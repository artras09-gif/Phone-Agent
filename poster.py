"""Исполнитель маршрутов публикации из recipes.json."""
import json
import os
import random
import re
import struct
import time

import abort
import adb
import config
import device
import human
import runlog
import ui
import vision


class StepFailed(RuntimeError):
    pass


def load_recipes():
    with open(config.RECIPES, encoding="utf-8") as f:
        return json.load(f)


def known_packages(recipes):
    """Все приложения, которые агент вообще открывает.

    Нужны, чтобы прибить их перед публикацией: чужое окно «картинка в
    картинке» перекрывает кнопки и ест тапы.
    """
    found = set()
    for value in recipes.values():
        if isinstance(value, dict) and value.get("package"):
            found.add(value["package"])
    for value in (recipes.get("_feed_apps") or {}).values():
        if isinstance(value, dict) and value.get("package"):
            found.add(value["package"])
    return sorted(found)


def _log_dir(tag):
    """Папка со скриншотами шагов публикации.

    Серийник в имени обязателен, когда телефонов несколько: `logs/` общая на
    всех, а имя складывалось из времени и площадки. Два телефона, начавшие
    публикацию в одну и ту же секунду, писали бы шаги В ОДНУ папку поверх
    друг друга (`exist_ok=True`, ошибки нет) — и разбирать сломанный маршрут
    пришлось бы по перемешанным экранам двух аппаратов.
    """
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    name = f"{stamp}_{tag}"
    if config.SERIAL:
        import devices

        name += "_" + devices.slug(config.SERIAL)
    path = os.path.join(config.LOG_DIR, name)
    os.makedirs(path, exist_ok=True)
    return path


def _snap(log_path, index, name):
    try:
        adb.screenshot(os.path.join(log_path, f"{index:02d}_{name}.png"))
    except adb.AdbError:
        pass


def _drop_snaps(log_path):
    """Убрать снимки шагов удачного маршрута, оставив текстовый отчёт."""
    try:
        names = os.listdir(log_path)
    except OSError:
        return
    for name in names:
        if name.lower().endswith(".png"):
            try:
                os.remove(os.path.join(log_path, name))
            except OSError:
                pass




def _vision_note(log_path, index, label):
    """Спросить у зрения, что за экран нас застопорил.

    Только описание в лог: в маршруте публикации агент не жмёт ничего
    по подсказке модели, никогда. Ошибка здесь
    стоит опубликованного не туда видео, а дерево экрана всё равно
    сохраняется рядом — по нему и правятся селекторы.
    """
    if not config.VISION_ENABLED:
        return ""
    try:
        png = adb.exec_out("screencap -p", timeout=25)
        hint = vision.rescue(png, goal=label, screen_size=adb.screen_size())
    except (adb.AdbError, vision.VisionError) as e:
        return f"\nзрение не помогло: {str(e)[:120]}"

    text = (f"экран: {hint.get('экран', '?')}\n"
            f"мешает: {hint.get('мешает', '?')}\n"
            f"модель предлагает: {hint.get('действие')} "
            f"({hint.get('почему', '')})")
    with open(os.path.join(log_path, f"{index:02d}_vision.txt"), "w",
              encoding="utf-8") as f:
        f.write(text)
    return "\n" + text


def _ensure_front(ctx, label):
    """Перед касанием ВСЛЕПУЮ (по месту, не по кнопке): на экране то самое
    приложение? Экран погас — разбудить и разблокировать. Приложения нет —
    честная остановка, а не касание по рабочему столу или мессенджеру
    (живьём 2026-10-21 на новом телефоне: «пауза» YouTube пришлась мимо
    приложения, модель увидела настройки мессенджера)."""
    package = ctx.get("package")
    if not package:
        return
    front = adb.current_app()[0]
    if front == package:
        return
    state = device.screen_state()
    if state in ("off", "locked"):
        device.unlock()
        human.pause(1.5, 2.2)
        front = adb.current_app()[0]
        if front == package:
            return
    raise StepFailed(f"«{label}»: приложение ушло с экрана — сейчас открыто "
                     f"{front or 'неизвестно что'} (экран: {state}). Вслепую не нажимаю.")


def _awake_if_dark(ctx):
    """Дерево пустое, а экран погас (TikTok долго открывает большой файл) —
    разбудить и разблокировать: в темноте кнопок не дождаться."""
    if device.screen_state() in ("off", "locked"):
        device.unlock()
        human.pause(1.5, 2.2)
        return True
    return False


def _target_words(step, selectors, label):
    """Что ищет шаг — словами, для модели: «кнопку «Post» (post button)»."""
    names = []
    for sel in selectors:
        for key in ("text", "desc", "text_has", "desc_has"):
            if sel.get(key):
                names.append(str(sel[key]))
        if sel.get("rid") and not any(sel.get(k) for k in ("text", "desc")):
            names.append(str(sel["rid"]).replace("_", " "))
    shown = ", ".join(dict.fromkeys(names))[:120]
    what = "кнопку публикации" if step.get("op") == "publish" else f"элемент «{label}»"
    return f"{what} ({shown})" if shown else what


def _model_clear(step, selectors, label, ctx, nodes):
    """Шаг не нашёл кнопку — модель расчищает экран, маршрут ищет снова.

    Свобода ограничена (`escape.clear_for_post`): закрыть список, окно или
    клавиатуру. Что она сделала — в отчёт публикации (`ctx["helper"]`).
    (узел, дерево) — как у `ui.wait_any`; узел None — не помогло."""
    import escape

    def found():
        return ui.find_any(ui.dump(retries=1, tolerant=True, timeout=6), selectors) is not None

    lines = []
    try:
        rep = escape.clear_for_post(_target_words(step, selectors, label), ctx.get("package"),
                                    found, log=lines)
    except (adb.AdbError, OSError) as e:
        lines.append(f"  модель: не смогла — {str(e)[:80]}")
        rep = {"ok": False}
    ctx.setdefault("helper", []).extend(lines)
    if not rep.get("ok"):
        return None, nodes
    return ui.wait_any(selectors, timeout=8)


def _goal_nav(step, selectors, label, ctx, nodes):
    """Шаг до экрана описания не нашёл кнопку — запомненный путь или модель
    с целью «дойти до этой кнопки» (`postnav`). (узел, дерево) — как у
    `ui.wait_any`; узел None — не помогло."""
    import postnav

    lines = []
    try:
        node = postnav.reach(ctx.get("target", ""), ctx.get("package", ""), label,
                             selectors, _target_words(step, selectors, label),
                             app=ctx.get("title", ""), log=lines, final=ctx.get("final", ()))
    except (adb.AdbError, OSError) as e:
        lines.append(f"  путь: не вышло — {str(e)[:80]}")
        node = None
    ctx.setdefault("helper", []).extend(lines)
    if node is None:
        return None, nodes
    return ui.wait_any(selectors, timeout=8)


def _confirm(step, ctx, node, label, log_path, index):
    """Нажали — открылось ли то, что должно (`expect`)? Нет — подождать и
    нажать ещё раз, ОДИН раз. Возвращает хвост строки отчёта.

    Раньше «нажал» значило «сделал»: 17–19.11 Instagram «выбирал» свежий ролик,
    редактор не открывался, а маршрут шёл дальше и падал шагом позже."""
    expect = step["expect"]
    wait = int(step.get("expect_timeout", 8) * ctx.get("patience", 1.0))
    hit, nodes = ui.wait_any(expect, timeout=wait)
    if hit is not None:
        return ""
    human.pause(2.0, 3.0)
    nodes = ui.dump(retries=1, tolerant=True)
    if ui.find_any(nodes, expect) is not None:
        return " (открылось не сразу)"
    again = ui.find_any(nodes, step.get("any", [])) if step.get("any") else node
    if again is None:
        _snap(log_path, index, "STUCK")
        raise StepFailed(f"нажал «{label}», но нужный экран не открылся, а кнопки уже нет")
    ui.tap_node(again)
    human.pause(1.5, 2.5)
    hit, nodes = ui.wait_any(expect, timeout=wait)
    if hit is None:
        _snap(log_path, index, "STUCK")
        with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
            f.write(ui.describe(nodes, limit=80))
        raise StepFailed(f"нажал «{label}» дважды, экран не сменился. Дерево экрана "
                         f"сохранено в {log_path}" + _vision_note(log_path, index, label))
    return " (со второго нажатия)"


# Превью ролика в галерее. Instagram 17–19.11: только что залитый ролик стоял
# тёмным квадратом без картинки (телефон ещё не сделал миниатюру), касание по
# нему ничего не открывало. Ждём, пока у клетки появится картинка.
THUMB_MIN_SPREAD = 10      # разброс яркости внутри клетки: меньше — пустая заливка
THUMB_WAIT = 20


def _thumb_spread(node):
    """Насколько пёстрая клетка галереи на снимке: стандартное отклонение
    яркости по выборке пикселей. None — снимок не снялся."""
    import accstats

    shot = accstats._raw_screen()
    if shot is None:
        return None
    w, h, px = shot
    x1, y1, x2, y2 = node.bounds
    # Без краёв (там подпись длины и рамка) — середина клетки.
    dx, dy = (x2 - x1) // 5, (y2 - y1) // 5
    vals = []
    for y in range(max(0, y1 + dy), min(h, y2 - dy), 6):
        for x in range(max(0, x1 + dx), min(w, x2 - dx), 6):
            i = (y * w + x) * 4
            vals.append((px[i] * 299 + px[i + 1] * 587 + px[i + 2] * 114) // 1000)
    if len(vals) < 20:
        return None
    mean = sum(vals) / len(vals)
    return (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5


def _wait_thumb(node, ctx, items):
    """Дождаться картинки у клетки нашего ролика. Возвращает (узел, пометка).
    Узел может смениться: галерея перерисовывается."""
    end = time.time() + THUMB_WAIT * ctx.get("patience", 1.0)
    rescanned, checks = False, 0
    started = time.time()
    while True:
        spread = _thumb_spread(node)
        checks += 1
        if spread is None or spread >= THUMB_MIN_SPREAD:
            waited = time.time() - started
            return node, (f", превью ждал {waited:.0f} с" if checks > 1 else "")
        if time.time() >= end or abort.requested():
            return node, ", превью так и не появилось — жму как есть"
        if not rescanned and time.time() - started > 6 and ctx.get("remote"):
            device.refresh_media(ctx["remote"])
            rescanned = True
        time.sleep(1.5)
        nodes = ui.dump(retries=1, tolerant=True)
        for sel in items:
            fresh = [n for n in ui.find(nodes, **sel) if n.area > 0]
            if fresh:
                node = fresh[0]
                break


def _wake_full():
    """Разбудить и разблокировать по-настоящему, с проверкой снимком.

    13.11 живьём (телефон T): экран погас по таймауту посреди серии постов —
    MIUI не считает касания через adb действием человека, и 10 минут прошли.
    `unlock()` в начале Facebook решил, что телефон уже разблокирован, и все
    три попытки прошли на погасшем экране блокировки («не дождался главной»).
    Так же, как сбор статистики: опрос состояния, затем снимок, затем снова
    разблокировка (после пробуждения снимком экран бывает на блокировке)."""
    return device.unlock() and device.ensure_awake() and device.unlock()


KEYGUARD_IDS = ("keyguard_root_view", "aod_root_view", "keyguard_message_area_container")


def _locked_tree(nodes):
    """На экране — блокировка MIUI (дерево системной оболочки), а не приложение."""
    return any(n.pkg == "com.android.systemui" and n.rid.rsplit("/", 1)[-1] in KEYGUARD_IDS
               for n in nodes or [])


HASHTAG_END = re.compile(r"[#@][^\s#@]+$")


def _keyboard_really_shown():
    """Клавиатура показана — и это не запоздалый ответ `dumpsys` после
    недавнего «назад»: спросить дважды с паузой."""
    if not device.keyboard_shown():
        return False
    time.sleep(1.2)
    return device.keyboard_shown()


def _own_button(selectors):
    """Селекторы, по которым кнопку не спутать с чужой: по id. Подпись
    «Загрузить» есть и у «+» внизу страницы канала — после настоящей
    загрузки он считался «кнопка не ушла» (живьём 2026-10-24)."""
    return [s for s in selectors if "rid" in s] or selectors


def _button_gone(selectors, wait):
    """Финальная кнопка ушла с экрана (приложение перешло дальше).

    Пустой снимок дерева — не «кнопка на месте»: экран сведений YouTube
    снимается всегда, а страница канала с играющими превью — через раз
    (живьём 2026-10-28: ролик грузился, 55 %, а программа насчитала «не
    ушёл»). Не ушла — только если кнопку и правда видно на последнем снимке."""
    end = time.time() + wait
    still = False
    while time.time() < end:
        nodes = ui.dump(retries=1, tolerant=True)
        if nodes:
            if ui.find_any(nodes, selectors) is None:
                return True
            still = True
        time.sleep(1.0)
    return not still


def _publish_went(step, selectors, node, label, log_path, index):
    """После финальной кнопки экран должен уйти. Не ушёл — касание пропало
    (клавиатура, загрузка): убрать клавиатуру и нажать ещё раз. Не ушёл и
    тогда — честная ошибка, а не «жду загрузку» того, что не загружается."""
    wait = step.get("gone_timeout", 12)
    selectors = _own_button(selectors)
    if _button_gone(selectors, wait):
        return f"тап «{label}» -> {node}; экран ушёл"
    if not step.get("keep_keyboard") and _keyboard_really_shown():
        device.hide_keyboard()
        human.pause(0.8, 1.2)
    again, nodes = ui.wait_any(selectors, timeout=5)
    if again is None:
        # Кнопки уже нет — экран всё-таки ушёл, просто позже ожидания.
        return f"тап «{label}» -> {node}; экран ушёл (не сразу)"
    ui.tap_node(again)
    human.pause(0.8, 1.8)
    if _button_gone(selectors, wait):
        return f"тап «{label}» со второго раза (первое касание не прошло) -> {again}"
    nodes = ui.dump(retries=2, tolerant=True)
    _snap(log_path, index, "STUCK")
    with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
        f.write(ui.describe(nodes, limit=80))
    raise StepFailed(f"нажал «{label}» дважды, но экран не ушёл — видео НЕ загружено. "
                     f"Дерево экрана сохранено в {log_path}")


def run_step(step, ctx, log_path, index):
    """Выполнить один шаг маршрута. Возвращает описание для лога."""
    if abort.requested():
        # Между шагами — единственное безопасное место, где можно бросить
        # публикацию: посреди тапа приложение осталось бы на полпути.
        raise StepFailed("остановлено")

    op = step["op"]
    selectors = step.get("any", [])
    # Повтор с главной — терпеливее: на 2-й попытке ждём в полтора раза
    # дольше, на 3-й — вдвое. Иначе три попытки были тремя одинаковыми
    # падениями секунда в секунду (Instagram 17–19.11: семь из семи).
    timeout = int(step.get("timeout", 20) * ctx.get("patience", 1.0))
    label = step.get("desc", op)

    if op == "sleep":
        human.pause(step.get("min", 1), step.get("max", 3))
        return f"пауза ({label})"

    if op == "back":
        device.back()
        return f"назад ({label})"

    if op == "hide_keyboard":
        return ("клавиатура убрана" if device.hide_keyboard()
                else "клавиатуры на экране нет")

    if op == "tap_xy":
        # Доля экрана, а не пиксели: у кнопки нет ни текста, ни id (миниатюра
        # галереи в камере Instagram), но место у неё постоянное.
        # `unless` — экран, на котором по этому месту жать НЕЛЬЗЯ. У Facebook
        # «Next» редактора Reels нажимается по месту (дерево пустое, пока
        # играет видео), а прямо перед редактором — галерея: если она ещё не
        # ушла, тап пришёлся бы в клетку с ДРУГИМ роликом. Ждём, пока уйдёт.
        unless = step.get("unless") or []
        if unless:
            end = time.time() + step.get("timeout", 15)
            while ui.find_any(ui.dump(retries=1, tolerant=True, timeout=8), unless) is not None:
                if time.time() >= end or abort.requested():
                    _snap(log_path, index, "STUCK")
                    raise StepFailed(f"экран не сменился — по месту не жму ({label})")
                time.sleep(1.0)
            human.pause(1.0, 1.8)
        _ensure_front(ctx, label)
        w, h = adb.screen_size()
        x, y = int(w * step["x"]), int(h * step["y"])
        adb.tap(x, y)
        human.pause(1.0, 2.0)
        return f"тап по месту {x},{y} ({label})"

    if op == "tap_first":
        # Первое совпадение В ПОРЯДКЕ ДЕРЕВА, а не самое крупное: в галерее
        # так выбирается свежее видео — оно идёт первым.
        node, nodes = ui.wait_any(selectors, timeout=timeout)
        first = None
        for sel in selectors:
            hits = [n for n in ui.find(nodes, **sel) if n.area > 0]
            if hits:
                first = hits[0]
                break
        if first is None:
            _snap(log_path, index, "STUCK")
            raise StepFailed(f"не нашёл ни одного «{label}»")
        ui.tap_node(first)
        human.pause(1.0, 2.0)
        return f"выбрал первое «{label}» -> {first}"

    if op == "dismiss":
        return "закрыто окно" if ui.dismiss_popup() else "закрывать нечего"

    if op == "permissions":
        # Окна разрешений идут по одному (микрофон, потом камера): закрываем
        # все, что всплывут за отведённое время.
        closed, deadline = 0, time.time() + step.get("timeout", 6)
        while time.time() < deadline and closed < 3:
            if ui.handle_permission(strict=True, app=ctx.get("title", ""),
                                    access=step.get("access_screen", True)):
                closed += 1
                deadline = time.time() + 3
            else:
                time.sleep(0.6)
        return (f"окон разрешений закрыто отказом: {closed}" if closed
                else "окон разрешений нет")

    if op == "home":
        return _to_home(step, ctx, log_path, index)

    if op == "discard_if":
        # Threads помнит недописанный пост: закрыли приложение на экране поста
        # — и в следующий раз «Create» открывает его же, с ПРОШЛЫМ роликом и
        # прошлым текстом (живьём 2026-11-13). Свой недописанный пост маршрут
        # убирает сам (`abandon`), значит этот — чужой, человека: не выбрасываем,
        # а сохраняем в черновики и начинаем чистый.
        nodes = ui.dump(retries=2, tolerant=True)
        stale = ui.find_any(nodes, step.get("if", [])) is not None or any(
            n.text.strip() for sel in step.get("filled", []) for n in ui.find(nodes, **sel))
        if not stale:
            return f"пусто — убирать нечего ({label})"
        for selectors in step["taps"]:
            node, nodes = ui.wait_any(selectors, timeout=step.get("timeout", 10))
            if node is None:
                _snap(log_path, index, "STUCK")
                with open(os.path.join(log_path, f"{index:02d}_screen.txt"),
                          "w", encoding="utf-8") as f:
                    f.write(ui.describe(nodes, limit=80))
                raise StepFailed(f"не смог убрать старый недописанный пост ({label})")
            ui.tap_node(node)
            human.pause(1.0, 1.8)
        return f"старый недописанный пост сохранён в черновики ({label})"

    if op == "cover":
        # Обложка из альбома (30.11): нет обложки — пропуск, не встала —
        # пост идёт без неё (`cover.step`).
        import cover

        return cover.step(step, ctx, log_path, index)

    if op == "pick_video":
        return _pick_video(step, ctx, log_path, index)

    if op == "advance_until":
        return _advance_until(step, ctx, log_path, index)

    if op == "reel_gallery":
        return _reel_gallery(step, ctx, log_path, index)

    if op == "yt_audience":
        return _yt_audience(step, log_path, index)

    if op == "yt_details":
        return _yt_details(step, ctx, log_path, index)

    if op == "clear_overlay":
        return _clear_overlay(step, log_path, index)

    if op == "publish_more":
        # Instagram 451: кнопка экрана подписи — «Далее» (share_button), за
        # ней окно «О Reels» со СВОЕЙ кнопкой «Поделиться» (живьём 2026-10-16:
        # пост не уходил — окно лежит ПОВЕРХ экрана подписи, и прежняя защита
        # «экран подписи на месте — второй раз не жму» срабатывала на нём и
        # отчитывалась «готово», оставив открытую живую кнопку).
        #
        # Теперь: жмём только кнопку, которая НЕ share_button (не та же самая,
        # что уже нажата, — так двойного поста не бывает), и ждём, что экран
        # подписи уйдёт. Нет ни окна, ни ухода — честная ошибка.
        if config.DRY_RUN:
            return f"СУХОЙ ПРОГОН: второй экран публикации не проверяю ({label})"
        unless = step.get("unless", [])
        first = step.get("first_rid", "share_button")
        human.pause(2.0, 3.0)
        end = time.time() + timeout
        blank = 0
        while time.time() < end:
            nodes = ui.dump(retries=1, tolerant=True)
            # Экран подписи статичный и снимается всегда. Дерева нет несколько
            # раз подряд — значит, Instagram уже показывает ленту с играющим
            # видео: пост ушёл (живьём 2026-10-20 на новом телефоне: лента
            # Reels и подсказка «Get inspired on Edits», а мы ждали дерево и
            # отчитались «пост не ушёл»).
            blank = blank + 1 if not nodes else 0
            if blank >= 3:
                return f"экран подписи ушёл (дальше лента с видео) — опубликовано ({label})"
            sheet = [n for sel in selectors for n in ui.find(nodes, **sel)
                     if n.area > 0 and n.enabled and n.rid.split("/")[-1] != first]
            if sheet:
                ui.tap_node(sheet[0])
                human.pause(1.5, 2.5)
                gone = time.time() + step.get("leave_timeout", 45)
                blank = 0
                while time.time() < gone:
                    nodes = ui.dump(retries=1, tolerant=True)
                    blank = blank + 1 if not nodes else 0
                    if blank >= 3 or (nodes and ui.find_any(nodes, unless) is None):
                        return f"второй экран: тап «{sheet[0].text or sheet[0].desc}» — опубликовано"
                    time.sleep(1.0)
                _snap(log_path, index, "STUCK")
                raise StepFailed("нажал «Поделиться» во втором окне, но экран подписи "
                                 "не ушёл — проверь, вышел ли пост")
            if nodes and ui.find_any(nodes, unless) is None:
                return f"второго окна нет — опубликовано первой кнопкой ({label})"
            time.sleep(1.0)
        _snap(log_path, index, "STUCK")
        with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
            f.write(ui.describe(nodes, limit=80))
        raise StepFailed("после финальной кнопки экран подписи остался, а кнопки «Поделиться» "
                         f"не появилось — пост не ушёл. Дерево экрана сохранено в {log_path}"
                         + _vision_note(log_path, index, label))

    if op in ("tap", "optional_tap", "wait", "publish"):
        if op == "publish" and step.get("verify_gone") and not step.get("keep_keyboard") \
                and _keyboard_really_shown():
            # Финальная кнопка — внизу, а клавиатура закрывает низ экрана.
            # Живьём 2026-10-23 на телефоне пользователя: после сведений
            # YouTube курсор встал в название, клавиатура выехала поверх
            # «Upload», касание ушло в клавиатуру — а отчёт сказал «нажал,
            # жду загрузку». На Redmi экран при клавиатуре ужимается, и
            # кнопка оставалась видна, поэтому там это не ловилось.
            # ТОЛЬКО там, где шаг об этом просит (YouTube): у TikTok и
            # Instagram прямо перед этим шаг «клавиатура убрана» уже нажал
            # «назад», dumpsys ещё отвечал «показана» — и второе «назад»
            # выбрасывало в редактор (живьём 2026-10-24, обе сети).
            device.hide_keyboard()
            human.pause(0.8, 1.2)
        pause_xy = step.get("pause_xy")
        node, nodes = ui.wait_any(selectors, timeout=timeout if not pause_xy else
                                  min(timeout, step.get("pause_after", 12)))
        if node is None and len(nodes or []) < 5 and _awake_if_dark(ctx):
            node, nodes = ui.wait_any(selectors, timeout=max(10, timeout // 2))
        if node is None and pause_xy and len(nodes or []) < 5:
            # В редакторе TikTok на новом телефоне играет видео — дерево не
            # снимается, и «Next» не видно (живьём 2026-10-20, оба поста).
            # Касание по видео ставит его на паузу, тогда кнопки видны.
            _ensure_front(ctx, label)
            w, h = adb.screen_size()
            adb.tap(int(w * pause_xy[0]), int(h * pause_xy[1]))
            human.pause(1.2, 1.8)
            node, nodes = ui.wait_any(selectors, timeout=max(10, timeout - 12))

        if node is None:
            # Классика: маршрут перекрыт внезапным окном. Пробуем убрать и повторить.
            if ui.dismiss_popup(nodes):
                node, nodes = ui.wait_any(selectors, timeout=max(6, timeout // 2))

        if (node is None and op in ("tap", "wait") and index < ctx.get("nav_until", 0)
                and config.POST_NAV):
            # До экрана описания — модель ведёт к ЦЕЛИ шага и запоминает путь
            # (`postnav`). Просто «расчистить экран» здесь мало: 21.11 YouTube
            # показал после «+» другой экран, и модель без цели нажала
            # «Открыть редактор» → «Другие инструменты» → «Закрыть».
            node, nodes = _goal_nav(step, selectors, label, ctx, nodes)
        elif node is None and op in ("tap", "wait", "publish") and nodes and config.POST_HELPER:
            node, nodes = _model_clear(step, selectors, label, ctx, nodes)

        if node is None and step.get("xy") and op in ("tap", "optional_tap") and (
                not step.get("xy_if") or ui.find_any(nodes, step["xy_if"]) is not None):
            # У кнопки нет ни подписи, ни постоянного id (галерея в камере
            # TikTok — id «bib», который меняется от версии к версии), но место
            # у неё постоянное. Только когда на экране то, где она бывает
            # (`xy_if`): касание по месту на чужом экране попало бы куда угодно.
            _ensure_front(ctx, label)
            w, h = adb.screen_size()
            x, y = int(w * step["xy"][0]), int(h * step["xy"][1])
            adb.tap(x, y)
            human.pause(1.2, 2.0)
            return f"тап по месту {x},{y} ({label})"

        if node is None:
            if op == "optional_tap":
                return f"пропущено, элемента нет ({label})"
            _snap(log_path, index, "STUCK")
            with open(os.path.join(log_path, f"{index:02d}_screen.txt"),
                      "w", encoding="utf-8") as f:
                f.write(ui.describe(nodes, limit=80))
            raise StepFailed(
                f"не нашёл элемент для «{label}». "
                f"Дерево экрана сохранено в {log_path} — поправь селектор в recipes.json"
                + _vision_note(log_path, index, label)
            )

        if op == "wait":
            return f"дождались «{label}» -> {node}"

        if op == "publish" and not node.enabled:
            # Серая кнопка: нажатие ничего не сделает, а отчёт сказал бы
            # «готово» (так было с YouTube: аудитория не выбрана, видео не
            # прочитано). Ждём, пока оживёт, — иначе честная ошибка.
            started = time.time()
            end = started + step.get("enabled_timeout", 30)
            nudged = False
            while time.time() < end and not node.enabled:
                time.sleep(1.5)
                if step.get("nudge_scroll") and not nudged and time.time() - started > 8:
                    # Facebook: «Share now» оживает быстрее, если чуть
                    # прокрутить экран настроек рилса (совет пользователя
                    # 2026-11-13). Протяжка посреди экрана — ничего не нажимает.
                    nudged = True
                    _ensure_front(ctx, label)
                    w, h = adb.screen_size()
                    adb.swipe(w // 2, int(h * 0.62), w // 2, int(h * 0.48), 450)
                    human.pause(1.0, 1.5)
                nodes = ui.dump(retries=1, tolerant=True)
                node = ui.find_any(nodes, selectors) or node
            if not node.enabled:
                _snap(log_path, index, "STUCK")
                with open(os.path.join(log_path, f"{index:02d}_screen.txt"),
                          "w", encoding="utf-8") as f:
                    f.write(ui.describe(nodes, limit=80))
                raise StepFailed(
                    f"кнопка «{node.text or node.desc}» неактивна — приложение не готово "
                    "публиковать (не выбрана аудитория, видео не прочитано или нет "
                    f"названия). Дерево экрана сохранено в {log_path}"
                    + _vision_note(log_path, index, label))

        if op == "publish" and config.DRY_RUN:
            _snap(log_path, index, "DRYRUN_publish")
            return f"СУХОЙ ПРОГОН: не нажимаю «{label}» (активна) -> {node}"

        if op == "publish":
            FINAL["tapped"] = True
        ui.tap_node(node)
        human.pause(0.8, 1.8)
        if op == "publish" and step.get("verify_gone"):
            return _publish_went(step, selectors, node, label, log_path, index)
        if op != "publish" and step.get("expect"):
            return f"тап «{label}» -> {node}" + _confirm(step, ctx, node, label, log_path, index)
        return f"тап «{label}» -> {node}"

    if op == "type":
        value = step.get("value", "")
        if value == "$caption":
            value = ctx.get("caption", "")
        if not value:
            return "текста нет, пропускаю"
        if HASHTAG_END.search(value):
            # Подпись кончается хэштегом или упоминанием — курсор стоит в нём, и
            # TikTok держит поверх формы список подсказок «#videoediting 1.1M
            # публикаций», а под ним прячется «Опубликовать» (живьём 2026-10-22:
            # «не нашёл ФИНАЛЬНУЮ КНОПКУ»). Пробел завершает хэштег — список уходит.
            # Тем же вводом, не вторым: каждый ввод переключает клавиатуру туда
            # и обратно, а второе переключение подряд путало «назад» (2026-10-28).
            device.type_text(value + " ")
            return f"введён текст ({len(value)} символов) + пробел после хэштега"
        device.type_text(value)
        return f"введён текст ({len(value)} символов)"

    raise StepFailed(f"неизвестная операция: {op}")


# ------------------------------------- всплывающая реклама поверх экрана
#
# Instagram показывает поверх редактора рекламу своего приложения Edits
# («Сделайте свои видео лучше с помощью Edits», «Установить приложение») —
# живьём 2026-10-21 на Redmi и 2026-10-20 на новом телефоне. В дереве экрана
# её НЕТ: Android отдаёт редактор под ней, и «Далее» жалось сквозь рекламу —
# в её же кнопку «Установить приложение». Видна она только на снимке.

ASK_OVERLAY = """Снимок экрана телефона. Поверх основного экрана открыто
всплывающее окно или шторка — реклама, подсказка, предложение установить
приложение (например Edits)? Ответь ТОЛЬКО JSON: {"окно": true, "что": "коротко"}
или {"окно": false}."""


def _overlay_on_screen():
    """Есть ли поверх экрана всплывающее окно (по снимку). None — не узнать."""
    import escape

    png, _, _ = escape._full_shot()
    if png is None:
        return None
    try:
        raw = vision.ask(png, ASK_OVERLAY, max_tokens=60, temperature=0.0)
    except vision.VisionError:
        return None
    data = vision._json_from(raw)
    if isinstance(data, dict):
        return data.get("окно") in (True, "true", "да")
    return None


def _clear_overlay(step, log_path, index):
    """Ждём следующий экран; стоим на месте — по снимку ищем всплывающее окно,
    закрываем «назад» (его кнопки не жмём никогда) и повторяем «вперёд»."""
    until = step.get("until", [])
    still = step.get("still", [])
    end = time.time() + step.get("timeout", 12)
    tries = step.get("tries", 2)
    notes = []
    while True:
        node, nodes = ui.wait_any(until, timeout=max(2, end - time.time()))
        if node is not None:
            return "; ".join(notes + ["следующий экран открылся"])
        here = ui.find_any(nodes, still) if still else None
        if here is None or tries <= 0:
            return "; ".join(notes + ["дальше разберётся следующий шаг"])
        tries -= 1
        seen = _overlay_on_screen()
        if not seen:
            notes.append("окна поверх нет (по снимку)")
            return "; ".join(notes)
        _snap(log_path, index, "overlay")
        device.back()                          # шторку закрывает «назад», не кнопки
        human.pause(1.2, 1.8)
        nodes = ui.dump(retries=2, tolerant=True)
        again = ui.find_any(nodes, still)
        if again is not None:
            ui.tap_node(again)
            human.pause(1.5, 2.2)
        notes.append("закрыл всплывающее окно поверх экрана («назад») и нажал ещё раз")
        end = time.time() + step.get("timeout", 12)


# ----------------------------------------- YouTube: описание и теги
#
# Просьба 2026-10-19: «постить на ютуб с тегами — дипсик подбирал теги и
# вбивал». Экран «Добавьте информацию» → «Развернуть» → строки без подписей в
# дереве (Compose): «Добавьте описание» — находим по снимку; «Атрибуты:
# Использование ИИ, Теги» — последняя строка над «Свернуть», внутри поле
# «Добавьте теги». Тег — по одному, каждый с Enter: через запятую приложение
# склеивает всё в один тег. Снято живьём на Redmi (YouTube, Ease.motion).

YT_EXPAND = ["Развернуть", "Expand", "Show more", "Mostrar más", "Ver más", "Más"]
YT_COLLAPSE = ["Свернуть", "Collapse", "Show less", "Mostrar menos", "Ver menos", "Contraer"]
YT_ADD_TAGS = ["Добавьте теги", "Add tags", "Agrega etiquetas", "Añade etiquetas",
               "Agregar etiquetas", "Añadir etiquetas"]
YT_DESC_WORDS = ("описан", "descrip")
ASK_ROW_AT = """Снимок экрана телефона, {w}x{h} пикселей. Это экран сведений о
видео YouTube со списком строк настроек. Есть ли строка {labels}? Если есть —
ответь {{"x": число, "y": число, "надпись": "как написано в строке"}}: центр
строки в пикселях этого снимка. Нет такой строки — {{"нет": true}}."""


def _exact(nodes, words):
    low = {w.lower() for w in words}
    return next((n for n in nodes or [] if n.clickable
                 and (n.text or n.desc).strip().lower() in low), None)


def _on_details(nodes, step):
    """Вернулись на экран сведений: на месте кнопка «Загрузить»."""
    return ui.find_any(nodes, step.get("upload", [{"rid": "upload_bottom_button"}])) is not None


def _calm_keyboard():
    """Убрать клавиатуру перед прокруткой. Возврат на экран сведений ставит
    курсор в поле НАЗВАНИЯ и открывает клавиатуру; прокрутка по ней — это
    набор жестом: в название приписалось «by» (живьём 2026-10-19)."""
    for _ in range(2):
        if not device.keyboard_shown():
            return True
        device.hide_keyboard()
        human.pause(0.6, 0.9)
    return not device.keyboard_shown()


def _title_text(nodes, step):
    """Текст поля названия. У YouTube оно без id (живьём 2026-10-19), поэтому
    запасной путь — поле ввода в верхней трети экрана сведений."""
    field = ui.find_any(nodes, step.get("title", [{"rid": "title_edit_text"}]))
    if field is None:
        field = next((n for n in nodes or [] if str(getattr(n, "cls", "")).endswith("EditText")
                      and 0 < n.bounds[1] < 900), None)
    return (field.text if field is not None else "").strip()


def _yt_desc_row(nodes, w):
    """Строка «Описание» на развёрнутом экране сведений: третья строка во всю
    ширину под полем названия — «Доступ», «Аудитория», «Описание» (живьём
    2026-10-22, Redmi; подписей у строк в дереве нет). None — строк меньше."""
    field = next((n for n in nodes or [] if str(getattr(n, "cls", "")).endswith("EditText")
                  and 0 < n.bounds[1] < 900), None)
    fold = _exact(nodes, YT_COLLAPSE)
    rows = _full_rows(nodes, w, field.bounds[3] if field is not None else 0,
                      fold.bounds[1] if fold is not None else 10 ** 6)
    return rows[2] if len(rows) >= 3 else None


def _is_desc_editor(nodes, step, h):
    """Открылся экран ввода описания: «Загрузить» нет, а поле ввода ровно одно и
    вверху (у «Местоположения» под полем поиска — список мест, у других строк
    поля нет вовсе). Заголовка «Добавьте описание» в дереве нет."""
    if _on_details(nodes, step):
        return False
    fields = [n for n in nodes or [] if str(getattr(n, "cls", "")).endswith("EditText")]
    lists = [n for n in nodes or [] if n.clickable and n.bounds[1] > h * 0.25
             and not str(getattr(n, "cls", "")).endswith("EditText")]
    return len(fields) == 1 and fields[0].bounds[1] < h * 0.25 and len(lists) < 3


def _back_to_details(step):
    for _ in range(3):
        nodes = ui.dump(retries=2, tolerant=True)
        if _on_details(nodes, step):
            return True
        device.back()
        human.pause(1.0, 1.5)
    return _on_details(ui.dump(retries=2, tolerant=True), step)


def _yt_details(step, ctx, log_path, index):
    """Описание целиком и теги — в «Развернуть» экрана сведений YouTube."""
    desc = str(ctx.get("description") or "").strip()
    tags = list(ctx.get("tags") or [])
    if desc == str(ctx.get("caption") or "").strip():
        desc = ""                                   # то же, что название, — незачем
    if not desc and not tags:
        return "описания и тегов нет — пропускаю"
    notes = []
    w, h = adb.screen_size()
    nodes = ui.dump(retries=2, tolerant=True)
    more = _exact(nodes, YT_EXPAND)
    if more is not None:
        ui.tap_node(more)
        human.pause(1.5, 2.2)

    if desc:
        # Сперва по порядку строк — модель зрения есть не везде (живьём
        # 2026-10-22: на ПК без ключа описание не вписалось вовсе). Не
        # узнали экран ввода — спросить модель по снимку.
        opened = False
        row = _yt_desc_row(ui.dump(retries=2, tolerant=True), w)
        if row is not None:
            ui.tap_node(row)
            human.pause(2.5, 3)
            opened = _is_desc_editor(ui.dump(retries=2, tolerant=True), step, h)
            if not opened:
                _back_to_details(step)
        if not opened:
            hit = _vision_point(ASK_ROW_AT.replace(
                "{labels}", "«Добавьте описание» (или «Описание», «Add description», «Agrega una descripción»)"))
            if hit and any(word in hit[2].lower() for word in YT_DESC_WORDS):
                adb.tap(hit[0], hit[1])
                human.pause(2.5, 3)
                opened = _is_desc_editor(ui.dump(retries=2, tolerant=True), step, h)
                if not opened:
                    _back_to_details(step)
        if opened:
            device.type_text(desc)
            human.pause(0.8, 1.2)
            device.hide_keyboard()
            notes.append(f"описание: {len(desc)} знаков"
                         + ("" if _back_to_details(step) else " [!] не вернулся к сведениям"))
        else:
            notes.append("строку описания не нашёл — описание только в названии")

    if tags:
        row = None
        for _ in range(4):
            if not _calm_keyboard():
                break                                   # прокручивать по клавиатуре нельзя
            nodes = ui.dump(retries=2, tolerant=True)
            fold = _exact(nodes, YT_COLLAPSE)
            if fold is not None and fold.bounds[1] < h * 0.95:
                rows = [n for n in nodes if n.clickable and n.bounds[0] <= 2 and n.bounds[2] >= w - 2
                        and abs(n.bounds[3] - fold.bounds[1]) < 40]
                if rows:
                    row = rows[-1]
                    break
            adb.shell(f"input swipe {w // 2} {int(h * 0.75)} {w // 2} {int(h * 0.4)} 400", check=False)
            human.pause(1.0, 1.4)
        field = None
        if row is not None:
            ui.tap_node(row)
            human.pause(2.5, 3)
            field = _exact(ui.dump(retries=2, tolerant=True), YT_ADD_TAGS)
        if field is None:
            notes.append("поле тегов не нашёл — теги не поставлены")
            _back_to_details(step)
        else:
            ui.tap_node(field)
            human.pause(1.5, 2)
            for tag in tags:
                device.type_text(tag)
                human.pause(0.4, 0.7)
                adb.shell("input keyevent 66", check=False)      # Enter — отдельный тег
                human.pause(0.6, 0.9)
            chips = sum(1 for n in ui.dump(retries=2, tolerant=True)
                        if any((n.text or n.desc).startswith(t + ",") for t in tags))
            device.hide_keyboard()
            notes.append(f"теги: {chips} из {len(tags)}"
                         + ("" if _back_to_details(step) else " [!] не вернулся к сведениям"))
    _calm_keyboard()
    # Название — то, что вписали. Изменилось (набор жестом, автозамена) —
    # не публикуем: испорченное название на YouTube хуже остановки.
    title = str(ctx.get("caption") or "").strip()
    for _ in range(3):
        nodes = ui.dump(retries=2, tolerant=True)
        if _on_details(nodes, step):
            break
        device.back()
        human.pause(1, 1.4)
    seen = _title_text(nodes, step)
    if not seen:
        # Поле названия уехало вверх за край — вернуть список к началу
        # (клавиатура уже убрана, прокрутка безопасна) и прочитать.
        w, h = adb.screen_size()
        for _ in range(3):
            adb.shell(f"input swipe {w // 2} {int(h * 0.3)} {w // 2} {int(h * 0.75)} 400", check=False)
            human.pause(0.8, 1.1)
            nodes = ui.dump(retries=2, tolerant=True)
            seen = _title_text(nodes, step)
            if seen:
                break
    _snap(log_path, index, "details")
    if title and seen and seen != title and not title.startswith(seen.rstrip("…. ")):
        raise StepFailed(f"название на экране изменилось: «{seen[:60]}» вместо «{title[:60]}» — "
                         "не публикую. Дерево экрана сохранено в " + str(log_path))
    return "; ".join(notes)


# ------------------------------------------------- YouTube: аудитория

def _full_rows(nodes, w, top=0, bottom=10 ** 6):
    """Кликабельные строки во всю ширину экрана — сверху вниз."""
    rows = [n for n in nodes if n.clickable and n.bounds[0] <= 2 and n.bounds[2] >= w - 2
            and 100 < n.bounds[3] - n.bounds[1] < 360 and top <= n.bounds[1] < bottom]
    return sorted(rows, key=lambda n: n.bounds[1])


def _yt_audience(step, log_path, index):
    """«Это видео предназначено для детей?» — «Видео не для детей».

    Без ответа YouTube держит «Загрузить» серой (живьём 2026-10-16, новый
    канал). Подписей у строк в дереве нет (ни «Доступ», ни «Аудитория», ни
    вариантов) — только кликабельные строки во всю ширину, поэтому по
    порядку: на экране информации под полем названия две строки — «Доступ» и
    «Аудитория»; на экране аудитории первая — «для детей», вторая — «не для
    детей». Канал уже отвечал раньше (кнопка живая) — шаг ничего не делает.
    """
    # Выбираем ВСЕГДА, даже при живой «Загрузить»: в новой раскладке (YouTube
    # 21.40, живьём 2026-10-16) кнопка активна и без аудитории, а что YouTube
    # спросит после нажатия — без настоящей загрузки не узнать. Выбор того же
    # варианта повторно ничего не портит.
    nodes = ui.dump(retries=2, tolerant=True)
    w, _ = adb.screen_size()
    title = ui.find_any(nodes, step.get("title", []))
    expand = ui.find_any(nodes, step.get("expand", []))
    top = title.bounds[3] if title is not None else 0
    bottom = expand.bounds[1] if expand is not None else 10 ** 6
    rows = _full_rows(nodes, w, top, bottom)
    if len(rows) < 2:
        return f"строки «Аудитория» не нашёл (строк под названием: {len(rows)}) — пропускаю"
    ui.tap_node(rows[1])
    human.pause(1.5, 2.5)
    nodes = ui.dump(retries=2, tolerant=True)
    options = _full_rows(nodes, w)
    back = ui.find_any(nodes, step.get("back", []))
    still = ui.find_any(nodes, step.get("upload", [])) is not None
    if len(options) < 2 or back is None or still:
        _snap(log_path, index, "STUCK")
        raise StepFailed("экран «Укажите аудиторию» не открылся или не узнан: вариантов "
                         f"{len(options)}, «Назад» {'есть' if back else 'нет'}")
    ui.tap_node(options[1])                      # «Видео не для детей»
    human.pause(1.0, 1.6)
    ui.tap_node(back)
    human.pause(1.5, 2.5)
    return "аудитория: «Видео не для детей»"


# ------------------------------------------- начать с главной соцсети
#
# Просьба 2026-10-30: «постинг начинать с главной домашней страницы каждой
# соцсети, а если возникают проблемы — возвращаться на главную и пробовать
# ещё раз запостить с неё». Раньше TikTok и YouTube получали ролик Intent'ом
# и открывались сразу в редакторе, мимо главной. Теперь все три сети идут
# как человек: главная -> «+» -> галерея -> наш ролик -> дальше как было.
# Повтор с главной — в `post`.

def _to_home(step, ctx, log_path, index):
    """Открыть приложение заново и дождаться его главной.

    Процесс закрывается целиком, а не «назад»: у Instagram за «назад» окно
    «Сохранить черновик / Удалить», и что бы ни было открыто до этого,
    с ярлыка приложение встаёт на свою главную."""
    package = ctx["package"]
    label = step.get("desc", "главная")
    device.stop_app(package)
    human.pause(0.8, 1.4)
    device.open_app(package)
    if not device.wait_for_app(package, timeout=step.get("open_timeout", 30)):
        raise StepFailed(f"{package} не открылся")
    human.pause(2.5, 4.0)
    paused = tab_tapped = False
    reveals = wakes = 0
    # Выходы на главную без дерева экрана (`home_uri`, `home_xy`) — по одному
    # разу, по порядку; `how` — каким вышли, для отчёта.
    exits = ([("uri", step["home_uri"])] if step.get("home_uri") else []) \
        + ([("xy", step["home_xy"])] if step.get("home_xy") else [])
    how = ""
    end = time.time() + step.get("timeout", 40)
    nodes = []
    while time.time() < end:
        if abort.requested():
            raise StepFailed("остановлено")
        nodes = ui.dump(retries=1, tolerant=True)
        if _locked_tree(nodes) and wakes < 2:
            # Экран погас и заблокировался — в темноте главной не дождаться.
            wakes += 1
            _wake_full()
            human.pause(1.0, 1.6)
            device.open_app(package)
            device.wait_for_app(package, timeout=15)
            human.pause(2.0, 3.0)
            continue
        # Строго — только при настоящем системном окне: на главной в подписях
        # чужих роликов бывает что угодно, и «доступ к камере и микрофону» из
        # подписи принялся бы за экран разрешений.
        if any(ui.permission_dialog(nodes)) and ui.handle_permission(nodes, strict=True, app=ctx.get("title", "")):
            continue
        if ui.find_any(nodes, step["home"]) is not None:
            ctx["at_home"] = True
            return f"{label}: открыта" + (f" ({how})" if how else "")
        if not nodes and step.get("pause_xy") and not paused:
            # Лента TikTok играет — дерево не снимается. Касание по ролику
            # ставит его на паузу, тогда кнопки видны (как в редакторе).
            _ensure_front(ctx, label)
            w, h = adb.screen_size()
            adb.tap(int(w * step["pause_xy"][0]), int(h * step["pause_xy"][1]))
            paused = True
            human.pause(1.0, 1.6)
            continue
        if nodes and ui.dismiss_popup(nodes):
            continue
        if nodes and step.get("reveal") and reveals < 3 \
                and ui.find_any(nodes, step.get("tab", [])) is None:
            # Facebook прячет шапку («Create») и нижние вкладки, пока лента
            # прокручена вниз, — а приложение помнит прокрутку и после
            # перезапуска (живьём 2026-11-04). Короткая протяжка вниз по ленте
            # их возвращает. Это свайп, не тап: нажать им ничего нельзя.
            _ensure_front(ctx, label)
            w, h = adb.screen_size()
            adb.swipe(int(w * 0.5), int(h * 0.40), int(w * 0.5), int(h * 0.62),
                      random.randint(250, 400))
            reveals += 1
            human.pause(1.0, 1.6)
            continue
        tab = ui.find_any(nodes, step.get("tab", []))
        if tab is not None and not tab_tapped:
            # Приложение открылось не на главной вкладке — жмём её.
            ui.tap_node(tab)
            tab_tapped = True
            human.pause(1.5, 2.5)
            continue
        if exits:
            # 25.11 вечером Instagram четыре раза подряд открылся сразу в ленте
            # Reels (запуск с ярлыка, после полного закрытия): в играющей ленте
            # дерево не снимается, вкладку «Дом» в нём не найти — публикация
            # сдавалась. Живьём 27.11 из Reels на главную ведут и прямая ссылка
            # instagram://mainfeed, и касание вкладки «Дом» по месту. Модель
            # здесь не зовём нарочно: в ленте личного аккаунта под пальцем
            # лайки и подписки.
            kind, value = exits.pop(0)
            if kind == "uri":
                device.open_uri(value, package)       # ссылка — в само приложение
                how = "вышел на главную по ссылке"
            else:
                _ensure_front(ctx, label)             # касание вслепую — только по нему
                w, h = adb.screen_size()
                adb.tap(int(w * value[0]), int(h * value[1]))
                how = "вышел на главную вкладкой «Дом» по месту"
            human.pause(1.5, 2.5)
            continue
        time.sleep(0.8)
    _snap(log_path, index, "STUCK")
    with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
        f.write(ui.describe(nodes, limit=80))
    raise StepFailed(f"не дождался главной ({label}). Дерево экрана сохранено в {log_path}"
                     + _vision_note(log_path, index, label))


DURATION = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2})\s*$")


def _seconds_of(text):
    """«0:23», «00:39», «1:02:03» -> секунды; не длина — None."""
    m = DURATION.match(text or "")
    if not m:
        return None
    return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _label_for(target, labels):
    """Подпись длины, которая относится к этой миниатюре: внутри неё (YouTube,
    Instagram) или под кружком выбора в той же клетке (TikTok: кружок вверху
    справа, длина внизу справа — правые края совпадают)."""
    x1, y1, x2, y2 = target.bounds
    best = None
    for lab in labels:
        cx, cy = lab.center
        inside = x1 <= cx <= x2 and y1 <= cy <= y2
        column = abs(lab.bounds[2] - x2) <= 45 and 0 <= lab.bounds[1] - y1 <= 800
        if inside or column:
            gap = lab.bounds[1] - y1
            if best is None or gap < best[0]:
                best = (gap, lab)
    return best[1] if best else None


AGO_NOW = re.compile(r"just now|moments? ago|только что|ahora mismo|hace un momento", re.I)
AGO = re.compile(r"(\d+)?\s*\b(seconds?|секунд|segundos?|minutes?|минут|minutos?)", re.I)


def _added_ago(text):
    """«Added on 21 seconds ago» -> 21, «2 minutes ago» -> 120, «только что» -> 0.
    Часы, дни и даты («7 days ago», «November 5») — None: это не свежее."""
    text = text or ""
    if AGO_NOW.search(text):
        return 0
    m = AGO.search(text)
    if not m:
        return None
    count = int(m.group(1)) if m.group(1) else 1          # «a minute ago»
    return count * (60 if m.group(2).lower().startswith(("min", "мин")) else 1)


def _cells_by_duration(nodes):
    """Клетки галереи, найденные по подписи длины, а не по id.

    TikTok меняет id клеток с каждой версией (eve/ioj -> ipj за две недели,
    12.11.2026 пост из-за этого сорвался). Подпись «00:09» есть всегда: клетка
    — это самая мелкая нажимаемая область в той же колонке над ней (кружок
    выбора вверху справа, длина внизу справа — правые края совпадают).
    Порядок — как на экране: сверху вниз, слева направо."""
    labels = [n for n in nodes if n.area > 0 and _seconds_of(n.text or n.desc) is not None]
    cells = []
    for lab in labels:
        above = [n for n in nodes if n.clickable and n.area > 0
                 and abs(n.bounds[2] - lab.bounds[2]) <= 45
                 and 0 <= lab.bounds[1] - n.bounds[1] <= 800
                 and n.bounds[3] <= lab.bounds[3]]
        if above:
            # Ближайшая над подписью — своей клетки; самая мелкая по всей
            # колонке была бы кружком ряда выше (поймано тестом 13.11).
            cell = min(above, key=lambda n: (lab.bounds[1] - n.bounds[1], n.area))
            if cell not in cells:
                cells.append(cell)
    return sorted(cells, key=lambda n: (n.bounds[1] // 50, n.bounds[0]))


def _pick_video(step, ctx, log_path, index):
    """Выбрать в галерее приложения НАШ ролик — тот, что программа только что залила.

    Залитый ролик стоит первым (`device.refresh_media` ставит ему свежую
    дату). Но «первый» ещё не значит «наш»: не успела медиатека — и вышел бы
    чужой ролик из галереи. Поэтому сверяем. YouTube подписывает миниатюру
    именем файла — ищем по имени. TikTok и Instagram пишут длину — первый
    ролик должен быть нашей длины (±1,6 с: «0:23» у ролика в 22,6 с).
    Не сошлось — ошибка, и `post` начнёт заново с главной."""
    items, labels_sel = step["items"], step.get("duration", [])
    name = (ctx.get("video_name") or "").strip().lower()
    want = ctx.get("video_seconds")
    label = step.get("desc", "наш ролик в галерее")
    seen, nodes = "галерея не открылась", []
    end = time.time() + step.get("timeout", 20) * ctx.get("patience", 1.0)
    while time.time() < end:
        nodes = ui.dump(retries=1, tolerant=True)
        targets = []
        for sel in items:
            targets = [n for n in ui.find(nodes, **sel) if n.area > 0]
            if targets:
                break
        if not targets and step.get("cell_by_duration"):
            targets = _cells_by_duration(nodes)
        if not targets:
            time.sleep(0.8)
            continue
        # Подписи длины — по селекторам и просто по виду «0:23»: id у них в
        # TikTok бессмысленные («dp3») и меняются от версии к версии.
        labels = [n for sel in labels_sel for n in ui.find(nodes, **sel) if n.area > 0]
        labels += [n for n in nodes if n.area > 0 and n not in labels
                   and _seconds_of(n.text or n.desc) is not None]
        if step.get("by_name") and name:
            mine = [n for n in targets if (n.desc or n.text).strip().lower() == name]
            if mine:
                ui.tap_node(mine[0])
                human.pause(1.2, 2.0)
                return f"выбран наш ролик по имени «{mine[0].desc or mine[0].text}»"
        first = targets[0]
        if step.get("fresh"):
            # Threads: клетка галереи не называет ни имени файла, ни длины —
            # только «Video thumbnail, Added on 21 seconds ago». Наш ролик
            # залит только что; первое видео старше `fresh` минут — чужое.
            said = first.desc or first.text
            age = _added_ago(said)
            if age is not None and age <= float(step["fresh"]) * 60:
                ui.tap_node(first)
                human.pause(1.2, 2.0)
                return f"выбран первый ролик: «{said[:60]}»"
            seen = f"первое видео — «{said[:60]}», а наш залит только что"
            time.sleep(1.0)       # медиатека могла ещё не обновиться
            continue
        lab = _label_for(first, labels)
        secs = _seconds_of(lab.text or lab.desc) if lab is not None else None
        if want is None and not step.get("by_name"):
            ui.tap_node(first)
            human.pause(1.2, 2.0)
            return "выбран первый ролик (длину нашего прочесть не удалось — не сверял)"
        if want is not None and secs is not None and abs(secs - want) <= 1.6:
            note = ""
            if step.get("thumb_ready"):
                first, note = _wait_thumb(first, ctx, items)
            ui.tap_node(first)
            human.pause(1.2, 2.0)
            line = f"выбран первый ролик: {lab.text or lab.desc}, наш — {want:.1f} с{note}"
            if step.get("expect"):
                line += _confirm(step, ctx, first, label, log_path, index)
            return line
        seen = (f"первым стоит «{(first.desc or first.text)[:50]}»" if step.get("by_name")
                else f"первым стоит ролик длиной {lab.text if lab is not None else '?'}")
        time.sleep(1.0)       # медиатека могла ещё не обновиться
    _snap(log_path, index, "STUCK")
    with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
        f.write(ui.describe(nodes, limit=80))
    ours = f"«{ctx.get('video_name', '')}»" + (f", {want:.0f} с" if want else "")
    raise StepFailed(f"в галерее не нашёл наш ролик {ours}: {seen}. Чужой не выбираю")


# --------------------------------------------- Instagram: к галерее Reels

def _is_reel_gallery(nodes, gallery):
    """Галерея именно Reels (а не «Новая публикация» или «История»)."""
    for n in nodes:
        label = (n.text or n.desc).lower()
        if n.rid.endswith("gallery_title_text") and "reel" in label:
            return True
    return ui.find_any(nodes, [s for s in gallery if "rid" not in s]) is not None


def _exact(nodes, words):
    """Кликабельный узел, чья подпись (desc или text) — РОВНО одно из слов.

    Не вхождением: «Create» как кусок «Create story» или «Add to story» увёл
    бы в историю."""
    wanted = [w.lower() for w in words]
    for word in wanted:
        for n in nodes:
            if n.clickable and n.area > 0 and (n.desc or n.text).strip().lower() == word:
                return n
    return None


def _reel_gallery(step, ctx, log_path, index):
    """Открыть галерею «New reel» — по возможности БЕЗ камеры.

    Просьба 2026-10-14: «можно другим путём, чтобы он не открывал камеру»
    (на новом телефоне открывалась фронталка). Путь 1 — «+» («Создать») на
    главной: открывает галерею, камера не нужна. Путь 2 (запасной, как
    раньше) — камера из вкладки Reels и миниатюра галереи; на новом телефоне
    миниатюра стоит в одном ряду с переключателем STORY/REEL, поэтому место
    считается от этого ряда, а старое место — последним.
    """
    package = step.get("package", "com.instagram.android")
    gallery = step["gallery"]
    reel_tab = step.get("reel_tab", [])
    tried = []

    def settle(seconds=15):
        """Дерево экрана, закрыв окна разрешений и «черновик с прошлого раза»."""
        # Одно чтение экрана за круг: на Redmi оно занимает ~4 с, и с двумя
        # чтениями (окна разрешений + сам экран) в 6 с не помещался даже один
        # круг — вопрос о черновике оставался неотвеченным (живьём 2026-10-15).
        end, nodes = time.time() + seconds, []
        while time.time() < end:
            nodes = ui.dump(retries=1, tolerant=True)
            if ui.handle_permission(nodes, strict=True, app=ctx.get("title", "")):
                continue
            draft = ui.find_any(nodes, step.get("new_draft", []))
            if draft is not None:
                ui.tap_node(draft)
                human.pause(1.0, 1.6)
                continue
            if _is_reel_gallery(nodes, gallery):
                return nodes, True
            time.sleep(0.7)
        return nodes, False

    def from_camera(nodes):
        """Камера Reels открыта: режим REEL и миниатюра галереи."""
        tab = ui.find_any(nodes, reel_tab)
        if tab is not None and not tab.selected:
            ui.tap_node(tab)
            human.pause(1.0, 1.6)
            nodes = ui.dump(retries=1, tolerant=True) or nodes
            tab = ui.find_any(nodes, reel_tab) or tab
        w, h = adb.screen_size()
        spots = []
        if tab is not None:
            spots.append((int(w * step.get("thumb_x", 0.1)), tab.center[1], "в ряду REEL"))
        tx, ty = step.get("thumb_xy", (0.09, 0.885))
        spots.append((int(w * tx), int(h * ty), "старое место"))
        for x, y, where in spots:
            _ensure_front(ctx, "миниатюра галереи")
            adb.tap(x, y)
            human.pause(1.5, 2.2)
            nodes, ok = settle(12)
            tried.append(f"миниатюра {where} {x},{y}")
            if ok:
                return nodes, True
        return nodes, False

    # Путь 1: «+» на главной. В дереве его НЕТ (живьём 2026-10-15, Instagram
    # 451: верхняя панель главной в дерево не попадает, а само дерево под
    # автовоспроизведением ленты снимается через раз) — поэтому, не найдя
    # подписи, жмём по месту. Что открылось — проверяем: «Новая публикация»
    # с вкладками ПУБЛИКАЦИЯ / ИСТОРИЯ / REELS (cam_dest_*) внизу. Если вместо
    # главной была вкладка Reels, на том же месте камера — её разбирает
    # `from_camera`, как запасной путь.
    if not ctx.get("at_home"):
        # Шаг «главная» (`_to_home`) уже открыл приложение заново — второй
        # раз не перезапускаем.
        device.stop_app(package)
        human.pause(0.8, 1.4)
        device.open_app(package)
        human.pause(3.0, 4.5)
    ui.handle_permission(strict=True, app=ctx.get("title", ""))
    nodes, ok = ui.dump(retries=1, tolerant=True), False
    create = _exact(nodes, step.get("create_words", []))
    if create is not None:
        ui.tap_node(create)
        tried.append("«+» на главной")
    else:
        w, h = adb.screen_size()
        px, py = step.get("plus_xy", (0.06, 0.071))
        _ensure_front(ctx, "«+» на главной")
        adb.tap(int(w * px), int(h * py))
        tried.append("«+» на главной (по месту)")
    human.pause(2.0, 3.0)
    if True:
        nodes, ok = settle(15)
        if not ok and ui.find_any(nodes, reel_tab) is not None:
            tab = ui.find_any(nodes, reel_tab)
            ui.tap_node(tab)
            human.pause(1.5, 2.2)
            tried.append("вкладка REEL")
            nodes, ok = settle(12)
            if not ok and ui.find_any(nodes, reel_tab) is not None:
                nodes, ok = from_camera(nodes)       # REEL открыл камеру
        if ok:
            return "галерея Reels: " + " -> ".join(tried)

    # Путь 2: камера из вкладки Reels (как раньше).
    device.open_uri(step.get("reels_uri", "instagram://reels_home"), package)
    human.pause(3.0, 5.0)
    cx, cy = step.get("camera_xy", (0.061, 0.071))
    w, h = adb.screen_size()
    _ensure_front(ctx, "камера из Reels")
    adb.tap(int(w * cx), int(h * cy))
    human.pause(3.0, 4.5)
    tried.append("камера из Reels")
    nodes, ok = settle(15)
    if not ok:
        nodes, ok = from_camera(nodes)
    if ok:
        return "галерея Reels: " + " -> ".join(tried)
    _snap(log_path, index, "STUCK")
    with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
        f.write(ui.describe(nodes, limit=80))
    raise StepFailed("не открылась галерея Reels (пробовал: " + "; ".join(tried)
                     + f"). Дерево экрана сохранено в {log_path}"
                     + _vision_note(log_path, index, "галерея Reels"))


# ---------------------------------------------- промежуточные экраны

# Длина ролика на кнопке выбора длительности: «15s», «60s», «3m», «1 мин».
RE_LENGTH = re.compile(r"^\s*(\d+)\s*(s|с|сек\.?|m|м|мин\.?|min)\s*$", re.I)
# Такие кнопки не нажимаются никогда, даже если совпали с «вперёд».
NEVER_ADVANCE = ("upload", "загруз", "опубликов", "publish", "post", "поделиться", "share")


def _length_of(text):
    m = RE_LENGTH.match(str(text or ""))
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    return n * 60 if unit.startswith(("m", "м")) else n


def mp4_seconds(path):
    """Длина mp4/mov по заголовку (атом mvhd). None — не разобрать.

    Своими силами, без ffprobe: на чужом ПК его нет.
    """
    try:
        with open(path, "rb") as f:
            data = f.read(8 * 1024 * 1024)
            at = data.find(b"mvhd")
            if at < 0:
                # moov бывает в конце файла — смотрим хвост.
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 8 * 1024 * 1024))
                data = f.read()
                at = data.find(b"mvhd")
            if at < 0:
                return None
        version = data[at + 4]
        if version == 1:
            scale, length = struct.unpack(">IQ", data[at + 24:at + 36])
        else:
            scale, length = struct.unpack(">II", data[at + 16:at + 24])
        return length / scale if scale else None
    except (OSError, struct.error, IndexError):
        return None


def _length_chip(nodes):
    """Кнопка длины («15s») — только в верхней четверти экрана: внизу на
    полосе обрезки есть свои подписи времени («6.1s»), их трогать нельзя."""
    height = max((n.bounds[3] for n in nodes), default=0) or 1
    for n in nodes:
        if n.area > 0 and _length_of(n.text or n.desc) and n.center[1] < height * 0.25:
            return n
    return None


def _set_length(nodes, ctx, notes):
    """Экран обрезки YouTube: кнопка длины («15s») — дотянуть до длины видео.

    Если нажать «Done» на «15s», YouTube обрежет ролик до 15 секунд. Жмём
    кнопку длины, пока на ней не станет не меньше длины видео (или пока она
    не перестанет расти — дальше максимум сети).
    """
    want = ctx.get("seconds")
    if want is None and ctx.get("video"):
        want = ctx["seconds"] = mp4_seconds(ctx["video"])
    chip = _length_chip(nodes)
    if chip is None or want is None:
        return nodes
    seen = []
    for _ in range(4):
        have = _length_of(chip.text or chip.desc)
        if have >= want - 0.5:
            notes.append(f"длина {have} с — видео {want:.0f} с влезает целиком")
            return nodes
        if have in seen:
            break                       # пошла по кругу — больше не бывает
        seen.append(have)
        ui.tap_node(chip)
        human.pause(0.8, 1.4)
        nodes = ui.dump(retries=2, tolerant=True)
        chip = _length_chip(nodes)
        if chip is None:
            return nodes
    best = max(seen + [_length_of(chip.text or chip.desc) or 0])
    notes.append(f"[!] видео {want:.0f} с длиннее, чем YouTube даёт ({best} с) — обрежется")
    # Ставим максимум, который видели: если ушли по кругу на меньшее — докручиваем.
    for _ in range(4):
        if (_length_of(chip.text or chip.desc) or 0) >= best:
            break
        ui.tap_node(chip)
        human.pause(0.8, 1.4)
        nodes = ui.dump(retries=2, tolerant=True)
        chip = _length_chip(nodes)
        if chip is None:
            break
    return nodes


# Трек, который YouTube подставляет сам (живьём 2026-12-01, YouTube 21.47 на
# Redmi): в редакторе Shorts сверху кнопка звука с названием трека
# («Chu♡Chu♡Chu»), а в «Громкости» — «Your audio 100%» и трек тоже 100%:
# музыка поверх голоса. Пост 01.12 так и вышел — «объяснялка без звука, только
# с музыкой». Убираем: кнопка звука → «Удалить трек». Не вышло — не публикуем.
SOUND_BUTTON = "shorts_edit_sound_button"
SOUND_TITLE = "sound_button_title"
SOUND_DELETE = [{"rid": "overlay_dialog_fragment_delete_button"}, {"desc": "Удалить трек"},
                {"desc": "Remove track"}, {"desc": "Delete track"}, {"desc": "Eliminar pista"},
                {"desc": "Quitar pista"}]
SOUND_CONFIRM = [{"text": "Удалить", "clickable": True}, {"text": "Delete", "clickable": True},
                 {"text": "Remove", "clickable": True}, {"text": "Eliminar", "clickable": True},
                 {"text": "Quitar", "clickable": True}]
SOUND_DONE = [{"rid": "overlay_dialog_fragment_done"}]
# Подпись кнопки звука, когда трека НЕТ, — это не трек (живьём 01.12 подставлял
# не каждый раз: без трека на кнопке «Добавить трек»).
NO_TRACK = re.compile(r"^((добавить|выбрать) (звук|трек|музыку)|звук|трек|музыка|"
                      r"add (a )?(sound|track|music)|sound|track|music|"
                      r"(añadir|agregar) (un )?(sonido|pista|música)|sonido|pista|música)$", re.I)


def _rid_is(node, rid):
    return (node.rid or "").split("/")[-1] == rid


def _added_track(nodes):
    """Название трека, подставленного в редакторе Shorts, или "" — трека нет."""
    for n in nodes or []:
        if _rid_is(n, SOUND_TITLE) and (n.text or "").strip() and not NO_TRACK.match(n.text.strip()):
            return n.text.strip()
    return ""


def _clean_editor(nodes):
    """Редактор Shorts на месте, и трека в нём нет."""
    return any(_rid_is(n, SOUND_BUTTON) for n in nodes or []) and not _added_track(nodes)


def _drop_sound(nodes, ctx, notes, log_path=None, index=0):
    """Редактор Shorts: подставленный YouTube трек — убрать. Возвращает
    свежее дерево экрана; убрать не вышло — StepFailed (с чужой музыкой не
    публикуем). Окно звука у длинного ролика открывается не сразу (живьём
    01.12 на 58-секундном не вышло с паузой в 2 с) — каждый шаг ждём до 8 с."""
    track = _added_track(nodes)
    if not track:
        return nodes

    def wait(test, seconds=8.0):
        end, tree = time.time() + seconds, nodes
        while True:
            tree = ui.dump(retries=1, tolerant=True)
            hit = test(tree)
            if hit or time.time() > end:
                return hit, tree
            time.sleep(0.7)

    for _ in range(2):
        button = next((n for n in nodes if _rid_is(n, SOUND_BUTTON) and n.clickable), None)
        if button is None:
            break
        ui.tap_node(button)
        delete, nodes = wait(lambda t: ui.find_any(t, SOUND_DELETE))
        if delete is None:
            device.back()                                 # открылось не то — закрыть
            _, nodes = wait(lambda t: any(_rid_is(n, SOUND_BUTTON) for n in t), 4)
            continue
        ui.tap_node(delete)
        # Дальше бывает «Удалить трек?» — подтвердить; окно звука может
        # остаться открытым — «Готово»; ждём редактор без трека.
        end = time.time() + 8
        while time.time() < end:
            human.pause(0.8, 1.2)
            nodes = ui.dump(retries=1, tolerant=True)
            if _clean_editor(nodes):
                break
            confirm = ui.find_any(nodes, SOUND_CONFIRM)
            done = ui.find_any(nodes, SOUND_DONE) if confirm is None else None
            if confirm is not None or (done is not None and ui.find_any(nodes, SOUND_DELETE) is None):
                ui.tap_node(confirm or done)
        if _clean_editor(nodes):
            notes.append(f"убрал трек «{track}», который YouTube подставил сам")
            return nodes
    if log_path:
        _snap(log_path, index, "SOUND")
        with open(os.path.join(log_path, f"{index:02d}_sound.txt"), "w", encoding="utf-8") as f:
            f.write(ui.describe(nodes, limit=80))
    raise StepFailed(f"YouTube сам подставил к видео трек «{track}» (музыка поверх звука), а убрать "
                     "его не вышло — с чужой музыкой не публикую")


# Где кнопка «вперёд», если дерево экрана не снимается (под играющим видео
# uiautomator молчит). Только для кнопок перехода — «Готово»/«Далее»; что
# модель назвала, сверяется со списком, публикующие отбрасываются.
ASK_BUTTON_AT = """Снимок экрана телефона, {w}x{h} пикселей. Есть ли на нём кнопка
с надписью {labels}? Если есть — ответь {{"x": число, "y": число, "надпись":
"как написано на кнопке"}}: центр кнопки в пикселях этого снимка. Нет такой
кнопки — {{"нет": true}}."""

ASK_LENGTH_AT = """Снимок экрана телефона, {w}x{h} пикселей. Вверху экрана есть
кнопка выбора длительности ролика с надписью вроде «15s», «60s» или «3m»?
Если есть — ответь {{"x": число, "y": число, "надпись": "как написано"}}:
центр кнопки в пикселях этого снимка. Нет — {{"нет": true}}."""


def _vision_point(prompt):
    """(x, y на экране, надпись) по снимку или None. Меткость — как у рук."""
    import escape

    png, iw, ih = escape._full_shot()
    if png is None:
        return None
    way = escape.hands_ready(iw, ih)
    if way is None:
        return None
    try:
        raw = vision.ask(png, prompt.format(w=iw, h=ih), system=escape.SYSTEM,
                         max_tokens=escape.ANSWER_TOKENS, temperature=0.1, shrink=1,
                         think=escape.THINK)
    except vision.VisionError:
        return None
    data = vision._json_from(raw)
    if isinstance(data, dict) and data.get("нет") in (True, "true", "да"):
        return None
    got = escape._point_of(raw)
    if not got:
        return None
    label = str((data or {}).get("надпись", "") if isinstance(data, dict) else "").strip()
    x, y = escape._to_image(got[0], got[1], way, iw, ih)
    w, h = adb.screen_size()
    return int(x * w / iw), int(y * h / ih), label


def _advance_by_sight(advance, ctx, notes):
    """Нажать «вперёд», найдя её по снимку. Надпись (или None, если не нашли)."""
    words = []
    for sel in advance:
        word = sel.get("text") or sel.get("desc")
        if word and word not in words:
            words.append(word)
    hit = _vision_point(ASK_BUTTON_AT.replace("{labels}", " или ".join(f"«{w}»" for w in words)))
    if hit is None:
        return None
    x, y, label = hit
    low = label.lower()
    if not label or any(w in low for w in NEVER_ADVANCE) \
            or not any(w.lower() in low for w in words):
        notes.append(f"по снимку модель назвала «{label}» — не жму")
        return None
    if low in ("done", "готово") and ctx.get("video"):
        _length_by_sight(ctx, notes)
    _ensure_front(ctx, label)
    adb.tap(x, y)
    return label


def _length_by_sight(ctx, notes):
    """Кнопка длины по снимку: дотянуть до длины видео, как `_set_length`."""
    want = ctx.get("seconds")
    if want is None:
        want = ctx["seconds"] = mp4_seconds(ctx["video"])
    if want is None:
        return
    seen = []
    for _ in range(4):
        hit = _vision_point(ASK_LENGTH_AT)
        have = _length_of(hit[2]) if hit else None
        if have is None:
            notes.append("кнопку длины по снимку не нашёл — длину не проверить")
            return
        if have >= want - 0.5:
            notes.append(f"длина {have} с (по снимку) — видео {want:.0f} с влезает")
            return
        if have in seen:
            notes.append(f"[!] видео {want:.0f} с длиннее, чем YouTube даёт ({max(seen)} с)")
            return
        seen.append(have)
        adb.tap(hit[0], hit[1])
        human.pause(1.0, 1.6)


def _advance_until(step, ctx, log_path, index):
    """Пройти промежуточные экраны («Done», «Next»), пока не появится цель.

    Нужно YouTube: по одним версиям он открывает сразу экран названия, по
    другим — сначала обрезку («Drag to adjust video» / «Done»), потом
    редактор («Next»), и только потом название (живой сбой 2026-10-14). Порядок
    и набор экранов от версии к версии разный, поэтому не шаги подряд, а
    круг: цель есть — готово; есть кнопка «вперёд» — жмём; нет — ждём.
    """
    targets = step.get("any", [])
    advance = step.get("advance", [])
    deadline = time.time() + step.get("timeout", 90)
    label = step.get("desc", "advance_until")
    done, notes, nodes = [], [], []
    last_tap = None
    started = time.time()
    sight_at = 0.0
    blind_since, paused = None, False
    while time.time() < deadline:
        if abort.requested():
            raise StepFailed("остановлено")
        nodes = ui.dump(retries=1, tolerant=True)
        if ui.find_any(nodes, targets) is not None:
            tail = ("; " + "; ".join(done)) if done else ""
            return f"дошли до «{label}»{tail}" + ("".join("\n     " + n for n in notes))
        node = None
        for sel in advance:
            hits = [n for n in ui.find(nodes, **sel) if n.area > 0
                    and not any(w in (n.text + " " + n.desc).lower() for w in NEVER_ADVANCE)]
            if hits:
                node = hits[-1]          # нижняя — кнопка, а не заголовок
                break
        if node is None:
            # Дерево пустое — экран не читается, пока играет видео (живьём
            # 2026-10-16: обрезка YouTube). Случайное нажатие по видео ставило
            # его на паузу, и дерево сразу читалось. Поэтому сначала ОДНО
            # нажатие в центр (на видео) — пауза; по снимку — только потом:
            # модель промахивалась по «Далее» на 15% масштаба.
            if nodes:
                blind_since, paused = None, False
            elif blind_since is None:
                blind_since = time.time()
            blind = time.time() - blind_since if blind_since is not None else 0.0
            pause_xy = step.get("pause_xy")
            if pause_xy and not paused and blind > step.get("pause_after", 6):
                _awake_if_dark(ctx)
                _ensure_front(ctx, label)
                w, h = adb.screen_size()
                adb.tap(int(w * pause_xy[0]), int(h * pause_xy[1]))
                paused = True
                notes.append("экран не читался — нажал на видео (пауза)")
                human.pause(1.0, 1.6)
                continue
            # Ни цели, ни кнопки дольше `vision_after` секунд — ищем по снимку.
            waited = blind if pause_xy else time.time() - started
            if step.get("vision_after") and waited > step["vision_after"] \
                    and time.time() - sight_at > 8:
                sight_at = time.time()
                pressed = _advance_by_sight(advance, ctx, notes)
                if pressed:
                    done.append(f"«{pressed}» (по снимку)")
                    human.pause(1.5, 2.5)
                    continue
            time.sleep(0.8)
            continue
        if step.get("length_chip"):
            nodes = _set_length(nodes, ctx, notes)
            again = [n for sel in advance for n in ui.find(nodes, **sel) if n.area > 0]
            node = again[-1] if again else node
        if step.get("drop_sound") and _added_track(nodes):
            nodes = _drop_sound(nodes, ctx, notes, log_path, index)
            again = [n for sel in advance for n in ui.find(nodes, **sel) if n.area > 0]
            node = again[-1] if again else node
        name = (node.text or node.desc or "?")[:30]
        # Тот же экран и та же кнопка, а цель не появилась — даём экрану время.
        if last_tap == (name, node.bounds) and time.time() - last_tap_at < 4:
            time.sleep(1.0)
            continue
        ui.tap_node(node)
        last_tap, last_tap_at = (name, node.bounds), time.time()
        done.append(f"«{name}»")
        human.pause(1.5, 2.5)
    _snap(log_path, index, "STUCK")
    with open(os.path.join(log_path, f"{index:02d}_screen.txt"), "w", encoding="utf-8") as f:
        f.write(ui.describe(nodes, limit=80))
    raise StepFailed(
        f"не дошёл до «{label}» (нажато: {', '.join(done) or 'ничего'}"
        + (f"; дерево экрана {'пустое' if not nodes else 'без нужных кнопок'}") + "). "
        + ("; ".join(notes) + ". " if notes else "")
        + f"Дерево экрана сохранено в {log_path}"
        + _vision_note(log_path, index, label))


# Папка разбора последней НЕУДАЧНОЙ публикации — для отчёта в Telegram.
LAST_FAIL = {"dir": "", "target": ""}
# Финальную кнопку уже нажимали в этой публикации. Тогда при сбое приложение
# НЕ закрываем и файл не удаляем: загрузка могла пойти, а закрытие её рвёт
# (живьём 2026-10-24: YouTube грузил ролик, программа сочла это ошибкой и
# закрыла его — ролик, к счастью, успел).
FINAL = {"tapped": False}


def failure_files(log_path):
    """(снимок экрана в байтах или None, текст «что на экране») из папки сбоя."""
    shot, screen = None, ""
    try:
        names = sorted(os.listdir(log_path))
    except OSError:
        return None, ""
    for name in reversed(names):
        path = os.path.join(log_path, name)
        if shot is None and name.lower().endswith(".png"):
            try:
                with open(path, "rb") as f:
                    shot = f.read()
            except OSError:
                pass
        if not screen and name.endswith(("_screen.txt", "_vision.txt")):
            try:
                with open(path, encoding="utf-8") as f:
                    screen = f.read()
            except OSError:
                pass
    return shot, screen


UPLOAD_WORDS = re.compile(
    r"^(?:загрузка|загружа\w+|uploading|публику\w+|публикация|posting|sharing|"
    r"обработка|обрабатыва\w+|processing|отправка|отправля\w+)(?:$|[\s.:…])", re.I)
UPLOAD_PERCENT = re.compile(r"\d{1,2}\s?%")


def _upload_on_screen(package):
    """Видно ли на экране приложения, что загрузка идёт («45 %», «Публикация…»)."""
    try:
        pkg, _ = adb.current_app()
        if pkg != package:
            return False
        nodes = ui.dump(retries=1, tolerant=True)
    except Exception:
        return False
    for n in nodes or []:
        for label in (n.text, n.desc):
            text = (label or "").strip()
            if UPLOAD_PERCENT.fullmatch(text) or UPLOAD_WORDS.match(text):
                return True
    return False


# Какая доля файла должна уйти в сеть, чтобы считать загрузку состоявшейся:
# YouTube грузит исходник, Instagram и TikTok пережимают (меньше), а Instagram
# ещё и начинает грузить заранее, пока набирается подпись. Поэтому счёт — с
# открытия приложения, а не с нажатия кнопки.
UPLOAD_SHARE = {"shorts": 0.5, "reels": 0.04, "tiktok": 0.04, "facebook": 0.04, "threads": 0.04}


def wait_upload(package, video_path, log, since=None, target=""):
    """Дождаться, пока опубликованное видео уйдёт в сеть. True — дождались.

    После «Опубликовать» приложение ещё минуты грузит видео в фоне. Раньше
    программа тут же удаляла файл с телефона (YouTube читает его во время
    загрузки) и шла в следующую сеть, закрывая предыдущее приложение, —
    загрузка обрывалась (2026-10-17: «не дожидается, пока загрузится видос»).

    Признаки, что грузит: телефон отправляет данные быстрее фона, в
    уведомлении приложения прогресс, на экране «45 %» или «Публикация…».
    Конец — всё это стихло на UPLOAD_IDLE_SEC секунд. TikTok сперва пережимает
    видео (сеть молчит, а работа идёт), поэтому, пока не ушла хотя бы треть
    файла, тишину в первые две минуты концом не считаем.
    """
    try:
        size = os.path.getsize(video_path)
    except OSError:
        size = 0
    started = time.time()
    first = device.tx_bytes()
    last_bytes, last_at = first, started
    known = first is not None
    base = since if (since is not None and known) else first
    need = size * UPLOAD_SHARE.get(target, 0.04) if size else 0
    # Без счётчиков сети — хотя бы по объёму: ~2 Мбит/с отправки.
    floor = config.UPLOAD_MIN_SEC if known else \
        max(config.UPLOAD_MIN_SEC, min(600, size / 1024 / 1024 * 4))
    idle_since, sent = None, 0
    warned = False
    while True:
        abort.sleep(config.UPLOAD_POLL_SEC)
        if abort.requested():
            log.append("  загрузку не дождался: остановили")
            return False
        now = time.time()
        rate = None
        tx = device.tx_bytes() if known else None
        if tx is not None and last_bytes is not None:
            rate = max(0, tx - last_bytes) / max(0.5, now - last_at)
            sent = tx - base
        last_bytes, last_at = tx, now
        progress = device.upload_progress(package)
        busy = bool(progress) or (rate is not None and rate > config.UPLOAD_IDLE_RATE) \
            or _upload_on_screen(package)
        idle_since = None if busy else (idle_since or now)
        elapsed = now - started
        # Ушло меньше, чем должно было, — это не конец, а ещё не начало
        # (живьём 2026-10-20: YouTube за 125 с отправил 0,1 МБ из сотни, а мы
        # объявили «закончилась» и удалили файл).
        short = known and need and sent < need
        if idle_since and now - idle_since >= config.UPLOAD_IDLE_SEC \
                and elapsed >= floor and not short:
            how = f", ушло {sent / 1024 / 1024:.1f} МБ" if known else ""
            log.append(f"  загрузка закончилась: ждал {elapsed:.0f} с{how}")
            return True
        if not warned and elapsed >= config.UPLOAD_WARN_SEC:
            warned = True
            if short:
                log.append(f"  [!] загрузка не подтверждена: за {elapsed / 60:.0f} мин отправлено "
                           f"{sent / 1024 / 1024:.1f} МБ из ~{size / 1024 / 1024:.0f}; "
                           "продолжаю ждать в приложении")
            else:
                log.append(f"  [!] загрузка не кончилась за {elapsed / 60:.0f} мин — "
                           "продолжаю ждать в приложении")


def _abandon(recipe, package, report):
    """Убрать за собой недописанный пост, пока приложение ещё открыто.

    Нужно там, где приложение помнит его и после закрытия (Threads): иначе
    следующая публикация начиналась бы с прошлым роликом в окне поста.
    `abandon` в маршруте — список касаний по порядку («Cancel», «Don't save»);
    кнопки нет — дальше не идём. Сбой здесь ничего не портит."""
    taps = recipe.get("abandon") or []
    try:
        if not taps or adb.current_app()[0] != package:
            return
        done = 0
        for selectors in taps:
            node, _ = ui.wait_any(selectors, timeout=4)
            if node is None:
                break
            ui.tap_node(node)
            human.pause(0.8, 1.4)
            done += 1
        if done:
            report.append("  недописанный пост убран из приложения")
    except (adb.AdbError, RuntimeError, OSError):
        pass


def _open_for_post(recipe, package, remote, caption):
    """Старый вход — сразу на экран публикации, мимо главной. Остался для
    маршрутов, которые не начинаются шагом «home» (свои маршруты человека)."""
    if recipe.get("open_uri"):
        # Instagram не принимает видео Intent'ом вовсе (проверено: и
        # content://, и file://, и явная активность — открывается главная
        # лента). Поэтому туда заходим как человек: открываем ленту и
        # дальше по шагам берём видео из галереи.
        device.open_uri(recipe["open_uri"], package)
    else:
        # Вид адреса задан в рецепте: единого, который принимают все, нет.
        # YouTube не открывается по content:// вовсе, Instagram игнорирует
        # file:// — оба случая пойманы живьём. Гадать в бою нельзя:
        # неудачная попытка оставляет приложение в странном состоянии.
        device.share_video(
            remote, package, caption,
            component=recipe.get("share_component"),
            use_content=recipe.get("share_uri", "content") != "file")
    if not device.wait_for_app(package, timeout=30):
        raise StepFailed(f"{package} не открылся")


def post(video_path, caption, target, recipes=None, extra=None):
    """Опубликовать видео в одну соцсеть. Возвращает (успех, отчёт).
    extra — что ещё нужно маршруту: описание и теги YouTube (`yt_details`)."""
    LAST_FAIL.update(dir="", target="", upload_unconfirmed=False)
    recipes = recipes or load_recipes()
    if target not in recipes:
        # Через Log, а не голой строкой: иначе при живом журнале сообщение
        # никто не напечатает — вызывающий на него уже не рассчитывает.
        return False, runlog.Log(f"нет маршрута «{target}» в recipes.json").text()

    recipe = recipes[target]
    package = recipe["package"]
    log_path = _log_dir(target)
    report = runlog.Log(f"=== {recipe.get('title', target)} : "
                        f"{os.path.basename(video_path)}")
    if config.DRY_RUN:
        report.append("режим: СУХОЙ ПРОГОН (финальная кнопка не нажимается)")

    remote = None
    published = False
    uploaded = False
    opened = False
    ctx = {}
    FINAL["tapped"] = False
    try:
        if not _wake_full():
            report.append("не смог разблокировать телефон")
            return False, report.text()
        device.keep_awake(True)
        # Соседние видеоприложения умеют висеть поверх «картинкой в картинке»
        # и перехватывать тапы. Убираем их до начала маршрута.
        device.close_overlays(known_packages(recipes), keep=package)

        if recipe.get("needs_storage") and device.has_storage_access(package) is False:
            # Видео уходит по file://, и без доступа к файлам приложение его не
            # прочтёт: экран откроется, превью — заглушка, кнопка — серая.
            raise ui.NeedsPermission(
                f"у {recipe.get('title', target)} нет доступа к файлам телефона — "
                "видео ему не прочитать. На телефоне: Настройки → Приложения → "
                f"{recipe.get('title', target).split()[0]} → Разрешения → «Файлы и медиа» "
                "(или «Фото и видео») → Разрешить. Один раз")

        try:
            device.cleanup_pushed()           # недогруженное с прошлых раз
        except (adb.AdbError, OSError):
            pass
        remote = device.push_video(video_path)
        device.remember_pushed(remote)
        report.append(f"залито: {remote}")
        tx_open = device.tx_bytes()            # счёт загрузки — с открытия приложения

        ctx = {"caption": caption, "video": video_path, "package": package,
               "title": recipe.get("title", target), "target": target, "remote": remote,
               "video_name": os.path.basename(remote),
               "video_seconds": mp4_seconds(video_path), **(extra or {})}
        steps = recipe["steps"]
        # До какого шага модель может вести к цели (`_goal_nav`): только до
        # ввода описания — дальше экран поста, там лишь «расчистить».
        ctx["nav_until"] = next((i for i, s in enumerate(steps, start=1)
                                 if s.get("op") in ("type", "publish", "yt_details")), 0)
        # Финальные кнопки маршрута — модель их не видит ни на каком экране.
        ctx["final"] = [sel for s in steps if s.get("op") in ("publish", "publish_more")
                        for sel in s.get("any", [])]
        from_home = bool(steps) and steps[0].get("op") == "home"
        attempts = max(1, int(recipe.get("attempts", config.POST_ATTEMPTS)))
        for attempt in range(1, attempts + 1):
            ctx.pop("at_home", None)
            ctx["patience"] = 1.0 + 0.5 * (attempt - 1)
            try:
                # Экран мог погаснуть за прошлую сеть или прошлую попытку.
                if not _wake_full():
                    raise StepFailed("телефон не разблокировался: экран не горит")
                opened = True
                if not from_home:
                    _open_for_post(recipe, package, remote, caption)
                    report.append("приложение открыто на экране публикации")
                for i, step in enumerate(steps, start=1):
                    try:
                        line = run_step(step, ctx, log_path, i)
                    finally:
                        for said in ctx.pop("helper", []):     # что делала модель
                            report.append(said)
                    report.append(f"  {i:2d}. {line}")
                break
            except (StepFailed, adb.AdbError, RuntimeError) as e:
                # С главной заново — только пока финальную кнопку не нажимали
                # (иначе ролик мог уйти и вышел бы дважды), не просили
                # остановиться и не нужен человек (доступ к файлам, камере).
                if (attempt >= attempts or FINAL["tapped"] or abort.requested()
                        or isinstance(e, ui.NeedsPermission)):
                    raise
                report.append(f"  сбой: {e}")
                report.append(f"  -> закрываю приложение и начинаю заново с главной "
                              f"(попытка {attempt + 1} из {attempts})")
                _snap(log_path, 90 + attempt, f"RETRY{attempt}")
                _abandon(recipe, package, report)
                try:
                    device.stop_app(package)
                except adb.AdbError:
                    pass
                device.refresh_media(remote)    # вдруг галерея не увидела ролик
                human.pause(2.0, 3.5)

        published = not config.DRY_RUN
        if published:
            report.append("  жду, пока видео догрузится…")
            uploaded = wait_upload(package, video_path, report, since=tx_open, target=target)
            if not uploaded:
                raise StepFailed("загрузка не подтверждена")
        if ctx.get("cover") and recipe.get("studio_cover"):
            # Shorts: своя картинка-значок — только в Творческой студии и
            # только у загруженного ролика (30.11). Не встал — ролик уже вышел.
            if published:
                import cover

                report.append("  " + cover.studio(recipe["studio_cover"], ctx, report,
                                                  log_path=log_path))
            else:
                report.append("  значок Shorts ставится в Студии после настоящей загрузки — "
                              "в сухом прогоне пропущен")
        report.append("готово")
        # Маршрут прошёл — снимки шагов больше не нужны: они для разбора
        # СБОЯ, а сбоя не было. Остаётся текстовый отчёт. Иначе каждая
        # публикация оставляла по десятку снимков экрана на неделю.
        _drop_snaps(log_path)
        return True, report.text()

    except (StepFailed, adb.AdbError, RuntimeError) as e:
        # NeedsPermission — тоже RuntimeError: текст для человека готовый.
        report.append(f"ОШИБКА: {e}")
        unconfirmed = not uploaded and (published or (FINAL["tapped"] and not config.DRY_RUN))
        if unconfirmed:
            report.append("[!] загрузка могла пойти — оставляю приложение открытым и файл на телефоне. "
                          "Проверь в приложении, вышел ли пост, "
                          "прежде чем публиковать заново")
        LAST_FAIL.update(dir=log_path, target=target, upload_unconfirmed=unconfirmed)
        _snap(log_path, 99, "FAIL")
        return False, report.text()

    finally:
        # Кнопку «Опубликовать» не нажали — сухой прогон или сбой посреди
        # маршрута — значит приложение стоит на экране публикации с набранной
        # подписью и ЖИВОЙ кнопкой. Поймано 2026-09-29: после сухого прогона
        # личный Instagram так и висел на «Новое видео Reels» с кнопкой
        # «Поделиться», телефон не заблокирован. Одно случайное касание —
        # и ролик в личном аккаунте. Закрываем процесс целиком: это не
        # нажимает в приложении ничего (в отличие от «назад», за которым у
        # Instagram идёт окно «Сохранить черновик / Удалить»), а
        # недоделанный ролик при этом не сохраняется.
        if opened and (uploaded or (not published and not FINAL["tapped"]) or config.DRY_RUN):
            if not FINAL["tapped"]:
                _abandon(recipe, package, report)
            device.finish_app(package, report, check_upload=False)
        device.keep_awake(False)
        # Файл удаляем, только когда приложение его больше не читает: не
        # публиковали — или загрузка кончилась. Не дождались — оставляем,
        # его уберёт `cleanup_pushed` через несколько часов.
        if remote and ((not published and not FINAL["tapped"]) or uploaded):
            device.remove_remote(remote)
            device.forget_pushed(remote)
        cover_remote = ctx.get("cover_remote")
        if cover_remote and ((not published and not FINAL["tapped"]) or uploaded):
            device.remove_remote(cover_remote)
            device.forget_pushed(cover_remote)
        with open(os.path.join(log_path, "report.txt"), "w", encoding="utf-8") as f:
            f.write(report.text())
