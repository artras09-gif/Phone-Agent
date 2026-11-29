"""Обложка поста (2026-11-30).

Просьба: «возможность создавать обложки, если в посте видео прикреплён файл для
обложки… если обложка не прикреплена — ничего не спрашивать и делать как
раньше, и если обложку не удаётся прикрепить — постить видео как есть, но
логику добавления обложки нужно делать умной».

Где что (разведка 30.11 на Redmi, ничего не публикуя):

* TikTok — экран описания: «Изменить обложку» → «+ Загрузить» → галерея → своя
  картинка → «Сохранить».
* Instagram Reels — экран подписи: «Изменить обложку» → «Добавить из
  фотопленки» → галерея → «Готово».
* YouTube Shorts — в приложении YouTube только кадр из видео. Своя картинка —
  в Творческой студии у уже загруженного ролика: «Контент» → ролик → «Изменить
  видео» → «Изменить значок» → «Загрузить» → «Выбрать» → «Сохранить» (`studio`).

Умное здесь — сверка картинок. В галерее телефона лежат и личные фото: на
разведке проба взяла «первую» клетку и попала в чужое фото. Поэтому клетка
выбирается по сходству с нашим файлом, а перед сохранением предпросмотр
сверяется с ним ещё раз. Не сошлось, не нашлось, что-то пошло не так — отмена,
возврат на экран описания, пост выходит без обложки. Обложка никогда не
роняет публикацию.

Сравнение — на стандартной библиотеке: ffmpeg разжимает снимок экрана и
картинку в серые байты, дальше — средние по клеткам 12x12 и разница узоров.
"""
import os
import shutil
import subprocess
import tempfile
import time

import abort
import adb
import config
import device
import human
import ui

GRID = 12                 # картинка сравнивается по 12x12 средним
SAME = 26                 # разница узоров ниже — та же картинка (на пробе: своя ~5-15, чужие 35+)
MARGIN = 6                # лучшая клетка должна быть заметно лучше второй
SCALE = 4                 # снимок экрана разбирается в 1/4 размера
STUDIO = "com.google.android.apps.youtube.creator"


class CoverFailed(Exception):
    """Обложку поставить не вышло — пост идёт без неё."""


# ------------------------------------------------------------- картинки

def ffmpeg():
    """ffmpeg без скачивания: вшитый, монтажный, найденный на ПК. Нет — None."""
    for path in (os.path.join(config.BASE, "tools", "ffmpeg", "ffmpeg.exe"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "PhoneAgent", "tools", "ffmpeg",
                              "ffmpeg.exe")):
        if os.path.exists(path):
            return path
    try:
        import stream

        return stream.ffmpeg_exe() or shutil.which("ffmpeg")
    except Exception:                                        # noqa: BLE001
        return shutil.which("ffmpeg")


def gray(path, width):
    """Картинка в серые байты шириной `width`: (w, h, bytes) или None."""
    ff = ffmpeg()
    if not ff:
        return None
    try:
        res = subprocess.run([ff, "-v", "error", "-i", path, "-frames:v", "1",
                              "-vf", f"scale={width}:-2,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    data = res.stdout
    if res.returncode != 0 or not data or len(data) % width:
        return None
    return width, len(data) // width, data


def pool(img, box, grid=GRID):
    """Средние яркости `grid` x `grid` клеток прямоугольника box=(x1, y1, x2, y2)."""
    w, h, px = img
    x1, y1, x2, y2 = (max(0, min(w, int(box[0]))), max(0, min(h, int(box[1]))),
                      max(0, min(w, int(box[2]))), max(0, min(h, int(box[3]))))
    if x2 - x1 < grid or y2 - y1 < grid:
        return None
    out = []
    for gy in range(grid):
        ya, yb = y1 + (y2 - y1) * gy // grid, y1 + (y2 - y1) * (gy + 1) // grid
        for gx in range(grid):
            xa, xb = x1 + (x2 - x1) * gx // grid, x1 + (x2 - x1) * (gx + 1) // grid
            total = n = 0
            for y in range(ya, yb, max(1, (yb - ya) // 4)):
                row = y * w
                for x in range(xa, xb, max(1, (xb - xa) // 4)):
                    total += px[row + x]
                    n += 1
            out.append(total / max(1, n))
    return out


def diff(a, b):
    """Разница двух узоров: по форме (без общей яркости) плюс половина разницы яркости."""
    if not a or not b:
        return 999.0
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    shape = sum(abs((x - ma) - (y - mb)) for x, y in zip(a, b)) / len(a)
    return shape + abs(ma - mb) * 0.5


def views(cover_img, aspect):
    """Как картинка может выглядеть в окне с соотношением `aspect` (ш/в): обрезанной
    по центру (клетки галереи) и целиком (предпросмотр с полями) — (узор, доля окна)."""
    w, h, _ = cover_img
    own = w / h
    if own > aspect:                              # шире окна: обрезка по бокам
        cw = h * aspect
        crop = ((w - cw) / 2, 0, (w + cw) / 2, h)
        fit = (0, (1 - aspect / own) / 2, 1, (1 + aspect / own) / 2)
    else:
        ch = w / aspect
        crop = (0, (h - ch) / 2, w, (h + ch) / 2)
        fit = ((1 - own / aspect) / 2, 0, (1 + own / aspect) / 2, 1)
    whole = pool(cover_img, (0, 0, w, h))
    return [(pool(cover_img, crop), (0, 0, 1, 1)), (whole, fit)]


def likeness(screen, box, cover_img):
    """Насколько область экрана `box` (в пикселях телефона) похожа на нашу
    картинку: меньшая разница из «обрезана по центру» и «целиком с полями»."""
    w, h, _ = screen
    x1, y1, x2, y2 = (v / SCALE for v in box)
    if x2 - x1 < GRID or y2 - y1 < GRID:
        return 999.0
    best = 999.0
    for want, part in views(cover_img, (x2 - x1) / (y2 - y1)):
        sub = (x1 + (x2 - x1) * part[0], y1 + (y2 - y1) * part[1],
               x1 + (x2 - x1) * part[2], y1 + (y2 - y1) * part[3])
        best = min(best, diff(pool(screen, sub), want))
    return best


def screen_gray(work):
    """Снимок экрана телефона в серые байты (1/SCALE размера) или None."""
    path = os.path.join(work, "screen.png")
    try:
        adb.screenshot(path)
    except Exception:                                        # noqa: BLE001
        return None
    sw, _ = adb.screen_size()
    return gray(path, max(64, sw // SCALE))


# ------------------------------------------------------------ экран

def _nodes():
    # Узлы нулевого размера — невидимые двойники кнопок: в Студии «Контент»
    # с рамкой (0,0,0,0) стоял в дереве раньше настоящей вкладки, и тап
    # уходил в угол экрана (живьём 30.11).
    return [n for n in (ui.dump(retries=2, tolerant=True, timeout=10) or [])
            if n.bounds[2] > n.bounds[0] and n.bounds[3] > n.bounds[1]]


def _final(ctx, node):
    """Узел — финальная кнопка маршрута (её здесь не жмём никогда)."""
    return node is not None and any(ui._matches(node, **sel) for sel in ctx.get("final") or [])


def _tap(ctx, selectors, what, timeout=12):
    """Нажать первое из `selectors`, дождавшись его до `timeout` с. Нет — CoverFailed."""
    end = time.time() + timeout
    while True:
        node = ui.find_any(_nodes(), selectors)
        if node is not None:
            if _final(ctx, node):
                raise CoverFailed(f"на месте «{what}» — кнопка публикации, не жму")
            ui.tap_node(node)
            human.pause(1.2, 2.0)
            return node
        if time.time() >= end or abort.requested():
            raise CoverFailed(f"нет кнопки «{what}»")
        time.sleep(0.8)


def cells(nodes, screen_h):
    """Клетки сетки галереи: самые частые одинаковые квадраты на экране."""
    sizes = {}
    for n in nodes:
        x1, y1, x2, y2 = n.bounds
        w, h = x2 - x1, y2 - y1
        if 120 <= w <= 600 and 120 <= h <= 700 and y1 >= 120 and y2 <= screen_h * 0.96:
            sizes.setdefault((round(w / 8), round(h / 8)), []).append(n)
    if not sizes:
        return []
    group = max(sizes.values(), key=len)
    if len(group) < 3:
        return []
    # Клетка и её картинка — два узла с рамками, отличными на пиксель (выбор
    # фото Android, живьём 30.11): одна клетка, а не две «одинаково похожих».
    seen, out = set(), []
    for n in sorted(group, key=lambda n: (n.bounds[1], n.bounds[0], not n.clickable)):
        key = tuple(round(v / 8) for v in n.bounds)
        if key not in seen:
            seen.add(key)
            out.append(n)
    return out


def pick_from_gallery(ctx, cover_img, work, say):
    """Найти нашу картинку среди клеток галереи по сходству и нажать её."""
    for attempt in range(3):
        human.pause(1.5, 2.2)
        nodes = _nodes()
        screen = screen_gray(work)
        found = cells(nodes, adb.screen_size()[1])
        if screen is None or not found:
            continue
        scored = sorted((likeness(screen, n.bounds, cover_img), i) for i, n in enumerate(found))
        best, i = scored[0]
        second = scored[1][0] if len(scored) > 1 else 999.0
        say(f"галерея: клеток {len(found)}, наша — №{i + 1}, разница {best:.0f} "
            f"(следующая {second:.0f})")
        if best <= SAME and second - best >= MARGIN:
            ui.tap_node(found[i])
            human.pause(1.5, 2.4)
            return
    raise CoverFailed("нашей картинки в галерее не нашёл")


def preview_matches(cover_img, work, selectors=None, say=None):
    """Предпросмотр обложки на экране — наша картинка? Окно предпросмотра — по
    селектору, иначе самая большая картинка «стоймя» на экране."""
    nodes = _nodes()
    screen = screen_gray(work)
    if screen is None:
        return False
    node = ui.find_any(nodes, selectors) if selectors else None
    boxes = [node.bounds] if node is not None else []
    sw, sh = adb.screen_size()
    tall = [n.bounds for n in nodes
            if 0.35 <= (n.bounds[2] - n.bounds[0]) / max(1, n.bounds[3] - n.bounds[1]) <= 0.9
            and (n.bounds[2] - n.bounds[0]) * (n.bounds[3] - n.bounds[1]) < sw * sh * 0.8
            and (n.bounds[2] - n.bounds[0]) >= sw * 0.3]
    boxes += sorted(set(tall), key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))[:4]
    scores = [likeness(screen, b, cover_img) for b in boxes]
    best = min(scores) if scores else 999.0
    if say:
        say(f"предпросмотр: разница {best:.0f} (своя — до {SAME})")
    return best <= SAME


def _back_to(selectors, cancel, tries=4):
    """Вернуться на экран `selectors`: «Отмена»/«Назад», иначе системное «назад»."""
    for _ in range(tries):
        nodes = _nodes()
        if ui.find_any(nodes, selectors) is not None:
            return True
        node = ui.find_any(nodes, cancel or [])
        if node is not None:
            ui.tap_node(node)
        else:
            device.back()
        human.pause(1.2, 2.0)
    return ui.find_any(_nodes(), selectors) is not None


# ------------------------------------------------------------ шаг маршрута

def step(spec, ctx, log_path, index):
    """Шаг `cover` маршрута публикации (TikTok, Reels). Обложки нет — пропуск.
    Любая неудача — отмена и возврат на экран описания; не вернулись — сбой
    шага (маршрут начнётся заново уже без обложки: `ctx["cover_failed"]`)."""
    path = ctx.get("cover")
    if not path:
        return "обложки нет — как раньше"
    if ctx.get("cover_failed"):
        return "обложка: в прошлой попытке не встала — без неё"
    said = ctx.setdefault("helper", [])
    say = said.append
    back = spec.get("back_to") or []
    work = tempfile.mkdtemp(prefix="pa_cover_")
    try:
        cover_img = gray(path, 160)
        if cover_img is None:
            raise CoverFailed("картинку обложки не разобрал (нет ffmpeg или файл битый)")
        if not ctx.get("cover_remote"):
            # В галерею — только сейчас: при выборе ролика картинки там ещё не было.
            ctx["cover_remote"] = device.push_video(path)
            device.remember_pushed(ctx["cover_remote"])
        _tap(ctx, spec["entry"], "изменить обложку")
        _tap(ctx, spec["upload"], "загрузить из галереи")
        pick_from_gallery(ctx, cover_img, work, say)
        for _ in range(3):                                  # обрезка/«Далее», если есть
            nodes = _nodes()
            if ui.find_any(nodes, spec["save"]) is not None:
                break
            node = ui.find_any(nodes, spec.get("next") or [])
            if node is None or _final(ctx, node):
                break
            ui.tap_node(node)
            human.pause(1.5, 2.2)
        if not preview_matches(cover_img, work, spec.get("preview"), say):
            raise CoverFailed("в предпросмотре не наша картинка")
        _tap(ctx, spec["save"], "сохранить обложку")
        if not _back_to(back, spec.get("cancel"), tries=2):
            raise CoverFailed("после сохранения не вернулся к описанию")
        ctx["cover_done"] = True
        return "обложка из альбома поставлена (сверена с файлом)"
    except (CoverFailed, adb.AdbError, OSError, RuntimeError) as e:
        if isinstance(e, RuntimeError) and abort.requested():
            raise
        _fail_shot(log_path, f"{index:02d}_cover_FAIL")
        ctx["cover_failed"] = True
        if _back_to(back, spec.get("cancel")):
            return f"обложка не встала ({e}) — публикую без неё"
        import poster

        raise poster.StepFailed(f"обложка не встала ({e}) и экран описания не вернулся")
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------- Shorts: Студия

def _norm(text):
    import re

    return re.sub(r"[\W_]+", " ", str(text or "")).strip().lower()


def find_video(title, wait, say):
    """В «Контенте» Студии — наш ролик по названию среди первых трёх. Узел или None."""
    want = _norm(title)[:28]
    end = time.time() + wait
    while not abort.requested():
        nodes = _nodes()
        rows = [n for n in nodes if n.text and len(_norm(n.text)) >= 6
                and n.bounds[1] > 200 and "просмотр" not in n.text.lower()
                and "view" not in n.text.lower()]
        rows.sort(key=lambda n: n.bounds[1])
        for n in rows[:3]:
            got = _norm(n.text)[:28]
            if want and (got.startswith(want[:20]) or want.startswith(got[:20])):
                return n
        if time.time() >= end:
            return None
        say("ролика в Студии ещё нет — жду")
        x = adb.screen_size()[0] // 2
        adb.shell(f"input swipe {x} 700 {x} 1500 300", check=False)      # обновить список
        time.sleep(20)
    return None


def _open_content(ctx, spec):
    """Вкладка «Контент» Студии. Подпись вкладки в дереве невидима (рамка
    0,0,0,0 — живьём 30.11), а сами кнопки нижней панели без текста — и
    выбранная вкладка в дереве не кликабельна, так что считать их по порядку
    нельзя. Жмём по МЕСТУ: вкладка, что накрывает долю ширины `content_tab_at`
    (вторая из пяти). Студия грузится не сразу — ждём до 30 с."""
    sw, sh = adb.screen_size()
    at = sw * float(spec.get("content_tab_at", 0.3))
    end = time.time() + 30
    while True:
        nodes = _nodes()
        node = ui.find_any(nodes, spec["content"])
        tabs = [n for n in nodes if n.bounds[1] >= sh * 0.85 and n.bounds[3] <= sh * 0.96
                and n.bounds[0] <= at <= n.bounds[2] and n.bounds[2] - n.bounds[0] < sw * 0.5]
        if node is not None or tabs or time.time() >= end or abort.requested():
            break
        time.sleep(1.5)
    if node is None:
        if not tabs:
            raise CoverFailed("Студия не загрузилась: нет вкладки «Контент»")
        node = min(tabs, key=lambda n: (not n.clickable, n.area))
    ui.tap_node(node)
    human.pause(2.0, 3.0)


def _fail_shot(log_path, name):
    """Снимок экрана при неудаче — в папку журнала публикации (для разбора)."""
    if not log_path:
        return
    try:
        adb.screenshot(os.path.join(log_path, name + ".png"))
    except Exception:                                        # noqa: BLE001
        pass


def studio(spec, ctx, report, dry=False, log_path=""):
    """Значок Shorts через Творческую студию у уже загруженного ролика.
    Строка для отчёта; никогда не бросает: ролик уже вышел, значок — довесок.
    `dry` — дойти до «Выбрать» и сверки, но НЕ сохранять (проба на канале)."""
    path = ctx.get("cover")
    if not path:
        return ""
    work = tempfile.mkdtemp(prefix="pa_studio_")
    said = []
    remote = None

    def say(line):
        said.append(line)

    pkg = spec.get("package", STUDIO)
    try:
        cover_img = gray(path, 160)
        if cover_img is None:
            raise CoverFailed("картинку обложки не разобрал")
        if not (adb.shell(f"pm path {pkg}", check=False) or "").strip():
            raise CoverFailed("Творческой студии YouTube нет на телефоне")
        device.keep_awake(True)                     # загрузка шла долго — экран мог погаснуть
        if not device.ensure_awake():
            raise CoverFailed("телефон не разблокировался")
        remote = device.push_video(path)
        device.stop_app(pkg)
        device.open_app(pkg)
        _open_content(ctx, spec)
        if dry:
            # Проба: самый верхний ролик — его строка «1,6 тыс. просмотров,5 часов
            # назад» (с цифрой: фильтр «Просмотры» — не ролик). Список грузится не сразу.
            import re

            node, end = None, time.time() + 25
            while node is None and time.time() < end:
                rows = [n for n in _nodes()
                        if re.search(r"\d.*(просмотр|view)", (n.text or n.desc).lower())]
                node = min(rows, key=lambda n: n.bounds[1]) if rows else None
                if node is None:
                    time.sleep(1.5)
        else:
            node = find_video(ctx.get("caption", ""), spec.get("wait", 360), say)
        if node is None:
            raise CoverFailed("ролик в Студии не нашёл — не трогаю ничего")
        ui.tap_node(node)
        human.pause(2.0, 3.0)
        _tap(ctx, spec["edit"], "Изменить видео", timeout=20)
        _tap(ctx, spec["thumb"], "Изменить значок", timeout=20)
        _tap(ctx, spec["upload"], "Загрузить")
        pick_from_gallery(ctx, cover_img, work, say)
        for _ in range(3):                                  # обрезка/«Готово», если есть
            nodes = _nodes()
            if ui.find_any(nodes, spec["choose"]) is not None:
                break
            node = ui.find_any(nodes, spec.get("next") or [])
            if node is None:
                break
            ui.tap_node(node)
            human.pause(1.5, 2.2)
        if not preview_matches(cover_img, work, spec.get("preview"), say):
            raise CoverFailed("в предпросмотре значка не наша картинка")
        _tap(ctx, spec["choose"], "Выбрать")
        if dry:
            return "значок Shorts: выбран и сверен, СУХОЙ ПРОГОН — не сохраняю"
        _tap(ctx, spec["save"], "Сохранить", timeout=15)
        human.pause(2.5, 3.5)
        if ui.find_any(_nodes(), spec["save"]) is not None:
            raise CoverFailed("«Сохранить» не сработало")
        return "значок Shorts поставлен в Творческой студии (сверен с файлом)"
    except (CoverFailed, adb.AdbError, OSError, RuntimeError) as e:
        _fail_shot(log_path, "studio_FAIL")
        return f"значок Shorts не поставлен ({e}) — у ролика значок, выбранный YouTube"
    finally:
        for line in said:
            report.append("  " + line)
        try:
            device.stop_app(pkg)            # недосохранённое — без следа
        except adb.AdbError:
            pass
        if remote:
            device.remove_remote(remote)
        shutil.rmtree(work, ignore_errors=True)
