"""Окно приложения вместо меню в консоли.

Почему браузер, а не tkinter: страницу можно сделать симпатичной, не заводя
первую зависимость из PyPI — сервер собран на стандартном `http.server`,
внешний вид описан обычным CSS. Чтобы это не выглядело сайтом, страница
открывается в оконном режиме браузера (`--app=...`): ни вкладок, ни адресной
строки — обычное окно, которое живёт в панели задач само по себе.

Что важно знать про устройство:

* Длинные действия (сессия, публикация) идут в фоновом потоке, по одному
  за раз — телефон один, и двум хозяевам его не поделить. За этим следит
  `Runner`; расписание и очередь только ставят в эту очередь работу, сами
  телефон не занимая (`Keeper`, `Dispatcher`).
* Строки прогона попадают на страницу через `runlog.set_sink`: тот же самый
  журнал, что печатается в консоли, дублируется в окно.
* Состояние телефона опрашивается по расписанию и кэшируется. Страница
  спрашивает раз в секунду, а дёргать adb с такой частотой нельзя — во время
  сессии каждый лишний вызов отнимает время у самой сессии.

Несколько телефонов (2026-10-30: «чтобы он мог полностью независимо работать
не с одним телефоном… нужно, чтобы они работали одновременно», и «даже
переключиться между телефонами не даёт, если у одного из них сессия»). Всё
перечисленное выше живёт в процессе ОДНОГО телефона — `run_worker`, «окно без
окна». Окно (`run`) — пульт: телефоном не правит само, поднимает службу
каждому подключённому (`fleet`), а запросы страницы пересылает службе того
телефона, что выбран наверху. Переключение — мгновенно и в любой момент:
ничьи пути и очереди при этом не переставляются.
"""
import abort
import datetime as dt
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

import adb
import config
import device
import devices
import fleet
import gate
import interests
import jobs
import plan
import prefs
import runlog
import scheduler
import stats
import usbdiag
import vision

HOST = "127.0.0.1"
PORT = 8765

# Токен от чужих вкладок. Сервер слушает только localhost, но любая открытая
# в браузере страница тоже может послать запрос на 127.0.0.1 — а тут кнопки,
# которые двигают живой телефон. Токен выдаётся самой странице при загрузке,
# и без него изменяющие запросы не принимаются.
TOKEN = secrets.token_urlsafe(24)

# Кто этот процесс: окно-пульт («hub») или служба одного телефона («worker»).
# Ни то ни другое — прежний режим «окно само ведёт телефон»: так работают
# проверки, которые поднимают классы окна прямо в своём процессе.
ROLE = {"hub": False, "worker": False, "closing": False}


def _base_dir():
    """Каталог с ресурсами: рядом с кодом, а в сборке — во временной распаковке."""
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------- действия

class Runner:
    """Одно длинное действие за раз плюс его журнал для страницы."""

    LIMIT = 4000        # строк в памяти; сессия бывает часовой

    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self.title = ""
        self.lines = []
        self.started_at = 0.0
        self.on_done = []      # кого разбудить, когда телефон освободился
        self.on_cancel = []    # кому сказать, что остановили кнопкой
        # Сессию остановили не кнопкой, а ради поста ко времени: остаток
        # потом досматривается (см. `preempt`, `Keeper._finished`).
        self.preempted = False

    def busy(self):
        thread = self._thread
        return thread is not None and thread.is_alive()

    def log(self, line):
        with self._lock:
            # Отчёты приходят и целыми кусками с переводами строк: на странице
            # это должны быть отдельные строки, иначе разъедется вёрстка.
            self.lines.extend(str(line).split("\n"))
            if len(self.lines) > self.LIMIT:
                del self.lines[:len(self.lines) - self.LIMIT]

    def tail(self, since):
        """Строки, которых страница ещё не видела, и сколько их всего."""
        with self._lock:
            total = len(self.lines)
            since = max(0, min(int(since), total))
            return total, self.lines[since:]

    def start(self, title, fn):
        # Проверку и захват держим под одним замком. Претендентов на телефон
        # четверо — кнопки, расписание, сторож очереди и бот, — и раздельные
        # `busy()` и `start()` позволяли двоим проскочить одновременно: оба
        # видели «свободно» до того, как первый успел занять место.
        with self._lock:
            if ROLE["closing"]:
                # Служба телефона закрывается: расписание или бот не должны
                # успеть начать новое, пока она ждёт конца текущего.
                raise RuntimeError("программа закрывается — новое не начинаю")
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError(f"сейчас идёт другое действие: {self.title}")
            self.lines = []
            self.title = title
            self.started_at = time.time()
            self.preempted = False
            abort.clear()      # сбрасываем прошлую остановку до запуска потока
            self._thread = threading.Thread(target=self._wrap(fn), daemon=True)
            self._thread.start()

    def _wrap(self, fn):
        """Обёртка вокруг работы: журнал, перехват падений, побудка ждущих."""

        def wrapper():
            previous = runlog.set_sink(self.log)
            try:
                fn()
            except Exception as e:                  # поток не должен падать молча
                self.log(f"ОШИБКА: {type(e).__name__}: {e}")
            finally:
                runlog.set_sink(previous)
                # Кто-то мог ждать освободившийся телефон — например,
                # отложенная публикация из очереди. Будим сразу, а не через
                # десять секунд опроса: «сразу после сессии» должно значить
                # именно сразу.
                for hook in list(self.on_done):
                    try:
                        hook()
                    except Exception:
                        pass

        return wrapper

    def preempt(self, why):
        """Приостановить СЕССИЮ ради поста с точным временем.

        Не `cancel`: та для кнопки «Остановить» и отменяет остаток блока
        расписания. Здесь сессия просто уступает телефон, а сторож расписания
        потом её досмотрит.
        """
        if not self.busy() or not self.title.startswith("сессия") or self.preempted:
            return False
        self.preempted = True
        abort.request()
        self.log(f"приостанавливаю сессию: {why}")
        return True

    def cancel(self):
        """Оборвать то, что идёт. Поток не убиваем — просим его закончить.

        Паузы агента спят через `abort.sleep`, поэтому просьба замечается
        сразу, а не после «отвлёкся на сорок секунд».
        """
        if not self.busy():
            return False
        abort.request()
        self.log("остановка по кнопке...")
        for hook in list(self.on_cancel):
            try:
                hook()
            except Exception:
                pass
        return True


class Keeper:
    """Расписание, у которого нет выключателя.

    Раньше служба сама была длинным действием и занимала единственный слот
    Runner целиком: включил — и кнопки «смотреть ленту» и «опубликовать»
    заблокированы до вечера. Поэтому её и приходилось выключать руками.

    Теперь она не работает, а **сторожит**: раз в полминуты смотрит, не
    подошло ли время очередного пункта плана, и если телефон свободен —
    ставит это действие в ту же общую очередь, что и кнопки. Пока правила в
    расписании есть, выключать её незачем: сама она телефон не занимает.

    Пункт помечается сделанным ДО запуска — иначе прерванная кнопкой
    «Остановить» сессия начиналась бы заново через полминуты.
    """

    EVERY = 30.0

    def __init__(self, runner):
        self.runner = runner
        self._wake = threading.Event()
        self.day = None
        self.schedule = []
        self.done = set()
        self.running = None      # какой пункт плана сейчас идёт
        self.running_since = 0.0   # когда он начался — для досмотра остатка
        self.running_seconds = 0.0
        self._stats_lock = threading.Lock()

    def rules(self):
        """Сколько включённых правил в расписании. Ноль — сторожить нечего."""
        return sum(1 for r in plan.load() if r.get("вкл", True))

    def live(self):
        return bool(self.rules())

    def reload(self):
        """Расписание поменяли — разыграть день заново."""
        self.day = None
        self._wake.set()

    def start(self):
        self.runner.on_done.append(self._finished)
        self.runner.on_cancel.append(self._cancelled)
        self._wake.set()        # первый круг сразу, а не через полминуты
        threading.Thread(target=self._loop, daemon=True).start()

    def _finished(self):
        """Действие закончилось. Если сессию прервали ради поста ко времени —
        вставить её остаток сразу следом, чтобы досмотреть после публикации."""
        i, self.running = self.running, None
        if i is not None and self.runner.preempted and i < len(self.schedule):
            when, kind, arg = self.schedule[i]
            left = self.running_seconds - (time.time() - self.running_since)
            if kind == "session" and arg and left >= scheduler.MIN_PIECE_SEC:
                self.schedule.insert(i + 1, (dt.datetime.now(), "session", (arg[0], left)))
                self.done = {j + 1 if j > i else j for j in self.done}
                scheduler._publish(self.day, self.schedule, self.done)
                self.runner.log(f"досмотрю остаток сессии {arg[0]} после публикации: "
                                f"{left / 60:.0f} мин")
        self._wake.set()

    def _cancelled(self):
        """«Остановить» посреди смешанного блока — отменить и его остаток.

        Иначе остановка не останавливала ничего: сессия обрывалась, телефон
        освобождался, и сторож тут же запускал следующий кусок блока — его
        время как раз подошло (жалоба 2026-10-01 «не может остановиться»).
        """
        i = self.running
        if i is None or i >= len(self.schedule):
            return
        skipped = 0
        now = dt.datetime.now()
        while i + 1 < len(self.schedule) and scheduler.chained(self.schedule, i, now):
            i += 1
            if i not in self.done:
                self.done.add(i)
                skipped += 1
        if skipped:
            scheduler._publish(self.day, self.schedule, self.done)
            self.runner.log(f"остаток блока отменён: {skipped} сесс.")

    def _digest(self):
        try:
            import telegram_bot

            said = telegram_bot.digest()
            if said:
                self.runner.log(said)
        except Exception as e:
            self.runner.log(f"подборка ссылок: {type(e).__name__}: {e}")

    def _day_stats(self, now):
        if not self._stats_lock.acquire(blocking=False):
            return                      # прошлый круг ещё шлёт — не дублировать
        try:
            for said in scheduler.maybe_day_stats(now):
                self.runner.log(said)
        finally:
            self._stats_lock.release()

    def _loop(self):
        while True:
            self._wake.wait(self.EVERY)
            self._wake.clear()
            try:
                self._tick()
            except Exception as e:
                # Сторож не имеет права падать: без него расписание мертво.
                self.runner.log(f"расписание: {type(e).__name__}: {e}")

    def _tick(self):
        now = dt.datetime.now()
        if now.date() != self.day:
            # Смена суток (или первый круг): хвост вчерашнего блока, который
            # идёт через полночь, переносим, а не теряем.
            carried = []
            if self.day is not None and self.schedule:
                carried = scheduler.carry_over(
                    self.schedule, self.done, self.running,
                    dt.datetime.combine(now.date(), dt.time()))
            self.day = now.date()
            fresh = scheduler._plan_for_today(self.day)
            # Пункты, время которых прошло до запуска окна, догонять не надо:
            # открыв программу вечером, не хочется получить пачку сессий
            # за весь день сразу.
            past = scheduler._already_past(fresh, now)
            rows = [(item, i in past, False) for i, item in enumerate(fresh)] + carried
            rows.sort(key=lambda r: r[0][0])
            self.schedule = [r[0] for r in rows]
            self.done = {i for i, r in enumerate(rows) if r[1]}
            running = [i for i, r in enumerate(rows) if r[2]]
            self.running = running[0] if running else None
            scheduler._publish(self.day, self.schedule, self.done)

        # Подборка ссылок и итог дня телефона не касаются: идут и посреди
        # сессии. Раньше пункт «подборка ссылок» доходил до разбора сессии
        # (`app, seconds = arg` при arg=None) и падал — в окне вечерняя
        # подборка не приходила вовсе (поймано 2026-10-16).
        for i, (when, kind, arg) in enumerate(self.schedule):
            if kind == "links" and i not in self.done and now >= when:
                self.done.add(i)
                scheduler._publish(self.day, self.schedule, self.done)
                threading.Thread(target=self._digest, daemon=True).start()
        threading.Thread(target=self._day_stats, args=(now,), daemon=True).start()

        if config.stop_requested() or self.runner.busy():
            return
        # Подошла публикация — телефон сначала ей: она ждёт точного времени,
        # а сессия свой остаток досмотрит следом.
        if jobs.due() is not None:
            return

        for i, (when, kind, arg) in enumerate(self.schedule):
            if i in self.done or now < when or kind == "links":
                continue
            self.done.add(i)
            if kind == "session" and arg and arg[1]:
                left = scheduler.trimmed(arg[1], (now - when).total_seconds())
                if left is None:
                    self.runner.log(f"пропускаю сессию {arg[0]} на {when:%H:%M}: "
                                    "телефон был занят, её время уже вышло")
                    continue
                if left < arg[1]:
                    self.runner.log(f"сессия {arg[0]} начинается позже плана — "
                                    f"укорачиваю до {left / 60:.0f} мин, чтобы "
                                    "кончить в окне")
                    arg = (arg[0], left)
            scheduler._publish(self.day, self.schedule, self.done)
            self.running = i
            self.running_since = time.time()
            self.running_seconds = float(arg[1] or 0) if kind == "session" and arg else 0.0
            if kind == "post":
                self.runner.start("публикация по расписанию", lambda: (
                    scheduler.scan_watch_dir(), scheduler.run_post_job(_tell)))
            else:
                app, seconds = arg
                keep = scheduler.chained(self.schedule, i, now)
                self.runner.start(
                    f"сессия {app}",
                    lambda a=app, sec=seconds, k=keep: scheduler.run_session(
                        a, sec, notify=None, keep_open=k))
            return                      # одно действие за раз, остальное подождёт

        # Аналитика аккаунтов (профили трёх сетей) — тоже действие с
        # телефоном, через общую очередь. Раз в день, к итогу дня, и только
        # когда по плану ничего не ждёт: расписание человека важнее (иначе
        # сессия, чьё время подошло, опаздывала бы и укорачивалась).
        try:
            import accstats

            if accstats.due(now):
                self.runner.start("аналитика аккаунтов",
                                  lambda: accstats.collect_all(log=runlog.Log("аналитика аккаунтов")))
        except Exception as e:
            self.runner.log(f"аналитика аккаунтов: {type(e).__name__}: {e}")

        # Утренняя пробная публикация (без финальной кнопки) — после всего
        # остального и только на свободном телефоне.
        try:
            import routecheck

            if not self.runner.busy() and routecheck.due(now):
                self.runner.start("пробная публикация",
                                  lambda: routecheck.run(runlog.Log("пробная публикация")))
        except Exception as e:
            self.runner.log(f"пробная публикация: {type(e).__name__}: {e}")


# ---------------------------------------------------------- состояние

class Dispatcher:
    """Очередь публикуется сама — без кнопки и без включённой службы.

    Раньше видео, присланное боту, могло осесть в очереди навсегда: бот
    публикует сразу, но если в этот момент шла сессия, задача оставалась
    ждать, а ждать её было некому. Теперь ждёт этот сторож: телефон
    освободился, время задачи пришло — публикуем.
    """

    EVERY = 10.0

    def __init__(self, runner):
        self.runner = runner
        self._wake = threading.Event()

    def start(self):
        # Сессия кончилась — проверяем очередь тут же, не досыпая свои
        # десять секунд. Видео, присланное во время сессии, публикуется
        # сразу по её окончании.
        self.runner.on_done.append(self._wake.set)
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self._wake.wait(self.EVERY)
            self._wake.clear()
            self._tick()

    def _tick(self):
        if self.runner.busy():
            # Публикация не ждёт конца сессии: сессия приостанавливается,
            # её остаток досмотрится потом (`Keeper._finished`). Просьба
            # 2026-10-27: «если постинг запланирован и в его время идёт
            # сессия — сессия прерывается и происходит постинг». Раньше
            # прерывал только пост с точным временем, а задача из окна
            # ждала конца сессии. Пост ко времени — первым, если подошли оба.
            try:
                job = jobs.due_exact() or jobs.due()
                if job is not None:
                    self.runner.preempt(f"пора публиковать задачу #{job['id']}")
            except Exception:
                pass
            return
        try:
            # Телефон свободен, а задача «публикуется» — её публикацию
            # оборвали (программа закрылась). Повторять сами не будем.
            jobs.interrupt_running()
            scheduler.scan_watch_dir()          # видео, брошенные в watch/
            if jobs.due() is None:
                return
            self.runner.start("публикация из очереди",
                              lambda: scheduler.run_post_job(notify=_tell))
        except Exception:
            # Сторож не имеет права падать: он единственный, кто
            # разгребает очередь в простое.
            pass


class Probe:
    """Состояние телефона, зрения и клавиатуры — с кэшем.

    Опрос стоит доли секунды, но страница обновляется раз в секунду, а во
    время сессии любой лишний вызов adb крадёт время у неё же. Поэтому
    опрашиваем раз в REFRESH секунд и никогда — пока идёт действие.
    """

    REFRESH = 12.0

    def __init__(self, runner):
        self.runner = runner
        self.data = {
            "phone": {"ok": False, "text": "проверяю..."},
            "vision": {"ok": False, "text": "проверяю..."},
            "keyboard": {"ok": False, "text": "проверяю..."},
            "devices": [],
            # Список моделей меняется редко, а `lms ls` стоит секунду —
            # обновляем его вместе с остальным опросом, а не на каждый запрос.
            "models": [],
        }
        self.checked_at = 0.0

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def refresh_soon(self):
        """Сбросить кэш: следующий круг опросит заново."""
        self.checked_at = 0.0

    def _loop(self):
        while True:
            if not self.runner.busy() and time.time() - self.checked_at >= self.REFRESH:
                try:
                    self._refresh()
                except Exception as e:
                    self.data["phone"] = {"ok": False,
                                          "text": f"сбой опроса: {type(e).__name__}"}
                self.checked_at = time.time()
            time.sleep(1.0)

    def _refresh(self):
        # Список телефонов для выпадающего списка. Имя модели спрашиваем у
        # каждого: серийник «74eed241» человеку ничего не говорит.
        found = []
        for serial, state in adb.devices():
            name = ""
            # Модель спрашиваем только у телефона без имени. Раньше — у всех
            # и каждые 12 с, причём в КАЖДОЙ службе: при 20 телефонах это
            # ~400 лишних обращений к adb за круг (17.12).
            if state == "device" and devices.name_of(serial) == serial:
                try:
                    name = adb.raw("-s", serial, "shell", "getprop",
                                   "ro.product.model", check=False,
                                   timeout=10).strip()
                except adb.AdbError:
                    name = ""
            if name:
                devices.remember(serial, name)
            found.append({"serial": serial, "state": state,
                          "name": devices.name_of(serial),
                          "link": "по сети" if ":" in serial else "кабель"})
        self.data["devices"] = found

        live = [d["serial"] for d in found if d["state"] == "device"]
        self.data["live"] = live
        if not live:
            self.data["phone"] = {"ok": False, "text": "не подключён"}
            self.data["keyboard"] = {"ok": False, "text": "телефона нет"}
        else:
            # Выбранный телефон не трогаем: пространство открыто именно его,
            # и опрос не имеет права увести работу на соседний.
            if not config.SERIAL:
                adb.prefer(live[0] if len(live) > 1 else None)
            model = adb.shell("getprop ro.product.model", check=False).strip()
            release = adb.shell("getprop ro.build.version.release", check=False).strip()
            screen = device.screen_state()
            by_cable = any(":" not in s for s in live)
            self.data["phone"] = {
                "ok": True,
                "text": f"{model or 'телефон'} · Android {release or '?'}",
                "screen": screen,
                "link": "кабель" if by_cable else "по сети",
            }
            keyboard = device.has_adb_keyboard()
            if keyboard:
                self.data["keyboard"] = {"ok": True, "text": "включена"}
            elif device.adb_keyboard_installed():
                self.data["keyboard"] = {"ok": False,
                                         "text": "установлена, но выключена"}
            else:
                self.data["keyboard"] = {"ok": False, "text": "нет — русский текст не введётся"}

        vis_ok, vis_info = vision.available()
        self.data["vision"] = {
            "ok": bool(vis_ok),
            "text": f"{vis_info} · {vision.where()}" if vis_ok else vis_info,
            "where": vision.where(),
        }
        try:
            self.data["models"] = vision.installed_models()
        except Exception:
            self.data["models"] = []


RUNNER = Runner()
KEEPER = Keeper(RUNNER)
PROBE = Probe(RUNNER)
DISPATCHER = Dispatcher(RUNNER)


def _start_bot():
    """Поднять Telegram-приёмник и отдать ему общую очередь действий.

    Через `set_submit` публикация из бота встаёт в тот же `Runner`, что и
    кнопки: телефон один, и пост не должен начаться посреди сессии.

    Читатель у Telegram ровно один: `getUpdates` отдаёт второму 409, и тогда
    ломаются оба — сообщения начинают доставаться случайному. Поэтому бота
    берём под тот же замок, что и службы телефонов. Окно в этой очереди
    первое по праву: оно и есть место, куда человек смотрит.
    """
    import telegram_bot

    # У каждого телефона свой бот (или общий — у одного телефона). Окно
    # читает бота ВЫБРАННОГО телефона: пост из него публикуется здесь же, на
    # этом телефоне. Сменили телефон — сменился и бот (`_switch_bot`).
    token = telegram_bot.load_settings()["token"]
    bot = telegram_bot._bot_of(token)
    if not token:
        _drop_bot_gate()
        return
    if _BOT_GATE["gate"] is not None and (_BOT_GATE["bot"] != bot or not _BOT_GATE["gate"].held()):
        telegram_bot.stop()
        _drop_bot_gate()
    if _BOT_GATE["gate"] is None:
        g = fleet.telegram_gate(bot)
        try:
            g.acquire(timeout=0.5)
        except gate.Timeout:
            print("Telegram-бота этого телефона уже читает служба телефона — "
                  "окно его не поднимает")
            _BOT_ELSEWHERE["yes"] = True
            return
        # Держим ссылку: замок живёт, пока жив объект. И второй раз его не
        # берём — свой же замок второй раз не даётся, и сохранение нового
        # токена раньше кончалось ложным «бота ведёт служба телефона».
        _BOT_GATE.update(gate=g, bot=bot)
        _BOT_ELSEWHERE["yes"] = False

    telegram_bot.set_submit(RUNNER.start)
    telegram_bot.start_background()


def _drop_bot_gate():
    g = _BOT_GATE.get("gate")
    if g is not None:
        try:
            g.release()
        except Exception:
            pass
    _BOT_GATE.update(gate=None, bot="")
    _BOT_ELSEWHERE["yes"] = False


def _switch_bot():
    """Телефон в окне сменили: бросить бота прежнего, поднять бота нового."""
    import telegram_bot

    telegram_bot.stop()
    _drop_bot_gate()
    _start_bot()


_BOT_ELSEWHERE = {"yes": False}
_BOT_GATE = {"gate": None, "bot": ""}


_TUNING = {"at": 0.0, "key": None, "rows": []}


def _tuning_state(taste):
    """Насколько настроена лента каждой соцсети — для вкладки «Вкусы».

    Страница спрашивает состояние раз в секунду, а считать это — три запроса к
    базе. Кэш на полминуты; поменяли вкусы — пересчёт сразу.
    """
    if not (taste.get("тема") or taste.get("язык")):
        return []
    key = (taste.get("тема"), taste.get("язык"))
    if _TUNING["key"] == key and time.time() - _TUNING["at"] < 30:
        return _TUNING["rows"]
    rows = []
    for app in _apps():
        try:
            t = interests.tuning(app["id"], taste)
        except Exception:
            continue
        rows.append({"id": app["id"], "title": app.get("title") or app["id"],
                     "stage": t["этап"], "lang": t["язык"], "topic": t["тема"],
                     "lang_seen": t["языков_учтено"], "topic_seen": t["тем_учтено"],
                     "langs": t["языки"], "need": t["порог"], "boost": t["усиление"],
                     "per_lang": t["по_языкам"],
                     "videos": t["роликов"], "text": t["текст"]})
    _TUNING.update(at=time.time(), key=key, rows=rows)
    return rows


def _bot_state():
    import telegram_bot

    cfg = telegram_bot.load_settings()
    trouble = telegram_bot.trouble()
    if _BOT_ELSEWHERE["yes"] and not telegram_bot.running():
        trouble = "бота ведёт служба телефона в другом процессе этой программы"
    import tgserver

    api_id, api_hash = telegram_bot.api_keys()
    if tgserver.url():
        size = "видео до 2 ГБ" if tgserver.is_local() is not False else \
            "но он запущен без --local — видео до 20 МБ"
        big = f"сервер Telegram: {tgserver.source() or 'на этом ПК'} — {size}"
    elif telegram_bot.server_url():
        big = (f"сервер по адресу {telegram_bot.server_url()} не отвечает — видео до 20 МБ "
               "(облако)")
    elif api_id and api_hash:
        big = "свой сервер не поднялся: " + (tgserver.why() or "ещё запускается…")
    else:
        big = ("видео до 20 МБ (облако Telegram). Уже запущенный сервер Bot API "
               "находится сам; нет его — впиши api_id и api_hash, и программа поднимет свой")
    return {"token": bool(cfg["token"]), "owner": cfg["owner"],
            "running": telegram_bot.running(), "trouble": trouble,
            "api": bool(api_id and api_hash), "big": big,
            "groups": telegram_bot.groups_text(),
            "phone": devices.name_of(config.SERIAL) if config.SERIAL else "",
            "username": telegram_bot._saved().get("username", ""),
            "server_url": telegram_bot.server_url(),
            "bots": _bots_list(),
            "setup": telegram_bot.setup() if cfg["token"] else None}


def _bots_list():
    """Боты всех телефонов: чей, как зовут, кто его сейчас читает."""
    import telegram_bot

    mine = telegram_bot._bot_of(telegram_bot.load_settings()["token"])
    rows = []
    for b in telegram_bot.bots():
        bot = telegram_bot._bot_of(b["token"])
        if bot == mine and telegram_bot.running():
            where = "работает здесь, в окне"
        elif fleet.bot_busy(bot):
            where = "работает в службе телефона"
        else:
            where = ("не запущен — выбери телефон в окне или запусти его службу во «Флоте»"
                     if b["serial"] else "ещё ничей — достанется телефону, который его запустит")
        rows.append({"phone": devices.name_of(b["serial"]) if b["serial"] else "",
                     "bot": "@" + b["username"] if b["username"] else f"бот {bot}",
                     "where": where, "current": bot == mine})
    return rows


def _tell(text):
    """Сказать в Telegram, если бот настроен. Молча промолчать, если нет.

    Нужно отложенной публикации: видео прислали во время сессии, опубликовал
    его сторож спустя полчаса — и без этой строки человек не узнал бы, что
    оно вообще вышло.
    """
    try:
        import telegram_bot

        if telegram_bot.load_settings()["token"]:
            telegram_bot.send(str(text))
    except Exception:
        pass


def _chosen():
    """Выбранное мышкой — для страницы. Ключ наружу не уходит.

    Страница сидит на localhost и под токеном, но показывать ключ ей всё
    равно незачем: он нужен только тому коду, который делает запрос.
    """
    data = dict(prefs.load())
    api = vision.provider() == vision.API
    data["has_key"] = bool(data["api_key"] or config.API_KEY.strip())
    data["api_key"] = ""
    data["has_pin"] = bool(device.read_pin())
    data["vision_provider"] = vision.provider()
    # Списков на странице по одному — того, кто сейчас отвечает. Показываем
    # то, что реально в силе: не выбрали своё — значит работает то, что
    # прописано в config.py, и выделенным должно быть именно оно.
    data["model"] = (config.API_MODEL if api else data["vision_model"])
    data["url"] = config.API_URL if api else config.VISION_URL
    data["presets"] = [{"id": k, "title": v[0], "url": v[1], "model": v[2]}
                       for k, v in config.API_PRESETS.items()]
    return data


def _queue():
    rows = []
    for r in jobs.running():
        rows.append({
            "id": r["id"], "running": True,
            "name": os.path.basename(r["video_path"]),
            "caption": r["caption"] or "",
            "targets": r["targets"],
            "when": "публикуется сейчас",
        })
    for r in jobs.pending():
        rows.append({
            "id": r["id"],
            "name": os.path.basename(r["video_path"]),
            "caption": r["caption"] or "",
            "targets": r["targets"],
            "when": time.strftime("%d.%m %H:%M", time.localtime(r["run_at"])),
        })
    return rows


_DRAW = {"day": None, "items": []}


def _today_plan():
    """Расписание на сегодня в человеческом виде.

    Служба работает по своему розыгрышу времени — если она поднята, берём
    план прямо у неё. Иначе разыгрываем сами, но **один раз в сутки**:
    `plan.for_date` каждый вызов выдаёт новое время внутри окна, а страница
    спрашивает состояние ежесекундно — цифры прыгали бы на глазах.
    """
    today = dt.date.today()

    if scheduler.CURRENT["day"] == today and scheduler.CURRENT["items"]:
        items = [(when, arg[0] if kind == "session" else None,
                  arg[1] if kind == "session" else None, kind)
                 for when, kind, arg in scheduler.CURRENT["items"]]
    else:
        if _DRAW["day"] != today:
            try:
                _DRAW["items"] = [(when, app, seconds, "session")
                                  for when, app, seconds in plan.for_date(today)]
            except Exception:
                _DRAW["items"] = []
            _DRAW["day"] = today
        items = _DRAW["items"]

    now = dt.datetime.now()
    lines, upcoming = [], ""
    for when, app, seconds, kind in items:
        if kind != "session":
            text = f"{when:%H:%M} — публикация"
        else:
            length = f", {seconds / 60:.0f} мин" if seconds else ""
            text = f"{when:%H:%M} — {app}{length}"
        past = when < now
        lines.append(text + (" · прошло" if past else ""))
        if not past and not upcoming:
            upcoming = f"{when:%H:%M}"
    return lines, upcoming


def _apps():
    """Ленты из recipes.json: что вообще можно смотреть.

    Список берётся из файла, а не из кода: добавил туда маршрут — приложение
    само появилось в окне и в расписании.
    """
    try:
        with open(config.RECIPES, encoding="utf-8") as f:
            feeds = json.load(f).get("_feed_apps", {})
    except (OSError, json.JSONDecodeError):
        feeds = {}

    out = []
    for name in config.FEED_APPS:
        cfg = feeds.get(name)
        if isinstance(cfg, dict) and cfg.get("package"):
            out.append({"id": name, "title": cfg.get("title") or name})
    return out or [{"id": "tiktok", "title": "TikTok"}]


def _minutes_text(value):
    """«30» или «20-40» — в файле это может быть число, а может быть пара."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return f"{float(value[0]):g}-{float(value[1]):g}"
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _plan_state():
    rules = []
    for i, rule in enumerate(plan.load(), start=1):
        rules.append({
            "n": i,
            "window": rule.get("окно", ""),
            "minutes": _minutes_text(rule.get("минут", "")),
            "days": rule.get("дни", ""),
            "app": rule.get("что") or config.FEED_APPS[0],
            "on": bool(rule.get("вкл", True)),
        })
    lines, upcoming = _today_plan()
    return {"rules": rules, "today": lines, "next": upcoming,
            "live": KEEPER.live()}


def _fleet_state():
    """Кто из телефонов сейчас работает своей службой.

    Список строится по ВСЕМ известным телефонам, а не по тем, кого запустило
    это окно: службы переживают закрытие окна (у них своё расписание), и
    новое окно должно их видеть, а не заводить вторую поверх.
    """
    rows = devices.known(_hub_live() if ROLE["hub"] else PROBE.data.get("live", []))
    seen = {d["serial"] for d in rows}

    # Телефоны, чьи службы мы ведём, но которых нет в списке известных.
    # Так бывает буднично: кабель выдернули посреди работы — телефон исчез
    # из `devices.known`, а служба осталась. Пропади он из списка, его нельзя
    # было бы даже остановить из окна.
    for serial, svc in list(fleet.FLEET.services.items()):
        if serial and serial not in seen and svc.running():
            rows.append({"serial": serial, "name": devices.name_of(serial),
                         "live": False, "link": "нет связи"})
            seen.add(serial)

    out = []
    for d in rows:
        st = fleet.FLEET.service(d["serial"]).state()
        st["live"] = d["live"]
        st["link"] = d["link"]
        if ROLE["hub"]:
            brief = HUB["brief"].get(d["serial"]) or {}
            st["here"] = d["serial"] == HUB["selected"]
            st["busy"] = bool(brief.get("busy"))
            st["action"] = brief.get("action", "")
        else:
            st["here"] = (d["serial"] == (config.SERIAL or ""))
        out.append(st)
    return out


def state(since=0):
    # Журнал отдаётся и здесь — на случай, если страница спросит состояние
    # раньше первого запроса за строками. Основной путь всё равно /api/log.
    total, lines = RUNNER.tail(since)
    taste = interests.load()
    running = RUNNER.busy()

    return {
        "phone": PROBE.data["phone"],
        "vision": PROBE.data["vision"],
        "keyboard": PROBE.data["keyboard"],
        "serving": KEEPER.live(),
        "spaces": devices.known(PROBE.data.get("live", [])),
        "device": config.SERIAL or "",
        "busy": running,
        "action": RUNNER.title if running else "",
        "elapsed": int(time.time() - RUNNER.started_at) if running else 0,
        "log": {"total": total, "lines": lines},
        "today": {
            "sessions": jobs.sessions_today(),
            "max_sessions": config.MAX_SESSIONS_PER_DAY,
            "posts": jobs.count_today("done"),
        },
        "queue": _queue(),
        "plan": _plan_state(),
        "fleet": _fleet_state(),
        "taste": {"topic": taste.get("тема", ""), "lang": taste.get("язык", ""),
                  "banned": taste.get("не_смотреть", ""),
                  "tuning": _tuning_state(taste)},
        "apps": _apps(),
        "bot": _bot_state(),
        "models": PROBE.data.get("models", []),
        "devices": PROBE.data.get("devices", []),
        "chosen": _chosen(),
        "post_times": list(config.POST_TIMES),
        # Куда можно постить — это не «какие ленты листаем»: в Threads агент
        # публикует, но ленту в нём не смотрит.
        "targets": list(scheduler.postspec.TITLES),
        "autostart": _autostart_state(),
    }


# ------------------------------------------------------------- команды

def _session(app, minutes):
    seconds = float(minutes) * 60 if minutes else None
    RUNNER.start(f"сессия {app}",
                 lambda: scheduler.run_session(app, seconds, notify=None,
                                               manual=True))


def _post_queue():
    RUNNER.start("публикация из очереди", lambda: scheduler.run_post_job())


def _save_upload(name, data):
    """Положить присланный файл в watch/ и сразу забрать в очередь."""
    name = os.path.basename(name or "").strip() or "video.mp4"
    # Имя приходит из браузера: чистим всё, что может увести запись из папки.
    name = re.sub(r"[^\w\s.()\[\]-]", "_", name, flags=re.UNICODE)
    # Длинное имя роняло запись с невнятной ошибкой файловой системы, да ещё
    # и с полным путём в тексте. Режем сами, оставляя расширение.
    stem, ext = os.path.splitext(name)
    name = stem[:80] + ext[:8]
    if not name.lower().endswith(scheduler.VIDEO_EXT):
        raise ValueError("нужен видеофайл: mp4, mov, mkv или webm")

    path = os.path.join(config.WATCH_DIR, name)
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path, n = f"{stem} ({n}){ext}", n + 1

    with open(path, "wb") as f:
        f.write(data)

    # Проверяем то, что реально легло на диск: браузер отдаёт байты как есть,
    # и оборванная передача выглядит нормальным файлом с правильным именем.
    why = scheduler.looks_like_video(path)
    if why:
        os.remove(path)
        raise ValueError(why)
    return os.path.basename(path)


COMMANDS = {}


def command(name):
    def wrap(fn):
        COMMANDS[name] = fn
        return fn
    return wrap


def session_blocked(app):
    """Почему сессия не начнётся. None — можно запускать.

    Заведено после того, как кнопка «Смотреть ленту» перестала работать
    после переноса и НИЧЕГО об этом не сказала: команда отвечала «ок»,
    сессия умирала через секунду, а причина оставалась в живом журнале,
    куда никто не смотрит. Теперь каждый отказ называется вслух.
    """
    if RUNNER.busy():
        return f"сейчас идёт другое: {RUNNER.title}"
    # Этот телефон может вести отдельная служба (см. fleet). Тогда кнопка в
    # окне — второй ведущий у одного аппарата: два маршрута перемешаются на
    # одном экране, и разобрать потом, кто куда нажал, будет нечем.
    # Служба телефона сама держит этот замок — себе она не помеха.
    if not ROLE["worker"] and fleet.busy_elsewhere(config.SERIAL or ""):
        return ("этот телефон уже ведёт своя служба — останови её "
                "во «Флоте» или открой другой телефон")
    if config.stop_requested():
        return "взведён стоп-кран — сними его, тогда пойдёт"
    if not adb.connected():
        return ("телефона не видно: кабель, «Отладка по USB» и подтверждение "
                "отпечатка на экране телефона")
    # Закрепить телефон ДО начала работы. Окно живёт часами, и телефон в нём
    # часто появляется уже после запуска: при старте его не было, закрепления
    # не случилось, а подключённый позже второй аппарат ломал каждую команду
    # («more than one device»). Стоит один вызов `adb devices`.
    adb.pin()
    try:
        import session as session_mod

        session_mod._feed_config(app)
    except Exception as e:
        return f"лента «{app}» не описана в recipes.json ({str(e)[:60]})"
    return None


@command("session")
def _cmd_session(body):
    app = body.get("app") or config.FEED_APPS[0]
    why = session_blocked(app)
    if why:
        return {"ok": False, "error": why}

    # Дневной лимит кнопку не держит: он стоит против разгона случайного
    # расписания, а нажатие руками — это уже решение (то же правило, что и
    # для правил, расставленных вручную). Но сказать об этом надо.
    over = jobs.sessions_today() >= config.MAX_SESSIONS_PER_DAY
    _session(app, body.get("minutes"))
    name = next((a["title"] for a in _apps() if a["id"] == app), app)
    return {"ok": True,
            "message": (f"дневной лимит уже выбран — иду по нажатию: {name}"
                        if over else f"смотрю ленту: {name}")}


@command("post-queue")
def _cmd_post_queue(body):
    _post_queue()
    return {"ok": True}


@command("device")
def _cmd_device(body):
    """Открыть пространство другого телефона.

    Переключать посреди работы нельзя: действие уже водит тот телефон, и
    смена путей на ходу увела бы очередь и кадры в чужую папку.
    """
    serial = str(body.get("serial", "")).strip()
    if ROLE["hub"]:
        # Пульт ничьих путей не переставляет — только показывает другой
        # телефон. Поэтому можно всегда, хоть посреди сессии на этом.
        HUB["selected"] = serial
        prefs.save(serial=serial)
        if serial and serial in _hub_live():
            fleet.FLEET.ensure(serial)
        return {"ok": True, "message": f"открыл телефон: {devices.name_of(serial)}"}
    if ROLE["worker"]:
        return {"ok": False, "error": "служба ведёт свой телефон — его не меняют"}
    if RUNNER.busy():
        return {"ok": False,
                "error": f"сейчас идёт «{RUNNER.title}» — сначала дождись или останови"}

    devices.use(serial)
    prefs.save(serial=serial)
    _plan_changed()
    PROBE.refresh_soon()
    _switch_bot()
    return {"ok": True, "message": f"открыл телефон: {devices.name_of(serial)}"}


@command("device-rename")
def _cmd_device_rename(body):
    serial = str(body.get("serial", "")).strip()
    live = _hub_live() if ROLE["hub"] else PROBE.data.get("live", [])
    if not serial or serial not in {d["serial"] for d in devices.known(live)}:
        return {"ok": False, "error": "телефон не найден"}
    try:
        name = devices.rename(serial, body.get("name", ""))
    except (ValueError, OSError) as e:
        return {"ok": False, "error": f"не удалось сохранить имя: {e}"}
    for d in HUB["devices"] if ROLE["hub"] else PROBE.data.get("devices", []):
        if d["serial"] == serial:
            d["name"] = name
    return {"ok": True, "message": f"имя телефона: {name}"}


@command("fleet-start")
def _cmd_fleet_start(body):
    """Поднять службу телефона: свой процесс, своё расписание.

    Телефон, открытый в этом окне, отдавать службе нельзя: окно водит его
    само (кнопки, сторож очереди, расписание внутри окна), и вдвоём они
    подерутся за экран.
    """
    serial = str(body.get("serial", "")).strip()
    if not serial:
        return {"ok": False, "error": "не сказано, какой телефон"}
    if not ROLE["hub"] and serial == (config.SERIAL or ""):
        if RUNNER.busy():
            return {"ok": False, "error": f"здесь идёт «{RUNNER.title}»"}
        return {"ok": False,
                "error": "этот телефон открыт в окне и работает отсюда. "
                         "Служба нужна для ОСТАЛЬНЫХ телефонов — открой "
                         "другой телефон, а этому нажми запуск"}
    # Две проверки, а не одна: замок ловит службу, поднятую откуда угодно,
    # а `alive` — нашу собственную. Вторую замок не видит, пока служба не
    # дошла до захвата телефона, и без неё окно молча заводило бы дубль.
    if fleet.busy_elsewhere(serial) or fleet.FLEET.service(serial).alive():
        return {"ok": False, "error": "служба этого телефона уже работает"}

    if not fleet.FLEET.start(serial):
        svc = fleet.FLEET.service(serial)
        return {"ok": False, "error": svc.stopped_reason or "не запустилась"}
    return {"ok": True, "message": f"служба запущена: {devices.name_of(serial)}"}


@command("fleet-stop")
def _cmd_fleet_stop(body):
    serial = str(body.get("serial", "")).strip()
    if not serial:
        return {"ok": False, "error": "не сказано, какой телефон"}
    name = devices.name_of(serial)
    if fleet.FLEET.stop(serial):
        return {"ok": True, "message": f"служба остановлена: {name}"}
    return {"ok": False,
            "error": f"{name}: за {fleet.STOP_GRACE:.0f} с не вышла — "
                     "смотри её журнал"}


@command("fleet-stop-all")
def _cmd_fleet_stop_all(body):
    """Останавливаем параллельно: по очереди вышло бы N × 45 секунд."""
    busy = [d["serial"] for d in _fleet_state() if d["running"]]
    if not busy:
        return {"ok": True, "message": "работающих служб нет"}
    fleet.FLEET.stop_all(pause=True)
    left = [devices.name_of(d["serial"]) for d in _fleet_state() if d["running"]]
    if left:
        return {"ok": False, "error": "не остановились: " + ", ".join(left)}
    return {"ok": True, "message": f"остановлено служб: {len(busy)}"}


@command("cancel")
def _cmd_cancel(body):
    """Остановить текущее действие.

    Расписание при этом не трогаем: пункт уже помечен сделанным, второй раз
    он не выстрелит, а следующий по плану — это уже другая сессия.
    """
    if not RUNNER.cancel():
        return {"ok": False, "error": "сейчас ничего не идёт"}
    return {"ok": True, "message": "останавливаю"}


@command("job-add")
def _cmd_job_add(body):
    path = (body.get("path") or "").strip('" ')
    if not os.path.exists(path):
        raise ValueError(f"файла нет: {path}")
    targets = scheduler.normalize_targets(body.get("targets") or body.get("target") or "")
    if not targets:
        raise ValueError("отметь хотя бы одну соцсеть в «Куда»")
    twin = jobs.duplicate_of(jobs.video_fingerprint(path), targets)
    if twin is not None:
        raise ValueError(f"это видео уже есть: задача #{twin['id']} ({twin['status']}) — "
                         "второй раз не ставлю")
    job_id = jobs.add(os.path.abspath(path), body.get("caption", ""), targets)
    return {"ok": True, "message": f"задача #{job_id} добавлена"}


@command("caption-last")
def _cmd_caption_last(body):
    """Подписать самую свежую задачу в очереди.

    Описание на странице вводится до перетаскивания файла — иначе пришлось бы
    городить форму поверх зоны загрузки. Файл прилетает отдельным запросом,
    поэтому подпись доклеивается к последней созданной задаче.
    """
    text = (body.get("caption") or "").strip()
    if not text:
        return {"ok": True}
    with jobs.connect() as con:
        row = con.execute(
            "SELECT id FROM jobs WHERE status='pending'" + jobs._mine()[0]
            + " ORDER BY id DESC LIMIT 1", jobs._mine()[1]
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "очередь пуста, подписывать нечего"}
        con.execute("UPDATE jobs SET caption=? WHERE id=?", (text, row["id"]))
    return {"ok": True, "message": "описание сохранено"}


@command("job-remove")
def _cmd_job_remove(body):
    with jobs.connect() as con:
        con.execute("DELETE FROM jobs WHERE id=? AND status='pending'",
                    (int(body["id"]),))
    return {"ok": True}


def _plan_changed():
    """Правило поменялось — и нарисованный план, и сторож устарели."""
    _DRAW["day"] = None
    KEEPER.reload()


@command("plan-add")
def _cmd_plan_add(body):
    plan.add(body.get("window", ""), body.get("minutes", ""),
             body.get("days") or "каждый день",
             app=body.get("app") or None)
    _plan_changed()
    return {"ok": True, "message": "правило добавлено"}


@command("plan-toggle")
def _cmd_plan_toggle(body):
    plan.enable(int(body["n"]), bool(body.get("on")))
    _plan_changed()
    return {"ok": True}


@command("plan-remove")
def _cmd_plan_remove(body):
    plan.remove(int(body["n"]))
    _plan_changed()
    return {"ok": True}


@command("taste")
def _cmd_taste(body):
    interests.set_choice(topic=body.get("topic", ""), lang=body.get("lang", ""),
                         banned=body.get("banned", ""))
    return {"ok": True}


@command("settings")
def _cmd_settings(body):
    """Выбор зрения, адреса, модели и телефона. Пусто = как в config.py."""
    changes = {}
    if "serial" in body:
        changes["serial"] = body["serial"]

    # Списки моделей и адреса у своего сервера и у сервиса по API разные,
    # поэтому выбор пишется в своё поле: переключение туда-обратно не должно
    # стирать чужой.
    where = str(body.get("vision_provider", "")).strip().lower()
    if where in (vision.LOCAL, vision.API):
        changes["vision_provider"] = where
    else:
        where = vision.provider()

    # Ключ приходит только когда его правда меняли: страница его не
    # показывает, и пустое поле значит «оставь как было», а не «сотри».
    # Стереть можно — для этого есть отдельный знак.
    key = str(body.get("api_key", "")).strip()
    switched = False
    if key:
        changes["api_key"] = "" if key == "-" else key
        # Вставили ключ, а «где считать» осталось на своём сервере. Раньше
        # ключ просто ложился в файл и не использовался ничем: `_endpoint`
        # подставляет его только на API. Человек видел «сохранено» и ровно
        # никакой разницы. Ключ вписывают затем, чтобы считать по API, —
        # переключаем сами и говорим об этом вслух.
        if key != "-" and where != vision.API:
            changes["vision_provider"] = where = vision.API
            switched = True

        # Ключ от одного сервиса, а адрес стоит от другого — верим ключу:
        # его вставили только что, он и есть свежее намерение. Иначе ключ
        # OpenRouter уходил бы стучаться в DashScope и получал 401, причём
        # с виду «ключ неверный», хотя неверен адрес.
        # Свой адрес, набранный руками, не трогаем: его в списке нет, и
        # подменять его угадкой нельзя.
        if key != "-":
            want = config.preset_for_key(key)
            now = config.preset_for_url(config.API_URL)
            if now and now != want:
                _, url, model = config.API_PRESETS[want]
                changes["api_url"] = url
                changes["api_model"] = model

    # Поля может не быть вовсе — так приходит переключение «где считать».
    # Тогда прежний выбор не трогаем. А при самопереключении по ключу их
    # брать НЕЛЬЗЯ: на странице в этот момент показаны адрес и модель
    # своего сервера, и они уехали бы в поля сервиса — зрение ушло бы
    # стучаться ключом в localhost.
    api = where == vision.API
    if not switched:
        if "vision_model" in body:
            changes["api_model" if api else "vision_model"] = body["vision_model"]
        if "url" in body:
            changes["api_url" if api else "vision_url"] = _clean_url(body["url"])

    data = prefs.save(**changes)
    # `prefs.save` сбросил кэш списка моделей, `refresh_soon` — кэш опроса:
    # ближайший круг спросит сервис заново, и выпадающий список сам
    # наполнится моделями нового ключа.
    #
    # Спрашивать прямо здесь НЕЛЬЗЯ, хотя соблазн был: обработчик запроса
    # ушёл бы в сеть на пятнадцать секунд таймаута, окно на это время
    # замирает, а стенды настроек (`key_only`, `keys_ui`) начинают ломиться
    # к настоящему сервису — они и поймали это первыми.
    PROBE.refresh_soon()

    # Ключ только что вписали — спрашиваем сервис прямо сейчас. Молчание
    # тут стоит дороже полсекунды ожидания: неверный ключ иначе всплывает
    # посреди сессии и выглядит как «зрение само отвалилось».
    if api and key and key != "-":
        good, said = vision.check_and_remember()
        if not good:
            # Сервис не принял ключ — но виноват может быть АДРЕС, а не ключ.
            # Угадка по началу строки врёт: OpenRouter выдаёт и обычные
            # `sk-…`, такой ключ уходил в DashScope, получал 401, и окно
            # объявляло рабочий ключ недействительным (поймано на живом
            # ключе). Поэтому спрашиваем сами сервисы, кто его признаёт.
            pid, url, visual, model = vision.detect_service(key)
            title = config.API_PRESETS[pid][0] if pid else ""
            if pid and model:
                prefs.save(api_url=url, api_model=model)
                PROBE.refresh_soon()
                good, said = vision.check_and_remember()
                if good:
                    return {"ok": True,
                            "message": f"ключ оказался от «{title}» — "
                                       f"переключил адрес, выбрал модель "
                                       f"{model} (проверил: картинку видит), "
                                       f"всего визуальных: {len(visual)}"}
            if pid:
                # Сервис ключ признал, а смотреть кадры ему нечем. Так
                # устроен DeepSeek: ключ рабочий, моделей две, и обе только
                # с текстом. Сказать про это прямо важнее, чем отделаться
                # словом «недействителен»: чинить человеку надо не ключ.
                return {"ok": False,
                        "error": f"ключ принят сервисом «{title}», но моделей, "
                                 "которые видят картинки, у него нет — зрение "
                                 "на нём не заработает. Нужен ключ сервиса с "
                                 "визуальными моделями либо LM Studio в своей сети."}
            return {"ok": False, "error": "ключ сохранён, но " + said}
        head = "переключил на «по API», " if switched else ""
        return {"ok": True, "message": head + said}

    ok, model = vision.available()
    if not ok:
        model = "выбирается сама"
    phone = data["serial"] or "выбирается сам"
    return {"ok": True,
            "message": f"зрение: {vision.where()}, модель: {model}, "
                       f"телефон: {phone}"}


def _clean_url(value):
    """Адрес сервера в том виде, который нужен коду.

    Люди копируют адрес из документации как придётся: с `/chat/completions`
    на конце, без схемы, с лишней косой чертой. Просить дописать `/v1`
    руками — верный способ получить «сервис не отвечает» на ровном месте.
    """
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    # Пробел внутри — это не адрес, а фраза. Сказать об этом сразу честнее,
    # чем сохранить и получить невнятную сетевую ошибку на первом же кадре.
    if any(ch.isspace() for ch in url):
        raise ValueError(f"адрес не похож на адрес: «{url}»")
    if "://" not in url:
        url = "http://" + url
    for tail in ("/chat/completions", "/completions", "/models"):
        if url.endswith(tail):
            url = url[:-len(tail)]
    return url.rstrip("/")


@command("pin")
def _cmd_pin(body):
    """PIN экрана телефона — в `pin.txt` рабочей папки.

    У exe рабочая папка — `%LOCALAPPDATA%\\PhoneAgent`, и «положить pin.txt
    рядом с программой», как раньше говорила инструкция, человек не сможет:
    рядом с exe эту папку не видно. Поэтому PIN вписывается в окне. Наружу,
    как и ключ, не отдаётся — страница знает только, что он есть.
    """
    pin = str(body.get("pin", "")).strip()
    if pin == "-":
        try:
            os.remove(config.PIN_FILE)
        except FileNotFoundError:
            pass
        return {"ok": True, "message": "PIN стёрт — считаю, что блокировки нет"}
    if not pin.isdigit() or not 4 <= len(pin) <= 16:
        return {"ok": False, "error": "PIN — только цифры, от 4 до 16"}
    with open(config.PIN_FILE, "w", encoding="utf-8") as f:
        f.write(pin)
    return {"ok": True, "message": "PIN сохранён — телефон разблокирую сам"}


@command("keyboard")
def _cmd_keyboard(body):
    import setup as setup_mod

    setup_mod.assume_yes()
    ok = setup_mod.step_keyboard(adb.connected())
    PROBE.refresh_soon()
    if ok:
        return {"ok": True, "message": "клавиатура включена"}
    # Для exe README рядом нет — говорим, что делать, прямо тут. С ПК MIUI
    # ставить не даёт, но `step_keyboard` уже положил apk на сам телефон.
    return {"ok": False,
            "error": "не вышло. Если телефон запретил установку с компьютера, "
                     "apk уже лежит на нём: Проводник → Download → "
                     "ADBKeyboard.apk → Установить, потом нажми кнопку ещё раз"}


@command("telegram")
def _cmd_telegram(body):
    """Сохранить настройки бота и поднять его."""
    import telegram_bot

    if "token" in body and str(body["token"] or "").strip() \
            and not telegram_bot.clean_token(body["token"]):
        return {"ok": False, "error": "это не похоже на токен бота — он выглядит "
                                      "так: 1234567890:AAH… (число, двоеточие, 35 знаков)"}
    if body.get("token"):
        # Один бот — один телефон: иначе двое разыгрывали бы одного бота, и
        # присланное видео уезжало бы на случайный телефон.
        other = telegram_bot.taken_by(telegram_bot.clean_token(body["token"]))
        if other:
            return {"ok": False, "error": f"этот бот уже у телефона «{devices.name_of(other)}». "
                                          "Для этого телефона создай в @BotFather "
                                          "отдельного бота (/newbot) и вставь его токен"}
    if any(k in body for k in ("token", "owner", "api_id", "api_hash", "server_url")):
        current = telegram_bot.load_settings()
        telegram_bot.save_settings(body.get("token", current["token"]),
                                   body.get("owner", current["owner"]),
                                   api_id=body.get("api_id"), api_hash=body.get("api_hash"),
                                   server_url=body.get("server_url"))
        # Новый токен — новый опрос с нуля, не дожидаясь, пока старый
        # долгий запрос (до 50 с) вернётся со старым токеном. Сначала бросаем
        # опрос и замок, потом `_start_bot` берёт замок НОВОГО бота и только
        # тогда опрашивает: иначе поток успевал бы читать чужого бота.
        telegram_bot.stop()
        _drop_bot_gate()
    ok, info = telegram_bot.check()
    if ok or telegram_bot.load_settings()["token"]:
        _start_bot()
    return {"ok": ok, "message" if ok else "error": info}


# ------------------------------------------- запуск вместе с Windows
#
# Ярлык в «Автозагрузке» (`install.set_autostart`). Команда пульта
# (`HUB_COMMANDS`): автозагрузка — дело компьютера, а не телефона, и
# включить её надо и тогда, когда ни один телефон не подключён.

def _autostart_state():
    import install

    return {"on": install.autostart_on(), "can": bool(getattr(sys, "frozen", False))}


@command("autostart")
def _cmd_autostart(body):
    import install

    ok, text = install.set_autostart(config.BASE, bool(body.get("on")))
    return {"ok": ok, "message" if ok else "error": text}


# ------------------------------------------- вход в Instagram для монтажа
#
# Просьба 2026-11-25: «я сделаю запасной акк, но его должно быть легко
# привязать в интерфейсе». Раньше вход давали только командой /login в теме
# «Монтаж» или файлом cookies.txt в Telegram. Теперь — кнопкой в окне: то же
# окно входа (`iglogin.login`), вход ложится туда же (`montage/cookies.txt`
# на этом ПК), и его видит монтаж любого телефона. Команды — самого окна
# (`HUB_COMMANDS`): вход принадлежит компьютеру, а не телефону.

IGLOGIN = {"busy": False, "text": "", "ok": None}


def _ig_state():
    from montaj import linkfetch

    until = linkfetch.cookie_until() if linkfetch.has_cookies() else 0
    if IGLOGIN["busy"]:
        text = "окно входа открыто на этом компьютере — войди в нём в ЗАПАСНОЙ аккаунт"
    elif linkfetch.has_cookies():
        text = ("вход есть" + (f", действует до {time.strftime('%d.%m.%Y', time.localtime(until))}"
                               if until else ""))
        if until and until < time.time():
            text = "вход устарел — войди заново"
    else:
        text = "входа нет — Instagram может не отдать ролик по ссылке"
    return {"busy": IGLOGIN["busy"], "has": linkfetch.has_cookies() and not (until and until < time.time()),
            "text": text, "last": IGLOGIN["text"], "last_ok": IGLOGIN["ok"]}


@command("ig-login")
def _ig_login(body):
    from montaj import iglogin

    if IGLOGIN["busy"]:
        return {"ok": True, "message": "окно входа уже открыто — войди в нём"}
    if not iglogin.browser():
        return {"ok": False, "error": "на компьютере нет ни Edge, ни Chrome — окно входа открыть "
                                      "нечем. Можно загрузить готовый cookies.txt"}
    IGLOGIN.update(busy=True, text="", ok=None)

    def run():
        try:
            IGLOGIN.update(text=iglogin.login(), ok=True)
        except Exception as e:                 # LoginError, ValueError и прочее — словами
            IGLOGIN.update(text=f"вход не забрал: {e}", ok=False)
        finally:
            IGLOGIN["busy"] = False

    threading.Thread(target=run, daemon=True, name="ig-login-ui").start()
    return {"ok": True, "message": "открыл окно входа Instagram — войди в запасной аккаунт"}


@command("ig-cookies")
def _ig_cookies(body):
    from montaj import linkfetch

    raw = str(body.get("text") or "")
    if not raw.strip():
        return {"ok": False, "error": "файл пустой"}
    try:
        said = linkfetch.save_cookies(raw)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    IGLOGIN.update(text=said, ok=True)
    return {"ok": True, "message": said}


@command("ig-logout")
def _ig_logout(body):
    from montaj import iglogin
    from montaj import linkfetch

    if IGLOGIN["busy"]:
        return {"ok": False, "error": "окно входа ещё открыто — закрой его или дождись входа"}
    for path in (linkfetch.COOKIES, linkfetch.COOKIES + ".tmp"):
        try:
            os.remove(path)
        except OSError:
            pass
    shutil.rmtree(iglogin.PROFILE, ignore_errors=True)
    IGLOGIN.update(text="вход стёрт с этого компьютера", ok=True)
    return {"ok": True, "message": "вход Instagram стёрт с этого компьютера"}


@command("bot-setup")
def _cmd_bot_setup(body):
    """Что бот делает и где, как часто шлёт статистику — сохранить из окна.

    Те же поля файла бота, что пишут команды /here и «/stats каждый день»:
    служба читает их при каждом сообщении, перезапускать бота не нужно."""
    import telegram_bot

    if not telegram_bot.load_settings()["token"]:
        return {"ok": False, "error": "сначала вставь токен бота"}
    try:
        message = telegram_bot.apply_setup(body)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "message": message, "setup": telegram_bot.setup()}


@command("montage-forget")
def _cmd_montage_forget(body):
    """«Очистить память» шаблона монтажа: принятое и отвергнутое."""
    import montaj
    import telegram_bot

    name = str(body.get("template") or "")
    if name not in [t["id"] for t in telegram_bot.montage_templates()["montage_templates"]]:
        return {"ok": False, "error": f"нет шаблона монтажа «{name}»"}
    montaj.forget(name)
    return {"ok": True, "message": "память шаблона очищена — «О чём канал» осталось"}


@command("bot-topic")
def _cmd_bot_topic(body):
    """Тема группы по ссылке — чтобы выбрать её в окне, даже если бот в ней
    ещё ничего не видел (списка тем Bot API не даёт)."""
    import telegram_bot

    try:
        message = telegram_bot.add_topic(body.get("link"), body.get("name"))
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "message": message}


@command("stats")
def _cmd_stats(body):
    # report() отдаёт СПИСОК строк, а не текст: без склейки страница печатала
    # его через запятую, одной кашей.
    lines = stats.report(int(body.get("days", 7)))
    if not isinstance(lines, str):
        lines = "\n".join(lines)
    return {"ok": True, "text": lines}


# --------------------------------------------------------------- сервер

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "PhoneAgent"

    def log_message(self, *args):
        pass                     # свой лог не нужен, окно и так перед глазами

    # ----- вспомогательное

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            pass                 # окно закрыли на полуслове — это не ошибка

    def _json(self, code, data):
        self._send(code, json.dumps(data, ensure_ascii=False))

    def _host_ok(self):
        """Защита от подмены имени: пускаем только по адресу localhost.

        Без этой проверки чужой домен, указывающий на 127.0.0.1, смог бы
        обращаться к серверу как к своему.
        """
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    # ----- запросы

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "нет", "text/plain; charset=utf-8")

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            try:
                with open(os.path.join(_base_dir(), "webui.html"),
                          encoding="utf-8") as f:
                    page = f.read()
            except OSError as e:
                return self._send(500, f"нет webui.html: {e}",
                                  "text/plain; charset=utf-8")
            page = page.replace("{{TOKEN}}", TOKEN)
            return self._send(200, page, "text/html; charset=utf-8")

        if parsed.path == "/help":
            # Инструкция лежит в рабочей папке, а у exe это скрытая
            # %LOCALAPPDATA%\PhoneAgent — самому её там не найти.
            try:
                with open(os.path.join(config.BASE, "ИНСТРУКЦИЯ.html"),
                          encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                return self._send(404, "инструкции нет", "text/plain; charset=utf-8")

        if parsed.path == "/api/state":
            global LAST_SEEN
            LAST_SEEN = time.time()        # страница жива — окно открыто
            since = int((query.get("since") or ["0"])[0])
            return self._json(200, _hub_state(since) if ROLE["hub"] else state(since))

        if parsed.path == "/api/brief":
            # Сводка для переключателя телефонов в пульте: занят ли и чем.
            running = RUNNER.busy()
            return self._json(200, {
                "busy": running, "action": RUNNER.title if running else "",
                "elapsed": int(time.time() - RUNNER.started_at) if running else 0,
                "phone": PROBE.data.get("phone", {})})

        if parsed.path == "/api/log":
            # Только строки прогона. Отдельно от состояния, потому что за
            # журналом страница ходит втрое чаще: иначе строка о ролике
            # появлялась уже после того, как агент его пролистнул.
            since = int((query.get("since") or ["0"])[0])
            if ROLE["hub"]:
                return self._json(200, _hub_log(since))
            total, lines = RUNNER.tail(since)
            running = RUNNER.busy()
            return self._json(200, {
                "total": total, "lines": lines, "busy": running,
                "action": RUNNER.title if running else "",
                "elapsed": int(time.time() - RUNNER.started_at) if running else 0,
            })

        if parsed.path == "/api/fleet":
            # Журнал ОДНОЙ службы. Отдельным запросом, а не внутри состояния:
            # строк много, а смотрят их по одному телефону за раз — тому,
            # что раскрыт на странице.
            serial = (query.get("serial") or [""])[0]
            since = int((query.get("since") or ["0"])[0])
            svc = fleet.FLEET.service(serial)
            total, lines = svc.tail(since)
            return self._json(200, dict(svc.state(), total=total, lines=lines))

        return self._send(404, "нет такой страницы", "text/plain; charset=utf-8")

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, "нет", "text/plain; charset=utf-8")

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)

        # «Окно закрывается» — страница шлёт это через sendBeacon, а он не умеет
        # заголовков, поэтому токен — в адресе. Ничего не делает, кроме отметки
        # времени: выходить или нет, решает `_quit_when_window_closes`.
        if parsed.path == "/api/bye":
            if (query.get("t") or [""])[0] != TOKEN:
                return self._json(403, {"ok": False, "error": "чужой запрос"})
            global BYE_AT
            BYE_AT = time.time()
            return self._send(204, "", "text/plain; charset=utf-8")

        if self.headers.get("X-Token") != TOKEN:
            # Тело дочитываем, прежде чем отказать: закрытое с непрочитанными
            # данными соединение Windows рвёт сбросом, и до клиента вместо 403
            # доходил обрыв (тест keys_ui падал через раз, 2026-10-30). Не
            # больше мегабайта — чужая страница не заставит читать гигабайты.
            try:
                self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 20))
            except (OSError, ValueError):
                pass
            return self._json(403, {"ok": False, "error": "чужой запрос"})
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""

        if parsed.path == "/api/upload" and ROLE["hub"]:
            # Видео ложится в очередь ТОГО телефона, что выбран наверху.
            return self._json(200, _hub_forward(self.path, raw=raw))

        if parsed.path == "/api/upload":
            targets = scheduler.normalize_targets((query.get("targets") or [""])[0])
            if not targets:
                return self._json(400, {"ok": False,
                                        "error": "отметь хотя бы одну соцсеть в «Куда»"})
            try:
                name = _save_upload((query.get("name") or [""])[0], raw)
            except (ValueError, OSError) as e:
                return self._json(400, {"ok": False, "error": str(e)})
            scheduler.DUPLICATES.clear()
            added = scheduler.scan_watch_dir(targets)
            if not added and scheduler.DUPLICATES:
                _n, twin_id, twin_status = scheduler.DUPLICATES[-1]
                what = {"done": "уже опубликовано", "running": "публикуется прямо сейчас"}.get(
                    twin_status, "уже в очереди")
                return self._json(200, {"ok": False,
                                        "error": f"это видео {what} (задача #{twin_id}) — "
                                                 "второй раз не ставлю"})
            return self._json(200, {"ok": True,
                                    "message": f"{name} — в очереди"
                                    if added else f"{name} принят"})

        name = parsed.path.rsplit("/", 1)[-1]
        handler = COMMANDS.get(name)
        if handler is None:
            return self._json(404, {"ok": False, "error": f"нет команды «{name}»"})

        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._json(400, {"ok": False, "error": "тело не разобралось"})

        if ROLE["hub"] and name not in HUB_COMMANDS:
            # Кнопки, очередь, расписание, вкусы, бот — у телефона, их делает
            # его служба.
            return self._json(200, _hub_forward("/api/" + name, body=body))

        try:
            result = handler(body) or {"ok": True}
            if ROLE["hub"] and name == "settings":
                _hub_broadcast("/api/prefs-reload")
            return self._json(200, result)
        except Exception as e:
            # Ошибка команды — обычное дело (кривое правило, занятый телефон),
            # и человек должен прочитать её в окне, а не в консоли.
            return self._json(200, {"ok": False, "error": f"{e}"})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ------------------------------------------------------ окно-пульт (hub)
#
# Телефоном пульт не правит. Он видит, какие телефоны подключены, держит у
# каждого службу (`fleet.FLEET.ensure`), раз в пару секунд спрашивает у служб
# короткую сводку («свободен» / «сессия tiktok») для переключателя наверху,
# а всё остальное пересылает службе ВЫБРАННОГО телефона.

HUB = {"selected": "", "devices": [], "names": {}, "brief": {}, "vision": None,
       "vision_at": 0.0}
HUB_EVERY = 2.0
# Команды самого пульта. Остальные — про телефон, их делает его служба.
HUB_COMMANDS = {"device", "device-rename", "fleet-start", "fleet-stop", "fleet-stop-all", "settings",
                "ig-login", "ig-cookies", "ig-logout", "autostart"}


def _hub_live():
    return [d["serial"] for d in HUB["devices"] if d["state"] == "device"]


# Сколько секунд подряд adb должен не видеть ни одного телефона (или не
# отвечать), прежде чем его перезапускать. 17.12, 8-20 телефонов: раньше
# хватало ОДНОГО пустого ответа, а перезапуск adb роняет все телефоны разом
# на 10-15 с — посреди сессий у всех. Настоящая «слепота» adb держится
# минутами (см. adb.heal_if_blind), так что 20 с ожидания ничего не стоят.
HUB_BLIND_AFTER = 20.0


def _hub_seen():
    """Список от adb — или None, если пустота/сбой пока слишком короткие,
    чтобы им верить: тогда окно оставляет прежний список как есть."""
    try:
        seen = adb.devices(strict=True)
    except adb.AdbError as e:
        usbdiag.adb_silent(e)
        seen = None
    if seen:
        HUB["blind_since"] = 0.0
        return seen
    now = time.time()
    HUB["blind_since"] = HUB.get("blind_since") or now
    if now - HUB["blind_since"] < HUB_BLIND_AFTER and HUB["devices"]:
        return None
    if HUB.get("healing"):
        return None                     # сервер уже перезапускают — не мешаем
    if adb.heal_if_blind():
        quiet = now - HUB["blind_since"]
        usbdiag.adb_restarted(quiet)
        print("[adb] телефонов не видно"
              + (f" уже {quiet:.0f} с" if quiet >= 1 else "")
              + " — перезапустил сервер adb", flush=True)
        try:
            seen = adb.devices(strict=True)
        except adb.AdbError:
            seen = None
    return seen or []


# Сколько секунд телефон должен быть потерян adb при ЖИВОМ USB, прежде чем
# лечить. 22.12: четыре телефона с одного хаба пропали из adb разом, Windows
# видела все девять, а окно молчало — оно умело лечить только полную «слепоту»
# (adb.heal_if_blind). Перезапуск сервера роняет на 10-15 с и живые телефоны,
# поэтому сначала ждём: телефон мог мигнуть и вернуться сам.
HUB_LOST_AFTER = 20.0
# Не чаще раза в столько секунд пробовать лечить: если телефон не вернулся,
# дёргать сервер каждым опросом нельзя (кулдаун есть и в adb.heal_lost).
HUB_HEAL_EVERY = 30.0
# Профилактика: раз в столько секунд — лёгкая команда на каждый живой телефон.
# Пустой USB-канал Windows усыпляет, и adb-сервер теряет связь с телефоном
# («read failed» 22.12 — разом у всех телефонов одного хаба). Пока по каналу
# идёт обмен, порт не засыпает.
KEEPALIVE_EVERY = 20.0
# Раз в столько проходов профилактики (по 20 с) обновлять сетевые адреса
# телефонов и включать им приём по сети — страховка на случай обрыва кабеля
# (см. adb.wifi_refresh и adb.heal_lost).
WIFI_REFRESH_EVERY = 30


def _hub_heal_lost(seen):
    """Телефоны, которых adb потерял при живом USB: лечим сами, в фоне.

    Лечение перезапускает сервер adb и ждёт возврата телефонов — делать это в
    потоке опроса нельзя, окно замерло бы на полминуты. Возвращает поток
    лечения (или None, если лечить нечего).
    """
    if not seen or HUB.get("healing"):
        return None
    live = {serial for serial, state in seen if state == "device"}
    states = dict(seen)
    lost = HUB.setdefault("lost_since", {})
    now = time.time()

    # Те, что были на связи у окна и пропали…
    missing = {d["serial"] for d in HUB["devices"]} - live
    # …и те, кого Windows видит, а adb не показывает вовсе: так бывает со
    # старта, когда сервер потерял телефоны ещё до запуска программы.
    absent = {d["serial"] for d in devices.known(sorted(live))} - live - missing
    if absent:
        win = usbdiag.usb_devices()
        if win is not None:
            in_windows = {d["serial"] for d in win if d["serial"]}
            missing |= {s for s in absent if s.upper() in in_windows}
    # «Не авторизован» — телефон на связи и ждёт нажатия на экране: перезапуск
    # сервера тут ни при чём.
    missing = {s for s in missing if states.get(s) != "unauthorized"}

    for serial in sorted(missing):
        lost.setdefault(serial, now)
    for serial in list(lost):
        if serial in live:
            lost.pop(serial, None)
    if now - HUB.get("heal_at", 0.0) < HUB.get("heal_wait", HUB_HEAL_EVERY):
        return None
    waiting = sorted(s for s, since in lost.items() if now - since >= HUB_LOST_AFTER)
    if not waiting:
        return None
    HUB["healing"] = True
    HUB["heal_at"] = now

    def work():
        try:
            result = adb.heal_lost(waiting)
            for serial in result.get("back") or []:
                lost.pop(serial, None)
            # Не вернулись — пауза до следующей попытки растёт, но не дальше
            # минуты: настоящий кулдаун (и на перезапуск сервера, и на
            # переподключение) держит adb, и он один на все процессы.
            wait = HUB.get("heal_wait", HUB_HEAL_EVERY)
            HUB["heal_wait"] = (min(wait * 2, 60.0) if result.get("lost")
                                else HUB_HEAL_EVERY)
        except Exception as e:                    # пульт не должен падать
            print(f"[adb] лечение не задалось: {type(e).__name__}: {e}", flush=True)
        finally:
            HUB["healing"] = False

    worker = threading.Thread(target=work, daemon=True, name="hub-heal")
    worker.start()
    return worker


def _hub_note_changes(live):
    """В журнал окна: какой телефон пропал и через сколько вернулся. По этим
    строкам видно, уходят телефоны разом (хаб, питание, adb) или по одному
    (кабель, разъём, сам телефон)."""
    now = time.time()
    before = HUB.get("live_set")
    HUB["live_set"] = set(live)
    if before is None:
        return                       # первый опрос: сравнивать не с чем
    gone_at = HUB.setdefault("gone_at", {})
    states = {d["serial"]: d["state"] for d in HUB["devices"]}
    for serial in sorted(before - set(live)):
        gone_at[serial] = now
        why = states.get(serial)
        print(f"[телефоны] {devices.name_of(serial)} пропал"
              + (f" ({why})" if why else ""), flush=True)
    for serial in sorted(set(live) - before):
        since = gone_at.pop(serial, None)
        print(f"[телефоны] {devices.name_of(serial)} "
              + (f"вернулся через {now - since:.0f} с" if since else "подключён"),
              flush=True)


def _hub_refresh():
    """Кто подключён, у всех ли подключённых есть служба, как у служб дела."""
    found = []
    seen = _hub_seen()
    if seen is None:
        return                       # короткий сбой adb: прежний список в силе
    _hub_heal_lost(seen)             # кого adb потерял при живом USB — лечим
    for serial, state in seen:
        name = HUB["names"].get(serial, "")
        if state == "device" and not name:
            try:
                name = adb.raw("-s", serial, "shell", "getprop", "ro.product.model",
                               check=False, timeout=10).strip()
            except adb.AdbError:
                name = ""
            if name:
                HUB["names"][serial] = name
                devices.remember(serial, name)
        found.append({"serial": serial, "state": state,
                      "name": devices.name_of(serial),
                      "link": "по сети" if ":" in serial else "кабель"})
    HUB["devices"] = found
    live = _hub_live()
    _hub_note_changes(live)
    # Журнал отключений: сверка adb с Windows, место телефона, чем был занят.
    usbdiag.tick(seen, {s: (b or {}).get("action", "") for s, b in HUB["brief"].items()})
    for serial in live:
        fleet.FLEET.ensure(serial)
    known = [d["serial"] for d in devices.known(live)]
    if not HUB["selected"] or HUB["selected"] not in known:
        HUB["selected"] = live[0] if live else (known[0] if known else "")
    for serial, svc in list(fleet.FLEET.services.items()):
        if svc.ready() is None:
            HUB["brief"].pop(serial, None)
            continue
        try:
            HUB["brief"][serial] = svc.call("/api/brief", timeout=3)
        except RuntimeError:
            HUB["brief"].pop(serial, None)


def _hub_loop():
    while True:
        try:
            _hub_refresh()
        except Exception as e:                        # пульт не должен падать
            print(f"[пульт] сбой опроса телефонов: {type(e).__name__}: {e}", flush=True)
        time.sleep(HUB_EVERY)


def _hub_keepalive_loop():
    """Профилактика: будит USB-канал каждого живого телефона лёгкой командой.

    22.12: телефоны одного внутреннего хаба теряли связь разом («read failed»),
    хотя Windows видела их как ни в чём не бывало, а счётчики USB не менялись.
    Пустой канал Windows усыпляет — а по спящему порту adb-сервер читать не
    может. Команда `echo` канал будит и заодно показывает, что телефон жив.

    Раз в WIFI_REFRESH_EVERY проходов ещё и обновляет сетевые адреса живых
    телефонов и включает им приём по сети: если кабель всё-таки отвалится,
    лечение подключит тот же телефон по Wi-Fi (adb.heal_lost).
    """
    rounds = 0
    while True:
        time.sleep(KEEPALIVE_EVERY)
        try:
            live = [d["serial"] for d in list(HUB.get("devices") or [])
                    if d.get("state") == "device"]
            for serial in live:
                try:
                    adb.raw("-s", serial, "shell", "echo", "ping",
                            check=False, timeout=8)
                except adb.AdbError:
                    pass
            rounds += 1
            if live and (rounds - 1) % WIFI_REFRESH_EVERY == 0:
                adb.wifi_refresh(live)
        except Exception as e:                    # пульт не должен падать
            print(f"[пульт] сбой профилактики: {type(e).__name__}: {e}", flush=True)


def _hub_phones():
    """Телефоны для переключателя: кто на связи и чем занят прямо сейчас."""
    rows = []
    live = _hub_live()
    for d in devices.known(live):
        svc = fleet.FLEET.services.get(d["serial"])
        brief = HUB["brief"].get(d["serial"]) or {}
        d = dict(d)
        d["running"] = bool(svc and svc.running())
        d["ready"] = bool(brief)
        d["busy"] = bool(brief.get("busy"))
        d["action"] = brief.get("action", "")
        rows.append(d)
    return rows


def _hub_waiting(serial):
    """Почему у выбранного телефона пока нет живой службы — для строки «Телефон»."""
    if not serial:
        return "телефонов не видно: кабель, «Отладка по USB» и подтверждение на телефоне"
    svc = fleet.FLEET.services.get(serial)
    if serial not in _hub_live():
        return "не подключён"
    if svc is None or not svc.running():
        if svc is not None and svc.paused:
            return "служба остановлена во «Флоте» — запусти её там"
        return "запускаю работу с телефоном…"
    if svc.stopped_reason:
        return svc.stopped_reason
    return "служба телефона поднимается…"


def _hub_vision():
    """Зрение — общее на все телефоны; пока служба не ответила, скажем сами."""
    if time.time() - HUB["vision_at"] > 30 or HUB["vision"] is None:
        ok, info = vision.available()
        HUB["vision"] = {"ok": bool(ok), "where": vision.where(),
                         "text": f"{info} · {vision.where()}" if ok else info}
        HUB["vision_at"] = time.time()
    return HUB["vision"]


def _hub_state(since):
    """Состояние для страницы: выбранного телефона — от его службы, общее — своё."""
    serial = HUB["selected"]
    svc = fleet.FLEET.services.get(serial) if serial else None
    data = None
    if svc is not None and svc.ready() is not None:
        try:
            data = svc.call(f"/api/state?since={int(since)}", timeout=5)
        except RuntimeError:
            data = None
    if not data:
        # Служба ещё не поднялась (или телефона нет): показываем общее, а в
        # строке «Телефон» — что происходит. Кнопки при этом скажут сами.
        data = state(since)
        data["phone"] = {"ok": False, "text": _hub_waiting(serial)}
        data["keyboard"] = {"ok": False, "text": "—"}
        data["vision"] = _hub_vision()
        data["busy"], data["action"], data["elapsed"] = False, "", 0
        data["waiting"] = True
    data["spaces"] = _hub_phones()
    data["device"] = serial
    data["fleet"] = _fleet_state()
    data["devices"] = [{"serial": d["serial"], "state": d["state"], "name": d["name"],
                        "link": d["link"]} for d in HUB["devices"]]
    data["hub"] = True
    data["iglogin"] = _ig_state()
    data["autostart"] = _autostart_state()
    return data


def _hub_log(since):
    serial = HUB["selected"]
    svc = fleet.FLEET.services.get(serial) if serial else None
    if svc is not None and svc.ready() is not None:
        try:
            data = svc.call(f"/api/log?since={int(since)}", timeout=5)
            data["device"] = serial
            return data
        except RuntimeError:
            pass
    return {"total": 0, "lines": [], "busy": False, "action": "", "elapsed": 0,
            "device": serial}


def _hub_forward(path, body=None, raw=None):
    """Переслать запрос страницы службе выбранного телефона."""
    serial = HUB["selected"]
    if not serial:
        return {"ok": False, "error": "телефон не выбран — подключи его кабелем"}
    svc = fleet.FLEET.services.get(serial)
    if svc is None or svc.ready() is None:
        return {"ok": False, "error": f"{devices.name_of(serial)}: {_hub_waiting(serial)}"}
    try:
        # Запуск действия отвечает сразу, а сохранение ключа или токена
        # проверяет его по сети — даём время.
        return svc.call(path, body=body, raw=raw, timeout=120)
    except RuntimeError as e:
        return {"ok": False, "error": f"{devices.name_of(serial)}: {e}"}


def _hub_broadcast(path, body=None):
    """Сказать всем живым службам (настройки зрения общие на все телефоны)."""
    for serial, svc in list(fleet.FLEET.services.items()):
        if svc.ready() is not None:
            try:
                svc.call(path, body=body if body is not None else {}, timeout=10)
            except RuntimeError:
                pass


@command("prefs-reload")
def _cmd_prefs_reload(body):
    """Пульт сохранил общие настройки (зрение, ключ) — перечитать их здесь."""
    prefs.apply()
    PROBE.refresh_soon()
    return {"ok": True}


# ------------------------------------------------------------- запуск окна

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


# Чтобы профиль окна не пух. Замер 2026-09-29: за несколько запусков он вырос
# до 103 МБ, и почти всё это Chrome докачал сам, в фоне: модели подсказок и
# «оптимизации» (51 МБ), встроенные расширения (18 МБ), метрики (16 МБ).
# Окну с одной локальной страницей ничего из этого не нужно.
LEAN_FLAGS = (
    "--no-first-run", "--no-default-browser-check",
    "--disable-component-update",           # модели и расширения-компоненты
    "--disable-background-networking",      # фоновые докачки и проверки
    "--disable-sync", "--disable-extensions",
    "--disable-features=OptimizationHints,OptimizationGuideModelDownloading,"
    "OptimizationHintsFetching,OptimizationTargetPrediction,"
    "MediaRouter,Translate",
    "--metrics-recording-only",             # метрики не копятся и не уходят
    "--disk-cache-size=5242880",            # кэш страниц — не больше 5 МБ
)


def open_window(url):
    """Открыть страницу отдельным окном, без вкладок и адресной строки.

    Возвращает (чем открыли, процесс окна или None).

    `--app` понимают Chrome и Edge, а они на Windows есть почти всегда. Если
    не нашлись — обычная вкладка в браузере по умолчанию: выглядит хуже,
    работает так же, но закрытие такого окна программа заметить не может.
    """
    profile = os.path.join(config.BASE, ".uiprofile")
    for exe in CHROME_PATHS:
        if not os.path.exists(exe):
            continue
        try:
            proc = subprocess.Popen(
                [exe, f"--app={url}", f"--user-data-dir={profile}",
                 "--window-size=1180,860", *LEAN_FLAGS],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return os.path.basename(exe), proc
        except OSError:
            continue

    webbrowser.open(url)
    return "браузер по умолчанию", None


def _tidy_quietly():
    try:
        freed = vision.tidy_up()
        if freed >= 1:
            print(f"убрал старые кадры и журналы: {freed:.0f} МБ")
    except Exception:
        pass


def _already_running(url):
    """Отвечает ли на этом адресе уже работающий PhoneAgent.

    Проверять надо ДО того, как занимать порт: у сервера стоит
    `allow_reuse_address`, а на Windows это разрешает второму процессу молча
    сесть на тот же порт. Второй двойной щелчок по exe поднимал бы второй
    сервер, и запросы окна уходили бы то в один, то в другой.
    """
    try:
        with urllib.request.urlopen(url + "api/state?since=0", timeout=2) as r:
            return "chosen" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


# Окно, закрытое раньше этого срока, считаем не закрытым, а «передавшим дела».
# Chrome с тем же профилем, если он уже запущен, отдаёт окно своему процессу,
# а новый завершается сразу — выход по такому сигналу погасил бы программу
# в момент её запуска.
#
# Было 5 с — и это оказалось много: передача дел занимает доли секунды, а
# окно, закрытое человеком через 4 с после открытия (или удалением программы
# сразу после запуска — так и поймано), принималось за передачу. Программа
# тогда ждала запасного признака три минуты, невидимо держа порт и телефон.
WINDOW_HANDOFF_SEC = 2.0

# Сколько ждать, пока идущее действие закончится после закрытия окна. Сессия
# в своём `finally` блокирует телефон — обрывать её на полуслове нельзя.
CLOSE_GRACE_SEC = 45.0

# Молчание страницы признаком закрытия больше НЕ считается. Раньше было: три
# минуты без вопросов от страницы — выходим. 14.11 в 23:08 программа так и
# погасла вместе со службой телефона и ботом, хотя окно никто не закрывал:
# Chrome усыпляет страницу свёрнутого окна или фоновой вкладки (и всю — при
# сне компьютера). Бот обязан работать и без окна. Если окно правда закрыли,
# а «пока» не дошло, программа живёт невидимо — и это не беда: повторный
# запуск exe просто откроет окно уже работающей (`_already_running`).

LAST_SEEN = 0.0            # когда страница последний раз спрашивала состояние

# Страница сказала «окно закрывается» (pagehide -> sendBeacon /api/bye). Это
# главный признак закрытия: Chrome после закрытия окна живёт ещё 15-30 с
# (замер 2026-10-01), и всё это время программа висела, держа порт, — а
# снова открытая сразу программа цеплялась к уходящей. Перезагрузка страницы
# тоже шлёт «пока», но через секунду снова спрашивает состояние — поэтому
# выход только если после «пока» страница молчит BYE_GRACE_SEC.
BYE_AT = 0.0
BYE_GRACE_SEC = 4.0


def _said_bye():
    return bool(BYE_AT) and time.time() - BYE_AT > BYE_GRACE_SEC and LAST_SEEN < BYE_AT


def _has_window(pid):
    """Есть ли у процесса видимое окно верхнего уровня. None — не знаем.

    Второй признак закрытия, кроме «пока» от страницы: Chrome, закрывая
    последнее окно, иногда не даёт странице его отправить (замер 2026-10-02:
    в одном прогоне из двух программа ждала выхода Chrome 30+ с). Окно же
    исчезает из Windows сразу, даже когда процесс Chrome доживает ещё полминуты.
    Свёрнутое окно для Windows по-прежнему видимое — ложного выхода нет.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        # Типы явно: дескриптор окна на 64-битной Windows — указатель, и без
        # объявления ctypes передал бы его как 32-битное число.
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        found = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def check(hwnd, _):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and user32.IsWindowVisible(hwnd) \
                    and user32.GetWindowTextLengthW(hwnd) > 0:
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(proc(check), 0)
        return bool(found)
    except (AttributeError, OSError):
        return None


def _quit_when_window_closes(proc, httpd):
    """Закрыли окно — остановить действие и выйти. Только для собранного exe.

    У exe нет консоли, и Ctrl+C нажать негде: без этого после закрытия окна
    оставался бы невидимый процесс, державший порт и телефон.

    Главный признак — завершился процесс окна. Но Chrome, у которого уже
    открыт браузер с тем же профилем, отдаёт окно ему и выходит сразу — и
    тогда закрытие ЭТОГО окна видно только по «пока» от страницы. Молчание
    страницы — не закрытие (см. выше, у LAST_SEEN): так гас бот.
    """
    def finish(why):
        print(f"{why} — завершаюсь")
        if RUNNER.cancel():
            deadline = time.time() + CLOSE_GRACE_SEC
            while RUNNER.busy() and time.time() < deadline:
                time.sleep(0.5)
        httpd.shutdown()

    def watch():
        started = time.time()
        saw_window, gone = False, 0
        while proc.poll() is None:
            if _said_bye():
                finish("окно закрыто")
                return
            alive = _has_window(proc.pid)
            if alive:
                saw_window, gone = True, 0
            elif alive is False and saw_window:
                gone += 1
                if gone >= 3:                # полторы секунды без окна
                    finish("окно закрыто")
                    return
            time.sleep(0.5)
        if time.time() - started >= WINDOW_HANDOFF_SEC:
            finish("окно закрыто")
            return
        # Окно ушло в чужой процесс браузера — ждём «пока» от самой страницы.
        while True:
            time.sleep(1)
            if _said_bye():
                finish("окно закрыто")
                return

    threading.Thread(target=watch, daemon=True).start()


def run(port=PORT, open_browser=True):
    url = f"http://{HOST}:{port}/"
    if _already_running(url):
        # Второй двойной щелчок: программа уже работает — просто показать окно.
        print(f"PhoneAgent уже запущен: {url}")
        if open_browser:
            open_window(url)
        return 0

    prefs.apply()         # выбранные мышкой зрение и телефон
    # Окно — пульт (см. начало файла): само ни одним телефоном не правит.
    # Выбранный в прошлый раз телефон — только какой показать первым.
    ROLE["hub"] = True
    HUB["selected"] = config.SERIAL or ""
    devices.use("")
    # Уборка кадров и журналов — при каждом открытии окна, а не только в
    # начале сессии: иначе у того, кто окно открывает, а сессий не гоняет,
    # старое не убиралось бы никогда. В фоне — окно не должно ждать.
    threading.Thread(target=_tidy_quietly, daemon=True).start()
    # Стоп-крана в окне больше нет, а файл от прошлых версий мог остаться и
    # молча блокировал бы службу. Снимаем на старте.
    config.set_stop(False)
    # Телефоны, их службы и сводки для переключателя.
    threading.Thread(target=_hub_loop, daemon=True).start()
    # Профилактика: USB-канал живых телефонов не должен засыпать.
    threading.Thread(target=_hub_keepalive_loop, daemon=True).start()

    httpd = Server((HOST, port), Handler)

    print(f"PhoneAgent: {url}")
    if open_browser:
        how, proc = open_window(url)
        print(f"окно: {how}")
        if proc is not None and getattr(sys, "frozen", False):
            _quit_when_window_closes(proc, httpd)
    print("Закрой окно и нажми Ctrl+C здесь, чтобы остановить.")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nостановлено")
    finally:
        httpd.server_close()
        _stop_phones()
    return 0


def _stop_phones():
    """Окно закрыли — остановить службы всех телефонов. Параллельно и штатно:
    идущая сессия прерывается, телефон блокируется, служба выходит сама."""
    running = [s for s in fleet.FLEET.services.values() if s.alive()]
    if not running:
        return
    print(f"останавливаю телефоны: {len(running)}", flush=True)
    fleet.FLEET.stop_all()
    print("телефоны остановлены", flush=True)


def run_worker():
    """Служба одного телефона: всё, что было в окне, — кнопки (через пульт),
    расписание, сторож очереди, бот, статистика, — но без окна. Телефон —
    из ANDROID_SERIAL, его раздаёт пульт (`fleet`)."""
    import telegram_bot

    serial = config.SERIAL or ""
    if not serial:
        print("службе не сказали, какой телефон вести (ANDROID_SERIAL)", flush=True)
        return 1
    fleet.guard_output(serial)       # окно уйдёт раньше — печать не уронит службу
    ROLE["worker"] = True
    devices.use(serial)
    lock = fleet.device_gate(serial)
    try:
        lock.acquire(timeout=1)
    except gate.Timeout:
        print(f"Телефон {devices.name_of(serial)} уже ведёт другая служба — выхожу",
              flush=True)
        return 1

    should_stop = fleet.install_child_stopper(
        serial, watch_stdin=os.environ.get("PHONEAGENT_MANAGED") == "1")
    PROBE.start()
    DISPATCHER.start()      # очередь этого телефона
    KEEPER.start()          # его расписание и отчёты статистики
    _start_bot()            # его бот, если он у телефона есть

    httpd = Server((HOST, 0), Handler)       # свободный порт — их много
    fleet.write_control(serial, httpd.server_address[1], TOKEN)
    print(f"служба телефона {devices.name_of(serial)} готова "
          f"(порт {httpd.server_address[1]})", flush=True)

    def closer():
        while not should_stop():
            time.sleep(0.5)
        ROLE["closing"] = True
        if RUNNER.cancel():
            deadline = time.time() + CLOSE_GRACE_SEC
            while RUNNER.busy() and time.time() < deadline:
                time.sleep(0.5)
        try:
            telegram_bot.stop()
        except Exception:
            pass
        httpd.shutdown()

    threading.Thread(target=closer, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        fleet.drop_control(serial)
        lock.release()
        print("служба телефона остановлена", flush=True)
    return 0


if __name__ == "__main__":
    run()
