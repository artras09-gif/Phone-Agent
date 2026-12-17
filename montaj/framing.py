"""Монтаж — настоящий кадр в исходнике, подсказки модели, чужой текст и лица."""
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

from . import common, media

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
STEADY_SHARE = 0.6         # строка — картинка хотя бы на такой доле кадров: общая часть всех сцен
STEADY_KEEP = 0.5          # общая часть ниже этой доли полосы — режем по полосе, как раньше
STEADY_LIT = 0.05          # в кадре строка занята картинкой хотя бы на эту долю ширины


def _gray_frames(path, ffmpeg, meta, count=7):
    """Несколько серых кадров PROBE_W x sh из разных мест ролика: (sh, [bytes])."""
    sh = max(8, int(round(PROBE_W * meta["h"] / meta["w"])) // 2 * 2)
    duration = meta.get("duration") or 0
    frames = []
    for i in range(count):
        at = duration * (i + 0.5) / count if duration > 1 else 0
        res = media._run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path,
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
    return _steady(frames, sw, near, (x1, y1, x2, y2))


def _steady(frames, sw, near, box):
    """Полоса по общей части всех сцен (16.12). У исходника сцены бывают
    разной высоты: в высоких над картинкой чужая надпись («For The First
    Time… 🇺🇸🇰🇵»), под ней водяной знак и лишний низ. Полоса — всё, что
    хоть раз было картинкой, и всё это выходило в ролик, а окно прыгало от
    сцены к сцене; руками ролик доделывали одним окном по той части, что
    есть в каждой сцене. Так и режем: строки, где картинка есть хотя бы на
    STEADY_SHARE кадров. Только сужаем и не меньше чем до STEADY_KEEP полосы."""
    x1, y1, x2, y2 = box
    least = STEADY_LIT * (x2 - x1 + 1)
    on = []
    for y in range(y1, y2 + 1):
        seen = sum(1 for fr in frames
                   if sum(near[fr[y * sw + x]] > DARK for x in range(x1, x2 + 1)) > least)
        on.append(seen / len(frames) >= STEADY_SHARE)
    a, b = _longest_run(on, gap=2)
    if b < a or (b - a + 1) < STEADY_KEEP * (y2 - y1 + 1):
        return box
    return x1, y1 + a, x2, y1 + b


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
        res = media._run([ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path,
                    "-frames:v", "1", "-vf", "scale=720:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                   media.BOARD_FRAME_SEC, step="кадр для модели")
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
    "faces", "main", "text"}, ...]: по ним ролик встаёт в каждой сцене
    по-своему, а текст кадра (16.12) размывается в своё время (`blur_spans`)."""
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
            by_frame.append({"at": png.at, "faces": found, "main": list(main) if main else [],
                             "text": [list(b) for b in per[-1]]})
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


# ------------------------------------------------ размытие чужого текста (16.12)
#
# Срезать можно только текст у края, и то если там нет лица. Остальной
# (титр посреди кадра, надпись у головы, ник рядом с главным) размывается —
# только пока он на экране: в сценах, где модель его видела. Время надписи
# известно по кадрам модели: от соседнего кадра без неё до соседнего кадра
# без неё, но не дальше склеек её сцены — на склейке надпись обычно меняется.

BLUR_PAD = 0.02      # запас вокруг рамки модели (доля стороны ролика)
BLUR_MAX = 0.3       # рамка больше этой доли кадра — это уже картинка, не размываем
BLUR_KEEP = 0.4      # от лица рамку подрезаем; осталось меньше этой доли — текст на лице, не трогаем


def _meet(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _off_face(box, face):
    """Рамка `box` без лица: самая большая её часть сверху, снизу, слева или
    справа от лица."""
    x1, y1, x2, y2 = box[:4]
    parts = [(x1, y1, x2, min(y2, face[1])), (x1, max(y1, face[3]), x2, y2),
             (x1, y1, min(x2, face[0]), y2), (max(x1, face[2]), y1, x2, y2)]
    return max(parts, key=lambda b: max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1]))


def blur_spans(by_frame, cuts, duration):
    """Что и когда размыть: [(x1, y1, x2, y2, с, по), ...] — рамки в долях
    ролика (с запасом BLUR_PAD), время в секундах; и сколько рамок не
    трогаем: больше BLUR_MAX кадра (инфографика) или текст прямо на лице.
    Лицо не размывается никогда (16.12, проба: рамка надписи над головой
    вместе с соседней накрыла лицо) — рамка подрезается от лиц своего
    времени. `by_frame` — кадры модели по времени: [{"at", "text": [рамки],
    "faces": [рамки]}], `cuts` — склейки."""
    frames = sorted((f for f in by_frame if "at" in f), key=lambda f: f["at"])
    edges = [0.0] + sorted(cuts) + [max(duration, frames[-1]["at"] if frames else 0.0)]
    spans, big = [], 0
    for i, f in enumerate(frames):
        at = f["at"]
        lo = max(e for e in edges[:-1] if e <= at) if at >= edges[0] else 0.0
        hi = min((e for e in edges[1:] if e > at), default=edges[-1])
        start = max(lo, frames[i - 1]["at"]) if i else lo
        end = min(hi, frames[i + 1]["at"]) if i + 1 < len(frames) else hi
        for x1, y1, x2, y2, *_ in f.get("text") or []:
            if (x2 - x1) * (y2 - y1) > BLUR_MAX:
                big += 1                    # инфографика во весь кадр — это картинка
                continue
            spans.append([max(0.0, x1 - BLUR_PAD), max(0.0, y1 - BLUR_PAD),
                          min(1.0, x2 + BLUR_PAD), min(1.0, y2 + BLUR_PAD), start, end])
    # Та же надпись на соседних кадрах — одна рамка на всё её время.
    merged = True
    while merged:
        merged = False
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                a, b = spans[i], spans[j]
                same = _covers(a, b) or _covers(b, a)       # та же надпись, а не соседняя строка
                if same and (a[4], a[5]) != (b[4], b[5]) and min(a[5], b[5]) > max(a[4], b[4]):
                    spans[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]),
                                min(a[4], b[4]), max(a[5], b[5])]
                    del spans[j]
                    merged = True
                    break
            if merged:
                break
    keep = []
    for s in spans:
        if (s[2] - s[0]) * (s[3] - s[1]) > BLUR_MAX or s[5] <= s[4]:
            continue
        box, area = s[:4], (s[2] - s[0]) * (s[3] - s[1])
        for f in frames:
            if s[4] <= f["at"] <= s[5]:
                for face in f.get("faces") or []:
                    if _meet(box, face):
                        box = _off_face(box, face)
        if (box[2] - box[0]) * (box[3] - box[1]) >= BLUR_KEEP * area and box[2] > box[0] and box[3] > box[1]:
            keep.append(tuple(round(v, 4) for v in (*box, s[4], s[5])))
    return sorted(keep, key=lambda s: (s[4], s[1])), big + len(spans) - len(keep)


def scene_cuts(path, ffmpeg, meta, crop=None):
    """Склейки ролика (секунды) — только уверенные: ffmpeg `scdet` по полосе
    съёмки (`crop`), скачок без соседей ближе CUT_QUIET. Вспышки и мелькание
    дают скачки пачкой (клип с Си, 04.12: десятки подряд) — это не склейки.
    Не вышло — пусто: ролик стоит на одном месте, как раньше."""
    chain = f"scale={meta['w']}:{meta['h']},setsar=1,"
    if crop:
        chain += f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]},"
    try:
        res = media._run([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", path, "-an", "-sn", "-dn",
                    "-vf", chain + f"scale=160:-2,scdet=threshold={CUT_SCORE}", "-f", "null", "-"],
                   max(60, int((meta.get("duration") or 0) * 2)), step="склейки")
    except common.MontageError:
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
