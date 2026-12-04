"""Монтажёр: ролик по ссылке (или файлом) → оформление по шаблону → «Запасы».

Просьба 2026-11-25: «кидаю в чат ссылку на видео из инсты — он накладывает
заготовленный шаблон, рендерит и отправляет в запасы сразу с подходящим
описанием». Шаблон пока один — Rusorama (`templates/rusorama`), снят с двух
примеров человека: чёрный кадр 9:16, сверху заголовок капсом шрифтом Rubik
Bold (первая строка жёлтая), в середине ролик во всю ширину, снизу глобус и
подпись канала.

Как устроено:
  * тема «Монтаж» — полка бота, как «Запасы» (`telegram_bot.SHELVES`):
    назначается по названию темы, `/here монтаж` или в окне. Ссылка там —
    заказ монтажа (текст рядом со ссылкой — свой заголовок), видео файлом —
    тоже заказ (его подпись — исходное описание), «/login» — окно входа в
    Instagram на компьютере (`iglogin`), файл cookies.txt — тот же вход
    готовым файлом (`linkfetch.save_cookies`).
  * скачивание — `linkfetch.fetch` (yt-dlp, сам чинится);
  * заголовок и описание пишет модель (`vision`) в два шага: разбор
    раскадровки всего ролика, потом текст по разбору и исходной подписи;
    под «✅ готово» — кнопки «другой заголовок» и «другой текст» (перемонтаж);
  * рендер — ffmpeg по `template.json`. Перенос строк заголовка считается по
    ширинам букв из самого шрифта (`Font`) — без сторонних библиотек;
  * готовое — `sendVideo` в «Запасы» и сразу запись в `stock`: свои сообщения
    бот не видит, и без записи после публикации не убрал бы видео в архив;
  * работает в своём потоке, по одному ролику и с низким приоритетом:
    телефон для монтажа не нужен, и очередь публикаций его не ждёт.
"""
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time

import config
import jobs

WORK_DIR = os.path.join(config.BASE, "montage")
TEMPLATE_FILE = "template.json"
DEFAULT_TEMPLATE = "rusorama"
MAX_LINKS = 5                     # ссылок из одного сообщения
# Telegram через облако принимает от бота файлы до 50 МБ; свой сервер — до
# 2 ГБ. Под облако ужимаем с запасом.
CLOUD_UPLOAD_MB = 48
LOW_PRIORITY = 0x00004000 if os.name == "nt" else 0       # BELOW_NORMAL
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
TEXT_PAUSES = (0, 45, 120)        # повторы вопроса модели, секунды
REDO_WORDS = re.compile(r"^(заново|ещё раз|еще раз|снова|again)$", re.I)


class MontageError(RuntimeError):
    """Монтаж не вышел — текст для человека."""


# ----------------------------------------------------------------- шрифт

class Font:
    """Ширины букв из файла TTF — чтобы перенести заголовок по строкам.

    Читаются только таблицы head, hhea, hmtx, cmap и OS/2. Кернинг не
    учитывается: ширина выходит чуть больше настоящей, и строка, которая
    «влезла» по этому счёту, влезает и на экране. Центрирует строку сам
    ffmpeg по её настоящей ширине (`text_w`)."""

    _cache = {}

    @classmethod
    def get(cls, path):
        font = cls._cache.get(path)
        if font is None:
            font = cls._cache[path] = cls(path)
        return font

    def __init__(self, path):
        with open(path, "rb") as f:
            data = f.read()
        self.path = path
        count = struct.unpack(">H", data[4:6])[0]
        tables = {}
        for i in range(count):
            tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
            tables[tag.decode("latin-1")] = offset
        head, hhea, hmtx = tables["head"], tables["hhea"], tables["hmtx"]
        self.upm = struct.unpack(">H", data[head + 18:head + 20])[0]
        self.ascent, self.descent = struct.unpack(">hh", data[hhea + 4:hhea + 8])
        metrics = struct.unpack(">H", data[hhea + 34:hhea + 36])[0]
        self.advances = [struct.unpack(">H", data[hmtx + 4 * i:hmtx + 4 * i + 2])[0]
                         for i in range(metrics)]
        self.cap = 0
        os2 = tables.get("OS/2")
        if os2 is not None and struct.unpack(">H", data[os2:os2 + 2])[0] >= 2:
            self.cap = struct.unpack(">h", data[os2 + 88:os2 + 90])[0]
        self.cmap = self._cmap(data, tables["cmap"])

    @staticmethod
    def _cmap(data, base):
        count = struct.unpack(">H", data[base + 2:base + 4])[0]
        subtables = {}
        for i in range(count):
            platform, encoding, offset = struct.unpack(
                ">HHI", data[base + 4 + 8 * i:base + 12 + 8 * i])
            subtables[(platform, encoding)] = base + offset
        for key in ((3, 10), (0, 4), (3, 1), (0, 3)):
            off = subtables.get(key)
            if off is None:
                continue
            fmt = struct.unpack(">H", data[off:off + 2])[0]
            if fmt == 12:
                groups = struct.unpack(">I", data[off + 12:off + 16])[0]
                table = {}
                for g in range(groups):
                    start, end, glyph = struct.unpack(
                        ">III", data[off + 16 + 12 * g:off + 28 + 12 * g])
                    for code in range(start, end + 1):
                        table[code] = glyph + code - start
                return table
            if fmt == 4:
                seg2 = struct.unpack(">H", data[off + 6:off + 8])[0]
                ends = off + 14
                starts = ends + seg2 + 2
                deltas = starts + seg2
                ranges = deltas + seg2
                table = {}
                for i in range(seg2 // 2):
                    end = struct.unpack(">H", data[ends + 2 * i:ends + 2 * i + 2])[0]
                    start = struct.unpack(">H", data[starts + 2 * i:starts + 2 * i + 2])[0]
                    delta = struct.unpack(">h", data[deltas + 2 * i:deltas + 2 * i + 2])[0]
                    roff = struct.unpack(">H", data[ranges + 2 * i:ranges + 2 * i + 2])[0]
                    for code in range(start, end + 1):
                        if code == 0xFFFF:
                            continue
                        if roff == 0:
                            glyph = (code + delta) & 0xFFFF
                        else:
                            at = ranges + 2 * i + roff + 2 * (code - start)
                            glyph = struct.unpack(">H", data[at:at + 2])[0]
                            glyph = (glyph + delta) & 0xFFFF if glyph else 0
                        if glyph:
                            table[code] = glyph
                return table
        return {}

    def has(self, char):
        return ord(char) in self.cmap

    def width(self, text, size):
        total = 0
        for char in text:
            glyph = self.cmap.get(ord(char), 0)
            total += self.advances[min(glyph, len(self.advances) - 1)]
        return total * size / self.upm


# --------------------------------------------------------------- шаблоны

def _template_roots():
    """Где искать шаблоны: свои (рядом с данными программы) раньше встроенных."""
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    roots, seen = [], set()
    for root in (os.path.join(config.BASE, "templates"), os.path.join(here, "templates")):
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen and os.path.isdir(root):
            seen.add(key)
            roots.append(root)
    return roots


def templates():
    """Имена шаблонов (папки с template.json)."""
    names = []
    for root in _template_roots():
        for name in sorted(os.listdir(root)):
            if name not in names and os.path.exists(os.path.join(root, name, TEMPLATE_FILE)):
                names.append(name)
    return names


def load_template(name=None):
    names = templates()
    if not names:
        raise MontageError("нет ни одного шаблона монтажа (папка templates)")
    name = name or (DEFAULT_TEMPLATE if DEFAULT_TEMPLATE in names else names[0])
    for root in _template_roots():
        folder = os.path.join(root, name)
        path = os.path.join(folder, TEMPLATE_FILE)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                tpl = json.load(f)
            tpl["dir"], tpl["id"] = folder, name
            return tpl
    raise MontageError(f"нет шаблона «{name}». Есть: {', '.join(names)}")


# ---------------------------------------------------------------- раскладка

def _wrap(words, font, size, width, glue):
    """Жадный перенос; предлог в конце строки уходит на следующую
    («…PERSONALMENTE A / VLADIMIR PUTIN» → «…PERSONALMENTE / A VLADIMIR PUTIN»,
    как на примере человека)."""
    lines, cur = [], []
    for word in words:
        if cur and font.width(" ".join(cur + [word]), size) > width:
            carry = []
            while len(cur) > 1 and cur[-1].lower().strip(",.:;") in glue:
                carry.insert(0, cur.pop())
            lines.append(" ".join(cur))
            cur = carry + [word]
        else:
            cur.append(word)
    if cur:
        lines.append(" ".join(cur))
    return lines


def layout_title(title, tpl):
    """(кегль, строки) заголовка: самый крупный кегль, при котором строк не
    больше `max_lines`; не вышло и на `min_size` — сколько получится.

    «|» в заголовке — перенос по смыслу от модели (на примерах человек рвёт
    строку не по ширине, а между «кто что сделал» и продолжением). Каждая
    часть при этом переносится по ширине сама, если не влезла."""
    t = tpl["title"]
    font = Font.get(os.path.join(tpl["dir"], t["font"]))
    parts = [p.split() for p in title.split("|") if p.strip()]
    glue = {w.lower() for w in t.get("glue", [])}
    # `prefer_lines` (с 26.11, крупный заголовок): сначала две ровные строки
    # чуть мельче, и только если не влезли и на `min_size` — до `max_lines`
    # крупнее. Иначе при кегле 64 вторая часть рвалась и внизу висел хвост
    # «LA SALA».
    for limit in [n for n in (t.get("prefer_lines"), t["max_lines"]) if n]:
        size = t["size"]
        while True:
            lines = [line for words in parts
                     for line in _wrap(words, font, size, t["max_width"], glue)]
            if len(lines) <= limit or size <= t["min_size"]:
                break
            size -= 1
        if len(lines) <= limit:
            break
    if len(lines) > t["max_lines"] and len(parts) > 1:
        # Перенос модели не влез — переносим целиком по ширине.
        return layout_title(" ".join(w for words in parts for w in words), tpl)
    return size, lines


def hook_lines(title, size, lines, tpl):
    """Сколько строк занимает крючок — часть заголовка до «|»: она вся
    акцентным цветом. При кегле 64 (с 26.11) крючок бывает и в две строки,
    и жёлтой была бы только первая половина фразы. Перенос модели не влез
    и заголовок переложен целиком по ширине — акцент, как раньше, одна строка."""
    parts = [p.split() for p in title.split("|") if p.strip()]
    if len(parts) < 2:
        return 1
    t = tpl["title"]
    font = Font.get(os.path.join(tpl["dir"], t["font"]))
    first = _wrap(parts[0], font, size, t["max_width"], {w.lower() for w in t.get("glue", [])})
    return len(first) if len(first) < len(lines) and lines[:len(first)] == first else 1


def fit_video(src_w, src_h, tpl):
    """Размер и место ролика в кадре: (w, h, x, y). Чётные числа — их требует
    yuv420p.

    Во всю ширину кадра («видео во всю ширину от экрана до экрана», просьба
    2026-11-25): прежде ролик вписывался целиком в `max_height`, и вертикальный
    исходник с чёрными полями выходил узкой полоской посередине. Невысокий
    ролик стоит по центру `center_y`, высокий — по центру кадра, а заголовок и
    подпись канала ложатся на него поверх плашки (`render`).
    `fill_width: false` в шаблоне — по-старому, целиком в `max_height`."""
    width, height = tpl["size"]
    box = tpl["video"]
    if box.get("fill_width", True):
        scale = width / src_w
    else:
        scale = min(width / src_w, box["max_height"] / src_h)
    w = max(2, int(round(src_w * scale)) // 2 * 2)
    h = max(2, int(round(src_h * scale)) // 2 * 2)
    x = (width - w) // 2
    if h <= box["max_height"]:
        y = int(round(box["center_y"] - h / 2)) // 2 * 2
    else:
        y = int(round((height - h) / 2)) // 2 * 2
    return w, h, x, y


def title_top(vh, vy, tpl):
    """Верх ролика, от которого отсчитывается заголовок. Высокий ролик
    (выше `max_height`) заходит под заголовок — тогда заголовок стоит там же,
    где стоял бы над роликом наибольшей высоты: место у него постоянное."""
    box = tpl["video"]
    if vh <= box["max_height"]:
        return vy
    return int(round(box["center_y"] - box["max_height"] / 2))


# ------------------------------------------------ настоящий кадр в исходнике
#
# Исходники канала — чаще всего чужие вертикальные ролики: чёрный кадр 9:16,
# сверху их собственный текст («When Putin's FSO Met Indian Security…»), в
# середине сама съёмка (живьём 25.11). Если вписывать такой ролик целиком,
# съёмка выходит узкой полоской, а чужой текст остаётся. Поэтому сначала
# находим полосу съёмки и обрезаем по ней: поля и текст на них уходят.
#
# Как отличить съёмку от текста на чёрном: строка съёмки занята картинкой
# почти во всю ширину и меняется от кадра к кадру; строка текста — редкие
# буквы на чёрном и стоит на месте. Без сторонних библиотек: несколько
# маленьких серых кадров сырыми байтами из ffmpeg.

#
# Поле бывает не только чёрным (29.11: белые полосы над и под съёмкой так и
# вышли в готовый ролик — белое считалось «ярко занятой» строкой, то есть
# съёмкой). Поэтому «пусто» меряется не яркостью, а отличием от цвета поля, а
# цвет поля берётся с краёв кадра — если край ровный во всех кадрах.

PROBE_W = 128              # ширина серых кадров для разбора
DARK = 28                  # дальше этого от цвета поля — уже не поле
ROW_SURE = 0.9             # так плотно занята картинкой — съёмка, даже если стоит
MOVE = 0.5                 # средняя разница яркости между кадрами: строка «живая»
BAR_MAX = 20               # самое большое отличие точки поля от его цвета (шум сжатия)
EDGE_FLAT = 16             # разброс яркости ровного края — это поле, а не съёмка


def _gray_frames(path, ffmpeg, meta, count=7):
    """Несколько серых кадров PROBE_W x sh из разных мест ролика: (sh, [bytes])."""
    sh = max(8, int(round(PROBE_W * meta["h"] / meta["w"])) // 2 * 2)
    duration = meta.get("duration") or 0
    frames = []
    for i in range(count):
        at = duration * (i + 0.5) / count if duration > 1 else 0
        res = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path,
                    "-frames:v", "1", "-vf",
                    f"scale={meta['w']}:{meta['h']},setsar=1,scale={PROBE_W}:{sh},format=gray",
                    "-f", "rawvideo", "-"], 120, step="поиск полей ролика")
        if len(res.stdout) == PROBE_W * sh:
            frames.append(res.stdout)
    return sh, frames


def _longest_run(flags, gap=2):
    """Самый длинный отрезок True, разрывы до `gap` подряд — не разрыв: (начало, конец)."""
    best, start, misses = (0, -1), None, 0
    for i, on in enumerate(list(flags) + [False] * (gap + 1)):
        if on:
            start = i if start is None else start
            misses = 0
        elif start is not None:
            misses += 1
            if misses > gap:
                end = i - misses
                if end - start > best[1] - best[0]:
                    best = (start, end)
                start, misses = None, 0
    return best


def field_colors(frames, sw, sh):
    """Цвета полей: яркость краёв кадра (верх, низ, бока), если край ровный во
    всех кадрах. Ровных краёв нет — [0]: чёрное поле, как было всегда."""
    found = []
    edges = [[y * sw + x for x in range(sw)] for y in (0, sh - 1)]
    edges += [[y * sw + x for y in range(sh)] for x in (0, sw - 1)]
    for cells in edges:
        px = sorted(fr[i] for fr in frames for i in cells)
        if px and px[-1] - px[0] <= EDGE_FLAT:
            c = px[len(px) // 2]
            if all(abs(c - o) > EDGE_FLAT for o in found):
                found.append(c)
    return found or [0]


def content_box(frames, sw, sh):
    """Полоса съёмки по серым кадрам: (x1, y1, x2, y2) в клетках PROBE_W x sh
    (концы включительно) или None — не нашлась или это весь кадр."""
    if not frames:
        return None
    n = len(frames)
    # Насколько точка не похожа на поле: 0..255 → отличие от ближайшего цвета поля.
    near = [min(abs(v - c) for c in field_colors(frames, sw, sh)) for v in range(256)]
    rows, moves = [0.0] * sh, [0.0] * sh
    for k, fr in enumerate(frames):
        for y in range(sh):
            line = fr[y * sw:(y + 1) * sw]
            lit = 0
            for x in range(sw):
                if near[line[x]] > DARK:
                    lit += 1
            rows[y] += lit / sw
            if k:
                prev = frames[k - 1][y * sw:(y + 1) * sw]
                moves[y] += sum(abs(a - b) for a, b in zip(line, prev)) / sw
    rows = [r / n for r in rows]
    moves = [m / max(1, n - 1) for m in moves]
    # Главный признак — движение: строки чужого текста на поле неподвижны
    # (разница между кадрами ровно 0), строки съёмки меняются. По одной
    # «занятости» не различить: на пробе с ночной съёмкой (тёмные костюмы на
    # чёрном, как на примере 25.11) буквы занимали строку на 50–70 %, а сама
    # съёмка — на треть. Плотно занятая строка (ярко, во всю ширину) —
    # съёмка, даже если стоит на месте.
    flags = [r >= ROW_SURE or (n > 1 and m >= MOVE) for r, m in zip(rows, moves)]
    y1, y2 = _longest_run(flags, gap=4)
    if y2 < y1 or (y2 - y1 + 1) < sh * 0.15:
        return None
    # Поля слева и справа — чистый чёрный по всей высоте полосы во всех
    # кадрах. Тёмная съёмка тоже бывает «пустой» по занятости, но хоть
    # где-то в столбце светлее поля — поэтому меряем самую яркую точку.
    peak = [max(near[fr[y * sw + x]] for fr in frames for y in range(y1, y2 + 1)) for x in range(sw)]
    x1, x2 = _longest_run([p > BAR_MAX for p in peak], gap=2)
    # Поля по бокам у настоящих исходников симметричны (ролик по центру).
    # Чёрное только с одной стороны — это тёмный угол самой съёмки (ночь),
    # резать нельзя: ширину оставляем всю.
    if x2 < x1 or abs(x1 - (sw - 1 - x2)) > sw * 0.06:
        x1, x2 = 0, sw - 1
    if (y2 - y1 + 1) >= sh * 0.97 and (x2 - x1 + 1) >= sw * 0.97:
        return None
    return x1, y1, x2, y2


# ------------------------------------------------ подсказка модели (29.11)
#
# По точкам находятся только ровные поля. Размытая копия ролика вместо полей,
# рамка с узором, видео внутри скриншота поста — для точек это «живая»
# картинка. Тогда спрашиваем модель по одному кадру, где сама съёмка: на
# пробе 29.11 она называла границу размытого фона с точностью до процента и
# одинаково с раза на раз (а по раскадровке 4x4 — нет: повторяла образец из
# вопроса). Режем всё равно не по её числам, а по ближайшей ПОСТОЯННОЙ
# границе в кадрах: край съёмки стоит на месте во всех кадрах, края внутри
# съёмки двигаются. Нет такой границы рядом — эту сторону не режем; у ролика
# по центру слабый край берём зеркально к найденному.
#
# Высокий вертикальный ролик заходит под плашки заголовка и подписи канала,
# и под заголовком оставалась голова человека. «Где главное» модель называла
# общими словами («почти весь кадр»), а лица — точно: по лицам ролик и
# сдвигается, чтобы они были между плашками (`place_marks`, ниже).

EDGE_MIN = 14        # перепад яркости на границе съёмки — в КАЖДОМ кадре не меньше
SNAP = 0.04          # граница ищется не дальше 4 % от места, названного моделью
CUT_MIN = 0.03       # меньше 3 % стороны — модель имела в виду «во весь кадр»
MIRROR = 0.02        # поля сверху и снизу (слева и справа) равны — ролик по центру

FRAME_ASK = ("Это один кадр видео. Где на нём сама съёмка — без полей, размытой копии видео "
             "вокруг, рамок и плашек с текстом? Посмотри внимательно на кадр. Ответ только JSON: "
             "{\"frame\": [лево, верх, право, низ]} — проценты ширины и высоты кадра.")
# Лица модель находит точно (проба 29.11: голова охранника — [17, 13, 47, 34] при
# настоящих ~[15, 12, 47, 33], одинаково с двух попыток), в отличие от «главного».
# С 03.12 тем же вопросом — и наложенный текст: по одному лицу из середины
# ролика плашка то оставляла чужой текст на виду, то закрывала лицо.
MARKS_ASK = ("Это один кадр видео. Ответ только JSON: {\"text\": [[лево, верх, право, низ], ...], "
             "\"faces\": [[лево, верх, право, низ], ...], \"main\": [лево, верх, право, низ]} — "
             "рамки в процентах ширины и высоты кадра. "
             "text — текст, НАЛОЖЕННЫЙ на видео при монтаже: заголовки, субтитры, подписи, ники и "
             "водяные знаки авторов, логотипы каналов; каждый блок текста — своей рамкой, плотно "
             "по буквам. Надписи, снятые камерой (вывески, одежда, экраны, номера машин), не нужны. "
             "faces — лица людей и персонажей: рамка каждого лица (только лицо и волосы, без тела). "
             "main — одна рамка вокруг главного в кадре: того, на что смотрит зритель и ради чего "
             "кадр снят (человек, животное, предмет, действие), плотно по нему, а не весь кадр. "
             "Чего нет — пустой список.")
# «Кто в кадре» — отдельным вопросом по крупным кадрам с лицами, без подписи
# автора (она бывает о другом и сбивает): веб-чат DeepSeek узнавал людей по
# одному кадру, а в общем разборе ролика модель их не называла.
WHO_ASK = ("Это кадры одного видео. Кто на них? Если узнаёшь известных людей — политиков, "
           "актёров, спортсменов, блогеров — или персонажей (аниме, кино, игр, мемов), назови по "
           "имени и скажи, по чему узнал. Не узнаёшь — опиши, кто это по виду (охранник, ведущий, "
           "ребёнок…), а имя не придумывай. Ответ по-русски, только JSON: {\"people\": [{\"who\": "
           "\"имя или кто по виду\", \"sure\": \"high | low\", \"by\": \"по чему узнал\"}]}")


def look_box(value, least=0.1):
    """[лево, верх, право, низ] в процентах кадра → доли (x1, y1, x2, y2) или
    None. Рамка уже `least` по любой стороне — мусор."""
    try:
        x1, y1, x2, y2 = (float(v) / 100 for v in value)
    except (TypeError, ValueError):
        return None
    x1, y1, x2, y2 = max(0.0, x1), max(0.0, y1), min(1.0, x2), min(1.0, y2)
    if x2 - x1 < least or y2 - y1 < least:
        return None
    return round(x1, 3), round(y1, 3), round(x2, 3), round(y2, 3)


def _ask_png(png, prompt, tokens=300):
    """Вопрос модели по картинке (или списку картинок): словарь из её JSON или
    None. Любая неудача — None: без подсказки монтаж идёт как раньше."""
    import vision

    try:
        raw = vision.ask(png, prompt, max_tokens=tokens, temperature=0.1, timeout=120, shrink=1)
        data = vision._json_from(raw or "")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _ask_frame(path, ffmpeg, meta, prompt):
    """Вопрос модели по одному кадру из середины ролика: словарь из её JSON
    или None."""
    at = max(0.0, (meta.get("duration") or 0) * 0.5)
    try:
        res = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path,
                    "-frames:v", "1", "-vf", "scale=720:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                   BOARD_FRAME_SEC, step="кадр для модели")
    except Exception:
        return None
    return _ask_png(res.stdout, prompt) if res.stdout[:4] == b"\x89PNG" else None


def frame_hint(path, ffmpeg, meta):
    """Где сама съёмка по мнению модели: доли кадра (x1, y1, x2, y2) или None."""
    data = _ask_frame(path, ffmpeg, meta, FRAME_ASK)
    return look_box(data.get("frame")) if data else None


def _boxes(value, least):
    return [b for b in (look_box(v, least) for v in (value if isinstance(value, list) else [])
                        if isinstance(v, list)) if b]


MARKS_TOTAL_SEC = 150              # на разметку всех кадров


def _covers(c, b):
    """Надпись `c` стоит там же, где `b`: заходят друг на друга по ширине и
    закрывают больше половины высоты `b` (субтитры разной длины, ник на
    месте). Склеивать рамки нельзя: ник автора под строкой титра делал
    «постоянным» и титр (проба 03.12)."""
    over = min(c[3], b[3]) - max(c[1], b[1])
    return min(c[2], b[2]) > max(c[0], b[0]) and over >= 0.5 * (b[3] - b[1])


def marks_hint(frames):
    """Где на кадрах ролика наложенный текст и лица: {"text": [[x1, y1, x2,
    y2, доля], ...], "faces": [[x1, y1, x2, y2], ...], "frames": сколько
    кадров разобрано} в долях кадра, или None — модель не ответила ни по
    одному кадру. Текст и лица по ходу ролика двигаются — рамки со всех
    кадров вместе. «Доля» у рамки текста — на какой доле кадров на этом месте
    есть текст: постоянный (субтитры, ник, чужой заголовок) прячется в первую
    очередь, а разовый (титр вступления, инфографика) полосы не стоит.
    Каждый кадр — отдельным вопросом: все кадры одним сообщением модель
    размечает грубее (шагом 5 %), а по трём кадрам из восьми (проба 03.12)
    не видно, где голова в остальное время.

    04.12 (голубь внизу кадра ушёл под подпись канала): ещё «главное» в
    кадре. У кадров из `shots` известно время — тогда "by_frame": [{"at",
    "faces", "main"}, ...]: по ним ролик встаёт в каждой сцене по-своему."""
    if not frames:
        return None
    per, faces, by_frame = [], [], []
    deadline = time.time() + MARKS_TOTAL_SEC     # сервис тормозит — хватит и части кадров
    for png in frames:
        if time.time() > deadline:
            break
        data = _ask_png(png, MARKS_ASK, tokens=500)
        if data is None:
            continue
        per.append(_boxes(data.get("text"), 0.005))
        found = [list(b) for b in _boxes(data.get("faces"), 0.02)]
        faces += found
        main = data.get("main")
        main = main[0] if isinstance(main, list) and main and isinstance(main[0], list) else main
        main = look_box(main, 0.02)
        if getattr(png, "at", None) is not None:
            by_frame.append({"at": png.at, "faces": found, "main": list(main) if main else []})
    if not per:
        return None
    text = [[*b, round(sum(any(_covers(c, b) for c in other) for other in per) / len(per), 3)]
            for boxes in per for b in boxes]
    got = {"text": text, "faces": faces, "frames": len(per)}
    if by_frame:
        got["by_frame"] = by_frame
    return got


def who_hint(frames):
    """Кто в кадре — отдельным вопросом по всем кадрам ролика (одним
    сообщением): строка для разбора ролика или "" (людей нет, модель не
    ответила). По кадрам только с найденными лицами нельзя: на пробе 03.12 Си
    Цзиньпин был как раз на тех, где рамки не спрашивались."""
    if not frames:
        return ""
    data = _ask_png(frames, WHO_ASK, tokens=600) or {}
    people = []
    for p in data.get("people") or []:
        if not isinstance(p, dict) or not str(p.get("who") or "").strip():
            continue
        line = str(p["who"]).strip()
        if str(p.get("by") or "").strip():
            line += f" ({str(p['by']).strip()})"
        if str(p.get("sure") or "").strip().lower() == "low":
            line += " — не уверен"
        people.append(line)
    return "; ".join(people)[:600]


def _snap(strength, at, size):
    """Самая сильная граница не дальше SNAP от `at` (в клетках): индекс или None."""
    reach = max(2, int(size * SNAP))
    near = range(max(1, int(round(at)) - reach), min(size - 1, int(round(at)) + reach) + 1)
    best = max(near, key=lambda i: strength[i], default=None)
    return best if best is not None and strength[best] >= EDGE_MIN else None


def _cut(strength, size, lo, hi):
    """Края съёмки (первая и последняя клетка) по долям модели `lo`, `hi`."""
    first = _snap(strength, lo * size, size) if lo >= CUT_MIN else None
    after = _snap(strength, hi * size, size) if hi <= 1 - CUT_MIN else None
    if abs(lo - (1 - hi)) <= MIRROR:            # по центру: слабый край — зеркально
        if first and not after:
            after = size - first
        elif after and not first:
            first = size - after
    return (first or 0), (after - 1 if after else size - 1)


def model_box(frames, sw, sh, frame):
    """Полоса съёмки по подсказке модели, края — по постоянным границам в
    кадрах: (x1, y1, x2, y2) в клетках или None — резать нечего или нельзя."""
    if not frames or not frame:
        return None
    fx1, fy1, fx2, fy2 = frame
    # Граница между строками y-1 и y: самый слабый перепад среди кадров —
    # у постоянной границы он большой во всех, у движущейся съёмки — нет.
    rows = [0.0] + [min(sum(abs(fr[y * sw + x] - fr[(y - 1) * sw + x]) for x in range(sw)) / sw
                        for fr in frames) for y in range(1, sh)]
    top, bottom = _cut(rows, sh, fy1, fy2)
    span = range(top, bottom + 1)
    cols = [0.0] + [min(sum(abs(fr[y * sw + x] - fr[y * sw + x - 1]) for y in span) / len(span)
                        for fr in frames) for x in range(1, sw)]
    left, right = _cut(cols, sw, fx1, fx2)
    if (left, top, right, bottom) == (0, 0, sw - 1, sh - 1):
        return None
    # Горизонтальный ролик на размытом фоне в вертикальном кадре — около трети
    # высоты; совсем узкая полоса — уже не съёмка, а ошибка.
    if right - left + 1 < sw * 0.2 or bottom - top + 1 < sh * 0.2:
        return None
    return left, top, right, bottom


# ------------------------------------------------ чужой текст и лица (03.12)
#
# Чужой текст поверх самой съёмки (субтитры, заголовок, ник) по точкам не
# найти — только модель (`marks_hint`). Дальше два хода, лицо важнее текста:
# 1. Текст у верхнего или нижнего края ролика срезается вместе с полосой
#    (`text_trim`) — если в этой полосе нет лица. Так у горизонтального ролика
#    уходят субтитры снизу, у вертикального — заголовок автора сверху.
# 2. Высокий ролик выше окна между плашками: подбирается его место и
#    насколько нарастить плашки, чтобы лица были в окне, а текст — под
#    плашками (`place_marks`).

TEXT_EDGE = 0.35     # текст в этой доле высоты от края — полосу с ним можно срезать
TRIM_PAD = 0.02      # запас под неточную рамку модели
TRIM_KEEP = 0.5      # от ролика остаётся не меньше половины высоты
TRIM_WIDE = 0.3      # заголовок или субтитры: текст шире этой доли кадра
TRIM_CHEAP = 0.15    # узкий текст (ник, значок) — только если полоса не глубже этого
PLATE_GROW = 0.2     # плашки нарастают не больше чем на эту долю окна между ними
PERSIST = 0.35       # текст хотя бы на такой доле кадров (3 из 8) — постоянный: ради него режем и растим
MAIN_MAX = 0.8       # «главное» выше этой доли окна — почти весь кадр, окно по нему не ставим
CUT_SCORE = 10       # scdet: насколько кадр не похож на прошлый (%), чтобы считаться склейкой
CUT_QUIET = 0.5      # с: у склейки соседних скачков нет (вспышки, мелькание, тряска дают их пачкой)
CUT_EDGE = 0.3       # с от начала и конца ролика — не склейка


def in_crop(boxes, meta, crop):
    """Рамки в долях исходного кадра → в долях обрезанного (`crop` — w, h, x, y
    в пикселях показа); что целиком за обрезкой — долой. Что в рамке после
    четырёх чисел (доля кадров у текста), остаётся как было."""
    cw, ch, cx, cy = crop if crop else (meta["w"], meta["h"], 0, 0)
    out = []
    for x1, y1, x2, y2, *rest in boxes:
        b = (max(0.0, (x1 * meta["w"] - cx) / cw), max(0.0, (y1 * meta["h"] - cy) / ch),
             min(1.0, (x2 * meta["w"] - cx) / cw), min(1.0, (y2 * meta["h"] - cy) / ch))
        if b[2] - b[0] > 0.004 and b[3] - b[1] > 0.004:
            out.append(b + tuple(rest))
    return out


def text_trim(texts, faces):
    """Сколько срезать сверху и снизу (доли высоты), чтобы постоянный
    наложенный текст у края (пятое число рамки — доля кадров, где он есть)
    ушёл вместе с полосой, не задев лиц: (сверху, снизу, мешало_лицо)."""
    face_top = min((f[1] for f in faces), default=1.0)
    face_bottom = max((f[3] for f in faces), default=0.0)
    top = bottom = 0.0
    blocked = False
    # Ради ника автора в углу не режем треть картинки (проба 03.12: ник на
    # 20–27 % высоты): узкий текст — только у самого края.
    for x1, y1, x2, y2, *share in texts:
        if share and share[0] < PERSIST:
            continue                     # титр на пару секунд полосы на весь ролик не стоит
        wide = x2 - x1 >= TRIM_WIDE
        if y2 <= TEXT_EDGE and (wide or y2 + TRIM_PAD <= TRIM_CHEAP):
            if y2 + TRIM_PAD <= face_top:
                top = max(top, y2 + TRIM_PAD)
            else:
                blocked = True
        elif y1 >= 1 - TEXT_EDGE and (wide or 1 - (y1 - TRIM_PAD) <= TRIM_CHEAP):
            if y1 - TRIM_PAD >= face_bottom:
                bottom = max(bottom, 1 - (y1 - TRIM_PAD))
            else:
                blocked = True
    if 1 - top - bottom < TRIM_KEEP:            # обе полосы сразу — слишком мало ролика
        top, bottom = (top, 0.0) if top <= bottom else (0.0, bottom)
    return round(top, 4), round(bottom, 4), blocked


def place_marks(vy, vh, texts, faces, top, bottom, part=1.0, mains=()):
    """Высокий ролик видно только между плашками (`top`..`bottom`). Подбираем
    его y и насколько нарастить плашки (сверху, снизу — не больше PLATE_GROW
    окна и никогда на лицо и главное): лица (рамки в долях ролика) — в окне,
    наложенный текст — под плашками. Что важнее, по порядку: не закрыть лицо,
    (если есть главное — запас вокруг лица), не закрыть главное (`mains`),
    запас вокруг главного, закрыть текст, запас вокруг лица, плашки поменьше,
    сдвиг поменьше.

    Главное (04.12: голубь внизу кадра, лиц в сцене нет — ушёл под подпись
    канала) выше MAIN_MAX окна — «весь кадр», не в счёт: окно держат лица.

    Пятое число рамки текста — доля кадров, где на этом месте есть текст:
    ради разового текста плашки не растут. `part` — сколько весит одна рамка
    (рамки — со всех кадров, на виду считаем в среднем на кадр).

    Возвращает {"y", "grow": (сверху, снизу), "left": сколько текста осталось
    на виду (высота в точках x доля ширины), "blocked": текст можно было
    закрыть, но мешало лицо, "hit": лицо всё равно под плашкой}."""
    grow = int((bottom - top) * PLATE_GROW)
    margin = max(16, int((bottom - top) * 0.04))
    mains = [m for m in mains if (m[3] - m[1]) * vh <= MAIN_MAX * (bottom - top)]
    lo, hi = sorted((top, bottom - vh))
    best = None

    def out(spans, pad):                     # сколько точек рамок за окном (с запасом `pad`)
        return sum(max(0.0, min(f2, top + pad) - f1) + max(0.0, f2 - max(f1, bottom - pad))
                   for f1, f2 in spans)

    for y in sorted(set(range(lo + lo % 2, hi + 1, 2)) | {vy}):
        fs = [(y + f[1] * vh, y + f[3] * vh) for f in faces]
        ms = [(y + m[1] * vh, y + m[3] * vh) for m in mains]
        hit, near = out(fs, 0), out(fs, margin)
        keep = fs + ms                           # плашки на них не растут
        room_t = max(0, min(grow, int(min((f1 for f1, _ in keep), default=1e9) - margin - top)))
        room_b = max(0, min(grow, int(bottom - margin - max((f2 for _, f2 in keep), default=-1e9))))
        g_t = g_b = 0
        left = 0.0
        for x1, y1, x2, y2, *share in texts:
            t1, t2 = y + y1 * vh, y + y2 * vh
            if t2 <= top + g_t or t1 >= bottom - g_b:
                continue                               # и так под плашкой или за кадром
            need_t, need_b = int(t2 - top) + 2, int(bottom - t1) + 2
            steady = not share or share[0] >= PERSIST
            if steady and need_t <= room_t and (need_t <= need_b or need_b > room_b):
                g_t = max(g_t, need_t)
            elif steady and need_b <= room_b:
                g_b = max(g_b, need_b)
            else:
                left += (min(t2, bottom) - max(t1, top)) * (x2 - x1) * part
        # Есть главное — запас вокруг лица важнее него: голову к плашке ради
        # края голубя не прижимаем. Без главного — порядок прежний.
        score = (round(hit), round(near) if mains else 0, round(out(ms, 0)), round(out(ms, margin)),
                 round(left), round(near), g_t + g_b, abs(y - vy))
        if best is None or score < best[0]:
            best = (score, {"y": y, "grow": (g_t, g_b), "left": round(left, 1), "hit": hit > 0})
    res = best[1]
    # Без лиц текста на виду осталось бы меньше — значит, мешали они.
    res["blocked"] = bool(res["left"] and faces
                          and place_marks(vy, vh, texts, [], top, bottom, part)["left"] < res["left"])
    return res


def place_scenes(cuts, frames, vy, vh, texts, top, bottom, part, whole):
    """Своё место высокого ролика в каждой сцене (04.12): одно на весь ролик
    ставилось по лицам из первой сцены, и голубь из второй, где лиц нет,
    ушёл под подпись канала. `cuts` — склейки (секунды), `frames` —
    [{"at", "faces", "main"}] в долях ролика; сцена без разобранного кадра —
    `whole` (место на весь ролик). На склейке картинка меняется целиком —
    сдвиг там не виден.

    Возвращает [(с какой секунды, место как у `place_marks`)]; соседние
    одинаковые склеены — одна запись значит одно место на весь ролик."""
    out = []
    for a, b in zip([0.0] + list(cuts), list(cuts) + [float("inf")]):
        inside = [f for f in frames if a <= f["at"] < b]
        got = (place_marks(vy, vh, texts, [x for f in inside for x in f["faces"]], top, bottom, part,
                           mains=[f["main"] for f in inside if f["main"]]) if inside else whole)
        if not out or (out[-1][1]["y"], out[-1][1]["grow"]) != (got["y"], got["grow"]):
            out.append((a, got))
    return out


def scene_cuts(path, ffmpeg, meta, crop=None):
    """Склейки ролика (секунды) — только уверенные: ffmpeg `scdet` по полосе
    съёмки (`crop`), скачок без соседей ближе CUT_QUIET. Вспышки и мелькание
    дают скачки пачкой (клип с Си, 04.12: десятки подряд) — это не склейки.
    Не вышло — пусто: ролик стоит на одном месте, как раньше."""
    chain = f"scale={meta['w']}:{meta['h']},setsar=1,"
    if crop:
        chain += f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]},"
    try:
        res = _run([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", path, "-an", "-sn", "-dn",
                    "-vf", chain + f"scale=160:-2,scdet=threshold={CUT_SCORE}", "-f", "null", "-"],
                   max(60, int((meta.get("duration") or 0) * 2)), step="склейки")
    except MontageError:
        return []
    if res.returncode != 0:
        return []
    jumps = [float(t) for t in re.findall(r"lavfi\.scd\.time: ([\d.]+)",
                                          res.stderr.decode("utf-8", "replace"))]
    end = meta.get("duration") or 0
    return [t for i, t in enumerate(jumps)
            if CUT_EDGE < t < end - CUT_EDGE
            and all(abs(t - o) > CUT_QUIET for j, o in enumerate(jumps) if j != i)]


def detect_content(path, ffmpeg, meta, hint=None):
    """Где в исходнике сама съёмка: (w, h, x, y) в пикселях показа для
    фильтра crop — или None (обрезать нечего / не понять). По краю — на
    одну клетку внутрь: на границе поля и съёмки бывает серая полоса.
    `hint()` — подсказка модели (доли кадра), спрашивается только когда
    ровных полей нет: ею режется размытый фон и рамки."""
    sh, frames = _gray_frames(path, ffmpeg, meta)
    box = content_box(frames, PROBE_W, sh)
    if box is None and hint is not None:
        frame = hint()
        box = model_box(frames, PROBE_W, sh, frame) if frame else None
    if box is None:
        return None
    x1, y1, x2, y2 = box
    fx, fy = meta["w"] / PROBE_W, meta["h"] / sh
    inset_x = 1 if x1 > 0 or x2 < PROBE_W - 1 else 0
    left = int((x1 + inset_x) * fx)
    right = int((x2 + 1 - inset_x) * fx)
    top = int((y1 + 1) * fy)
    bottom = int(y2 * fy)
    w, h = (right - left) // 2 * 2, (bottom - top) // 2 * 2
    if w < 16 or h < 16:
        return None
    return w, h, left // 2 * 2, top // 2 * 2


def title_baselines(count, size, video_top, tpl):
    t = tpl["title"]
    pitch = round(size * t["line_height"])
    last = video_top - t["gap"]
    return [last - pitch * (count - 1 - i) for i in range(count)]


# -------------------------------------------------------------------- ffmpeg

def _run(cmd, timeout, cwd=None, step=""):
    # stdin закрыт всегда (и `-nostdin`): ffmpeg без него читает «клавиши» из
    # унаследованного stdin, а у службы телефона это труба от окна. 27.11
    # монтаж падал «ffmpeg не уложился в 5 мин» и на лёгких роликах.
    if (cmd and len(cmd) > 1 and "-nostdin" not in cmd
            and "ffmpeg" in os.path.basename(str(cmd[0])).lower()):
        cmd = [cmd[0], "-nostdin"] + list(cmd[1:])
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd,
                             stdin=subprocess.DEVNULL,
                             creationflags=LOW_PRIORITY | NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        said = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-2:]
        what = f" ({step})" if step else ""
        tail = f": {' / '.join(said)}" if said else ""
        limit = f"{timeout // 60} мин" if timeout >= 60 else f"{timeout} с"
        raise MontageError(f"ffmpeg завис{what} — не уложился в {limit}{tail}") from e
    except OSError as e:
        raise MontageError(f"ffmpeg не запустился: {e}") from e
    return res


def _probe_ffmpeg(path, ffmpeg):
    """То же, что `probe`, но по выводу самого ffmpeg — когда ffprobe нет.

    26.11 монтаж на этом ПК не начался: ffmpeg был, ffprobe — нет, программа
    пошла качать полный ffmpeg (100 МБ), а связи в ту минуту не было. Всё, что
    нужно монтажу (размер, поворот, форма пикселя, длина, звук), ffmpeg и так
    печатает в шапке `ffmpeg -i`."""
    res = _run([ffmpeg, "-hide_banner", "-nostdin", "-i", path], 120)
    text = res.stderr.decode("utf-8", "replace")
    video = re.search(r"Stream #\S+.*?: Video: .*", text)
    if not video:
        raise MontageError("в файле нет видео")
    size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", video.group(0))
    if not size:
        raise MontageError("не понял размер кадра ролика")
    w, h = int(size.group(1)), int(size.group(2))
    sar = re.search(r"\[SAR (\d+):(\d+)", video.group(0))
    if sar and int(sar.group(1)) and int(sar.group(2)):
        w = round(w * int(sar.group(1)) / int(sar.group(2)))
    turn = re.search(r"rotation of (-?[\d.]+) degrees|rotate\s*:\s*(-?\d+)", text)
    rotation = int(float(turn.group(1) or turn.group(2))) if turn else 0
    if abs(rotation) % 180 == 90:
        w, h = h, w
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    duration = (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else 0.0
    return {"w": w, "h": h, "duration": duration, "audio": bool(re.search(r"Stream #\S+.*?: Audio:", text))}


def probe(path, ffprobe, ffmpeg=None):
    """Ширина и высота КАК ПОКАЗЫВАЕТСЯ (с поворотом и формой пикселя),
    длительность и есть ли звук. Нет ffprobe — по выводу ffmpeg."""
    if not ffprobe or not os.path.exists(ffprobe):
        if not ffmpeg:
            raise MontageError("нет ни ffprobe, ни ffmpeg — не понять, что за ролик")
        return _probe_ffmpeg(path, ffmpeg)
    res = _run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path], 120)
    try:
        data = json.loads(res.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise MontageError("в файле нет видео")
    w, h = int(video.get("width") or 0), int(video.get("height") or 0)
    sar = str(video.get("sample_aspect_ratio") or "1:1")
    m = re.fullmatch(r"(\d+):(\d+)", sar)
    if m and int(m.group(1)) and int(m.group(2)):
        w = round(w * int(m.group(1)) / int(m.group(2)))
    rotation = 0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            rotation = int(float(side["rotation"]))
    rotation = rotation or int(float((video.get("tags") or {}).get("rotate") or 0))
    if abs(rotation) % 180 == 90:
        w, h = h, w
    duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    if not w or not h:
        raise MontageError("не понял размер кадра ролика")
    return {"w": w, "h": h, "duration": duration,
            "audio": any(s.get("codec_type") == "audio" for s in streams)}


SHOTS = 8                         # кадров ролика для модели — каждый отдельной картинкой (6 на пробе 03.12 пропустили Путина)
SHOT_SIDE = 1920                  # длинная сторона кадра не больше: это и есть полный размер
BOARD_FRAME_SEC = 40              # на один кадр
BOARD_TOTAL_SEC = 180             # на все кадры


class Shot(bytes):
    """Кадр PNG для модели и `at` — его секунда в ролике (по ней рамки кадра
    относятся к своей сцене)."""
    at = None


def shots(path, ffmpeg, meta):
    """Кадры всего ролика для модели: до SHOTS картинок PNG по порядку,
    равномерно по длине, каждая в полном размере исходника.

    Прежде была раскадровка — 16 кадров по 360 точек одной сеткой 4x4. Лиц
    на ней не узнать, и модель городила сюжет по мелким картинкам (#17,
    02.12: «OJO CLÍNICO DE SERIE» про ролик с Путиным, охраной и голубем, а
    веб-чат DeepSeek по ОДНОМУ крупному кадру понял всё). Кадры теперь идут
    одним сообщением, но отдельными картинками (`vision.ask` со списком).

    Кадры — по одному, быстрым переходом к месту (`-ss` до `-i`), а не
    фильтром fps по всему ролику: тот декодировал ролик целиком, и 27.11
    падал «ffmpeg не уложился в 5 мин» — и монтаж вместе с ним. Не снялось
    ничего — пустой список: текст тогда пишется по подписи."""
    duration = meta.get("duration") or 0
    w, h = meta.get("w") or 0, meta.get("h") or 0
    k = min(1.0, SHOT_SIDE / max(w, h)) if w and h else 1.0
    size = (f"scale={max(2, int(w * k) // 2 * 2)}:{max(2, int(h * k) // 2 * 2)},setsar=1"
            if w and h else "setsar=1")
    times = [duration * (i + 0.5) / SHOTS for i in range(SHOTS)] if duration > 1 else [0.0]
    out, deadline = [], time.time() + BOARD_TOTAL_SEC
    for at in times:
        if time.time() > deadline:
            break
        try:
            res = _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path,
                        "-frames:v", "1", "-an", "-vf", size, "-f", "image2pipe", "-c:v", "png", "-"],
                       BOARD_FRAME_SEC, step="кадр для модели")
        except MontageError:
            continue
        if res.stdout[:4] == b"\x89PNG":
            png = Shot(res.stdout)
            png.at = round(at, 3)
            out.append(png)
    return out


# --------------------------------------------------------- речь и субтитры
#
# 04.12: субтитры на языке канала («Испанские сабы»). Речь распознаёт сам
# ffmpeg: в сборке gyan.dev, вшитой в программу, есть фильтр whisper
# (whisper.cpp) — нужна только модель, она качается один раз в tools\whisper
# с проверкой контрольной суммы. Модель — large-v3-turbo: на пробе 04.12 small
# писал «певные бутылки» и терял фразы по-русски. VAD (Silero) у фильтра есть,
# но с ним разбор в 10–20 раз дольше (3,5 мин на 84 с) — мусор с музыки
# отсекаем сами (повторы, «субтитры сделал…») и руками переводчика. Перевод —
# модель текста, фраза к фразе, с тем, что известно о ролике: имена — как на
# экране, а не как их услышало распознавание («Alice Wong» при титре «Alice Huang»).

WHISPER_DIR = os.path.join(config.BASE, "tools", "whisper")
_HF = "https://huggingface.co/"
SPEECH_MODELS = (      # имя, откуда, размер, sha256
    ("ggml-large-v3-turbo-q5_0.bin", _HF + "ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin",
     574041195, "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2"),
)
SPEECH_QUEUE = 20      # секунд звука за проход whisper: длиннее — точнее текст
SPEECH_LINE = 40       # знаков во фразе распознавания: короче — точнее время на экране
SPEECH_FACTS = 3000    # знаков речи в разбор ролика
SUBS_BATCH = 60        # фраз в одном вопросе о переводе
NOT_VOICE = ("song", "none")   # разбор кадров: звучит не речь — субтитров нет (04.12: слова песни под нарезкой)
NOT_SPEECH = re.compile(r"^[\W_]*$|^\s*[\[(*♪♫《「『].*[\])*♪♫》」』]\s*$")   # «♪», «[Music]», «(музыка)», «《新鮮》»
# Что whisper «слышит» в музыке и тишине — подписи из своих учебных субтитров.
HALLUCINATED = re.compile(r"字幕|subtit|субтитр|спасибо за просмотр|продолжение следует|"
                          r"thanks? (you )?for watching|подпишитесь|amara\.org", re.I)
SPEECH_LINE_RE = re.compile(r'^\s*\{\s*"start"\s*:\s*(\d+)\s*,\s*"end"\s*:\s*(\d+)\s*,\s*"text"\s*:\s*"(.*)"\s*\}\s*$')
_MODELS_LOCK = threading.Lock()


def speech_models(say=None):
    """Пути к моделям whisper. Нет на диске — скачать (один раз, ~0,6 ГБ)."""
    import linkfetch

    with _MODELS_LOCK:
        paths = []
        for name, url, size, sha in SPEECH_MODELS:
            path = os.path.join(WHISPER_DIR, name)
            paths.append(path)
            if os.path.isfile(path) and os.path.getsize(path) == size:
                continue
            os.makedirs(WHISPER_DIR, exist_ok=True)
            if say and size > 50 * 1024 * 1024:
                say(f"⬇️ Скачиваю модель распознавания речи для субтитров "
                    f"({size / 1024 ** 3:.1f} ГБ) — это один раз.".replace(".", ",", 1))
            part = path + ".part"
            try:
                if linkfetch._download_file(url, part, timeout=120) != sha:
                    raise MontageError(f"модель {name} скачалась битой: контрольная сумма не сошлась")
                os.replace(part, path)
            except MontageError:
                raise
            except Exception as e:                   # сеть, диск, обрыв посреди файла
                raise MontageError(f"модель распознавания речи не скачал: {e}") from e
            finally:
                try:
                    os.remove(part)
                except OSError:
                    pass
        return paths


def _filter_path(path, cwd):
    """Путь в параметр фильтра ffmpeg: относительный и через «/» — без «C:»,
    двоеточие которого пришлось бы экранировать в два слоя."""
    try:
        return os.path.relpath(path, cwd).replace("\\", "/")
    except ValueError:                               # другой диск
        return "'" + path.replace("\\", "/").replace(":", "\\:") + "'"


def transcribe(path, ffmpeg, meta, work, say=None):
    """Речь ролика: [[начало, конец, текст], ...] (секунды), речи нет — []."""
    if not meta.get("audio"):
        return []
    model = speech_models(say)[0]
    out = os.path.join(work, "speech.json")
    res = None
    # Видеокарта — в 4–5 раз быстрее (10 с против 48 на 38 с речи); не
    # завелась на чужом ПК — тот же разбор на процессоре.
    for gpu in ("true", "false"):
        try:
            os.remove(out)
        except OSError:
            pass
        whisper = (f"whisper=model={_filter_path(model, work)}:language=auto"
                   f":queue={SPEECH_QUEUE}:max_len={SPEECH_LINE}:use_gpu={gpu}"
                   f":format=json:destination=speech.json")
        res = _run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path,
                    "-map", "0:a:0", "-vn", "-af", "aresample=16000," + whisper, "-f", "null", "-"],
                   max(600, int(meta["duration"] * 6)), cwd=work, step="распознавание речи")
        if res.returncode == 0:
            break
    if res.returncode != 0:
        tail = res.stderr.decode("utf-8", "replace").strip().splitlines()[-2:]
        raise MontageError("речь не распознал: " + (" / ".join(tail) or f"код {res.returncode}"))
    if not os.path.exists(out):
        return []                                    # ни одной фразы
    segs, last = [], ""
    with open(out, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                # Фильтр не экранирует кавычки в тексте: «"text":""和其他人""»
                # (проба 04.12) — такую строку разбираем сами.
                m = SPEECH_LINE_RE.match(line)
                if not m:
                    continue
                d = {"start": int(m[1]), "end": int(m[2]), "text": m[3]}
            if not isinstance(d, dict):
                continue
            text = " ".join(str(d.get("text") or "").split()).strip('"').strip()
            # Зацикливание whisper на музыке: одна и та же фраза подряд
            # («《新鮮》» ×40 на пробе 04.12) — речь так не звучит.
            same, last = text.lower() == last, text.lower()
            if not text or NOT_SPEECH.match(text) or same or HALLUCINATED.search(text):
                continue
            start, end = float(d.get("start") or 0) / 1000, float(d.get("end") or 0) / 1000
            start = max(start, segs[-1][1]) if segs else max(0.0, start)
            if segs and end - start < 0.1:   # хвост на стыке проходов (39.99–39.99) — к прошлой фразе
                segs[-1][2] += " " + text
            else:
                segs.append([round(start, 2), round(max(end, start + 0.5), 2), text])
    # Зацикливание внутри фраз: «Это очень важный, очень важный, очень / важный,
    # очень важный» на музыке вместо речи Путина (проба 04.12) — обе фразы вон.
    loop = {i for i, s in enumerate(segs) if _looped(s[2])}
    for i in range(len(segs) - 1):                 # круг через стык двух фраз
        if i not in loop and i + 1 not in loop and _looped(segs[i][2] + " " + segs[i + 1][2]):
            loop |= {i, i + 1}
    return [s for i, s in enumerate(segs) if i not in loop]


def _looped(text, times=3):
    """Одни и те же 2–4 слова подряд `times` раз — так whisper «поёт» по кругу.
    Одно слово — от пяти раз («Один, один, один, один, один», 04.12): «No, no,
    no» и «muy, muy» — живая речь."""
    words = re.findall(r"\w+", text.lower())
    if any(len(set(words[i:i + 5])) == 1 for i in range(len(words) - 4)):
        return True
    for n in (2, 3, 4):
        for i in range(len(words) - n * times + 1):
            if all(words[i:i + n] == words[i + k * n:i + (k + 1) * n] for k in range(1, times)):
                return True
    return False


def speech_text(segs):
    """Речь одной строкой — в разбор ролика."""
    text = " ".join(s[2] for s in segs or [])
    return text if len(text) <= SPEECH_FACTS else text[:SPEECH_FACTS].rsplit(" ", 1)[0] + " …"


SUBS_ASK = """Это субтитры ролика: речь распознана автоматически, по фразам, в именах и редких словах бывают ошибки.
Что известно о ролике:
{facts}

Переведи каждую фразу на язык: {language}. Это субтитры: коротко, живым разговорным языком, смысл важнее дословности; вопросы, обращения и интонацию сохрани. Фразы — куски одной речи, предложение может переходить из фразы в фразу: переводи по смыслу всей речи, но раскладывай перевод по тем же фразам, чтобы текст шёл в такт голосу. Имена и названия пиши так, как в надписях на экране и в разборе выше, а не как их услышало распознавание: имя в речи похоже по звучанию на имя из надписей — значит, это оно, пиши как в надписи. Фраза уже на этом языке — только поправь ошибки распознавания. Оборванную фразу переводи тоже обрывом, не дописывай. Распознавание ошибается на музыке и шуме: фраза явно не речь из ролика (бессмыслица, одно слово по кругу, подпись чьих-то субтитров) — верни для неё пустую строку "".
Фразы по порядку:
{lines}
Ответ — только JSON: {{"lines": ["...", ...]}} — ровно {count} строк, по одной на каждую фразу, в том же порядке."""


def translate_subs(segs, tpl, facts=""):
    """Фразы речи — на язык канала: [[начало, конец, текст], ...]."""
    import vision

    language = tpl.get("texts", {}).get("language", "español")
    out = []
    for at in range(0, len(segs), SUBS_BATCH):
        part = segs[at:at + SUBS_BATCH]
        prompt = SUBS_ASK.format(facts=facts or "—", language=language, count=len(part),
                                 lines=json.dumps([s[2] for s in part], ensure_ascii=False, indent=0))
        extra, lines, why = "", None, ""
        for attempt in (1, 2):
            data, why = _model_json(lambda: vision.ask_text(prompt + extra, 4000, 0.3, 120), (0, 20))
            lines = data.get("lines") if data else None
            if isinstance(lines, list) and len(lines) == len(part):
                break
            got = len(lines) if isinstance(lines, list) else 0
            why = why or f"{got} строк вместо {len(part)}"
            extra = f"\n\nВ прошлом ответе было {got} строк, а фраз {len(part)}: нужна строка на каждую."
            lines = None
        if lines is None:
            raise MontageError(f"субтитры не перевёл ({why})")
        out += [[s[0], s[1], " ".join(str(t).split())] for s, t in zip(part, lines) if str(t).strip()]
    return out


def sub_pieces(subs, font, size, width, max_lines=2, glue=()):
    """Фразы — в куски для экрана: [(начало, конец, [строки])]. Кусок — не
    больше `max_lines` строк; длинная фраза делится на РАВНЫЕ куски (а не
    полный и хвостик из одного слова), время — по доле знаков."""
    out = []
    for start, end, text in subs or []:
        words = text.split()
        if not words:
            continue
        count, cur = 1, []
        for w in words:                                # сколько кусков нужно жадно
            if cur and len(_wrap(cur + [w], font, size, width, glue)) > max_lines:
                count, cur = count + 1, [w]
            else:
                cur.append(w)
        pieces = []
        while True:
            pieces, cur, total = [], [], len(" ".join(words))
            goal = total / count
            for w in words:
                if cur and len(" ".join(cur + [w])) > goal * 1.15 and len(pieces) < count - 1:
                    pieces.append(cur)
                    cur = []
                cur.append(w)
            pieces.append(cur)
            if all(len(_wrap(p, font, size, width, glue)) <= max_lines for p in pieces):
                break
            count += 1
        chars = [len(" ".join(p)) for p in pieces]
        t = start
        for p, n in zip(pieces, chars):
            d = (end - start) * n / sum(chars)
            out.append((round(t, 2), round(t + d, 2), _even(p, font, size, width, glue)))
            t += d
    return out


def _even(words, font, size, width, glue):
    """Две строки субтитра — примерно равные, а не полная и огрызок:
    «…Wong, Alice / Wong, sin supervisión» → «…Wong, / Alice Wong, sin…».
    Перенос после запятой и точки — охотнее, предлог в конце строки — нет."""
    lines = _wrap(words, font, size, width, glue)
    if len(lines) != 2:
        return lines
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        wa, wb = font.width(a, size), font.width(b, size)
        if max(wa, wb) > width:
            continue
        cost = max(wa, wb) - (size * 2 if a[-1] in ",.;:!?" else 0) \
            + (size * 3 if words[i - 1].lower().strip(",.:;") in glue else 0)
        if best is None or cost < best[0]:
            best = (cost, [a, b])
    return best[1] if best else lines


def _color(value):
    return "0x" + str(value).lstrip("#").upper()


def render(src, title, tpl, out, tools, meta=None, cap_mb=None, hint=None, marks=None, subs=None):
    """Смонтировать ролик по шаблону в `out` (mp4, H.264 + AAC).

    Всё, что рисуется, кладётся в рабочую папку рядом с `out` и зовётся
    относительными именами: в фильтрах ffmpeg двоеточие пути Windows («C:»)
    пришлось бы экранировать в два слоя, а текст заголовка идёт файлом
    (`textfile`, без разбора `%`), чтобы кавычки и запятые не ломали фильтр.

    `hint()` — где съёмка по мнению модели (`detect_content`); `marks()` —
    где на кадрах наложенный текст и лица (`marks_hint`): текст у края
    срезается, высокий ролик встаёт так, чтобы лица были между плашками, а
    текст — под ними. `subs` — субтитры [[начало, конец, текст], ...]: под
    роликом, если там хватает места до подписи канала, иначе — на нижней
    части ролика."""
    ffmpeg, ffprobe = tools
    meta = meta or probe(src, ffprobe, ffmpeg)
    width, height = tpl["size"]
    fps = int(tpl.get("fps", 30))
    try:
        crop = (detect_content(src, ffmpeg, meta, hint)
                if tpl["video"].get("crop_bars", True) else None)
    except MontageError:
        crop = None                 # поля не нашлись — монтируем без обрезки, а не падаем
    seen = marks() if marks is not None else None
    overlay = faces = []
    part = 1.0
    trim = (0.0, 0.0, False)
    if seen:
        # Каждая рамка — с одного кадра: на виду текста в среднем на кадр.
        part = 1 / max(1, int(seen.get("frames") or 1))
        share = [[*t[:4], t[4] if len(t) > 4 else 1.0] for t in seen.get("text") or []]
        overlay = in_crop(share, meta, crop)
        faces = in_crop(seen.get("faces") or [], meta, crop)
        # Полосу с текстом режем только у невысокого ролика: высокий и так
        # заходит под плашки, а срез сдвигал картинку вниз и резал головы
        # (проба 03.12, Наполеон) — там текст прячет `place_marks`.
        cw, ch = (crop[0], crop[1]) if crop else (meta["w"], meta["h"])
        if fit_video(cw, ch, tpl)[1] <= tpl["video"]["max_height"]:
            trim = text_trim(overlay, faces)
        if trim[0] or trim[1]:
            cw, ch, cx, cy = crop if crop else (meta["w"], meta["h"], 0, 0)
            cut_t, cut_b = int(ch * trim[0]) // 2 * 2, int(ch * trim[1]) // 2 * 2
            crop = (cw, (ch - cut_t - cut_b) // 2 * 2, cx, cy + cut_t)
            overlay = in_crop(share, meta, crop)
            faces = in_crop(seen.get("faces") or [], meta, crop)
            overlay = [t for t in overlay if t[3] - t[1] > 0.01]     # полоса от срезанного — не текст
    # Лица и главное по кадрам — со временем кадра: для места в каждой сцене.
    # Главное — только в кадре без лиц: где люди, окно держат лица (подкаст
    # 04.12: «главное» — человек со столом — поднимало ролик, и из-под плашки
    # вылезали чужие субтитры).
    by_frame = []
    for f in (seen or {}).get("by_frame") or []:
        try:
            people = in_crop(f.get("faces") or [], meta, crop)
            main = in_crop([f["main"]], meta, crop) if f.get("main") and not people else []
            by_frame.append({"at": float(f["at"]), "faces": people, "main": main[0] if main else ()})
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    mains = [f["main"] for f in by_frame if f["main"]]
    cw, ch = (crop[0], crop[1]) if crop else (meta["w"], meta["h"])
    vw, vh, vx, vy = fit_video(cw, ch, tpl)
    size, lines = layout_title(title, tpl)
    work = out + ".parts"
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    t, badge = tpl["title"], tpl.get("badge") or {}
    fonts = {}

    def font_file(name):
        if name not in fonts:
            fonts[name] = f"f{len(fonts)}.ttf"
            shutil.copyfile(os.path.join(tpl["dir"], name), os.path.join(work, fonts[name]))
        return fonts[name]

    texts = []

    def draw(text, font, fsize, color, x, y):
        name = f"t{len(texts)}.txt"
        with open(os.path.join(work, name), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        texts.append(f"drawtext=fontfile={font_file(font)}:textfile={name}:expansion=none:"
                     f"fontsize={fsize}:fontcolor={_color(color)}:x={x}:y={y}:y_align=baseline")

    accent = hook_lines(title, size, lines, tpl) if (t.get("accent") == "first_line"
                                                     and len(lines) > 1) else 0
    bases = title_baselines(len(lines), size, title_top(vh, vy, tpl), tpl)
    for i, (line, base) in enumerate(zip(lines, bases)):
        color = t["accent_color"] if i < accent else t["color"]
        draw(line, t["font"], size, color, "(w-text_w)/2", base)
    for line, base in zip(badge.get("lines", []), badge.get("baselines", [])):
        draw(line, badge["font"], badge["size"], badge["color"], badge["x"], base)

    # Плашки: ролик во всю ширину бывает выше места между заголовком и
    # подписью канала. Тогда верх кадра до низа заголовка и низ от подписи
    # канала закрываются цветом фона: текст читается, а чужой текст вверху и
    # внизу исходника (его заголовок, ник, субтитры) уходит под плашку. Узкая
    # полоса только под строками выглядела бы зеброй и чужой текст выше
    # заголовка оставляла бы на виду (проверено на пробном ролике 25.11).
    plates = []
    pad = round(size * 0.6)
    regions = [(0, bases[-1] + round(size * 0.3) + pad)] if bases else []
    if badge:
        tops = [base - badge["size"] for base in badge.get("baselines", [])]
        bottoms = [base + round(badge["size"] * 0.3) for base in badge.get("baselines", [])]
        if badge.get("image"):
            half = badge["image_size"] // 2
            tops.append(badge["image_center_y"] - half)
            bottoms.append(badge["image_center_y"] + half)
        if tops:
            bpad = round(badge["size"] * 0.8)
            regions.append((min(tops) - bpad, height))
    # Высокий ролик: лица — между плашками, чужой текст — под ними (29.11, 03.12),
    # и в каждой сцене своё место — по её лицам и главному (04.12, голубь).
    shifted = False
    has_floor = bool(badge) and len(regions) > (1 if bases else 0)     # плашка подписи канала
    window = (bases[-1] + round(size * 0.3) + pad if bases else 0,
              regions[-1][0] if has_floor else height)
    # Невысокий ролик стоит целиком между плашками: что не срезалось — на виду.
    left = sum((t[3] - t[1]) * vh * (t[2] - t[0]) * part for t in overlay)
    blocked, hit = trim[2] and left > 0, False
    scenes = [(0.0, vy, (0, 0))]        # (с какой секунды, y ролика, рост плашек сверху и снизу)
    if (seen and (overlay or faces or mains) and vh > tpl["video"]["max_height"]
            and window[1] - window[0] > 200):
        placed = place_marks(vy, vh, overlay, faces, *window, part=part, mains=mains)
        layout = [(0.0, placed)]
        if len(by_frame) > 1:
            cuts = scene_cuts(src, ffmpeg, meta, crop)
            if cuts:
                layout = place_scenes(cuts, by_frame, vy, vh, overlay, *window, part, placed)
        shifted = any(p["y"] != vy for _, p in layout)
        scenes = [(a, p["y"], p["grow"]) for a, p in layout]
        vy = scenes[0][1]
        # По сценам — худшее: сколько текста на виду, лицо под плашкой.
        left = max(p["left"] for _, p in layout)
        hit = any(p["hit"] for _, p in layout)
        blocked = any(p["blocked"] for _, p in layout) or (trim[2] and left > 0)
    floor = height
    for i, (start, y, (g_t, g_b)) in enumerate(scenes):
        # Сцен несколько — у каждой свои плашки, только в её время.
        when = ""
        if len(scenes) > 1:
            when = f"gte(t,{start:.3f})" + (f"*lt(t,{scenes[i + 1][0]:.3f})" if i + 1 < len(scenes) else "")
            when = f":enable='{when}'"
        regs = list(regions)
        if bases:
            regs[0] = (regs[0][0], regs[0][1] + g_t)
        if has_floor:
            regs[-1] = (regs[-1][0] - g_b, regs[-1][1])
            floor = min(floor, regs[-1][0])
        for top, bottom in regs:
            top, bottom = max(0, top), min(height, bottom)
            if bottom > top and top < y + vh and bottom > y:      # ролик под текстом
                plates.append(f"drawbox=x=0:y={top}:w={width}:h={bottom - top}:"
                              f"color={_color(tpl.get('background', '#000000'))}:t=fill{when}")
    ypos = str(scenes[-1][1])           # y ролика по времени: на склейке — место новой сцены
    for i in range(len(scenes) - 2, -1, -1):
        ypos = f"if(lt(t,{scenes[i + 1][0]:.3f}),{scenes[i][1]},{ypos})"
    ypos = f"'{ypos}'" if len(scenes) > 1 else ypos

    # Субтитры (04.12): под роликом, если до подписи канала хватает места на
    # все строки, — так они не закрывают съёмку; иначе — на нижней части
    # видимого ролика, строки растут вверх от его низа.
    st, pieces, sub_at = tpl.get("subtitles") or {}, [], ""
    if subs and st.get("font"):
        sfont = Font.get(os.path.join(tpl["dir"], st["font"]))
        ssize, most = int(st.get("size", 56)), int(st.get("max_lines", 2))
        step = round(ssize * float(st.get("line_height", 1.2)))
        pieces = sub_pieces(subs, sfont, ssize, int(st.get("max_width", 940)), most,
                            tuple(t.get("glue", ())))
        margin = round(ssize * 0.35)
        shown = min(min(y + vh, floor) for _, y, _ in scenes)     # низ видимой части ролика
        below = shown + margin
        need = (most - 1) * step + round(ssize * 1.05)     # все строки с хвостами букв
        sub_at = "под видео" if floor - below - margin // 2 >= need else "на видео"
        for a, b, rows in pieces:
            if sub_at == "под видео":
                lines_y = [below + round(ssize * 0.8) + i * step for i in range(len(rows))]
            else:
                last = shown - margin - round(ssize * 0.25)
                lines_y = [last - (len(rows) - 1 - i) * step for i in range(len(rows))]
            for row, base in zip(rows, lines_y):
                name = f"t{len(texts)}.txt"
                with open(os.path.join(work, name), "w", encoding="utf-8", newline="") as f:
                    f.write(row)
                texts.append(
                    f"drawtext=fontfile={font_file(st['font'])}:textfile={name}:expansion=none:"
                    f"fontsize={ssize}:fontcolor={_color(st.get('color', '#FFFFFF'))}:"
                    f"borderw={int(st.get('outline', 5))}:"
                    f"bordercolor={_color(st.get('outline_color', '#000000'))}:"
                    f"x=(w-text_w)/2:y={base}:y_align=baseline:"
                    f"enable='between(t,{a:.2f},{b:.2f})'")

    src_chain = (f"scale={meta['w']}:{meta['h']}:flags=lanczos,setsar=1,"
                 f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}," if crop else "")
    graph = [f"color=c={_color(tpl.get('background', '#000000'))}:s={width}x{height}:r={fps}[bg]",
             f"[0:v]{src_chain}scale={vw}:{vh}:flags=lanczos,setsar=1,fps={fps}[v]",
             f"[bg][v]overlay=x={vx}:y={ypos}:shortest=1" + "".join("," + p for p in plates) + "[s0]"]
    inputs = ["-i", src]
    last = "s0"
    if badge.get("image"):
        shutil.copyfile(os.path.join(tpl["dir"], badge["image"]), os.path.join(work, "badge.png"))
        inputs += ["-loop", "1", "-framerate", str(fps), "-i", "badge.png"]
        side = badge["image_size"]
        graph += [f"[1:v]scale={side}:{side}:flags=lanczos[b]",
                  f"[s0][b]overlay={badge['image_x']}:{badge['image_center_y'] - side // 2}"
                  f":shortest=1[s1]"]
        last = "s1"
    graph.append(f"[{last}]" + ",".join(texts or ["null"]) + "[out]")
    # Граф — аргументом, а не файлом: `-filter_complex_script` в ffmpeg 8
    # убрали, а `-/filter_complex` нет в старых. Оболочки между нами и ffmpeg
    # нет, так что экранировать нечего.

    rate = []
    if cap_mb and meta["duration"] > 0:
        # Под облако Telegram (50 МБ): потолок битрейта по длине ролика.
        kbps = int(cap_mb * 8 * 1024 * 0.92 / meta["duration"]) - 160
        if kbps < 6000:
            rate = ["-maxrate", f"{max(kbps, 600)}k", "-bufsize", f"{max(kbps, 600) * 2}k"]
    cmd = ([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"] + inputs
           # Главы и метаданные исходника не переносим: ffmpeg иначе кладёт
           # главы отдельной текстовой дорожкой (живьём 25.11 на образце mp4),
           # а в публикацию не должно уйти ничего из чужого файла.
           + ["-filter_complex", ";".join(graph), "-map", "[out]", "-map", "0:a:0?",
              "-map_chapters", "-1", "-map_metadata", "-1", "-dn", "-sn",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
              "-profile:v", "high", "-r", str(fps)] + rate
           + ["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-shortest",
              os.path.abspath(out)])
    res = _run(cmd, max(600, int(meta["duration"] * 30)), cwd=work, step="рендер")
    if res.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) < 1024:
        tail = res.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise MontageError("ffmpeg не смонтировал: " + (" / ".join(tail) or f"код {res.returncode}"))
    shutil.rmtree(work, ignore_errors=True)
    return {"size": size, "lines": lines, "video": (vw, vh, vx, vy), "meta": meta,
            "crop": crop, "plates": len(plates), "shifted": shifted, "trim": trim[:2],
            "text_left": round(left, 1), "blocked": blocked, "face_hit": hit,
            "subs": len(pieces), "subs_at": sub_at, "scenes": len(scenes)}


def layout_note(info):
    """Пометка в «✅ готово», если чужой текст на видео закрыть не вышло."""
    if not info or info.get("text_left", 0) < 20:    # ник или значок в углу — не в счёт
        return ""
    why = ("мешало лицо, его не закрываю" if info.get("blocked")
           else "он поверх самой съёмки")
    return f"⚠️ Чужой текст на видео закрыл не весь — {why}."


# ------------------------------------------------------------------- тексты

# Тексты пишутся в два шага (27.11): сначала модель разбирает раскадровку
# всего ролика («что это, кто, в чём идея»), потом по разбору и подписи
# автора пишет заголовок и описание. В один шаг по кадру она описывала
# картинку («Си Цзиньпин и самолёт»), а не смысл ролика.
#
# 03.12: вместо сетки 4x4 — кадры отдельными картинками в полный размер
# (`shots`), кто в кадре — отдельным вопросом (`who_hint`), и запрет
# досочинять сюжет: по мелкой сетке модель связывала кадры выдуманной
# историей (#17 «OJO CLÍNICO DE SERIE»).
LOOK = """Перед тобой {count} кадров одного ролика — каждый отдельной картинкой, по порядку от начала до конца.
{people}{source}
Разбери ролик целиком: что на кадрах и в чём его идея. Опирайся на то, что видно, и на подпись: не придумывай событий и связей между кадрами, которых не видно. Ответь по-русски, только JSON:
{{"kind": "новость | речь | нарезка/сравнение | юмор | другое",
  "people": ["кого узнал и по чему"],
  "on_screen": "текст на кадрах, если есть (ники и водяные знаки авторов не нужны)",
  "story": "что происходит от начала до конца, 2–3 фразы",
  "theme": "о чём ролик одной фразой — его идея, а не перечень кадров",
  "striking": "самое цепляющее в ролике",
  "voice": "что звучит, судя по распознанному тексту и кадрам: speech — люди говорят (в кадре или за кадром: интервью, речь, диалог, рассказ) | song — песня или музыка со словами (слова не относятся к тому, что видно, повторы, рифма, ролик-нарезка под трек) | none — речь не распознана или текст не похож ни на то, ни на другое",
  "sure": "high | low — low, только если не понял, что показано на кадрах (о скрытом смысле и о том, как звук связан с кадрами, не гадай)",
  "unclear": "что осталось непонятным, или пусто"}}"""

WRITE = """Ты редактор канала «{channel}». Пишешь на языке: {language}.
О канале: {about}
Мы публикуем у себя чужой ролик со своим оформлением: сверху на видео — заголовок, под постом — описание.

Что в ролике:
{facts}
{user_title}{rejected}
{taste}{rules}
Нужно:
1. title — заголовок поверх видео. Не констатация факта («X сделал Y», «X и Y на одном экране»), а образ или обобщение, которое схватывает идею ролика: игра слов, метафора, контраст, неожиданный угол, чуть с юмором — чтобы хотелось досмотреть. Интрига конкретная: не «не то, чем кажется» и не «никто не ожидал». По смыслу — правда, без выдуманных подробностей. Строго не длиннее {title_chars} знаков, обычными буквами (капсом на видео сделаем сами), без эмодзи, кавычек, хэштегов и точки в конце. {title_rule} Знак | — только место переноса строки на видео: без него заголовок читается правильной фразой. Примеры стиля канала (стиль, не темы):
{examples}
Сначала придумай 5 вариантов (variants), потом выбери лучший (title): самый образный, точный по смыслу и короткий.
{emoji}2. caption — описание поста: {caption_style} Не длиннее {caption_chars} знаков, без хэштегов. Примеры:
{caption_examples}
3. hashtags — {hashtags}
4. title_ru и caption_ru — перевод title и caption на русский (для проверки, в пост не идёт).
Без ссылок, @упоминаний и призывов подписаться.

Ответ — только JSON: {{"variants": ["..."], "title": "...", "title_emoji": "...", "caption": "...", "hashtags": ["#..."], "title_ru": "...", "caption_ru": "..."}}"""

# Переделка кнопкой под «✅ готово» (27.11): что не зашло и что оставить.
REDO_TEXT = {
    "all": "Прошлый вариант человеку не зашёл — напиши заметно по-другому: другой образ, другая "
           "мысль, другое построение фразы. Прошлый: «{title}» / «{caption}»\n",
    "title": "Описание уже есть, его не меняем: «{caption}». Нужен только новый заголовок к нему "
             "(caption верни пустым). Прошлый заголовок человеку не зашёл: «{title}» — придумай с "
             "нуля, а не замени в нём слово: другой образ и другое построение.\n",
    "caption": "Прошлое описание человеку не зашло — напиши заметно по-другому: другая мысль, другой "
               "крючок, другое начало и по-другому построенный вопрос в конце. Прошлое: «{caption}»\n",
}

CAPTION_STYLE = ("не пересказ ролика, а мысль вокруг него: наблюдение, обобщение, ирония, "
                 "второй смысл. 2–3 коротких предложения живым языком.")
MAX_VARIANTS = 3                  # другие заголовки — для старых кнопок «1. …» под «готово»

EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")


def _clean_title(text, font, upper=True):
    """Заголовок без эмодзи, кавычек, хэштегов и точки. На видео — капсом
    (`upper`), в тексте поста — обычными буквами, как написала модель."""
    text = EMOJI.sub("", str(text or ""))
    text = re.sub(r"#\w+", "", text)
    text = text.replace("«", "").replace("»", "").replace('"', "").replace("“", "").replace("”", "")
    text = re.sub(r"\s*\|\s*", " | ", text)
    text = re.sub(r"\s+", " ", text).strip().strip("|").strip().rstrip(".").strip()
    if upper:
        text = text.upper()
    return "".join(ch for ch in text if ch in " |" or font.has(ch))


def _utf16(text):
    return len(text.encode("utf-16-le")) // 2


MAX_TAGS = 5


def _clean_caption(text, limit, head="", max_tags=MAX_TAGS):
    """Текст поста: заголовок, описание и хэштеги — через пустую строку
    (просьба 2026-11-26: «пустыми строками отделить заголовок, описание и
    хэштеги, а он всё в одну кучу»). Хэштеги вынимаются из ответа модели, где
    бы она их ни поставила: хвост из хэштегов уходит вниз целиком, а тег
    посреди фразы («la #OTAN responde») остаётся в ней словом. `max_tags`=0 —
    без хэштегов совсем. Без ссылок и @упоминаний, в пределах `limit` знаков
    UTF-16 (так считает Threads — самый строгий из списка, 500); не влезает —
    укорачивается описание, заголовок и хэштеги остаются."""
    text = re.sub(r"https?://\S+", "", str(text or ""))
    # С пробелом перед ником: «la firma @autor, especialista» → «la firma, especialista».
    text = re.sub(r"[ \t]*(?<!\w)@[\w.]+", "", text)
    tags, seen = [], set()
    for tag in re.findall(r"#\w+", text):
        if tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    tags = " ".join(tags[:max_tags])
    tail = re.search(r"(?:\s*#\w+[,;]?)+[\s.]*$", text)
    body = text[:tail.start()] if tail else text
    body = re.sub(r"#(\w+)", r"\1", body)
    body = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in body.splitlines())
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    head = str(head or "").replace(" | ", " ").strip()
    room = limit - sum(_utf16(p) + 2 for p in (head, tags) if p)
    # Вопрос в конце поста (27.11: пост кончается вопросом к читателю) при
    # обрезке остаётся — сокращается то, что перед ним.
    ask, glue = "", ""
    if _utf16(body) > room and body.endswith("?") and "¿" in body:
        start = mark = body.rfind("¿")
        while start > 0 and (body[start - 1] in " \t\n" or EMOJI.match(body[start - 1])):
            start -= 1
        if 0 < start and _utf16(body[start:].strip()) < room // 2:
            glue = "\n" if "\n" in body[start:mark] else " "
            ask, body = body[start:].strip(), body[:start].rstrip()
            room -= _utf16(ask) + 1
    cut = body if room > 1 else ""
    while _utf16(cut) > room:
        ends = [m.end() for m in re.finditer(r"[.!?…](?=\s)", cut[:-1])]
        if ends:
            cut = cut[:ends[-1]]
            continue
        cut = cut[:room - 1]
        while _utf16(cut) > room - 1:              # эмодзи в UTF-16 — два знака
            cut = cut[:-1]
        cut = cut.rstrip() + "…"
    cut = cut.strip()
    if ask:
        cut = f"{cut}{glue}{ask}" if cut else ask
    return "\n\n".join(p for p in (head, cut, tags) if p)


def _model_json(ask, pauses):
    """Ответ модели JSON-объектом, с повторами через `pauses`: (dict, "") или
    (None, почему не вышло)."""
    import vision

    why = ""
    for pause in pauses:
        time.sleep(pause)
        try:
            answer = ask()
        except Exception as e:                       # VisionError, сеть, оплата (402)
            why = f"{type(e).__name__}: {e}"[:200]
            continue
        data = vision._json_from(answer or "") if answer else None
        if isinstance(data, dict):
            return data, ""
        why = "ответила не по форме"
    return None, why


def _plain(text):
    """Заголовок одной строкой: без знака переноса «|»."""
    return " ".join(re.sub(r"\s*\|\s*", " ", str(text or "")).split())


def _avoided(text, words):
    """Запрещённые обороты шаблона (`texts.avoid`), найденные в тексте."""
    return [w for w in words
            if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text, re.I)]


# ---------------------------------------------------------- память шаблона
#
# Просьба 2026-11-27: у каждого шаблона свой контекст описаний — о чём канал,
# что человек принял и что отверг. Принятое — «✅ Одобрить», текст, который
# вышел в публикацию, и заголовок, выбранный старой кнопкой; отвергнутое — то,
# что переделали кнопками «Заголовок», «Описание», «Всё заново». Правила канала
# (шаблон) память не трогает. Хранится до MEMORY_KEEP записей каждого
# вида, старые выпадают (скользящее окно — выбор человека: без выжимки);
# модель видит последние MEMORY_SHOW. Файл — в данных программы, а не в
# шаблоне: встроенный шаблон лежит внутри exe, и память общая на все телефоны.
MEMORY_DIR = os.path.join(config.BASE, "montage_memory")
MEMORY_KEEP = 30
MEMORY_SHOW = 5
_MEMORY_LOCK = threading.Lock()


def _memory_path(tpl_id):
    return os.path.join(MEMORY_DIR, re.sub(r"[^\w.-]", "_", str(tpl_id)) + ".json")


def memory(tpl_id):
    """{"about": "...", "accepted": [...], "rejected": [...]}; запись —
    {"title", "caption", "theme", "at"}, старые первыми."""
    try:
        with open(_memory_path(tpl_id), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    out = {"about": str(data.get("about") or "").strip()}
    for kind in ("accepted", "rejected"):
        items = data.get(kind) if isinstance(data.get(kind), list) else []
        out[kind] = [e for e in items if isinstance(e, dict) and e.get("title")]
    return out


def _memory_save(tpl_id, mem):
    os.makedirs(MEMORY_DIR, exist_ok=True)
    path = _memory_path(tpl_id)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def _post_parts(title, caption):
    """Заголовок обычными буквами и описание из текста поста (заголовок /
    описание / хэштеги через пустую строку). Первый абзац — заголовок, только
    если он и есть заголовок: в публикации его могли переписать или убрать."""
    parts = [p.strip() for p in str(caption or "").split("\n\n") if p.strip()]
    while parts and re.fullmatch(r"(#\w+[\s,;]*)+", parts[-1]):
        parts.pop()
    plain = _plain(title)
    if parts and _key(parts[0]) == _key(title):
        return parts[0], "\n".join(parts[1:])
    # Заголовок с видео — капсом; в память — обычными буквами (с эмодзи впереди
    # заглавная — первая буква, а не эмодзи).
    if plain.isupper():
        low = plain.lower()
        at = next((i for i, ch in enumerate(low) if ch.isalpha()), 0)
        plain = low[:at] + low[at:at + 1].upper() + low[at + 1:]
    return plain, "\n".join(parts)


def _key(title):
    """Заголовок для сравнения: без «|», эмодзи и регистра («👰 PUTIN ENTRE
    NOVIAS» в посте и «PUTIN | ENTRE NOVIAS» на видео — один заголовок)."""
    return _plain(EMOJI.sub("", str(title or ""))).lower()


def _head_rest(title, caption):
    """Первый абзац поста, если это заголовок, и всё остальное — описание с
    хэштегами, как есть."""
    caption = str(caption or "").strip()
    head, _, rest = caption.partition("\n\n")
    if _key(head) == _key(title):
        return head, rest.strip()
    return "", caption


def remember(tpl_id, kind, title, caption="", theme="", what="", own=""):
    """Записать принятое (`kind`="accepted") или отвергнутое ("rejected").
    `what`="caption" — не зашло только описание (заголовок к нему был хорош).
    `own`="title"/"caption" — это человек написал сам (кнопка «✍️»): для модели
    самый сильный образец.

    Та же запись в другом списке убирается: последнее слово человека. «Та
    же» — тот же заголовок и то же описание (или у одной из них описания нет):
    отвергнутое описание под заголовком, который потом приняли с другим
    описанием, остаётся в отвергнутом."""
    if not tpl_id or not _key(title):
        return
    head, body = _post_parts(title, caption)
    entry = {"title": head, "caption": body[:600], "theme": str(theme or "")[:200],
             "at": time.strftime("%Y-%m-%d")}
    if what:
        entry["what"] = what
    if own:
        entry["own"] = own
    key, text = _key(head), " ".join(entry["caption"].split())

    def same(e):
        other = " ".join(str(e.get("caption") or "").split())
        return _key(e["title"]) == key and (not text or not other or other == text)

    with _MEMORY_LOCK:
        mem = memory(tpl_id)
        twins = [e for e in mem[kind] if same(e)]
        if twins and not entry["caption"]:            # тот же заголовок без описания —
            entry["caption"] = twins[-1].get("caption", "")   # описание прежней записи
        for other in ("accepted", "rejected"):
            mem[other] = [e for e in mem[other] if not same(e)]
        mem[kind] = (mem[kind] + [entry])[-MEMORY_KEEP:]
        _memory_save(tpl_id, mem)


def set_about(tpl_id, about):
    """«О чём канал» из окна. Совпадает с описанием в шаблоне — не храним:
    правка шаблона тогда дойдёт и сюда."""
    about = str(about or "").strip()[:1500]
    try:
        if about == str(load_template(tpl_id)["texts"].get("about") or "").strip():
            about = ""
    except (MontageError, OSError, ValueError, KeyError):
        pass
    with _MEMORY_LOCK:
        mem = memory(tpl_id)
        if mem["about"] != about:
            mem["about"] = about
            _memory_save(tpl_id, mem)


def forget(tpl_id):
    """«Очистить память»: принятое и отвергнутое — прочь, «О чём канал» остаётся."""
    with _MEMORY_LOCK:
        mem = memory(tpl_id)
        mem["accepted"], mem["rejected"] = [], []
        _memory_save(tpl_id, mem)


def _taste(mem):
    """Память шаблона — в запрос модели: последние принятые и отвергнутые."""
    def line(e):
        text = f"- «{e['title']}»"
        if e.get("caption"):
            caption = " ".join(str(e["caption"]).split())[:300]
            text = (f"- описание к заголовку «{e['title']}»: {caption}" if e.get("what") == "caption"
                    else f"{text} — {caption}")
        if e.get("theme"):
            text += f" (ролик: {e['theme']})"
        if e.get("own"):
            text += (" — ЗАГОЛОВОК НАПИСАЛ САМ ЧЕЛОВЕК" if e["own"] == "title"
                     else " — ОПИСАНИЕ НАПИСАЛ САМ ЧЕЛОВЕК") + ": так он хочет, это главный ориентир"
        return text

    lines = []
    # Написанное самим человеком — в ориентир первым делом, даже если после
    # него одобрено ещё много; остальное принятое — на оставшиеся места.
    acc = mem["accepted"]
    own = [e for e in acc if e.get("own")][-MEMORY_SHOW:]
    rest = [e for e in acc if not e.get("own")][-(MEMORY_SHOW - len(own)):] if len(own) < MEMORY_SHOW else []
    good, bad = [e for e in acc if e in own or e in rest], mem["rejected"][-MEMORY_SHOW:]
    if good:
        lines.append("Что человек принял раньше — ориентир по вкусу и подходу (не копируй "
                     "их фразы и образы, ролик сейчас другой):")
        lines += [line(e) for e in reversed(good)]
    if bad:
        lines.append("Что человек отверг — так не писать: ни эти образы, ни то же построение "
                     "фразы с другими словами:")
        lines += [line(e) for e in reversed(bad)]
    return "\n".join(lines) + "\n" if lines else ""


def on_published(file, caption):
    """Видео монтажа вышло в публикацию — его текст принят. Пост мог быть
    поправлен перед публикацией: запоминается то, что вышло."""
    try:
        row = jobs.montage_by_file(file)
        if row and row["tpl"]:
            remember(row["tpl"], "accepted", row["title"], caption or row["caption"],
                     row["theme"])
    except Exception as e:                         # публикацию это не портит
        print(f"[монтаж] память шаблона: {type(e).__name__}: {e}", flush=True)


def write_texts(tpl, source, author="", board=(), user_title="", rejected=None, redo="all",
                facts=None, keep="", people="", speech=""):
    """Заголовок и текст поста от модели — словарь: title (на видео, капсом),
    caption (заголовок, описание и хэштеги через пустую строку), variants
    (другие заголовки), title_ru и caption_ru (перевод для человека), theme и
    facts (что модель знала о ролике — для переделки без скачивания).

    Шаг 1 — разбор кадров `board` (что за ролик и в чём его идея; `people` —
    кто в кадре, отдельным вопросом; `speech` — что говорят, распознанная
    речь), шаг 2 — текст по разбору и подписи автора. Модель не уверена, что поняла ролик,
    а ни подписи, ни своего заголовка нет — MontageError с просьбой подсказать:
    выдуманный заголовок хуже вопроса. `facts` — готовый разбор и подпись из
    прошлого монтажа: тогда шаг 1 не нужен.

    `rejected` — (заголовок, текст поста), которые человек отверг кнопкой, и
    `redo` — что именно: "all" — всё, "title" — только заголовок (описание
    `keep` остаётся), "caption" — только описание (заголовок — `user_title`,
    первая строка поста `keep` остаётся)."""
    import postspec
    import vision

    tx = tpl["texts"]
    font = Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    source = source.strip()
    look, voice = None, ""
    if facts is None:
        board = [board] if isinstance(board, bytes) else list(board or [])
        board = [b for b in board if b]
        speech = (speech or "").strip()
        known = bool(source or user_title)
        if not known and not board:
            raise MontageError("у ролика нет ни подписи, ни кадра — не из чего писать заголовок")
        if board:
            hint = (f"Подпись автора ролика: «{source[:1500]}»" if source else "Подписи у ролика нет.")
            if speech:
                # Не «что говорят»: слова песни под нарезкой модель сверяла с
                # кадрами и не понимала ролик (04.12, голубь).
                hint += (f"\nЗвук ролика, распознан автоматически — это может быть речь людей, а может "
                         f"быть песня: «{speech}»")
            who = (f"Кто в кадре — отдельный разбор крупных кадров: {people}\n" if people else "")
            look, why = _model_json(lambda: vision.ask(
                board, LOOK.format(source=hint, count=len(board), people=who), max_tokens=900,
                temperature=0.2, timeout=180, shrink=1), (0,) if known else TEXT_PAUSES)
            if look is None and not known:
                raise MontageError(f"модель не разобрала ролик ({why})")
        if look and not known and str(look.get("sure", "")).strip().lower() == "low":
            unclear = str(look.get("unclear") or "").strip()
            raise MontageError("по кадрам не понял, о чём ролик" + (f" ({unclear})" if unclear else "")
                               + ", а подписи у него нет. Пришли ссылку ещё раз и рядом свой "
                               "заголовок — или видео файлом с парой слов в подписи: по ним напишу.")
        # Песня под нарезку (04.12, голубь): слова трека — не то, что говорят
        # в ролике; ни в субтитры, ни в разбор для заголовка.
        voice = str((look or {}).get("voice") or "").strip().lower() if speech else ""
        voice = voice if voice in ("speech", "song", "none") else ""
        if voice in NOT_VOICE:
            speech = ""
        lines = [f"Кто в кадре (отдельный разбор крупных кадров): {people}"] if people else []
        if look:
            lines.append("Разбор по кадрам: " + json.dumps(
                {k: v for k, v in look.items() if k not in ("sure", "unclear", "voice")},
                ensure_ascii=False))
        if voice == "song":
            lines.append("Звучит песня или музыка — речи в ролике нет.")
        if speech:
            lines.append(f"Что говорят в ролике (речь распознана автоматически, в именах бывают "
                         f"ошибки — сверяй с надписями на экране): «{speech}»")
        if source:
            lines.append(f"Подпись автора ролика{f' ({author})' if author else ''}: «{source[:2500]}»")
        facts = "\n".join(lines)
    redo = redo if redo in REDO_TEXT else "all"
    if rejected:
        old_head, old_body = _post_parts(*rejected)
        rejected = REDO_TEXT[redo].format(title=old_head, caption=" ".join(old_body.split()))
    tags_max = int(tx.get("hashtags", MAX_TAGS))
    emoji = bool(tx.get("title_emoji"))
    rules = tx.get("rules") or ""
    rules = ("\n".join(rules) if isinstance(rules, list) else str(rules)).strip()
    mem = memory(tpl["id"])
    prompt = WRITE.format(
        channel=tpl.get("name", tpl["id"]), about=mem["about"] or tx.get("about", ""),
        taste=_taste(mem), rules=(f"Правила канала:\n{rules}\n" if rules else ""),
        language=tx.get("language", "español"), facts=facts,
        user_title=(f"Заголовок уже выбран: «{user_title}». Оставь его как есть "
                    f"(title — он же, variants — пустой список), напиши к нему описание.\n"
                    if user_title else ""),
        rejected=rejected or "",
        title_chars=tx.get("title_chars", 70), title_rule=tx.get("title_rule", ""),
        examples="\n".join(f"- {e}" for e in tx.get("examples", [])),
        emoji=("   title_emoji — один уместный тематический эмодзи к заголовку: он встанет перед "
               "заголовком в тексте поста (на видео его не будет); не подобрать — пусто.\n"
               if emoji else "   title_emoji — пусто.\n"),
        caption_style=tx.get("caption_style", CAPTION_STYLE),
        caption_examples="\n".join(f"- {e}" for e in tx.get("caption_examples", [])) or "-",
        caption_chars=tx.get("caption_chars", 450),
        hashtags=(f"{min(3, tags_max)}–{tags_max} хэштегов по теме." if tags_max
                  else "пустой список: хэштегов в посте у канала нет."))
    limit = postspec.LIMITS["threads"]
    extra, why = "", ""
    for attempt in (1, 2):
        data, why = _model_json(lambda: vision.ask_text(prompt + extra, 1500, 0.8, 120),
                                TEXT_PAUSES)
        if data is None:
            break
        raw = user_title or str(data.get("title") or "")
        title = _clean_title(raw, font)
        body = keep if redo == "title" else str(data.get("caption") or "").strip()
        if not title or not body:
            why = "пустой заголовок или описание"
            continue
        sign = str(data.get("title_emoji") or "").strip() if emoji else ""
        sign = sign if len(sign) <= 8 and re.fullmatch(f"(?:{EMOJI.pattern})+", sign) else ""
        if redo == "caption" and keep:
            head = keep                               # первая строка поста — как была
        else:
            head = _clean_title(raw, font, upper=bool(tx.get("post_title_upper")))
            head = f"{sign} {head}" if sign and head else head
        tags = [] if redo == "title" else data.get("hashtags") or []
        tags = tags.split() if isinstance(tags, str) else tags
        tags = ["#" + re.sub(r"\W", "", str(t)) for t in tags if re.sub(r"\W", "", str(t))]
        tags = tags[:tags_max]
        # Обороты, которых в канале быть не должно («en el video», «es una
        # señal»), и описание длиннее, чем влезет в пост (обрезка съела бы
        # вопрос в конце): один раз просим переписать, второй раз — берём как есть.
        wrong = []
        found = _avoided(raw if redo == "title" else f"{raw}\n{body}", tx.get("avoid", []))
        if found:
            wrong.append("были обороты, которых быть не должно: "
                         + ", ".join(f"«{w}»" for w in found) + ". Перепиши без них")
        most = int(tx.get("title_chars", 70))
        if not user_title and _utf16(_plain(title)) > most:
            wrong.append(f"заголовок «{_plain(raw)}» длиннее {most} знаков. Короче")
        room = limit - _utf16(head.replace(" | ", " ")) - 2 - (_utf16(" ".join(tags)) + 2 if tags else 0)
        if redo != "title" and _utf16(body) > room:
            wrong.append(f"описание длиннее, чем помещается в пост: {_utf16(body)} знаков из "
                         f"{room}. Сократи, вопрос в конце оставь")
        if wrong and attempt == 1:
            extra = "\n\nВ прошлом ответе " + "; ".join(wrong) + "."
            continue
        caption = _clean_caption(body + "\n" + " ".join(tags), limit, head=head, max_tags=tags_max)
        variants, seen = [], {_plain(raw).lower()}
        for v in ([] if user_title else data.get("variants") or []):
            v = _clean_title(v, font, upper=False)
            if v and _plain(v).lower() not in seen and _utf16(v) <= tx.get("title_chars", 70) + 10:
                seen.add(_plain(v).lower())
                variants.append(v)
        return {"title": title, "caption": caption, "variants": variants[:MAX_VARIANTS],
                "title_ru": _plain(data.get("title_ru")), "caption_ru": _plain(data.get("caption_ru")),
                "theme": str((look or {}).get("theme") or "")[:200], "facts": facts, "voice": voice}
    raise MontageError(f"модель не написала заголовок и описание ({why})")


# --------------------------------------------------------------- очередь

_QUEUE = queue.Queue()
_THREAD = {"t": None, "resumed": False}
_LOCK = threading.Lock()


def start():
    """Поднять поток монтажа (один на процесс). Незаконченное после
    перезапуска программы подхватывается заново."""
    with _LOCK:
        worker = _THREAD["t"]
        if worker is not None and worker.is_alive():
            return
        _THREAD["t"] = threading.Thread(target=_loop, daemon=True, name="montage")
        _THREAD["t"].start()


def _home():
    import telegram_bot as tb

    return tb.shelf_home("montage")


def _loop():
    home = _home()
    if home and not _THREAD["resumed"]:
        _THREAD["resumed"] = True
        for row in jobs.montage_unfinished(home[0]):
            _QUEUE.put(row["id"])
    while True:
        try:
            task = _QUEUE.get(timeout=600)
        except queue.Empty:
            _check_health()
            continue
        try:
            process(task)
        except Exception as e:                       # поток не должен умирать
            print(f"[монтаж] #{task}: {type(e).__name__}: {e}", flush=True)


def _say_to(chat, thread):
    import telegram_bot as tb

    topic = tb.GENERAL if not thread or thread == tb.GENERAL else int(thread)

    def say(text):
        tb.send(text, preview=False, chat_id=chat, thread=topic)
    return say


def _check_health():
    import linkfetch

    home = _home()
    if not home or not linkfetch.health_due():
        return
    say = _say_to(home[0], home[1])
    error = linkfetch.health(os.path.join(WORK_DIR, "health"), say=say)
    if error is not None:
        say("⚠ Проверка скачивания: " + linkfetch.explain(error))


def enqueue(url="", file_id="", note="", chat="", thread="", msg=0):
    task = jobs.montage_add(url=url, file_id=file_id, note=note, chat=str(chat),
                            thread=str(thread or ""), msg=msg)
    _QUEUE.put(task)
    start()
    return task


def process(task_id):
    """Один заказ от начала до «Запасов». Ошибка — в чат, не наружу."""
    import linkfetch
    import telegram_bot as tb

    row = jobs.montage_get(task_id)
    if not row or row["status"] == "done":
        return
    say = _say_to(row["chat"], row["thread"])
    # Перемонтаж кнопкой: прежнее видео лежит в запасах, пока не встанет новое.
    # Не вышло — заказ остаётся готовым (старое видео на месте), и кнопки
    # снова под ошибкой: можно попробовать ещё раз.
    redo = bool(row["stock_msg"])
    jobs.montage_set(task_id, status="running", error="")
    work = os.path.join(WORK_DIR, f"task{task_id}")
    try:
        title, stock, texts, note = _make(row, work, say)
    except Exception as e:
        if isinstance(e, linkfetch.FetchError):
            error, text = f"{e.kind}: {e.detail}", "не скачал. " + linkfetch.explain(e)
        elif isinstance(e, MontageError):
            error = text = str(e)
        else:
            error = f"{type(e).__name__}: {e}"
            text = "ошибка монтажа: " + error
        jobs.montage_set(task_id, status="done" if redo else "failed", error=error[:500],
                         done_at=time.time(), redo="")
        if redo:
            _say_buttons(row, f"❌ #{task_id}: не переделал — {text}\nВ запасах всё осталось "
                         "как было.", _buttons(task_id))
        else:
            say(f"❌ #{task_id}: {text}")
        return
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _say_buttons(row, done_text(task_id, stock, title, texts, note), _buttons(task_id))


def done_text(task_id, stock, title, texts, note=""):
    """«✅ готово»: заголовок на видео и перевод на русский — пост на
    испанском, а проверить его надо сразу."""
    lines = [f"✅ #{task_id} в «{stock}»: {_plain(title)}"]
    if note:
        lines.append(note)
    ru = [s for s in (texts.get("title_ru"), texts.get("caption_ru")) if s]
    if ru:
        lines += ["", "По-русски:"] + ru
    return "\n".join(lines)


# Кнопки под «✅ готово» (просьба 2026-11-27: «одобрить кнопкой либо
# перегенерировать — заголовок, описание или полностью»). Код — в
# callback_data: «m:7:ok», «m:7:t», «m:7:c», «m:7» — всё заново. «m:7:2» —
# кнопки другого заголовка под прежними «готово»: они работают и дальше.
REDO_SAY = {
    "title": "пишу новый заголовок и перемонтирую — описание оставлю, прежнее видео в запасах "
             "заменю.",
    "caption": "пишу новое описание — поменяю подпись у видео в запасах, ролик тот же.",
    "caption_slow": "пишу новое описание и перемонтирую с тем же заголовком — прежнее видео в "
                    "запасах заменю.",
    "all": "перемонтирую с другим заголовком и описанием — прежнее видео в запасах заменю.",
}


def _buttons(task_id):
    def button(text, code=""):
        return {"text": text, "callback_data": f"m:{task_id}{code}"}

    rows = [[button("✅ Одобрить", ":ok")],
            [button("🔄 Заголовок", ":t"), button("🔄 Описание", ":c")],
            [button("✍️ Свой заголовок", ":mt"), button("✍️ Своё описание", ":mc")],
            [button("🔄 Всё заново")]]
    return json.dumps({"inline_keyboard": rows}, ensure_ascii=False)


# Свой текст человека (просьба 2026-12-01: «дай возможность свои описания и
# заголовки ставить, если меня совершенно не устраивает, что написал дипсик, и
# в память ему это вбивать»). «✍️» под «готово» — и следующее сообщение того,
# кто нажал, в теме «Монтаж» (без ссылки и видео — это новый заказ) — его
# заголовок или описание. {(чат, человек): (заказ, "title"|"caption", когда, «готово»)}.
_OWN = {}
OWN_WAIT_SEC = 15 * 60
OWN_ASK = {
    "title": "✍️ #{id}: напиши свой заголовок одним сообщением (ответом на это) — перемонтирую "
             "с ним, описание оставлю. Строку на видео можно разделить знаком |.",
    "caption": "✍️ #{id}: напиши своё описание одним сообщением (ответом на это) — поставлю его "
               "подписью к видео в запасах как есть, заголовок оставлю.",
}
OWN_TAGS = 30          # хэштеги в своём описании человека — его выбор, не правило шаблона


def _drop_own(task_id):
    for key in [k for k, v in _OWN.items() if v[0] == task_id]:
        _OWN.pop(key, None)


def take_own(chat_id, sender, text):
    """Ответ на «✍️ Свой заголовок / Своё описание». True — сообщение было им."""
    key = (str(chat_id), str(sender or ""))
    waiting = _OWN.get(key)
    if not waiting or not str(text or "").strip():
        return False
    task_id, kind, asked, done_msg = waiting
    row = jobs.montage_get(task_id)
    if time.time() - asked > OWN_WAIT_SEC or not row or row["status"] != "done" or not row["stock_msg"]:
        _OWN.pop(key, None)              # передумал, пишет уже о другом — или заказ ушёл дальше
        return False
    say = _say_to(row["chat"], row["thread"])
    try:
        done = (_own_title if kind == "title" else _own_caption)(row, str(text).strip(), say)
    except Exception as e:                           # шаблон удалили, сеть — сказать, не молчать
        say(f"✍️ #{task_id}: не вышло — {type(e).__name__}: {e}")
        done = True
    if done:
        _OWN.pop(key, None)
        import telegram_bot as tb

        tb._call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": done_msg,
                                            "reply_markup": json.dumps({"inline_keyboard": []})},
                 timeout=20)
    return True


def _own_title(row, text, say):
    """Свой заголовок: в память (принято — с пометкой, что написал человек;
    прежний — в отвергнутое) и перемонтаж с ним без модели, описание то же.
    False — заголовок не годится, ждём другой."""
    tpl = load_template(row["tpl"] or None)
    font = Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    if not _clean_title(text, font):
        say(f"✍️ #{row['id']}: в заголовке не осталось букв, которые есть в шрифте видео — "
            "напиши его ещё раз, словами.")
        return False
    if row["tpl"]:
        try:
            remember(row["tpl"], "rejected", _post_parts(row["title"], row["caption"])[0],
                     theme=row["theme"])
            remember(row["tpl"], "accepted", text, _head_rest(row["title"], row["caption"])[1],
                     row["theme"], own="title")
        except OSError as e:
            print(f"[монтаж] память шаблона: {e}", flush=True)
    jobs.montage_set(row["id"], status="queued", pick=text, redo="own", error="")
    say(f"🔄 #{row['id']}: перемонтирую с твоим заголовком «{_plain(text)}» — описание оставлю, "
        "прежнее видео в запасах заменю. Запомнил его как образец.")
    _QUEUE.put(row["id"])
    start()
    return True


def _own_caption(row, text, say):
    """Своё описание: подписью к тому же видео в запасах сразу, без модели и
    перемонтажа; первая строка поста (заголовок) — как была. В память —
    принятым с пометкой «написал человек», прежнее — в отвергнутое.
    False — не поставилось (длинно или Telegram не дал), ждём другое."""
    import postspec
    import telegram_bot as tb

    stock = tb.shelf_home("stock")
    if not stock:
        say("«Запасы» не назначены — некуда ставить описание.")
        return False
    head, _ = _head_rest(row["title"], row["caption"])
    limit = postspec.LIMITS["threads"]
    caption = _clean_caption(text, 10 ** 6, head=head, max_tags=OWN_TAGS)
    if _utf16(caption) > limit:
        say(f"✍️ #{row['id']}: длинновато — вместе с заголовком {_utf16(caption)} знаков, а в пост "
            f"влезает {limit} (столько берёт Threads). Сократи и пришли ещё раз.")
        return False
    res = tb._call("editMessageCaption", {"chat_id": stock[0], "message_id": row["stock_msg"],
                                          "caption": caption}, timeout=30)
    if not res.get("ok"):
        say(f"✍️ #{row['id']}: подпись у видео в «{stock[2]}» не поменял (Telegram: {tb._why(res)}) — "
            "может, его уже опубликовали или удалили.")
        return True                       # ждать нечего: видео нет
    if row["tpl"]:
        try:
            remember(row["tpl"], "rejected", row["title"], row["caption"], row["theme"], what="caption")
            remember(row["tpl"], "accepted", row["title"], caption, row["theme"], own="caption")
        except OSError as e:
            print(f"[монтаж] память шаблона: {e}", flush=True)
    jobs.montage_set(row["id"], caption=caption)
    _say_buttons(row, f"✅ #{row['id']}: описание у видео в «{stock[2]}» — твоё, ролик тот же. "
                      "Запомнил его как образец.", _buttons(row["id"]))
    return True


def _own_texts(tpl, title, rest, row):
    """Тексты к перемонтажу со своим заголовком человека — без модели:
    заголовок на видео и первой строкой поста — его, описание — прежнее."""
    import postspec

    font = Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    head = _clean_title(title, font, upper=bool(tpl["texts"].get("post_title_upper")))
    caption = _clean_caption(rest, postspec.LIMITS["threads"], head=head, max_tags=OWN_TAGS)
    return {"title": _clean_title(title, font), "caption": caption, "variants": [],
            "title_ru": "", "caption_ru": "", "theme": row["theme"] or "", "facts": row["facts"] or ""}


def _stored_variants(row):
    try:
        return [v for v in json.loads(row["variants"] or "[]") if isinstance(v, str)]
    except ValueError:
        return []


def _say_buttons(row, text, markup):
    import telegram_bot as tb

    topic = tb.GENERAL if not row["thread"] or row["thread"] == tb.GENERAL else int(row["thread"])
    tb.send(text, preview=False, chat_id=row["chat"], thread=topic, markup=markup)


def on_button(data, chat_id, message_id, sender=""):
    """Кнопка под «✅ готово». «Одобрить» — заголовок и описание в принятое
    памяти шаблона; «Заголовок», «Описание», «Всё заново» — не зашедшее в
    отвергнутое и переделка: видео в запасах заменяется новым, а новое
    описание встаёт подписью к тому же видео. «✍️ Свой заголовок / Своё
    описание» — ждём текст от нажавшего (`take_own`). Возвращает всплывающую
    подсказку."""
    import telegram_bot as tb

    try:
        parts = data.split(":")
        task_id = int(parts[1])
        code = parts[2] if len(parts) > 2 else ""
    except (IndexError, ValueError):
        return "не понял кнопку"
    if code not in ("", "ok", "t", "c", "mt", "mc") and not code.isdigit():
        return "не понял кнопку"
    row = jobs.montage_get(task_id)
    if not row or str(row["chat"]) != str(chat_id):
        return "этого заказа уже нет"
    if row["status"] in ("queued", "running"):
        return "уже переделываю — пришлю, как будет готово"
    if row["status"] != "done" or not row["stock_msg"]:
        return "этот ролик не смонтирован — пришли ссылку ещё раз"
    _drop_own(task_id)                               # другая кнопка — свой текст уже не ждём
    if code in ("mt", "mc"):
        kind = "title" if code == "mt" else "caption"
        _OWN[(str(chat_id), str(sender or ""))] = (task_id, kind, time.time(), message_id)
        _say_to(row["chat"], row["thread"])(OWN_ASK[kind].format(id=task_id))
        return "жду твой заголовок одним сообщением" if kind == "title" else \
            "жду твоё описание одним сообщением"
    title = ""
    if code.isdigit():
        variants = _stored_variants(row)
        if not 0 < int(code) <= len(variants):
            return "этого варианта уже нет"
        title = variants[int(code) - 1]
    redo = {"t": "title", "c": "caption"}.get(code, "all")
    # Память шаблона: одобренное — принято; заменённый заголовок, описание
    # или весь текст — отвергнуты; выбранный кнопкой заголовок — принят.
    if row["tpl"]:
        try:
            if code == "ok":
                remember(row["tpl"], "accepted", row["title"], row["caption"], row["theme"])
            elif title or redo == "title":
                old = _post_parts(row["title"], row["caption"])[0]       # без описания
                remember(row["tpl"], "rejected", old, theme=row["theme"])
                if title:
                    remember(row["tpl"], "accepted", title, theme=row["theme"])
            else:
                remember(row["tpl"], "rejected", row["title"], row["caption"], row["theme"],
                         what="caption" if redo == "caption" else "")
        except OSError as e:
            print(f"[монтаж] память шаблона: {e}", flush=True)
    # Кнопки убираем: второе нажатие не закажет переделку дважды, а
    # одобренное больше не переделать.
    tb._call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                        "reply_markup": json.dumps({"inline_keyboard": []})},
             timeout=20)
    if code == "ok":
        return "одобрено — запомнил как удачное"
    jobs.montage_set(task_id, status="queued", pick=title, redo="" if title else redo, error="")
    if title:
        text = f"перемонтирую с заголовком «{_plain(title)}» — прежнее видео в запасах заменю."
    else:
        text = REDO_SAY["caption_slow" if redo == "caption" and not row["facts"] else redo]
    _say_to(row["chat"], row["thread"])(f"🔄 #{task_id}: {text}")
    _QUEUE.put(task_id)
    start()
    return "пишу новое описание" if redo == "caption" and not title else "перемонтирую"


def _recaption(row, stock, tpl):
    """«🔄 Описание»: новое описание — подписью к тому же видео в запасах, без
    скачивания и перемонтажа. Первая строка поста (заголовок) — как была."""
    import telegram_bot as tb

    head, _ = _head_rest(row["title"], row["caption"])
    texts = write_texts(tpl, "", user_title=row["title"], rejected=(row["title"], row["caption"]),
                        redo="caption", facts=row["facts"], keep=head)
    res = tb._call("editMessageCaption", {"chat_id": stock[0], "message_id": row["stock_msg"],
                                          "caption": texts["caption"]}, timeout=30)
    if not res.get("ok"):
        raise MontageError(f"подпись у видео в «{stock[2]}» не поменял (Telegram: {tb._why(res)}) — "
                           "может, его уже опубликовали или удалили")
    jobs.montage_set(row["id"], status="done", done_at=time.time(), caption=texts["caption"],
                     pick="", redo="")
    return row["title"], stock[2], texts, "Описание у видео в запасах заменил — ролик тот же."


def _make(row, work, say):
    import linkfetch
    import scheduler
    import telegram_bot as tb

    stock = tb.shelf_home("stock")
    if not stock:
        raise MontageError("«Запасы» не назначены — некуда класть готовое. Назови тему "
                           "«Запасы» и положи в неё что-нибудь — или /here запасы в ней.")
    # Тот же выбор, что видно в окне: выбранный шаблон удалили — основной.
    tpl = load_template(tb.montage_templates()["montage_template"] or None)
    # Переделка кнопкой: что именно. Новое описание при сохранённом разборе
    # ролика — без скачивания и перемонтажа, подписью к тому же видео.
    # «✍️ Свой заголовок»: как «🔄 Заголовок» (описание и прошлый разбор — те
    # же), только заголовок — человека, и модель не нужна.
    own = bool(row["pick"]) and row["redo"] == "own"
    redo = "title" if own else (row["redo"] or "all") if row["stock_msg"] and not row["pick"] else ""
    if redo == "caption" and row["facts"]:
        return _recaption(row, stock, tpl)
    tools = linkfetch.ffmpeg_tools()
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)

    user_title = ""
    if row["url"]:
        path, info, notes = linkfetch.fetch(row["url"], work, say=say)
        if notes:
            say("🔧 " + "; ".join(notes) + ".")
        source = str(info.get("description") or info.get("title") or "")
        author = str(info.get("uploader") or info.get("channel") or "")
        user_title = row["note"].strip()
        if REDO_WORDS.match(user_title):
            user_title = ""
    else:
        path = tb._download(row["file_id"], work)
        if not path:
            raise MontageError("не смог взять видео из Telegram"
                               + (f": {tb.DOWNLOAD['why']}" if tb.DOWNLOAD.get("why") else ""))
        source, author = row["note"], ""
    # Заголовок, выбранный кнопкой под «✅ готово», — как свой заголовок
    # человека; переделка — модели показываем, что не зашло.
    # «Заголовок» — свой заголовок человека тоже меняем, «Описание» — заголовок
    # прежний; разбор ролика берём из прошлого раза, если он есть.
    user_title = row["pick"] or {"title": "", "caption": row["title"]}.get(redo, user_title)
    rejected = (row["title"], row["caption"]) if redo else None
    head, rest = _head_rest(row["title"], row["caption"])
    keep = {"title": rest, "caption": head}.get(redo, "")
    facts = row["facts"] if redo in ("title", "caption") and row["facts"] else None
    why = scheduler.looks_like_video(path)
    if why:
        raise MontageError(f"скачалось не видео: {why}")

    meta = probe(path, tools[1], tools[0])
    # Где съёмка, где наложенный текст и лица по мнению модели. При переделке
    # заголовка — прошлые ответы: ролик выйдет в той же обрезке и на том же
    # месте, без лишних вопросов.
    asked = {}
    if facts:
        try:
            saved = json.loads(row["frame"] or "{}")
            asked["frame"] = tuple(saved["frame"]) if saved.get("frame") else None
            if isinstance(saved.get("marks"), dict):
                asked["marks"] = saved["marks"]
            for kind in ("speech", "subs"):                # речь и перевод — те же
                if isinstance(saved.get(kind), list):
                    asked[kind] = saved[kind]
            if saved.get("voice") in ("speech", "song", "none"):     # песня осталась песней
                asked["voice"] = saved["voice"]
        except (TypeError, ValueError, KeyError, IndexError, AttributeError):
            asked = {}
    got = {}

    def frames():
        if "shots" not in got:
            got["shots"] = shots(path, tools[0], meta)
        return got["shots"]

    def ask(kind, fn):
        def once():
            if kind not in asked:
                asked[kind] = fn(path, tools[0], meta)
            return asked[kind]
        return once

    marks = ask("marks", lambda *a: marks_hint(frames()))
    # Речь (04.12) — для субтитров и для разбора ролика. Не вышло — ролик всё
    # равно монтируется, только без субтитров и с пометкой в «готово».
    speech, subs, sub_note = [], [], ""
    if (tpl.get("subtitles") or {}).get("font"):
        try:
            speech = ask("speech", lambda p, f, m: transcribe(p, f, m, work, say))()
        except MontageError as e:
            sub_note = f"⚠️ Субтитры не сделал: {e}."
    if own:
        texts = _own_texts(tpl, row["pick"], keep, row)
    else:
        board = [] if facts else frames()
        people = who_hint(board) if board else ""
        texts = write_texts(tpl, source, author, board, user_title, rejected, redo=redo or "all",
                            facts=facts, keep=keep, people=people, speech=speech_text(speech))
    title, caption = texts["title"], texts["caption"]
    voice = texts.get("voice") or asked.get("voice") or ""
    if speech and voice:
        asked["voice"] = voice
    if speech and voice in NOT_VOICE:
        sub_note = ("🎵 Субтитры не делал: в ролике песня или музыка, а не речь." if voice == "song"
                    else "Субтитры не делал: распознанный текст не похож на речь.")
    elif speech:
        try:
            subs = ask("subs", lambda *a: translate_subs(
                speech, tpl, texts.get("facts") or row["facts"] or ""))()
        except MontageError as e:
            sub_note = f"⚠️ Субтитры не сделал: {e}."

    out = os.path.join(work, "montage.mp4")
    cap = None if tb.max_download_mb() >= 2000 else CLOUD_UPLOAD_MB
    info = render(path, title, tpl, out, tools, meta, cap_mb=cap,
                  hint=ask("frame", frame_hint), marks=marks, subs=subs)
    texts["frame"] = json.dumps(asked) if any(asked.values()) else ""
    size_mb = os.path.getsize(out) / 1024 / 1024
    if cap and size_mb > 49.5:
        raise MontageError(f"готовое видео {size_mb:.0f} МБ, а через облако Telegram бот "
                           "отправляет до 50 МБ. Впиши api_id и api_hash во вкладке «Бот» — "
                           "свой сервер примет до 2 ГБ.")

    width, height = tpl["size"]
    res = tb.send_video(out, caption, chat_id=stock[0], thread=stock[1], width=width,
                        height=height, duration=int(meta["duration"]))
    if not res.get("ok"):
        raise MontageError(f"Telegram не принял видео в «{stock[2]}»: {tb._why(res)}")
    sent = res.get("result") or {}
    video = sent.get("video") or sent.get("document") or {}
    # Свои сообщения бот не получает, поэтому `_remember_stock` это видео не
    # увидит — записываем сами, иначе после публикации оно не уйдёт в архив.
    jobs.stock_add(video.get("file_unique_id", ""), stock[0],
                   "" if stock[1] == tb.GENERAL else stock[1], sent.get("message_id"),
                   str((sent.get("from") or {}).get("id", "")), sent.get("date"))
    note = ""
    if row["stock_msg"]:
        # Перемонтаж: новое видео встало — прежнее из запасов убираем.
        res = tb._call("deleteMessage", {"chat_id": stock[0], "message_id": row["stock_msg"]},
                       timeout=30)
        if res.get("ok") or "not found" in tb._why(res).lower():
            jobs.stock_drop(stock[0], row["stock_msg"])
            note = "Прежнее видео из запасов убрал." if res.get("ok") else ""
        else:
            note = (f"Прежнее видео из «{stock[2]}» удалить не смог (Telegram: {tb._why(res)}) — "
                    "удали вручную.")
    note = "\n".join(n for n in (layout_note(info), sub_note, note) if n)
    jobs.montage_set(row["id"], status="done", stock_msg=sent.get("message_id") or 0,
                     done_at=time.time(), title=title, caption=caption, pick="",
                     variants=json.dumps(texts["variants"], ensure_ascii=False),
                     tpl=tpl["id"], theme=texts.get("theme") or row["theme"] or "",
                     out_file=video.get("file_unique_id", ""), redo="",
                     facts=texts.get("facts") or "", frame=texts.get("frame") or "")
    return title, stock[2], texts, note


# -------------------------------------------------------- сообщения из темы

def _cookies_doc(msg):
    doc = msg.get("document") or {}
    name = str(doc.get("file_name") or "").lower()
    return doc if name.endswith(".txt") and ("cookie" in name or "instagram" in name) else None


LOGIN_WORDS = re.compile(r"^(/login|/вход|вход|войти|логин)$", re.I)
_LOGIN = {"busy": False}


def _start_login(say):
    """«/login»: окно входа Instagram на компьютере (`iglogin`), ждём в фоне —
    бот тем временем отвечает остальным."""
    import iglogin

    if _LOGIN["busy"]:
        say("Окно входа уже открыто на компьютере — войди в нём.")
        return
    if not iglogin.browser():
        say("Не нашёл на компьютере ни Edge, ни Chrome — окно входа открыть нечем. "
            "Пришли cookies.txt файлом.")
        return
    _LOGIN["busy"] = True

    def run():
        try:
            say("Открыл на компьютере, где работает программа, окно входа Instagram. "
                "Войди в ЗАПАСНОЙ аккаунт — дальше я сам (жду до 10 минут).")
            say("✅ " + iglogin.login() + " Окно закрыл — можно кидать ссылки.")
        except (iglogin.LoginError, ValueError) as e:
            say(f"Вход не забрал: {e}.")
        except Exception as e:
            say(f"Вход не забрал: {type(e).__name__}: {e}.")
        finally:
            _LOGIN["busy"] = False

    threading.Thread(target=run, daemon=True, name="ig-login").start()


def on_message(msg, text, chat_id, thread, sender, owner):
    """Сообщение в теме «Монтаж». Остальное в теме — разговор, бот молчит."""
    import linkfetch
    import telegram_bot as tb
    import weblink

    topic = thread or tb.GENERAL
    say = _say_to(chat_id, topic)
    if LOGIN_WORDS.match(text.strip()):
        if str(sender) == str(owner):
            _start_login(say)
        return
    doc = _cookies_doc(msg)
    if doc:
        if str(sender) != str(owner):
            return
        tmp = os.path.join(WORK_DIR, "incoming")
        os.makedirs(tmp, exist_ok=True)
        path = tb._download(doc["file_id"], tmp)
        # В сообщении — вход в аккаунт: убираем из чата сразу, что бы ни вышло.
        tb._call("deleteMessage", {"chat_id": chat_id, "message_id": msg.get("message_id")},
                 timeout=20)
        if not path:
            say("Не смог взять файл cookies из Telegram — пришли ещё раз.")
            return
        try:
            with open(path, "rb") as f:
                raw = f.read()
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            say(linkfetch.save_cookies(raw) + " Сообщение с ними удалил.")
        except ValueError as e:
            say(f"Не принял cookies: {e}. Сообщение удалил.")
        return

    urls = weblink.find_urls(text, msg.get("entities") or msg.get("caption_entities"))
    video = msg.get("video") or msg.get("document") or msg.get("animation")
    if not urls and not video and take_own(chat_id, sender, text):
        return                            # свой заголовок или описание после «✍️»
    if urls:
        note = weblink.strip_urls(text).strip()
        for url in urls[:MAX_LINKS]:
            twin = jobs.montage_twin(url)
            if twin and not REDO_WORDS.match(note):
                state = {"done": "уже смонтирован и лежит в запасах",
                         "running": "монтируется прямо сейчас",
                         "queued": "уже в очереди"}[twin["status"]]
                say(f"Этот ролик {state} — #{twin['id']}. Смонтировать ещё раз — пришли "
                    "ссылку со словом «заново».")
                continue
            task = enqueue(url=url, note=note, chat=chat_id, thread=topic,
                           msg=msg.get("message_id"))
            say(f"🎬 Взял в монтаж: #{task}. Готовое положу в запасы.")
        if len(urls) > MAX_LINKS:
            say(f"Больше {MAX_LINKS} ссылок за раз не беру — остальные пришли следующим сообщением.")
        return
    if video and tb._is_video(msg, video):
        task = enqueue(file_id=video["file_id"], note=text, chat=chat_id, thread=topic,
                       msg=msg.get("message_id"))
        say(f"🎬 Взял в монтаж: #{task}. Готовое положу в запасы.")
