"""Тонкая обёртка над adb. Всё общение с телефоном идёт через этот модуль."""
import json
import os
import shutil
import subprocess
import threading
import time

import abort
import config
import usbdiag


class AdbError(RuntimeError):
    pass


# Какое устройство предпочитать, когда их несколько. Заполняется в `pin()`:
# телефон может быть виден и по USB, и по сети сразу, а adb в такой ситуации
# отказывается работать вовсе («more than one device»). Приоритет у кабеля.
_PREFERRED = None


def prefer(serial):
    global _PREFERRED
    _PREFERRED = serial


def _base():
    cmd = [config.ADB]
    serial = config.SERIAL or _PREFERRED
    if serial:
        cmd += ["-s", serial]
    return cmd


# Так adb отвечает, когда устройств несколько, а какое брать — не сказано.
MULTIPLE = "more than one device"

# Команды самого сервера adb: их не повторяют и не лечат по телефону.
SERVER_COMMANDS = {"devices", "kill-server", "start-server", "reconnect",
                   "version", "help", "host-features", "usb", "tcpip",
                   "wait-for-device"}


def _serial_in(cmd):
    """Серийник из команды adb; `-s` бывает дважды — действует последний."""
    serial = ""
    for i, part in enumerate(cmd[:-1]):
        if part == "-s":
            serial = cmd[i + 1]
    return serial


def _command_of(cmd):
    """Первое слово команды (после пути к adb и `-s <серийник>`)."""
    i = 1
    while i < len(cmd):
        if cmd[i] == "-s":
            i += 2
            continue
        if cmd[i].startswith("-"):
            i += 1
            continue
        return cmd[i]
    return ""


def _never_reached(err):
    """Ответ adb, означающий, что команда ДО ТЕЛЕФОНА НЕ ДОШЛА.

    Такую команду можно повторить: она ничего не сделала. «protocol fault» и
    «connection reset» сюда не входят — команда могла уйти на телефон, и
    повторный `input tap` нажал бы дважды.
    """
    low = (err or "").lower()
    return (("not found" in low and "device" in low)
            or "device offline" in low
            or "device unauthorized" in low
            or "no devices/emulators" in low)


# Без окна консоли: из программы без консоли (exe, pythonw) Windows иначе
# открывает на каждый вызов adb новое окно поверх всех — а вызовов десятки
# в минуту. Для exe то же делает `bundled.quiet_children` на всех, здесь —
# явно, потому что adb главный источник.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def raw(*args, timeout=60, check=True, binary=False, _healed=False, _retried=False):
    """Выполнить adb-команду. binary=True — вернуть байты (для screencap)."""
    # Внутри `abort.guarded()` после «Остановить» телефон больше не трогаем:
    # бросаем `abort.Stopped` вместо касания (лента, 2026-11-25).
    abort.check()
    cmd = _base() + list(args)
    started = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        usbdiag.adb_failure(cmd, "timeout", time.monotonic() - started)
        raise AdbError(f"таймаут adb {' '.join(args)}") from e
    except FileNotFoundError as e:
        raise AdbError(
            f"adb.exe не найден (искал: {config.ADB}). "
            "Скачай platform-tools и укажи путь в переменной ADB_PATH."
        ) from e
    except OSError as e:
        # WinError 193 — по пути лежит папка или не-exe (частый случай:
        # в ADB_PATH указали каталог platform-tools вместо самого adb.exe).
        raise AdbError(
            f"не удалось запустить adb ({config.ADB}): {e}. "
            "В ADB_PATH должен быть путь к файлу adb.exe, а не к папке."
        ) from e

    usbdiag.adb_slow(cmd, time.monotonic() - started)
    if p.returncode != 0:
        # Журнал отключений: «device offline / not found» — след пропавшего
        # телефона, даже если вызывающий ошибку не проверяет.
        usbdiag.adb_failure(cmd, p.stderr.decode("utf-8", "replace").strip())

    if check and p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()

        # «Устройств несколько, а какое — не сказано». Чинится на месте:
        # закрепляем телефон и повторяем команду один раз. Без этого одна
        # такая осечка отравляла ВСЮ сессию — телефон подключился уже после
        # старта процесса, закрепления не случилось, и каждая следующая
        # команда падала так же до самого конца сессии.
        if not _healed and MULTIPLE in err and pin():
            print(f"[adb] устройств несколько — закрепляю "
                  f"{config.SERIAL or _PREFERRED}", flush=True)
            return raw(*args, timeout=timeout, check=check, binary=binary,
                       _healed=True, _retried=_retried)

        # Телефон пропал из adb (22.12: четыре телефона с одного хаба разом,
        # Windows их видела). Команда до телефона не дошла — значит повторить
        # её безопасно: дожидаемся возврата телефона, при нужде лечим сервер.
        if (not _retried and not _in_heal() and _never_reached(err)
                and _serial_in(cmd) and _command_of(cmd) not in SERVER_COMMANDS):
            serial = _serial_in(cmd)
            print(f"[adb] {serial} пропал — жду возврата и повторяю "
                  f"{' '.join(args)[:60]}", flush=True)
            if _bring_back(serial):
                return raw(*args, timeout=timeout, check=check, binary=binary,
                           _healed=True, _retried=True)

        raise AdbError(f"adb {' '.join(args)} -> {p.returncode}: {err}")

    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


def quote(value):
    """Значение как один аргумент для shell на телефоне.

    Нужно всюду, где в команду подставляется имя файла: `rm -f /sdcard/мой
    ролик.mp4` телефон читает как три аргумента, файл остаётся лежать, а
    имя вида «x; rm -rf …» и вовсе выполнится как отдельная команда.
    Одинарные кавычки закрывают всё, кроме самой кавычки, — её склеиваем.
    """
    return "'" + str(value).replace("'", "'" + chr(92) + "''") + "'"


def shell(cmd, timeout=60, check=True):
    """adb shell '<cmd>'. Команда передаётся одной строкой."""
    return raw("shell", cmd, timeout=timeout, check=check)


def exec_out(cmd, timeout=60):
    """Как shell, но без порчи бинарных данных переводами строк."""
    return raw("exec-out", cmd, timeout=timeout, binary=True)


def devices(strict=False):
    """[(serial, state), ...]

    `strict` — отличать «телефонов нет» от «adb не ответил»: во втором случае
    AdbError, а не пустой список. Без этого сбой самого adb выглядел как
    «отключили все телефоны», и окно перезапускало сервер, роняя их все."""
    out = raw("devices", check=False, timeout=30)
    if strict and "List of devices" not in out:
        raise AdbError(f"adb devices не ответил: {out.strip()[:80]!r}")
    res = []
    for line in out.splitlines()[1:]:
        if "\t" in line:
            serial, state = line.split("\t", 1)
            res.append((serial.strip(), state.strip()))
    return res


_HEALED = {"at": 0.0}


def _restart_server():
    """Снять сервер adb, дождаться, пока он отпустит USB, и поднять заново.

    Слепым сервер становится, если его подняли раньше, чем прежний отпустил
    USB. А поднимает его любой вызов adb — соседние потоки окна, службы, —
    через долю секунды после kill-server. Поэтому на время, пока USB
    отпускается, порт сервера занимаем сами: клиенты получают ошибку и
    сервер не запускают (проверено 13.11 — без этого лечение проигрывало
    соседнему опросу раз за разом).
    Живьём 21.12: сервер завис, `kill-server` четыре раза подряд ждал по 30 с
    и бросал AdbError — лечение обрывалось, окно сыпало «сбой опроса», а
    живой зависший сервер держал USB. Теперь не ответил за 10 с — снимаем
    СВОЙ adb.exe (чужие копии не трогаем) и ждём, пока он уйдёт.
    """
    for _ in range(4):
        try:
            raw("kill-server", check=False, timeout=10)
        except AdbError:
            _force_stop_own_adb()
        if _hold_port(SERVER_PORT, settle=5.0):
            break
        _force_stop_own_adb()
    try:
        raw("start-server", check=False, timeout=30)
    except AdbError as e:
        print(f"[adb] сервер не поднялся: {e}", flush=True)
    time.sleep(3)


def heal_if_blind(cooldown=60.0):
    """Сервер adb не видит ни одного устройства — перезапустить его. True — перезапустили.

    Живьём 13.11: сервер, поднятый сразу после того, как прежний погасили,
    оставался «слепым» — телефоны воткнуты, Windows их видит, а список пуст, и
    сам он не оживал. Ни одна служба телефона не поднималась, пока сервер не
    перезапустили руками. Не чаще раза в `cooldown` секунд: если телефонов и
    правда нет, незачем дёргать сервер каждый опрос окна."""
    if time.time() - _HEALED["at"] < cooldown:
        return False
    _HEALED["at"] = time.time()
    _restart_server()
    return True


def _force_stop_own_adb():
    """Снять зависший сервер adb — только с нашим путём к adb.exe. True — снимали."""
    try:
        import bundled
        import winsys
        own = os.path.normcase(os.path.abspath(shutil.which(config.ADB) or config.ADB))
        victims = [pid for pid in (bundled.pids("adb.exe") or [])
                   if winsys.image_path(pid)
                   and os.path.normcase(os.path.abspath(winsys.image_path(pid))) == own]
        for pid in victims:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                           timeout=15, creationflags=NO_WINDOW)
        if victims:
            usbdiag.write("adb_force_stop", pids=victims)
            time.sleep(1.0)
        return bool(victims)
    except Exception:
        return False


SERVER_PORT = 5037


def _hold_port(port, settle, grab=5.0):
    """Занять порт сервера adb, как только прежний сервер его отпустит, и
    держать `settle` секунд, сбрасывая всех, кто постучится. True — удалось."""
    import socket
    import threading

    sock = None
    end = time.monotonic() + grab
    while time.monotonic() < end:
        candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            candidate.bind(("127.0.0.1", port))
            candidate.listen(16)
            sock = candidate
            break
        except OSError:
            candidate.close()
            time.sleep(0.05)
    if sock is None:
        return False                 # порт снова занят: сервер уже подняли
    sock.settimeout(0.2)
    stop = time.monotonic() + settle

    def bounce():
        while time.monotonic() < stop:
            try:
                conn, _ = sock.accept()
                conn.close()
            except OSError:
                pass

    worker = threading.Thread(target=bounce, daemon=True)
    worker.start()
    worker.join(settle + 1)
    sock.close()
    return True


# ------------------------------------------------- лечение потерянных телефонов
#
# 22.12: четыре телефона с одного хаба пропали из adb разом, хотя Windows
# видела все девять и составные устройства были в порядке. Окно умело лечить
# только полную «слепоту» (heal_if_blind) и молчало, а сессии листали ленту
# вслепую. Теперь потеря конкретных телефонов лечится сама.

# Не чаще раза в столько секунд на ВСЕ процессы: перезапуск сервера роняет
# на 10-15 с даже живые телефоны, и дёргать его в цикле нельзя.
HEAL_COOLDOWN = 90.0
HEAL_WAIT = 45.0               # сколько ждать возврата телефонов после перезапуска
# Сколько ждать возврата после мягкого переподключения зависших «offline».
HEAL_RECONNECT_WAIT = 20.0
# Лечение можно выключить переменной окружения: тесты с подставными
# телефонами не должны трогать настоящий сервер adb.
HEAL_ENABLED = os.environ.get("PHONEAGENT_ADB_HEAL", "1") != "0"

_HEAL_FILE = os.path.join(config.LOG_DIR, "adb_heal.json")
_HEAL_LOCK = threading.Lock()
_HEAL_LOCAL = threading.local()
_HEAL_GATE = None


def _in_heal():
    """Этот поток уже лечит: вложенное лечение запрещено — иначе поток
    встанет на собственный замок."""
    return getattr(_HEAL_LOCAL, "on", False)


def _heal_gate():
    """Замок на перезапуск сервера: один на все процессы программы."""
    global _HEAL_GATE
    if _HEAL_GATE is None:
        import gate

        _HEAL_GATE = gate.Gate("adb-heal", 1, os.path.join(config.BASE, ".gates"))
    return _HEAL_GATE


def _heal_state():
    try:
        with open(_HEAL_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _heal_write(data):
    try:
        with open(_HEAL_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass


def _heal_mark(serials):
    """Запомнить момент перезапуска — кулдаун общий на все процессы."""
    data = _heal_state()
    data.update({"at": time.time(), "pid": os.getpid(), "serials": list(serials)})
    _heal_write(data)


def _heal_done(lost):
    """Итог лечения: не вернулись — неудача, пауза до следующей попытки
    удваивается; вернулись все — счётчик сброшен."""
    data = _heal_state()
    data["fails"] = (int(data.get("fails") or 0) + 1) if lost else 0
    data["still"] = list(lost)
    _heal_write(data)


def _heal_recent(cooldown):
    """Перезапускали ли сервер недавно. Пауза растёт с неудачами (90 с, 3 мин,
    6 мин, 15 мин): телефон, который не лечится, не должен ронять остальные."""
    data = _heal_state()
    try:
        at = float(data.get("at") or 0)
    except (TypeError, ValueError):
        return False
    fails = min(int(data.get("fails") or 0), 4)
    return time.time() - at < min(cooldown * (2 ** fails), 900.0)


def _is_device(serial):
    """Телефон в списке adb и в состоянии «device»."""
    try:
        return any(s == serial and state == "device" for s, state in devices())
    except AdbError:
        return False


def _wait_back(serials, timeout):
    """Дождаться, пока телефоны снова станут «device». Вернуть вернувшихся."""
    want = set(serials)
    back = set()
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            now = {s for s, state in devices() if state == "device"}
        except AdbError:
            now = set()
        back |= want & now
        if back == want or time.monotonic() >= deadline:
            return sorted(back)
        if abort.sleep(1.0):          # «Остановить» не должно ждать конца лечения
            return sorted(back)


def windows_sees(serial):
    """Видит ли Windows этот телефон прямо сейчас. None — не знаем."""
    devs = usbdiag.usb_devices()
    if devs is None:
        return None
    return any(d["serial"] == str(serial).upper() for d in devs if d["serial"])


def _offline(serials):
    """Кто из телефонов adb показывает, но завис в состоянии «offline»."""
    try:
        states = dict(devices())
    except AdbError:
        return []
    return [s for s in serials if states.get(s) == "offline"]


def _reconnect_offline():
    """Сбросить зависшие «offline»-соединения: `adb reconnect offline`.

    22.12, 14:26: сервер adb перезапустили, все девять телефонов появились в
    списке — и восемь зависли в «offline». Перезапуск сервера их не лечил, а
    `reconnect offline` сбрасывает только зависшие соединения и живые
    телефоны не трогает. Команда серверная и серийник не принимает, поэтому
    зовём adb напрямую: `raw()` добавил бы `-s` закреплённого телефона.
    """
    try:
        p = subprocess.run([config.ADB, "reconnect", "offline"],
                           capture_output=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def heal_lost(serials, cooldown=HEAL_COOLDOWN, wait=HEAL_WAIT):
    """Телефоны, которые Windows видит, а adb — нет: вернуть их.

    Сначала мягко: зависшие в «offline» переподключаются (`reconnect offline`),
    и только если не помогло — перезапускается сервер adb.

    Возвращает {"restarted", "back", "lost", "why"}: перезапускали ли,
    кто вернулся, кто нет и почему не лечили.
    """
    all_serials = sorted({s for s in (serials or []) if s and ":" not in s})
    result = {"restarted": False, "back": [], "lost": list(all_serials), "why": ""}
    if not all_serials:
        result["why"] = "некого лечить"
        return result
    if not HEAL_ENABLED:
        result["why"] = "лечение выключено (PHONEAGENT_ADB_HEAL=0)"
        return result
    if _in_heal():
        result["why"] = "уже лечим"
        return result
    if _heal_recent(cooldown):
        result["why"] = "сервер недавно перезапускали"
        return result
    # Windows их видит? Не видит — дело не в adb: кабель, порт хаба, питание.
    # Перезапуск сервера тогда только уронит живые телефоны.
    devs = usbdiag.usb_devices()
    if devs is not None:
        seen = {d["serial"] for d in devs if d["serial"]}
        targets = [s for s in all_serials if s.upper() in seen]
        if not targets:
            result["why"] = "Windows эти телефоны не видит — это не adb"
            usbdiag.write("adb_heal_skip", serials=all_serials, why=result["why"])
            return result
    else:
        targets = list(all_serials)
    if not _HEAL_LOCK.acquire(timeout=20):        # потоки одного процесса — по одному
        result["why"] = "лечит другой поток"
        return result
    try:
        return _heal_locked(result, targets, cooldown, wait)
    finally:
        _HEAL_LOCK.release()


def _heal_locked(result, targets, cooldown, wait):
    """Вторая половина heal_lost: под замком на потоки и на все процессы."""
    lock = _heal_gate()
    try:
        lock.acquire(timeout=15)
    except Exception:
        result["why"] = "лечит другой процесс"
        return result
    _HEAL_LOCAL.on = True
    try:
        if all(_is_device(s) for s in targets):
            result.update(back=list(targets), lost=[], why="вернулись сами")
            return result
        if _heal_recent(cooldown):        # пока ждали замок, лечил сосед
            result["why"] = "сервер недавно перезапускали"
            return result
        _heal_mark(targets)
        usbdiag.write("adb_heal_lost", serials=targets)

        # Сначала мягко: зависшие в «offline» переподключаем сами — перезапуск
        # сервера ради них роняет на 10-15 с и живые телефоны.
        back = set()
        stuck = _offline(targets)
        if stuck:
            print(f"[adb] зависли в offline: {', '.join(stuck)}"
                  " — переподключаю, живые телефоны не трогаю", flush=True)
            _reconnect_offline()
            back |= set(_wait_back(targets, HEAL_RECONNECT_WAIT))
            if len(back) == len(targets):
                usbdiag.write("adb_heal_result", serials=targets,
                              back=sorted(back), lost=[], soft=True)
                _heal_done([])
                print(f"[adb] вернулись: {', '.join(sorted(back))}", flush=True)
                result.update(back=sorted(back), lost=[], why="переподключил")
                return result

        rest = [s for s in targets if s not in back]
        print(f"[adb] Windows видит, а adb потерял: {', '.join(rest)}"
              " — перезапускаю сервер adb", flush=True)
        _restart_server()
        back |= set(_wait_back(rest, wait))
        back = sorted(back)
        lost = [s for s in targets if s not in back]
        usbdiag.write("adb_heal_result", serials=targets, back=back, lost=lost)
        _heal_done(lost)
        if back:
            print(f"[adb] вернулись: {', '.join(back)}", flush=True)
        if lost:
            print(f"[adb] не вернулись: {', '.join(lost)}"
                  " — переткни кабель или перезагрузи телефон", flush=True)
        result.update(restarted=True, back=back, lost=lost)
        return result
    finally:
        _HEAL_LOCAL.on = False
        lock.release()


def _bring_back(serial, first_wait=8.0, extra_wait=30.0):
    """Телефон пропал из adb: подождать и, если Windows его видит, вылечить.

    True — телефон снова в списке adb в состоянии «device».
    """
    if _is_device(serial):
        return True
    if _wait_back([serial], first_wait):
        return True
    try:
        result = heal_lost([serial])
    except Exception as e:                     # лечение не должно ронять сессию
        usbdiag.write("adb_heal_error", serial=serial, error=str(e)[:150])
        result = {}
    if _is_device(serial):
        return True
    if not result.get("restarted"):
        # Сервер перезапускает кто-то другой (кулдаун, соседний процесс) —
        # подождём его, а не станем лечить вторым подряд.
        return bool(_wait_back([serial], extra_wait))
    return False


def connected():
    return any(state == "device" for _, state in devices())


def usb_devices():
    """Живые устройства на кабеле. Сетевые отличаются двоеточием в серийнике."""
    return [s for s, state in devices() if state == "device" and ":" not in s]


def pin():
    """Закрепить за процессом ОДИН конкретный телефон. True — есть за что.

    Закрепляем ВСЕГДА, даже когда телефон сейчас единственный. Раньше стояло
    «меньше двух — не трогаем», и это выходило боком: процесс, начавший
    работу с одним телефоном, оставался незакреплённым, а когда второй
    появлялся посреди сессии, каждый следующий вызов уходил без `-s` и adb
    отвечал «more than one device/emulator». Сессия при этом не падала — она
    доживала до конца, сыпля в журнал «сбой adb, продолжаю», то есть листала
    вслепую и ничего не делала.

    Приоритет у кабеля: он быстрее сети в разы и не зависит от туннеля.
    """
    alive = [s for s, state in devices() if state == "device"]
    if not alive:
        return False
    if config.SERIAL:
        return True                 # выбран явно — он главнее любых догадок
    if _PREFERRED in alive:
        return True                 # закреплённый на месте, не переигрываем
    # Закреплённый пропал (выдернули кабель, уснул) — выбираем заново.
    usb = [s for s in alive if ":" not in s]
    prefer(usb[0] if usb else alive[0])
    return True


def ensure(retries=3, delay=3, serial=None):
    """Дождаться СВОЕГО телефона, при необходимости вылечить его.

    Раньше хватало «есть ли хоть какое-то устройство»: при пяти живых
    телефонах потерянный шестой считался нормой, и команда уходила работать
    с чужим. Теперь проверяем свой серийник, а если Windows видит телефон, а
    adb — нет, лечим (heal_lost).

    Работаем по кабелю. Сеть — только запасной путь и только если он включён
    в config.REMOTE_ENABLED: тогда агент подтянет запомненный адрес, если
    телефона нет на USB.
    """
    want = serial or config.SERIAL or _PREFERRED
    healed = False
    for attempt in range(retries):
        if (_is_device(want) if want else connected()):
            pin()
            return True

        if config.REMOTE_ENABLED and not usb_devices():
            import remote

            address = remote.saved()
            if address:
                remote.connect(address, timeout=10)
                if connected():
                    pin()
                    return True

        if want and not healed and windows_sees(want):
            healed = heal_lost([want])["restarted"]
        elif attempt and not healed:
            raw("kill-server", check=False, timeout=30)
            raw("start-server", check=False, timeout=30)
        time.sleep(delay)
    return _is_device(want) if want else connected()


def screen_size():
    """(ширина, высота) в пикселях, с учётом Override size."""
    out = shell("wm size")
    w = h = None
    for line in out.splitlines():
        if ":" in line:
            try:
                a, b = line.split(":")[1].strip().split("x")
                if "Override" in line or w is None:
                    w, h = int(a), int(b)
            except ValueError:
                continue
    if not w:
        raise AdbError(f"не разобрал wm size: {out!r}")
    return w, h


def window_dump(section="displays"):
    """Раздел `dumpsys window` — без снимка «LAST ANR».

    Живьём 22.11: TikTok на секунду завис в сухом прогоне, и Android записал
    снимок окон на момент зависания — ПОЛНУЮ копию дампа со всеми разделами,
    первой в `dumpsys window`, до перезагрузки. В ней mCurrentFocus — TikTok,
    и `current_app` читал её вместо настоящего: Instagram и YouTube
    открывались, а программа три попытки подряд считала «не открылся».
    Запрос одного раздела (`displays`, `policy`) этого снимка не содержит."""
    return shell(f"dumpsys window {section}")


def current_app():
    """(package, activity) активного окна."""
    out = window_dump()
    for line in out.splitlines():
        if "mCurrentFocus" in line or "mFocusedApp" in line:
            for token in line.replace("}", " ").split():
                if "/" in token and "." in token:
                    pkg, _, act = token.partition("/")
                    return pkg, act
    return None, None


def keyevent(name):
    shell(f"input keyevent {name}")


def tap(x, y):
    shell(f"input tap {int(x)} {int(y)}")


def swipe(x1, y1, x2, y2, ms=300):
    shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")


def screenshot(path):
    data = exec_out("screencap -p")
    with open(path, "wb") as f:
        f.write(data)
    return path
