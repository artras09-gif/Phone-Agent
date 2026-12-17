"""Монтажёр (2026-11-25) — без телефона и без сети.

Ссылка в теме «Монтаж» → скачивание (yt-dlp, сам чинится) → заголовок и
описание от модели → рендер по шаблону Rusorama → видео в «Запасы» и запись
в `stock`, чтобы после публикации оно ушло в архив.

Проверяется:
  * шрифт и раскладка заголовка — как на примерах человека;
  * место ролика в кадре, чистка заголовка и описания;
  * цепочка починки скачивания на подставных запусках yt-dlp;
  * приём cookies.txt;
  * маршрут сообщений бота: в теме «Монтаж» ссылка — заказ монтажа, а не
    подборка ссылок; «/here монтаж», тема по названию, окно;
  * путь заказа до «Запасов» и честная ошибка без них;
  * отправка видео файлом кусками;
  * настоящий рендер, если на ПК есть ffmpeg.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import config  # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_montage_")
config.BASE = tmp
config.SERIAL = ""
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")

import jobs          # noqa: E402
from montaj import linkfetch     # noqa: E402
import montaj  # noqa: E402
from montaj import common, placing, framing, media, subtitles, rendering, writing, orders  # noqa: E402,F401
import telegram_bot  # noqa: E402

for mod in (linkfetch,):
    mod.HOME = os.path.join(tmp, "montage")
    mod.BIN = os.path.join(mod.HOME, "bin")
    mod.STATE_FILE = os.path.join(mod.HOME, "fetch.json")
    mod.COOKIES = os.path.join(mod.HOME, "cookies.txt")
common.WORK_DIR = os.path.join(tmp, "montage")
common.TEXT_PAUSES = (0, 0, 0)

ok = True


def say(good, text):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


tpl = common.load_template()
say(tpl["id"] == "rusorama" and os.path.isdir(tpl["dir"]), "шаблон Rusorama находится")

print("1. Шрифт и заголовок — как на примерах")
font = common.Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
say(all(font.has(c) for c in "ÁÉÍÓÚÑÜ¿¡áéíóúñü|"), "в Rubik Bold есть все буквы испанского")
w = font.width("KIM JONG-UN RECIBE PERSONALMENTE", 40)
say(780 < w < 820, f"ширина строки примера при кегле 40 — {w:.0f} px (на примере ~800)")
# Логика переноса — на прежних мерках примеров (40/33, две строки): числа
# сверены с ними. Нынешний шаблон крупнее — ниже, отдельно.
big = tpl
tpl = copy.deepcopy(big)
tpl["title"].update(size=40, min_size=33, max_width=864, max_lines=2)
size, lines = placing.layout_title("KIM JONG-UN RECIBE PERSONALMENTE A VLADIMIR PUTIN", tpl)
say(lines == ["KIM JONG-UN RECIBE PERSONALMENTE", "A VLADIMIR PUTIN"] and size == 40,
    f"предлог «A» не висит в конце строки: {lines} @ {size}")
size, lines = placing.layout_title(
    "UN GRUPO DE MODELOS VESTIDAS DE NOVIA | RODEÓ A PUTIN PARA TOMARSE UNA SELFIE CON ÉL", tpl)
say(lines == ["UN GRUPO DE MODELOS VESTIDAS DE NOVIA",
              "RODEÓ A PUTIN PARA TOMARSE UNA SELFIE CON ÉL"] and size == 33,
    f"перенос «|» от модели соблюдён, кегль ужат до 33, как на примере: {size}")
size, lines = placing.layout_title("PUTIN | Y XI JINPING FIRMAN UN ACUERDO HISTÓRICO SOBRE "
                                   "ENERGÍA, COMERCIO Y SEGURIDAD EN MOSCÚ", tpl)
say(lines[0] != "PUTIN" and size == 33,
    f"неудачный перенос модели не ломает раскладку: {lines}")
say(all(font.width(line, size) <= tpl["title"]["max_width"] for line in lines),
    "ни одна строка не шире 864 px")
tpl = big
size, lines = placing.layout_title("KIM JONG-UN ROMPE EL PROTOCOLO | Y RECIBE A PUTIN EN PERSONA", tpl)
say(size >= 52 and len(lines) <= 3 and all(font.width(x, size) <= 960 for x in lines),
    f"шаблон сейчас: заголовок в 45 знаков — крупно, до трёх строк: {lines} @ {size}")
say(placing.hook_lines("KIM JONG-UN ROMPE EL PROTOCOLO | Y RECIBE A PUTIN EN PERSONA", size, lines, tpl) == 2,
    "крючок в две строки — жёлтые обе")
say(placing.hook_lines("KIM ROMPE EL PROTOCOLO | Y RECIBE A PUTIN", 64, ["KIM ROMPE EL PROTOCOLO", "Y RECIBE A PUTIN"],
                       tpl) == 1 and placing.hook_lines("SIN CORTE", 64, ["SIN CORTE"], tpl) == 1,
    "крючок в строку — жёлтая одна; без «|» — как раньше")
size2, lines2 = placing.layout_title("SILENCIO INCÓMODO | Y ERDOGAN ABANDONA LA SALA", tpl)
say(lines2 == ["SILENCIO INCÓMODO", "Y ERDOGAN ABANDONA LA SALA"] and 52 <= size2 < 64,
    f"влезает в две строки чуть мельче — две, без хвоста «LA SALA»: {lines2} @ {size2}")
size2, lines2 = placing.layout_title("PUTIN RECIBE PATATAS | DEL HUERTO", tpl)
say(size2 == 79 and len(lines2) == 2, f"в 33 знака — две строки чуть мельче 84: {lines2} @ {size2}")
size2, lines2 = placing.layout_title("PUTIN | ENTRE NOVIAS", tpl)
say(tpl["title"]["size"] == 84 and size2 == 84 and lines2 == ["PUTIN", "ENTRE NOVIAS"],
    f"2–3 слова (27.11) — полным кеглем 84, крючок и развязка строками: {lines2} @ {size2}")
bases = framing.title_baselines(len(lines), size, placing.title_top(1920, 0, tpl), tpl)
say(bases[0] - size > 0, f"три строки над высоким роликом не уходят за верх кадра: {bases}")

print("2. Ролик в кадре")
say(placing.fit_video(1280, 720, tpl) == (1080, 608, 0, 682), "16:9 — во всю ширину, по центру 986")
vw, vh, vx, vy = placing.fit_video(720, 1280, tpl)
say((vw, vh, vx, vy) == (1080, 1920, 0, 0),
    f"вертикальный — тоже во всю ширину, «от экрана до экрана»: {vw}x{vh} в {vx},{vy}")
say(placing.title_top(vh, vy, tpl) == 986 - 430, "высокий ролик: заголовок на постоянном месте")
say(placing.title_top(608, 682, tpl) == 682, "невысокий: заголовок над роликом")
base = framing.title_baselines(2, 40, 682, tpl)
say(base[1] == 582 and base[0] == 582 - round(40 * 1.22), f"заголовок в 100 px над роликом: {base}")

print("2а. Настоящий кадр в чужом вертикальном ролике")
# Серые кадры 128x228, как их даёт ffmpeg: чёрное поле (0), сверху чужой
# текст — неподвижные буквы, в середине съёмка — меняется от кадра к кадру.
import random  # noqa: E402
SW, SH = 128, 228


def frames_like(text_rows, shot_rows, shot_cols=(0, SW), dark=False, count=5):
    out = []
    for k in range(count):
        rnd = random.Random(k)
        fr = bytearray(SW * SH)
        for y in text_rows:
            for x in range(20, 108):
                fr[y * SW + x] = 255 if (x * 7 + y) % 3 else 0        # буквы — на месте
        for y in range(*shot_rows):
            for x in range(*shot_cols):
                top = 70 if dark else 250
                fr[y * SW + x] = rnd.randrange(0, top)                 # съёмка — живая
        out.append(bytes(fr))
    return out


box = framing.content_box(frames_like(range(60, 72), (78, 150)), SW, SH)
say(box is not None and box[1] == 78 and box[3] == 149 and box[0] == 0 and box[2] == SW - 1,
    f"поля и чужой текст сверху — съёмка найдена, текст не захвачен: {box}")
box = framing.content_box(frames_like(range(66, 76), (76, 150), dark=True), SW, SH)
say(box is not None and box[1] >= 76 and box[3] == 149,
    f"тёмная съёмка и текст вплотную над ней — текст не захвачен: {box}")
box = framing.content_box(frames_like(range(40, 50), (55, 170), shot_cols=(21, 107)), SW, SH)
say(box is not None and (box[0], box[2]) == (21, 106), f"поля по бокам — обрезаны: {box}")
box = framing.content_box(frames_like(range(40, 50), (55, 170), shot_cols=(0, 70)), SW, SH)
say(box is not None and (box[0], box[2]) == (0, SW - 1),
    f"чёрное только с одного боку (ночь) — ширину не режем: {box}")
say(framing.content_box(frames_like([], (0, SH)), SW, SH) is None, "съёмка на весь кадр — резать нечего")
# 16.12: высокие сцены (2 кадра из 7) с чужой надписью над картинкой и лишним низом.
mixed = frames_like([], (60, 170), count=7)
for k in (2, 5):
    fr = bytearray(frames_like(range(30, 40), (45, 205), count=k + 1)[k])
    mixed[k] = bytes(fr)
box = framing.content_box(mixed, SW, SH)
say(box and 60 <= box[1] <= 62 and 167 <= box[3] <= 169,
    f"сцены разной высоты — окно по общей для всех части, надпись и низ высоких сцен срезаны: {box}")
apart = frames_like([], (20, 120), count=4) + [frames_like([], (100, 210), count=k + 1)[k] for k in range(3)]
box = framing.content_box(apart, SW, SH)
say(box and box[1] <= 22 and box[3] >= 207,
    f"сцены в разных местах кадра — общей части мало, полоса как раньше: {box}")
say(framing.content_box(frames_like(range(60, 72), (0, 0)), SW, SH) is None,
    "одни неподвижные буквы — съёмки не нашёл, не режу")

print("2б. Поля не только чёрные (29.11: белые полосы вышли в готовый ролик)")


def frames_field(top, bottom, shot, side=None, text_rows=(), count=5):
    """Кадры с полями заданной яркости: top/bottom — цвет верхнего и нижнего
    поля, shot — строки съёмки, side — (цвет, ширина) полей по бокам."""
    out = []
    for k in range(count):
        rnd = random.Random(k)
        fr = bytearray(SW * SH)
        for y in range(SH):
            for x in range(SW):
                fr[y * SW + x] = top if y < shot[0] else bottom
        for y in text_rows:
            for x in range(20, 108):
                fr[y * SW + x] = 0 if (x * 7 + y) % 3 else top          # чёрные буквы на поле
        for y in range(*shot):
            for x in range(SW):
                if side and (x < side[1] or x >= SW - side[1]):
                    fr[y * SW + x] = side[0]
                else:
                    fr[y * SW + x] = rnd.randrange(0, 250)
        out.append(bytes(fr))
    return out


box = framing.content_box(frames_field(255, 255, (40, 190)), SW, SH)
say(box == (0, 40, SW - 1, 189), f"белые полосы сверху и снизу — срезаны: {box}")
box = framing.content_box(frames_field(255, 255, (40, 190), text_rows=range(12, 30)), SW, SH)
say(box == (0, 40, SW - 1, 189), f"белая плашка с чёрным текстом над роликом (мем) — ушла: {box}")
box = framing.content_box(frames_field(0, 255, (40, 190)), SW, SH)
say(box == (0, 40, SW - 1, 189), f"сверху чёрное поле, снизу белое — оба срезаны: {box}")
box = framing.content_box(frames_field(200, 200, (0, SH), side=(200, 20)), SW, SH)
say(box == (20, 0, SW - 21, SH - 1), f"серые поля по бокам — срезаны: {box}")
say(framing.content_box(frames_field(255, 255, (0, SH)), SW, SH) is None,
    "съёмка во весь кадр, светлая — резать нечего")

print("2в. Подсказка модели: размытый фон вместо полей, главное в кадре")


def frames_blur(shot=(60, 170), count=5):
    """Вокруг съёмки — размытая копия (плавная, чуть меняется), съёмка — плавная картинка,
    которая двигается. Граница съёмки стоит на месте во всех кадрах."""
    import math
    out = []
    for k in range(count):
        fr = bytearray(SW * SH)
        for y in range(SH):
            for x in range(SW):
                if shot[0] <= y < shot[1]:
                    v = 128 + 100 * math.sin((x + y * 0.5 + k * 7) / 9)
                else:
                    v = 90 + 40 * math.sin((x + k * 5) / 25) + 20 * math.sin(y / 15)
                fr[y * SW + x] = int(v)
        out.append(bytes(fr))
    return out


blur = frames_blur()
say(framing.content_box(blur, SW, SH) is None, "по точкам размытый фон не отличить от съёмки — ровных полей нет")
box = framing.model_box(blur, SW, SH, (0, 0.24, 1, 0.77))
say(box == (0, 60, SW - 1, 169), f"модель назвала края приблизительно — режем по настоящей границе: {box}")
say(framing.model_box(blur, SW, SH, (0, 0, 1, 1)) is None, "модель: съёмка во весь кадр — не режем")
say(framing.model_box(blur, SW, SH, (0, 0.05, 1, 0.95)) is None,
    "модель показала мимо: рядом с её краем нет границы — не режем")


def frames_soft_bottom(shot=(60, 168), count=5):
    """Как размытый фон, но внизу граница съёмки слабая (тёмное на тёмном)."""
    out = []
    for fr in frames_blur(shot, count):
        fr = bytearray(fr)
        for y in range(shot[1], SH):
            fr[y * SW:(y + 1) * SW] = fr[(shot[1] - 1) * SW:shot[1] * SW]
        out.append(bytes(fr))
    return out


soft = frames_soft_bottom()
box = framing.model_box(soft, SW, SH, (0, 0.26, 1, 0.74))
say(box == (0, 60, SW - 1, 167), f"ролик по центру, нижний край слабый — взят зеркально к верхнему: {box}")
box = framing.model_box(soft, SW, SH, (0, 0.26, 1, 0.9))
say(box == (0, 60, SW - 1, SH - 1), f"не по центру — слабый край не режем, только найденный: {box}")
say(framing.look_box([0, 24, 100, 77]) == (0.0, 0.24, 1.0, 0.77) and framing.look_box("мимо") is None
    and framing.look_box([50, 50, 52, 52]) is None, "ответ модели в процентах → доли, мусор отброшен")
print("2в. Чужой текст и лица (03.12)")
_saved_ap = framing._ask_png
per_frame = {b"F0": {"text": [[5, 4, 95, 12], "мусор"], "faces": [[30, 40, 50, 55]]},
             b"F1": {"text": [[12, 84, 88, 91]], "faces": []},
             b"F3": {"text": [[10, 85, 90, 92]], "faces": [[20, 30, 60, 60], [5, 5, 5.5, 5.5]]},
             b"F5": None}
shots_asked = []
framing._ask_png = lambda png, prompt, tokens=300: (shots_asked.append((png, prompt)), per_frame.get(png))[1]
got = framing.marks_hint([b"F0", b"F1", b"F2", b"F3", b"F4", b"F5"])
say([p for p, _ in shots_asked] == [b"F0", b"F1", b"F2", b"F3", b"F4", b"F5"] and "НАЛОЖЕННЫЙ" in shots_asked[0][1],
    f"текст и лица спрашиваются по каждому кадру отдельно: {[p for p, _ in shots_asked]}")
say(got == {"text": [[0.05, 0.04, 0.95, 0.12, 0.333], [0.12, 0.84, 0.88, 0.91, 0.667],
                     [0.1, 0.85, 0.9, 0.92, 0.667]],
            "faces": [[0.3, 0.4, 0.5, 0.55], [0.2, 0.3, 0.6, 0.6]], "frames": 3},
    f"рамки со всех кадров, мусор отброшен; у текста — доля кадров, где на том же месте есть текст: {got}")
say(framing._covers((0.7, 0.2, 0.93, 0.26), (0.0, 0.14, 1.0, 0.28)) is False
    and framing._covers((0.0, 0.14, 1.0, 0.28), (0.7, 0.2, 0.93, 0.26)) is True,
    "ник под строкой титра титр постоянным не делает, а титр поверх ника — ник «есть»")
say("main" in shots_asked[0][1] and "животное" in shots_asked[0][1],
    "по кадру спрашивается и главное в нём (04.12, голубь)")


def shot(data, at):
    s = media.Shot(data)
    s.at = at
    return s


per_frame = {b"G0": {"text": [], "faces": [[30, 10, 50, 25]], "main": [[0, 20, 100, 90]]},
             b"G1": {"text": [], "faces": [], "main": [64, 66, 80, 74]},
             b"G2": {"text": [], "faces": [], "main": "голубь"}}
got = framing.marks_hint([shot(b"G0", 1.25), shot(b"G1", 8.1), shot(b"G2", 9.3)])
say(got["by_frame"] == [{"at": 1.25, "faces": [[0.3, 0.1, 0.5, 0.25]], "main": [0.0, 0.2, 1.0, 0.9], "text": []},
                        {"at": 8.1, "faces": [], "main": [0.64, 0.66, 0.8, 0.74], "text": []},
                        {"at": 9.3, "faces": [], "main": [], "text": []}],
    f"у кадров со временем — лица и главное по кадру (рамка и списком в списке, мусор — пусто): {got['by_frame']}")
per_frame = {b"H0": {"text": [[10, 40, 90, 46]], "faces": []}, b"H1": {"text": [], "faces": []}}
got = framing.marks_hint([shot(b"H0", 2.0), shot(b"H1", 6.0)])
say([f["text"] for f in got["by_frame"]] == [[[0.1, 0.4, 0.9, 0.46]], []],
    f"у кадра со временем — и его текст: по нему надпись размывается в своё время (16.12)")
print("2д. Размытие чужого текста (16.12)")
sub = [0.1, 0.4, 0.9, 0.46]
bf = [{"at": 2.0, "text": []}, {"at": 6.0, "text": [sub]}, {"at": 10.0, "text": [[0.12, 0.41, 0.88, 0.47]]},
      {"at": 14.0, "text": []}, {"at": 18.0, "text": [[0, 0, 1, 0.6]]}]
got = framing.blur_spans(bf, [], 20)
say(got == ([(0.08, 0.38, 0.92, 0.49, 2.0, 14.0)], 1),
    f"надпись на двух кадрах подряд — одна рамка с запасом, от кадра без неё до кадра без неё; "
    f"во весь кадр — не трогаем: {got}")
got = framing.blur_spans(bf, [4.5, 12.0], 20)
say(got == ([(0.08, 0.38, 0.92, 0.49, 4.5, 12.0)], 1), f"время надписи — не дальше склеек её сцен: {got}")
got = framing.blur_spans([{"at": 1, "text": [[0.1, 0.1, 0.3, 0.15]]}, {"at": 3, "text": [[0.6, 0.8, 0.9, 0.85]]}], [], 4)
say(got == ([(0.08, 0.08, 0.32, 0.17, 0.0, 3), (0.58, 0.78, 0.92, 0.87, 1, 4)], 0),
    f"разные надписи — каждая своей рамкой; у первого кадра — с начала, у последнего — до конца: {got}")
got = framing.blur_spans([{"at": 6.0, "text": [[0.1, 0.4, 0.9, 0.46]], "faces": [[0.4, 0.44, 0.6, 0.6]]}], [], 8)
say(got == ([(0.08, 0.38, 0.92, 0.44, 0.0, 8)], 0), f"лицо под надписью не размывается — рамка подрезана до лица: {got}")
got = framing.blur_spans([{"at": 2.0, "text": [[0.3, 0.3, 0.5, 0.36]], "faces": [[0.28, 0.25, 0.52, 0.45]]}], [], 8)
say(got == ([], 1), f"надпись прямо на лице — не трогаем: {got}")
got = framing.blur_spans([{"at": 2.0, "text": [[0.05, 0.4, 0.3, 0.46], [0.06, 0.47, 0.31, 0.53], [0.33, 0.31, 0.67, 0.37]],
                           "faces": [[0.55, 0.53, 0.62, 0.57]]}], [], 8)
say(len(got[0]) == 3 and not any(framing._meet(b, (0.55, 0.53, 0.62, 0.57)) for b in got[0]),
    f"соседние надписи одного кадра не склеиваются в одну рамку на голову (проба 16.12): {got}")
say(framing.blur_spans([], [], 20) == ([], 0) and framing.blur_spans([{"at": 1.0, "faces": []}], [], 5) == ([], 0),
    "текста нет (или разметка старая, без текста по кадрам) — размывать нечего")
framing._ask_png = lambda png, prompt, tokens=300: None
say(framing.marks_hint([b"F0", b"F1"]) is None, "модель не ответила ни по одному кадру — None, монтаж как раньше")
who_asked = []
framing._ask_png = lambda png, prompt, tokens=300: (who_asked.append((png, prompt)), {"people": [
    {"who": "Владимир Путин", "sure": "high", "by": "лицо"}, {"who": "охранник", "sure": "low"},
    "мусор", {"who": ""}]})[1]
frames6 = [b"F0", b"F1", b"F2", b"F3", b"F4", b"F5"]
people = framing.who_hint(frames6)
say(who_asked[-1][0] == frames6 and "Кто на них" in who_asked[-1][1]
    and people == "Владимир Путин (лицо); охранник — не уверен",
    f"«кто в кадре» — отдельным вопросом по всем кадрам: {people!r}")
n = len(who_asked)
say(framing.who_hint([]) == "" and len(who_asked) == n, "кадров нет — про людей не спрашиваем")
framing._ask_png = _saved_ap

say(framing.text_trim([(0.05, 0.03, 0.95, 0.12)], [(0.3, 0.3, 0.6, 0.6)]) == (0.14, 0.0, False),
    "заголовок автора сверху, лицо ниже — верхняя полоса с ним срезается")
say(framing.text_trim([(0.1, 0.86, 0.9, 0.93)], []) == (0.0, 0.16, False),
    "субтитры снизу — нижняя полоса срезается")
say(framing.text_trim([(0.05, 0.03, 0.95, 0.12)], [(0.3, 0.05, 0.6, 0.3)]) == (0.0, 0.0, True),
    "текст сверху рядом с лицом — не режем, лицо важнее")
say(framing.text_trim([(0.1, 0.45, 0.9, 0.52)], []) == (0.0, 0.0, False),
    "текст посреди кадра полосой не срезать")
say(framing.text_trim([(0.72, 0.2, 0.93, 0.27)], []) == (0.0, 0.0, False),
    "ник автора на 20–27 % высоты — ради него треть картинки не режем (проба 03.12)")
say(framing.text_trim([(0.7, 0.02, 0.95, 0.06)], []) == (0.08, 0.0, False),
    "ник у самого края — узкая полоса с ним срезается")
say(framing.text_trim([(0.05, 0.03, 0.95, 0.12, 0.125)], []) == (0.0, 0.0, False),
    "титр вступления (на одном кадре из восьми) — полосу на весь ролик ради него не режем")
got = framing.place_marks(0, 1920, [(0.1, 0.40, 0.9, 0.46, 0.125)], [], 531, 1447)
say(got["grow"] == (0, 0), f"ради разового текста плашки не растут: {got}")
say(framing.text_trim([(0, 0.2, 1, 0.28), (0, 0.68, 1, 0.8)], []) == (0.3, 0.0, False),
    "срезать обе полосы — останется меньше половины ролика: режем одну, меньшую")
# Окно между плашками 531..1447 (rusorama), ролик 1080x1920, по центру y=0.
W1, W2 = 531, 1447
got = framing.place_marks(0, 1920, [], [(0.3, 0.1, 0.6, 0.2)], W1, W2)
say(got["y"] >= W1 - int(0.1 * 1920) + 16 and not got["hit"] and got["grow"] == (0, 0),
    f"лицо наверху под заголовком — ролик опущен, лицо в окне: y {got['y']}")
got = framing.place_marks(0, 1920, [], [(0.3, 0.4, 0.6, 0.5)], W1, W2)
say(got["y"] == 0 and got["grow"] == (0, 0), f"лицо и так в окне, текста нет — не двигаем: {got}")
got = framing.place_marks(0, 1920, [(0.1, 0.62, 0.9, 0.68)], [(0.3, 0.3, 0.6, 0.45)], W1, W2)
t1 = got["y"] + 0.62 * 1920
f1, f2 = got["y"] + 0.3 * 1920, got["y"] + 0.45 * 1920
say(got["left"] == 0 and t1 >= W2 - got["grow"][1] and f1 >= W1 + got["grow"][0] and f2 <= W2 - got["grow"][1],
    f"субтитры посреди ролика — под нижней плашкой, лицо в окне: {got}")
got = framing.place_marks(0, 1920, [(0.1, 0.40, 0.9, 0.46)], [(0.3, 0.25, 0.6, 0.38), (0.3, 0.48, 0.6, 0.66)], W1, W2)
say(not got["hit"] and got["left"] > 0 and got["blocked"],
    f"текст между двумя лицами — лица важнее, текст остался, сказано почему: {got}")
got = framing.place_marks(0, 1920, [(0.1, 0.40, 0.9, 0.46)], [], W1, W2)
say(got["left"] == 0 and max(got["grow"]) <= int((W2 - W1) * framing.PLATE_GROW),
    f"лиц нет — текст закрыт сдвигом и плашкой не больше {framing.PLATE_GROW:.0%} окна: {got}")
# 04.12, голубь: ролик 1322 в окне 698..1444, лиц нет, главное — внизу кадра.
PIGEON = (0.64, 0.80, 0.80, 0.89)
got = framing.place_marks(299, 1322, [(0.12, 0.0, 0.88, 0.15, 1.0)], [], 698, 1444, mains=[PIGEON])
p1, p2 = got["y"] + PIGEON[1] * 1322, got["y"] + PIGEON[3] * 1322
say(p1 >= 698 + got["grow"][0] and p2 <= 1444 - got["grow"][1] - 16,
    f"главное внизу кадра — ролик поднят, главное в окне с запасом: y {got['y']}, голубь {p1:.0f}..{p2:.0f}")
got = framing.place_marks(299, 1322, [], [(0.3, 0.2, 0.45, 0.32)], 698, 1444, mains=[PIGEON])
f1 = got["y"] + 0.2 * 1322
say(f1 >= 698 + max(16, int((1444 - 698) * 0.04)) and not got["hit"],
    f"лицо и главное не влезают вместе — лицо важнее, и не прижато к плашке: y {got['y']}")
got = framing.place_marks(299, 1322, [], [(0.3, 0.2, 0.45, 0.32)], 698, 1444, mains=[(0.0, 0.1, 1.0, 0.95)])
same = framing.place_marks(299, 1322, [], [(0.3, 0.2, 0.45, 0.32)], 698, 1444)
say(got == same, "главное «почти весь кадр» — не в счёт, окно по лицам как раньше")
whole = framing.place_marks(299, 1322, [], [(0.3, 0.2, 0.45, 0.32)], 698, 1444, mains=[PIGEON])
frames_at = [{"at": 1.0, "faces": [(0.3, 0.2, 0.45, 0.32)], "main": ()},
             {"at": 5.0, "faces": [(0.3, 0.2, 0.45, 0.32)], "main": (0.0, 0.1, 1.0, 0.95)},
             {"at": 8.0, "faces": [], "main": PIGEON}]
got = framing.place_scenes([6.6], frames_at, 299, 1322, [], 698, 1444, 1 / 3, whole)
y1, y2 = got[0][1]["y"], got[-1][1]["y"]
say(len(got) == 2 and got[1][0] == 6.6 and y1 + 0.2 * 1322 >= 698 and y2 + PIGEON[3] * 1322 <= 1444 - 16,
    f"две сцены — у каждой своё место: до 6,6 с по лицу (y {y1}), после — по голубю (y {y2})")
centre = framing.place_marks(299, 1322, [], [], 698, 1444)
got = framing.place_scenes([3.0, 6.6], frames_at[:1] + frames_at[2:], 299, 1322, [], 698, 1444, 1 / 2, centre)
say([a for a, _ in got] == [0.0, 3.0, 6.6] and got[1][1] is centre,
    f"сцена без разобранного кадра — место на весь ролик: {[(a, p['y']) for a, p in got]}")
got = framing.place_scenes([6.6], frames_at[:2], 299, 1322, [], 698, 1444, 1 / 2, whole)
say(len(got) == 1, "место во всех сценах одно — одна запись, ролик не дёргается")
say(rendering.layout_note({"text_left": 30, "blocked": True}).endswith("мешало лицо, его не закрываю.")
    and rendering.layout_note({"text_left": 30}).endswith("он поверх самой съёмки.")
    and rendering.layout_note({"text_left": 12}) == "",
    "в «готово» — пометка, если чужой текст закрыть не вышло (мелочь не в счёт)")
asked_frames = []
import vision as _v  # noqa: E402
_saved_ask = _v.ask
_v.ask = lambda png, prompt, **k: (asked_frames.append(prompt), '{"frame": [0, 16, 100, 59]}')[1]
got = framing.frame_hint(os.devnull, "нет-такого-ffmpeg", {"duration": 4})
say(got is None and not asked_frames, "кадр не снялся — модель не спрашиваем, монтаж идёт без подсказки")
_v.ask = _saved_ask

print("2г. Субтитры (04.12): речь → перевод на язык канала → куски на экране")
say(tpl.get("subtitles", {}).get("font") == "Rubik-Bold.ttf", "у шаблона Rusorama субтитры включены")
font_s = common.Font.get(os.path.join(tpl["dir"], tpl["subtitles"]["font"]))
got = subtitles.sub_pieces([[1.0, 3.0, "Hola, ¿qué tal?"]], font_s, 56, 940)
say(got == [(1.0, 3.0, ["Hola, ¿qué tal?"])], f"короткая фраза — один кусок в одну строку: {got}")
long_es = ("Le diste a la señora Huang acceso sin supervisión a tu teléfono y a tu computadora, "
           "¿verdad que sí, señor director de la empresa?")
got = subtitles.sub_pieces([[0.0, 10.0, long_es]], font_s, 56, 940)
say(len(got) >= 2 and all(len(r) <= 2 for _, _, r in got) and got[0][0] == 0.0
    and abs(got[-1][1] - 10.0) < 0.02 and all(abs(got[i][1] - got[i + 1][0]) < 0.02 for i in range(len(got) - 1))
    and " ".join(" ".join(r) for _, _, r in got) == long_es,
    f"длинная фраза — куски по 1–2 строки встык по времени, ни слова не потеряно: {got}")
sizes = [len(" ".join(r)) for _, _, r in got]
say(min(sizes) >= max(sizes) * 0.5, f"куски примерно равные, без хвостика из одного слова: {sizes}")
say(all(font_s.width(line, 56) <= 940 for _, _, r in got for line in r), "ни одна строка не шире места")
got = subtitles.sub_pieces([[0.0, 4.0, "Le diste a la señorita Wong, Alice Wong, sin supervisión"]], font_s, 56, 940)
say(got == [(0.0, 4.0, ["Le diste a la señorita Wong,", "Alice Wong, sin supervisión"])],
    f"две строки — ровные, перенос после запятой, а не «…Wong, Alice / Wong…»: {got}")

_saved_models, _saved_run = subtitles.speech_models, media._run
subtitles.speech_models = lambda say=None: [os.path.join(subtitles.WHISPER_DIR, "m.bin")]
runs = []


def whisper_run(cmd, timeout, cwd=None, step=""):
    runs.append(cmd[cmd.index("-af") + 1])
    if "use_gpu=true" in runs[-1]:
        return subprocess.CompletedProcess(cmd, 1, b"", b"ggml_vulkan: no device")
    with open(os.path.join(cwd, "speech.json"), "w", encoding="utf-8") as f:
        for s, e, t in ((0, 5440, "You gave Miss Wong,"), (5440, 8620, "  access to your   phone "),
                        (9000, 9400, "[Music]"), (9400, 9900, "♪ ♪"), (10600, 13290, "I did not, sir."),
                        (13290, 13290, "However."), (13000, 14000, "You think?"),
                        (14000, 15000, "you think?")):
            f.write(json.dumps({"start": s, "end": e, "text": t}) + "\n")
        # так фильтр пишет кавычки в тексте — без экранирования (проба 04.12)
        f.write('{"start":15000,"end":16500,"text":""和其他人的成功""}\n' * 2)
        f.write(json.dumps({"start": 16500, "end": 18000, "text": "中文字幕:孟靖雄"}) + "\n")
        f.write(json.dumps({"start": 18000, "end": 19000, "text": "Спасибо за просмотр!"}) + "\n")
        for s, e, t in ((19000, 20000, "《新鮮》"), (20000, 32080, "Это очень важный, очень важный, очень"),
                        (32080, 39990, "важный, очень важный."), (40000, 41000, "No, no, no, sir."),
                        (41000, 42000, "Muy, muy importante.")):
            f.write(json.dumps({"start": s, "end": e, "text": t}, ensure_ascii=False) + "\n")
    return subprocess.CompletedProcess(cmd, 0, b"", b"")


media._run = whisper_run
wdir = os.path.join(tmp, "w1")
os.makedirs(wdir, exist_ok=True)
segs = subtitles.transcribe("src.mp4", "ffmpeg", {"audio": True, "duration": 15}, wdir)
say(segs == [[0.0, 5.44, "You gave Miss Wong,"], [5.44, 8.62, "access to your phone"],
             [10.6, 13.29, "I did not, sir. However."], [13.29, 14.0, "You think?"],
             [15.0, 16.5, "和其他人的成功"], [40.0, 41.0, "No, no, no, sir."],
             [41.0, 42.0, "Muy, muy importante."]],
    f"фразы распознавания: без «[Music]», «♪» и зацикленных повторов, хвост на стыке — к прошлой, "
    f"без наложений: {segs}")
say(len(runs) == 2 and "use_gpu=false" in runs[1] and "model=../tools/whisper/m.bin" in runs[1]
    and ":\\" not in runs[1] and "C:" not in runs[1],
    f"видеокарта не завелась — то же на процессоре; пути к моделям без «C:»: {runs[-1]}")
runs.clear()
say(subtitles.transcribe("src.mp4", "ffmpeg", {"audio": False, "duration": 15}, wdir) == [] and not runs,
    "у ролика нет звука — распознавание не запускается")
media._run = lambda cmd, timeout, cwd=None, step="": subprocess.CompletedProcess(cmd, 0, b"", b"")
say(subtitles.transcribe("src.mp4", "ffmpeg", {"audio": True, "duration": 15}, wdir) == [],
    "речи нет (whisper не записал ни фразы) — пусто, без ошибки")
media._run = lambda cmd, timeout, cwd=None, step="": subprocess.CompletedProcess(cmd, 1, b"", b"boom")
try:
    subtitles.transcribe("src.mp4", "ffmpeg", {"audio": True, "duration": 15}, wdir)
    say(False, "сломанное распознавание прошло молча")
except common.MontageError as e:
    say("речь не распознал" in str(e) and "boom" in str(e), f"сломалось — честная ошибка: {e}")
subtitles.speech_models, media._run = _saved_models, _saved_run
say(subtitles._looped("Один, один, один, один, один") and subtitles._looped("Uno uno uno uno uno uno")
    and not subtitles._looped("No, no, no, no, sir.") and not subtitles._looped("Muy, muy importante."),
    "одно слово пять раз подряд — whisper поёт по кругу (04.12, голубь); «no, no, no, no» — речь")
say(subtitles.speech_text([[0, 1, "uno"], [1, 2, "dos"]]) == "uno dos"
    and subtitles.speech_text([[0, 1, "палка " * 2000]]).endswith(" …"),
    "речь в разбор — одной строкой, длинная обрезана по слову")

import hashlib  # noqa: E402
_saved_dl, _saved_list = linkfetch._download_file, subtitles.SPEECH_MODELS
downloads, said_dl = [], []


def fake_dl(url, dest, timeout=600):
    downloads.append(url)
    with open(dest, "wb") as f:
        f.write(b"abc")
    return hashlib.sha256(b"abc" if "good" in url else b"xyz").hexdigest()


linkfetch._download_file = fake_dl
subtitles.SPEECH_MODELS = (("a.bin", "http://good/a", 3, hashlib.sha256(b"abc").hexdigest()),)
got = subtitles.speech_models(say=said_dl.append)
again = subtitles.speech_models(say=said_dl.append)
say(got == again == [os.path.join(subtitles.WHISPER_DIR, "a.bin")] and downloads == ["http://good/a"]
    and os.path.getsize(got[0]) == 3, f"модель качается один раз, дальше берётся с диска: {downloads}")
subtitles.SPEECH_MODELS = (("b.bin", "http://bad/b", 3, hashlib.sha256(b"abc").hexdigest()),)
try:
    subtitles.speech_models()
    say(False, "битая модель прошла")
except common.MontageError as e:
    left = sorted(os.listdir(subtitles.WHISPER_DIR))
    say("битой" in str(e) and left == ["a.bin"], f"битая модель — ошибка, на диске ничего не осталось: {left}")
linkfetch._download_file, subtitles.SPEECH_MODELS = _saved_dl, _saved_list

import vision as _vs  # noqa: E402
_saved_text = _vs.ask_text
tr_asked = []
tr_answers = [{"lines": ["¿Le diste a la señorita Huang,"]},
              {"lines": ["Le diste a la señorita Huang,", "acceso a tu teléfono", "¿Primera pista, Sherlock?"]}]
_vs.ask_text = lambda prompt, *a, **k: (tr_asked.append(prompt), json.dumps(tr_answers.pop(0)))[1]
three = [[0.0, 5.44, "You gave Miss Wong,"], [5.44, 8.62, "access to your phone"],
         [17.9, 19.4, "What was the first clue, Sherlock?"]]
got = subtitles.translate_subs(three, tpl, "Надписи: HUANG: I DID NOT BELIEVE ALICE HUANG WAS A CHINESE SPY")
say(got == [[0.0, 5.44, "Le diste a la señorita Huang,"], [5.44, 8.62, "acceso a tu teléfono"],
            [17.9, 19.4, "¿Primera pista, Sherlock?"]],
    f"перевод — фраза к фразе, время то же: {got}")
say("español latinoamericano" in tr_asked[0] and "ALICE HUANG" in tr_asked[0]
    and "как в надписях на экране" in tr_asked[0] and "1 строк, а фраз 3" in tr_asked[1],
    "модели даны язык канала и надписи с экрана (имена); не то число строк — переспросили")
tr_answers[:] = [{"lines": ["uno"]}, {"lines": ["uno", "dos"]}]
try:
    subtitles.translate_subs(three, tpl)
    say(False, "перевод не по числу фраз принят")
except common.MontageError as e:
    say("не перевёл" in str(e), f"дважды не то число строк — честная ошибка: {e}")
_vs.ask_text = _saved_text

print("3. Чистка текстов")
say(writing._clean_title("«Putin» llega a Pekín 🇨🇳. #news", font) == "PUTIN LLEGA A PEKÍN",
    "заголовок: без кавычек, эмодзи, хэштегов и точки, капсом")
long_caption = ("Primera frase del vídeo. " * 40) + "Más en https://x.com/a @autor #rusia #putin #historia"
cap = writing._clean_caption(long_caption, 450)
say(writing._utf16(cap) <= 450 and "https" not in cap and "@autor" not in cap and "#rusia" in cap,
    f"описание: ≤450 знаков UTF-16, без ссылок и @, хэштеги сохранены ({writing._utf16(cap)})")
long_q = "Una frase larga del texto. " * 30 + "Final.\n👀 ¿Y tú qué harías en su lugar?"
cap = writing._clean_caption(long_q, 500, head="👰 PUTIN ENTRE NOVIAS", max_tags=0)
say(writing._utf16(cap) <= 500 and cap.endswith("Una frase larga del texto.\n👀 ¿Y tú qué harías en su lugar?")
    and cap.startswith("👰 PUTIN ENTRE NOVIAS\n\nUna frase"),
    f"длинное описание с вопросом — режется середина, вопрос в конце остаётся ({writing._utf16(cap)})")
cap = writing._clean_caption("Uno. " * 150 + "🤔 ¿Seguro?", 300)
say(writing._utf16(cap) <= 300 and cap.endswith("Uno. 🤔 ¿Seguro?"),
    "вопрос в той же строке — тоже остаётся, через пробел")
cap = writing._clean_caption("Detrás está la firma @autor_x, especialista en esto.", 500, max_tags=0)
say(cap == "Detrás está la firma, especialista en esto.", f"ник вырезан вместе с пробелом перед ним: {cap}")
say(writing._clean_title("Kim rompe el protocolo | y recibe a Putin", font, upper=False)
    == "Kim rompe el protocolo | y recibe a Putin", "для текста поста заголовок — обычными буквами")
post = writing._clean_caption("Kim recibió a Putin en el aeropuerto. La #OTAN responde con dureza. "
                              "#rusia #putin #corea #RUSIA", 500, head="Kim rompe el protocolo | y recibe a Putin")
say(post == ("Kim rompe el protocolo y recibe a Putin\n\n"
             "Kim recibió a Putin en el aeropuerto. La OTAN responde con dureza.\n\n"
             "#OTAN #rusia #putin #corea"),
    f"текст поста: заголовок / описание / хэштеги через пустую строку, без повторов:\n{post}")
post = writing._clean_caption(long_caption, 500, head="Un titular de prueba")
parts = post.split("\n\n")
say(writing._utf16(post) <= 500 and parts[0] == "Un titular de prueba" and parts[-1].startswith("#rusia"),
    f"длинное описание укорочено, заголовок и хэштеги на месте ({writing._utf16(post)} знаков)")
post = writing._clean_caption("😀" * 600 + " #a", 500, head="T")
say(writing._utf16(post) <= 500 and post.endswith("#a"), "описание из одних эмодзи — режется без зацикливания")

print("3б. Тексты: раскадровка → разбор → заголовок и описание-мысль")
import vision  # noqa: E402
asked, answers = [], {}


def fake_ask(png, prompt, **k):
    asked.append(("look", prompt, k))
    if answers["look"] is None:
        raise RuntimeError("сервис молчит")
    return json.dumps(answers["look"], ensure_ascii=False)


def fake_ask_text(prompt, *a, **k):
    asked.append(("write", prompt, a))
    return json.dumps(answers["write"].pop(0), ensure_ascii=False)


def texts_err(*a, **k):
    try:
        writing.write_texts(*a, **k)
    except common.MontageError as e:
        return str(e)
    return ""


saved_vision = (vision.ask, vision.ask_text)
vision.ask, vision.ask_text = fake_ask, fake_ask_text
LOOK_OK = {"kind": "нарезка/сравнение", "people": ["Трамп", "Си Цзиньпин"],
           "theme": "сравнение ВВС четырёх держав", "sure": "high", "unclear": ""}
GOOD = {"variants": ["Quién manda | en el cielo", "Cuatro gallos | y un solo cielo",
                     "Alas de acero, | egos de titanio", "Cuatro gallos y un solo cielo"],
        "title": "Quién manda | en el cielo", "title_emoji": "✈️",
        "caption": "Cada uno presume de sus alas, pero la verdadera pelea no está en el aire.",
        "hashtags": ["#Aviación", "Geopolítica", "#China"],
        "title_ru": "Кто правит в небе | решается на земле",
        "caption_ru": "Каждый красуется своими крыльями, но настоящая схватка идёт не в воздухе."}
answers.update(look=LOOK_OK, write=[dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "")
say(out["title"] == "QUIÉN MANDA | EN EL CIELO", f"заголовок от модели: {out['title']}")
say(asked[0][0] == "look" and asked[0][2].get("shrink") == 1 and "Подписи у ролика нет" in asked[0][1],
    "сначала — разбор раскадровки в полный размер (не ужатый кадр)")
say("сравнение ВВС четырёх держав" in asked[1][1] and '"sure"' not in asked[1][1]
    and "En septiembre de 2016" in asked[1][1] and "¿Qué opinas?" in asked[1][1]
    and "Только 2–3 слова" in asked[1][1] and "не длиннее 28 знаков" in asked[1][1],
    "текст пишется по разбору, по правилам и образцам из промпта человека (27.11)")
say("Правила канала:\nЧувствительная лексика" in asked[1][1] and "equipo militar" in asked[1][1]
    and "Никакой искусственной цензуры" in asked[1][1],
    "правила чувствительной лексики — в запросе модели")
say("хэштегов в посте у канала нет" in asked[1][1] and "один уместный тематический эмодзи" in asked[1][1],
    "модели сказано: без хэштегов, эмодзи к заголовку — отдельным полем")
say(out["caption"] == ("✈️ QUIÉN MANDA EN EL CIELO\n\n"
                       "Cada uno presume de sus alas, pero la verdadera pelea no está en el aire."),
    f"пост: заголовок капсом с эмодзи, хэштеги модели выброшены:\n{out['caption']}")
answers.update(look=LOOK_OK, write=[dict(GOOD, title_emoji="avión 🔥🔥🔥🔥🔥")])
say(writing.write_texts(tpl, "", "", b"PNG", "")["caption"].startswith("QUIÉN MANDA"),
    "вместо эмодзи прислала слова — заголовок без эмодзи, а не с мусором")
tagged = copy.deepcopy(tpl)
tagged["texts"].update(hashtags=5, title_emoji=False, post_title_upper=False, rules="")
asked.clear()
answers.update(look=LOOK_OK, write=[dict(GOOD)])
out = writing.write_texts(tagged, "", "", b"PNG", "")
say(out["caption"] == ("Quién manda en el cielo\n\n"
                       "Cada uno presume de sus alas, pero la verdadera pelea no está en el aire.\n\n"
                       "#Aviación #Geopolítica #China")
    and "Правила канала" not in asked[1][1] and "3–5 хэштегов" in asked[1][1],
    f"шаблон с хэштегами — отдельным полем и вниз блоком, «#» дописан сам:\n{out['caption']}")
say(out["variants"] == ["Cuatro gallos | y un solo cielo", "Alas de acero, | egos de titanio"],
    f"другие заголовки — без выбранного и без повторов: {out['variants']}")
say(out["title_ru"] == "Кто правит в небе решается на земле" and out["caption_ru"].startswith("Каждый"),
    "перевод на русский — для сообщения «готово»")
say(out["theme"] == "сравнение ВВС четырёх держав", "тема ролика из разбора — для памяти шаблона")
say("О канале: канал о политике" in asked[1][1] and "Что человек" not in asked[1][1],
    "память пуста — «О канале» из шаблона, примеров принятого и отвергнутого нет")

asked.clear()
answers.update(look=dict(LOOK_OK, sure="low", unclear="кто на кадрах"), write=[dict(GOOD)])
err = texts_err(tpl, "", "", b"PNG", "")
say("не понял" in err and "кто на кадрах" in err and len(asked) == 1,
    f"не понял ролик, а подсказки нет — просит её, а не выдумывает: {err}")
asked.clear()
answers.update(write=[dict(GOOD)])
out = writing.write_texts(tpl, "Trump, Xi, Putin y Modi: fuerzas aéreas", "", b"PNG", "")
say(out["title"] and "Подпись автора ролика: «Trump" in asked[1][1],
    "с подписью автора — пишет и при неуверенном разборе")
asked.clear()
answers.update(look=None, write=[dict(GOOD)])
err = texts_err(tpl, "", "", b"PNG", "")
say("не разобрала" in err and not [a for a in asked if a[0] == "write"],
    "разбор не удался и подписи нет — честная ошибка")
out = writing.write_texts(tpl, "Putin y Kim", "", b"PNG", "")
say(out["title"], "разбор не удался, но подпись есть — пишет по подписи")

asked.clear()
bad = dict(GOOD, caption="En el video aparecen cuatro líderes con sus aviones.")
answers.update(look=LOOK_OK, write=[dict(bad), dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "")
writes = [a for a in asked if a[0] == "write"]
say(len(writes) == 2 and "«en el video»" in writes[1][1] and "«aparecen»" in writes[1][1]
    and out["caption"].split("\n\n")[1].startswith("Cada uno"),
    "запрещённый оборот («en el video») — один раз просит переписать")
asked.clear()
answers.update(write=[dict(bad), dict(bad)])
out = writing.write_texts(tpl, "", "", b"PNG", "")
say(len([a for a in asked if a[0] == "write"]) == 2 and "En el video" in out["caption"],
    "второй раз — берёт как есть: монтаж из-за слова не встаёт")
say(writing._avoided("desaparece", ["aparece"]) == [], "«aparece» не ловится внутри «desaparece»")

# 04.12: что говорят в ролике — и в разбор кадров, и в факты для текста.
asked.clear()
answers.update(look=LOOK_OK, write=[dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "", speech="What was the first clue, Sherlock?")
say("Звук ролика" in asked[0][1] and "может быть песня" in asked[0][1] and "Sherlock" in asked[0][1]
    and "Что говорят в ролике" in out["facts"] and "Sherlock" in asked[1][1],
    "распознанный звук — в разборе кадров (речь или песня — решает разбор), речь — в фактах для текста")
say(out["voice"] == "", f"разбор не сказал, что звучит, — как раньше, речь: {out['voice']!r}")
say('"voice"' in asked[0][1] and "song" in asked[0][1], "разбор кадров спрашивает, речь звучит или песня")
asked.clear()
answers.update(look=dict(LOOK_OK, voice="song"), write=[dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "", speech="Сама не знаю, сердце бьётся, а чего?")
say(out["voice"] == "song" and "сердце" not in out["facts"] and "сердце" not in asked[1][1]
    and "Звучит песня" in out["facts"] and '"voice"' not in out["facts"],
    "звучит песня (04.12, нарезка под трек) — слова песни не идут в текст как «что говорят»")
asked.clear()
answers.update(look=dict(LOOK_OK, voice="speech"), write=[dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "", speech="What was the first clue, Sherlock?")
say(out["voice"] == "speech" and "Sherlock" in out["facts"], "речь — речь, как раньше")
asked.clear()
answers.update(look=dict(LOOK_OK, voice="song"), write=[dict(GOOD)])
out = writing.write_texts(tpl, "", "", b"PNG", "")
say(out["voice"] == "" and "Звучит песня" not in out["facts"],
    "речь не распознана — про песню и не спрашиваем: субтитров нет и так")

asked.clear()
answers.update(write=[dict(GOOD)])
out = writing.write_texts(tpl, "Putin llega a Pekín", "", b"", "Mi titular | propio",
                          rejected=("TÍTULO VIEJO", "descripción vieja"))
say(out["title"] == "MI TITULAR | PROPIO" and out["variants"] == []
    and not [a for a in asked if a[0] == "look"],
    "свой заголовок человека — как есть, без вариантов; без раскадровки — без разбора")
say("не зашёл" in asked[-1][1] and "«Título viejo» / «descripción vieja»" in asked[-1][1],
    "«Всё заново»: модели показан отвергнутый вариант")

# Переделка кнопкой (27.11): только заголовок, только описание — по прошлому разбору.
OLD_POST = "👰 PUTIN ENTRE NOVIAS\n\nEran modelos, no novias.\n🤔 ¿Te imaginas algo así?"
FACTS = "Разбор по кадрам: {\"theme\": \"Путин и невесты на Красной площади\"}"
asked.clear()
answers.update(write=[dict(GOOD, caption="Otra cosa que no debe usarse.", hashtags=["#x"])])
out = writing.write_texts(tpl, "", rejected=("PUTIN | ENTRE NOVIAS", OLD_POST), redo="title",
                          facts=FACTS, keep="Eran modelos, no novias.\n🤔 ¿Te imaginas algo así?")
say(not [a for a in asked if a[0] == "look"] and "Путин и невесты" in asked[-1][1],
    "«Заголовок»: разбор ролика — из прошлого раза, раскадровку заново не смотрит")
say("Нужен только новый заголовок" in asked[-1][1] and "«👰 PUTIN ENTRE NOVIAS»" in asked[-1][1]
    and "«Eran modelos, no novias. 🤔 ¿Te imaginas algo así?»" in asked[-1][1],
    "«Заголовок»: модели сказано, что описание остаётся, и какой заголовок не зашёл")
say(out["caption"] == ("✈️ QUIÉN MANDA EN EL CIELO\n\n"
                       "Eran modelos, no novias.\n🤔 ¿Te imaginas algo así?")
    and out["title"] == "QUIÉN MANDA | EN EL CIELO" and out["facts"] == FACTS,
    f"«Заголовок»: новый заголовок, описание прежнее слово в слово:\n{out['caption']}")
asked.clear()
answers.update(write=[dict(GOOD, title="Otro título", title_emoji="🔥")])
out = writing.write_texts(tpl, "", user_title="PUTIN | ENTRE NOVIAS",
                          rejected=("PUTIN | ENTRE NOVIAS", OLD_POST), redo="caption", facts=FACTS,
                          keep="👰 PUTIN ENTRE NOVIAS")
say("Прошлое описание человеку не зашло" in asked[-1][1] and "Заголовок уже выбран: «PUTIN | ENTRE NOVIAS»"
    in asked[-1][1] and "по-другому построенный вопрос в конце" in asked[-1][1],
    "«Описание»: заголовок оставить, прошлое описание показано как не зашедшее")
say(out["caption"] == ("👰 PUTIN ENTRE NOVIAS\n\n"
                       "Cada uno presume de sus alas, pero la verdadera pelea no está en el aire.")
    and out["title"] == "PUTIN | ENTRE NOVIAS",
    f"«Описание»: первая строка поста — прежняя (с тем же эмодзи), описание новое:\n{out['caption']}")
asked.clear()
longer = "Primera idea larga sobre el tema del vídeo. " * 14 + "¿Y tú qué harías?"
answers.update(write=[dict(GOOD, caption=longer), dict(GOOD)])
out = writing.write_texts(tpl, "", facts=FACTS)
say(len([a for a in asked if a[0] == "write"]) == 2 and "длиннее, чем помещается" in asked[-1][1]
    and "вопрос в конце оставь" in asked[-1][1] and out["caption"].endswith("en el aire."),
    "описание не влезает в пост (обрезка съела бы вопрос) — один раз просит сократить")
asked.clear()
answers.update(write=[dict(GOOD, title="Cuatro siluetas | y sus escuadrones"), dict(GOOD)])
out = writing.write_texts(tpl, "", facts=FACTS)
say(len([a for a in asked if a[0] == "write"]) == 2
    and "заголовок «Cuatro siluetas y sus escuadrones» длиннее 28 знаков" in asked[-1][1]
    and out["title"] == "QUIÉN MANDA | EN EL CIELO",
    "заголовок длиннее нормы шаблона (2–3 слова, 28 знаков) — один раз просит короче")
REAL_WRITE = writing.write_texts
vision.ask, vision.ask_text = saved_vision

print("4. Скачивание: причины по тексту ошибки")
cases = {
    "ERROR: [Instagram] X: Unable to download webpage: HTTP Error 429: Too Many Requests": "login",
    "ERROR: [Instagram] X: Requested content is not available, rate-limit reached or login required": "login",
    "ERROR: [Instagram] X: Unable to download webpage: Failed to perform, curl: (28) Resolving timed out": "network",
    "ERROR: Unsupported URL: https://example.com/": "unsupported",
    "ERROR: [Instagram] X: Unable to extract shared data; please report this issue": "broken",
    "ERROR: [youtube] X: Private video. Sign in if you've been granted access": "gone",
    # живьём 25.11: этот текст уходил в «непонятные», и цепочка зря качала ночную
    "ERROR: [youtube] BaW_jenozKc: This video is unavailable": "gone",
}
for text, want in cases.items():
    say(linkfetch.classify(text) == want, f"{want:11} ← {text[:60]}…")


class Fake:
    """Подставной yt-dlp: по способу — что ответить."""

    def __init__(self, answers):
        self.answers = answers          # способ -> список (код, out, err) по очереди
        self.calls = []
        self.refreshed = []

    def ensure(self, method, refresh=False):
        if refresh:
            self.refreshed.append(method)
        return f"/bin/{method}", bool(refresh and method in self.updates)

    def run(self, method, path, url, outdir, probe=False):
        self.calls.append(method)
        answer = self.answers.get(method, [(1, "", "ERROR: no answer")])
        code, out, err = answer.pop(0) if len(answer) > 1 else answer[0]
        if code == 0 and not probe:
            video = os.path.join(outdir, "source.mp4")
            with open(video, "wb") as f:
                f.write(b"x" * 100)
            with open(os.path.join(outdir, "source.info.json"), "w", encoding="utf-8") as f:
                json.dump({"description": "Kim recibe a Putin", "uploader": "autor"}, f)
            out = video + "\n"
        return code, out, err


def chain(answers, updates=(), url="https://www.instagram.com/reel/AAA/"):
    fake = Fake(answers)
    fake.updates = set(updates)
    linkfetch.ensure, linkfetch._run = fake.ensure, fake.run
    linkfetch.version = lambda method: "2026.11.23"
    linkfetch._ask_model = lambda text: ""
    linkfetch.time.sleep = lambda s: None
    try:
        result = linkfetch.fetch(url, os.path.join(tmp, "dl"), say=lambda t: None)
        return fake, result, None
    except linkfetch.FetchError as e:
        return fake, None, e


DNS = (1, "", "ERROR: [Instagram] X: Unable to download webpage: curl: (28) Resolving timed out")
OKAY = (0, "", "")
fake, result, err = chain({"stable-py": [DNS], "stable-exe": [OKAY]})
say(result and fake.calls == ["stable-py", "stable-exe"], f"нет связи у одного способа — другой: {fake.calls}")
say(linkfetch._state().get("good") == "stable-exe", "сработавший способ запомнен")
fake, result, err = chain({"stable-exe": [OKAY]})
say(fake.calls == ["stable-exe"], "следующий раз — сразу запомненным способом")

linkfetch._update(good="")
BROKEN = (1, "", "ERROR: [Instagram] X: Unable to extract video url; please report this issue")
fake, result, err = chain({"stable-py": [BROKEN, OKAY]}, updates={"stable-py"})
say(result and fake.calls == ["stable-py", "stable-py"] and fake.refreshed == ["stable-py"]
    and any("обновил" in n for n in result[2]),
    f"«сайт поменялся» — обновиться и ещё раз: {fake.calls}, заметки {result and result[2]}")

linkfetch._update(good="")
fake, result, err = chain({"stable-py": [BROKEN], "stable-exe": [BROKEN], "nightly-py": [OKAY]})
say(result and fake.calls[-1] == "nightly-py", f"обновление не помогло — ночная сборка: {fake.calls}")

linkfetch._update(good="")
LOGIN = (1, "", "ERROR: [Instagram] X: Unable to download webpage: HTTP Error 429: Too Many Requests")
fake, result, err = chain({"stable-py": [LOGIN], "stable-exe": [LOGIN]})
say(err and err.kind == "login" and not any(c.startswith("nightly") for c in fake.calls),
    f"«нужен вход» — ночную не качаем зря, причина login: {fake.calls}")
text = linkfetch.explain(err)
say("/login" in text and "ЗАПАСНОЙ" in text, "человеку сказано, как дать вход запасного аккаунта (/login)")

from montaj import iglogin as _ig  # noqa: E402
_ig.refresh = lambda timeout=40: True
fake, result, err = chain({"stable-py": [LOGIN, OKAY]})
say(result and fake.calls == ["stable-py", "stable-py"] and "обновил вход в Instagram" in result[2],
    f"вход устарел, а окно входа было — свежие cookies из него и сразу ещё раз: {fake.calls}")
_ig.refresh = lambda timeout=40: False

GONE = (1, "", "ERROR: [Instagram] X: This content isn't available")
fake, result, err = chain({"stable-py": [GONE]})
say(err and err.kind == "gone" and fake.calls == ["stable-py"], "ролик удалён — сразу честный ответ")

print("5. Cookies")
good = ("# Netscape HTTP Cookie File\n"
        ".instagram.com\tTRUE\t/\tTRUE\t1900000000\tsessionid\tabc123\n"
        ".instagram.com\tTRUE\t/\tTRUE\t1900000000\tcsrftoken\tz\n").encode()
say("приняты" in linkfetch.save_cookies(good) and linkfetch.has_cookies(), "файл с sessionid принят")
for bad, why in ((b"just text", "не тот формат"),
                 (good.replace(b"sessionid", b"ds_user"), "без входа (sessionid)"),
                 (good.replace(b"instagram", b"example"), "не Instagram")):
    try:
        linkfetch.save_cookies(bad)
        say(False, f"отбит: {why}")
    except ValueError:
        say(True, f"отбит: {why}")

print("5б. Вход окном браузера (/login), без файла cookies")
from montaj import iglogin  # noqa: E402
iglogin.PROFILE = os.path.join(tmp, "montage", "browser")
devtools = [
    {"domain": ".instagram.com", "name": "csrftoken", "value": "c", "path": "/", "secure": True,
     "httpOnly": False, "expires": 1900000000.5},
    {"domain": ".instagram.com", "name": "sessionid", "value": "s", "path": "/", "secure": True,
     "httpOnly": True, "expires": 1900000000},
]
text = iglogin.to_netscape(devtools)
say("#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t1900000000\tsessionid\ts" in text,
    "cookies из DevTools → строка cookies.txt, как её читает yt-dlp")
say("приняты" in linkfetch.save_cookies(text), "такой файл проходит проверку входа")


class Proc:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


polls = {"n": 0}


def cookies_after(n):
    def get(port):
        polls["n"] += 1
        return devtools if polls["n"] >= n else devtools[:1]
    return get


proc = Proc()
closed = []
iglogin._launch = lambda url, headless=False: (proc, 1)
iglogin._close = lambda p, port: closed.append(port)
iglogin.instagram_cookies = cookies_after(3)
iglogin.time.sleep = lambda s: None
msg_text = iglogin.login(timeout=60, poll=0)
say("приняты" in msg_text and polls["n"] >= 3 and closed, "ждём, пока человек войдёт; вошёл — записали и закрыли окно")
proc.code = 0
polls["n"] = 0
try:
    iglogin.login(timeout=60, poll=0)
    say(False, "закрытое до входа окно — ошибка")
except iglogin.LoginError as e:
    say("закрыли" in str(e), f"окно закрыли до входа — честно: {e}")

print("6. Бот: тема «Монтаж»")
GROUP, MONT, STOCK = "-1001", 7, 9
with open(os.path.join(tmp, "telegram.json"), "w", encoding="utf-8") as f:
    json.dump({"token": "1:T", "owner": "42", "groups": [{"id": GROUP, "title": "Rusorama"}]}, f)
sent, api = [], []


def fake_call(method, params=None, timeout=70, _retry=True):
    api.append((method, params))
    if method == "getMe":
        return {"ok": True, "result": {"id": 99, "username": "testbot",
                                       "can_read_all_group_messages": True}}
    if method == "getFile":
        return {"ok": False, "description": "нет"}
    return {"ok": True, "result": {}}


telegram_bot._call = fake_call
marks = []
telegram_bot.send = lambda text, *a, **k: sent.append(text) or marks.append((text, k.get("markup"))) or True
telegram_bot._ME.clear()
started = []
montaj.start = orders.start = lambda: started.append(1)


def msg(text="", thread=MONT, **extra):
    m = {"message_id": 100 + len(api), "chat": {"id": int(GROUP), "type": "supergroup",
                                               "is_forum": True},
         "from": {"id": 42}, "text": text, "is_topic_message": True,
         "message_thread_id": thread}
    m.update(extra)
    return m


telegram_bot._handle(msg(thread=MONT, text="", forum_topic_created={"name": "Монтаж"}))
say(telegram_bot.shelf_home("montage") and telegram_bot.shelf_home("montage")[1] == MONT,
    "тема «Монтаж» стала монтажом по названию")
say(sent and "шаблону «Rusorama»" in sent[-1] and "Запасы не назначены" in sent[-1],
    "бот сказал, что умеет, и что запасов нет")
telegram_bot._handle(msg(thread=STOCK, text="/here запасы"))
say(telegram_bot.shelf_home("stock") and telegram_bot.shelf_home("stock")[1] == STOCK, "запасы назначены")

sent.clear()
url = "https://www.instagram.com/reel/DAbc123/"
telegram_bot._handle(msg(text=f"{url} PUTIN EN PEKÍN", entities=[]))
row = jobs.montage_get(1)
say(row and row["url"] == url.rstrip("/") and row["note"] == "PUTIN EN PEKÍN"
    and row["thread"] == str(MONT),
    "ссылка в теме монтажа — заказ монтажа, текст рядом — свой заголовок")
say(jobs.links_waiting() == 0, "в подборку ссылок она НЕ попала")
say(started and any("Взял в монтаж: #1" in s for s in sent), "заказ принят, поток монтажа поднят")
sent.clear()
telegram_bot._handle(msg(text=url))
say(any("уже в очереди" in s for s in sent) and jobs.montage_get(2) is None, "та же ссылка второй раз не берётся")
telegram_bot._handle(msg(text=url + " заново"))
say(jobs.montage_get(2) is not None, "со словом «заново» — берётся")
telegram_bot._handle(msg(thread=3, text="https://www.instagram.com/reel/OTHER/"))
say(jobs.montage_get(3) is None and jobs.links_waiting() == 1, "в другой теме ссылка идёт в подборку, как раньше")

api.clear()
cookie_msg = msg(text="", document={"file_id": "F1", "file_name": "www.instagram.com_cookies.txt",
                                    "mime_type": "text/plain"})
saved = []
telegram_bot._download = lambda file_id, dest, size_mb=0: (
    open(os.path.join(dest, "c.txt"), "wb").write(good) and os.path.join(dest, "c.txt"))
linkfetch.save_cookies = lambda raw: saved.append(raw) or "Cookies Instagram приняты."
telegram_bot._handle(cookie_msg)
say(saved == [good] and any(m == "deleteMessage" for m, _ in api),
    "cookies.txt от владельца принят, сообщение с ним удалено из чата")
saved.clear()
cookie_msg["from"] = {"id": 555}
telegram_bot._handle(cookie_msg)
say(not saved, "cookies от чужого участника не принимаются")

logins = []
iglogin.browser = lambda: "edge.exe"
iglogin.login = lambda: logins.append(1) or "Cookies Instagram приняты."
sent.clear()
telegram_bot._handle(msg(text="/login"))
for t in threading.enumerate():
    if t.name == "ig-login":
        t.join(5)
say(logins and any("окно входа" in s for s in sent) and any(s.startswith("✅") for s in sent),
    "/login от владельца — окно входа на компьютере, итог в теме")
logins.clear()
other_login = msg(text="/login")
other_login["from"] = {"id": 555}
telegram_bot._handle(other_login)
say(not logins, "/login от чужого участника — молчим")

setup = telegram_bot.setup()
say("montage" in setup["order"] and setup["jobs"]["montage"]["topic"] == str(MONT),
    "в окне видно дело «Монтаж» и его тема")

print("7. Заказ до «Запасов»")
renders, uploads = [], []
linkfetch.ffmpeg_tools = lambda: ("ffmpeg", "ffprobe")
linkfetch.fetch = lambda url, outdir, say=None, probe=False: (
    os.path.join(outdir, "source.mp4"), {"description": "Kim Jong-un recibe a Putin", "uploader": "a"},
    ["обновил скачивалку (stable-py, 2026.11.23)"])
media.probe = lambda path, ffprobe, ffmpeg=None: {"w": 1280, "h": 720, "duration": 12.0, "audio": True}
media.shots = lambda *a: [b"PNG1", b"PNG2"]
import scheduler  # noqa: E402
scheduler.looks_like_video = lambda path: None
texts = {}


def fake_texts(tpl_, source, author="", board=(), user_title="", rejected=None, redo="all",
               facts=None, keep="", people="", speech=""):
    texts.update(source=source, user_title=user_title, rejected=rejected, board=board, redo=redo,
                 facts=facts, keep=keep, people=people, speech=speech)
    if texts.pop("fail", None):
        raise common.MontageError("модель не написала заголовок и описание (тест)")
    return {"title": user_title or texts.get("next_title") or "KIM JONG-UN RECIBE | A PUTIN",
            "caption": texts.get("next_caption") or "Kim recibe a Putin. #rusia",
            "variants": ["Otra idea | distinta", "Tercera | vía"],
            "title_ru": "Ким встречает Путина", "caption_ru": "Ким встречает Путина.",
            "theme": "" if facts else "встреча Кима и Путина", "facts": facts or "РАЗБОР-1",
            "voice": texts.pop("next_voice", "")}


writing.write_texts = fake_texts


looks, hints = [], []
framing.frame_hint = lambda path, ff, meta: (hints.append(path), (0.0, 0.1, 1.0, 0.9))[1]
MARKS = {"text": [[0.0, 0.0, 1.0, 0.1]], "faces": [[0.3, 0.1, 0.5, 0.2]]}
framing.marks_hint = lambda frames: (hints.append(("marks", frames)), json.loads(json.dumps(MARKS)))[1]
framing.who_hint = lambda frames: (hints.append(("who", frames)), "Путин (по лицу)")[1]


SPEECH = [[0.0, 2.0, "You gave Miss Wong,"], [2.0, 4.0, "access to your phone"]]
SUBS = [[0.0, 2.0, "Le diste a la señorita Huang,"], [2.0, 4.0, "acceso a tu teléfono"]]
heard, rendered_subs = [], []
subtitles.transcribe = lambda path, ff, meta, work, say=None: (
    heard.append(("speech", work)), json.loads(json.dumps(SPEECH)))[1]
subtitles.translate_subs = lambda segs, tpl_, facts="": (
    heard.append(("subs", segs, facts)), json.loads(json.dumps(SUBS)))[1]


def fake_render(src, title, tpl_, out, tools, meta=None, cap_mb=None, hint=None, marks=None, subs=None):
    renders.append((title, cap_mb))
    rendered_subs.append(subs)
    looks.append(hint() if hint else None)    # ровных полей «нет» — спросили модель
    looks.append(marks() if marks else None)  # где чужой текст и лица — спросили модель
    with open(out, "wb") as f:
        f.write(b"v" * 2048)


rendering.render = fake_render
telegram_bot.max_download_mb = lambda: 2000


def fake_send_video(path, caption="", chat_id=None, thread=None, **k):
    uploads.append((chat_id, thread, caption))
    return {"ok": True, "result": {"message_id": 554 + len(uploads), "date": 1764000000, "from": {"id": 99},
                                   "video": {"file_unique_id": "UNIQ"}}}


telegram_bot.send_video = fake_send_video
sent.clear()
orders.process(1)
row = jobs.montage_get(1)
say(row["status"] == "done" and row["stock_msg"] == 555, "заказ #1 выполнен")
say(texts["user_title"] == "PUTIN EN PEKÍN" and texts["source"].startswith("Kim"),
    "модели дана исходная подпись, свой заголовок человека сохранён")
say(uploads == [(GROUP, STOCK, "Kim recibe a Putin. #rusia")], f"видео ушло в тему запасов: {uploads}")
found = jobs.stock_find("UNIQ")
say(found and found[0]["msg"] == 555 and found[0]["thread"] == str(STOCK),
    "видео записано в stock — после публикации уйдёт в архив")
say(any("обновил скачивалку" in s for s in sent) and any(s.startswith("✅ #1") for s in sent),
    "в теме монтажа — заметка о починке и «✅ #1»")
say(renders[-1][1] is None, "свой сервер Bot API — без потолка размера")
say(texts["board"] == [b"PNG1", b"PNG2"] and texts["people"] == "Путин (по лицу)"
    and ("marks", [b"PNG1", b"PNG2"]) in hints and ("who", [b"PNG1", b"PNG2"]) in hints,
    "модели даны кадры ролика и отдельно — кто в кадре")
done = next(s for s in sent if s.startswith("✅ #1"))
say("Otra idea" not in done and "По-русски:" in done and "Ким встречает Путина." in done,
    f"в «готово» — заголовок и перевод, без списка других заголовков:\n{done}")
keys = json.loads(next(m for t, m in marks if t == done))["inline_keyboard"]
say([[(b["text"], b["callback_data"]) for b in row_] for row_ in keys]
    == [[("✅ Одобрить", "m:1:ok")], [("🔄 Заголовок", "m:1:t"), ("🔄 Описание", "m:1:c")],
        [("✍️ Свой заголовок", "m:1:mt"), ("✍️ Своё описание", "m:1:mc")], [("🔄 Всё заново", "m:1")]],
    f"под «готово» — «Одобрить», «Заголовок», «Описание», «Свой…», «Всё заново»: {keys}")
say(jobs.montage_get(1)["facts"] == "РАЗБОР-1" and jobs.montage_get(1)["theme"] == "встреча Кима и Путина",
    "разбор ролика сохранён в заказе — для нового описания без скачивания")
say(looks[-2:] == [(0.0, 0.1, 1.0, 0.9), MARKS]
    and json.loads(jobs.montage_get(1)["frame"]) == {"marks": MARKS, "frame": [0.0, 0.1, 1.0, 0.9],
                                                     "speech": SPEECH, "subs": SUBS},
    f"где съёмка, чужой текст и лица — в рендер и в заказ (для переделки): {looks[-2:]}")
say(texts["speech"] == "You gave Miss Wong, access to your phone" and rendered_subs[-1] == SUBS
    and heard[-1] == ("subs", SPEECH, "РАЗБОР-1"),
    f"речь — в разбор ролика, перевод (с разбором — ради имён) — субтитрами в рендер: {heard}")

print("7б. Видео файлом из Telegram — главный путь, пока ссылки не готовы")
uploads.clear()
texts.clear()
sent.clear()
video_msg = msg(text="", caption="Putin llega a Pekín para reunirse con Xi Jinping",
                video={"file_id": "VID1", "file_unique_id": "U1", "mime_type": "video/mp4",
                       "file_size": 5 * 1024 * 1024})
video_msg.pop("text")
telegram_bot._handle(video_msg)
file_task = max(r["id"] for r in jobs.connect().execute("SELECT id FROM montage").fetchall())
row = jobs.montage_get(file_task)
say(row["file_id"] == "VID1" and row["url"] == "" and row["note"].startswith("Putin llega"),
    "видео в теме монтажа — заказ, подпись — исходное описание")
say(not jobs.pending() and not jobs.connect().execute("SELECT 1 FROM jobs").fetchall(),
    "черновика публикации из него НЕ сделано — сначала монтаж")
got = []


def fake_download(file_id, dest, size_mb=0):
    got.append(file_id)
    path = os.path.join(dest, "in.mp4")
    with open(path, "wb") as f:
        f.write(b"v" * 4096)
    return path


telegram_bot._download = fake_download
telegram_bot.max_download_mb = lambda: 2000
orders.process(file_task)
say(got == ["VID1"] and jobs.montage_get(file_task)["status"] == "done",
    "видео взято из Telegram и смонтировано")
say(texts.get("source", "").startswith("Putin llega") and not texts.get("user_title"),
    "заголовок и описание модель пишет по подписи видео")
say(uploads and uploads[-1][:2] == (GROUP, STOCK), "готовое — в «Запасы»")

telegram_bot.max_download_mb = lambda: 20
orders.process(2)
say(renders[-1][1] == common.CLOUD_UPLOAD_MB, "через облако Telegram — рендер под 48 МБ")

# 04.12: распознавание не вышло (нет сети для модели) — ролик всё равно смонтирован.
_good_speech = subtitles.transcribe


def _no_speech(*a, **k):
    raise common.MontageError("модель распознавания речи не скачал: нет сети")


subtitles.transcribe = _no_speech
telegram_bot.max_download_mb = lambda: 2000
sent.clear()
jobs.montage_set(file_task, status="queued", stock_msg=0, frame="", facts="")
orders.process(file_task)
done_msg = next((s for s in sent if s.startswith(f"✅ #{file_task}")), "")
say(jobs.montage_get(file_task)["status"] == "done" and rendered_subs[-1] == []
    and "⚠️ Субтитры не сделал: модель распознавания речи не скачал: нет сети." in done_msg
    and "speech" not in json.loads(jobs.montage_get(file_task)["frame"] or "{}"),
    f"распознавание сломалось — ролик без субтитров, в «готово» сказано, в следующий раз попробует снова:\n{done_msg}")
subtitles.transcribe = _good_speech

# 04.12 (голубь): звучит песня — слова трека не субтитры.
sent.clear()
heard.clear()
jobs.montage_set(file_task, status="queued", stock_msg=0, frame="", facts="")
texts["next_voice"] = "song"
orders.process(file_task)
done_msg = next((s for s in sent if s.startswith(f"✅ #{file_task}")), "")
saved = json.loads(jobs.montage_get(file_task)["frame"] or "{}")
say(jobs.montage_get(file_task)["status"] == "done" and rendered_subs[-1] == []
    and [h[0] for h in heard] == ["speech"] and "🎵 Субтитры не делал: в ролике песня" in done_msg
    and saved.get("voice") == "song",
    f"песня — субтитров нет, перевод не спрашивали, в «готово» сказано:\n{done_msg}")
heard.clear()
jobs.montage_set(file_task, status="queued", redo="title", pick="")
orders.process(file_task)
say(jobs.montage_get(file_task)["status"] == "done" and rendered_subs[-1] == [] and not heard
    and texts["facts"] == "РАЗБОР-1",
    "«🔄 Заголовок» у песни — по прошлому разбору, и субтитров снова нет")

print("7в. «Не заходит»: другой текст или другой заголовок кнопкой")


def press(data):
    api.clear()
    telegram_bot._handle_callback({
        "id": "cb", "data": data, "from": {"id": 42},
        "message": {"message_id": 777, "chat": {"id": int(GROUP), "type": "supergroup"},
                    "message_thread_id": MONT, "is_topic_message": True}})
    return next((p.get("text") for m, p in api if m == "answerCallbackQuery"), None)


before = jobs.montage_get(1)
say(before["tpl"] == "rusorama" and before["out_file"] == "UNIQ",
    "в заказе — шаблон и файл готового видео: по нему узнаем его в публикации")
sent.clear()
note = press("m:1")
row = jobs.montage_get(1)
mem = writing.memory("rusorama")
say([e["title"] for e in mem["rejected"]] == ["Putin en pekín"]
    and mem["rejected"][0]["caption"] == "Kim recibe a Putin. #rusia" and not mem["accepted"],
    f"«🔄 Другой текст» — заголовок и описание в отвергнутое памяти шаблона: {mem['rejected']}")
say(note == "перемонтирую" and row["status"] == "queued" and row["pick"] == "",
    f"«🔄 Другой текст» — заказ снова в очереди: {note}")
say(any(m == "editMessageReplyMarkup" for m, _ in api) and any(s.startswith("🔄 #1") for s in sent),
    "кнопки под старым «готово» убраны, в теме — «перемонтирую»")
say(press("m:1").startswith("уже переделываю"), "второе нажатие не заказывает перемонтаж дважды")
api.clear()
sent.clear()
orders.process(1)
row = jobs.montage_get(1)
say(texts["rejected"] == (before["title"], before["caption"]), "модели показан отвергнутый вариант")
say(row["status"] == "done" and row["stock_msg"] not in (0, before["stock_msg"]),
    f"новое видео в запасах: #{row['stock_msg']}")
say(("deleteMessage", before["stock_msg"]) in [(m, p.get("message_id")) for m, p in api]
    and not [r for r in jobs.stock_find("UNIQ") if r["msg"] == before["stock_msg"]],
    "прежнее видео из запасов удалено и забыто")
say(any(s.startswith("✅ #1") and "Прежнее видео из запасов убрал" in s for s in sent),
    "в «готово» сказано, что прежнее убрано")

press("m:1:2")
say(jobs.montage_get(1)["pick"] == "Tercera | vía", "кнопка заголовка — выбранный вариант запомнен")
mem = writing.memory("rusorama")
say([e["title"] for e in mem["accepted"]] == ["Tercera vía"] and not mem["accepted"][0]["caption"]
    and [e["title"] for e in mem["rejected"]] == ["Putin en pekín"],
    "память: выбранный кнопкой заголовок — принят, заменённый — отвергнут (без двойной записи)")
orders.process(1)
row = jobs.montage_get(1)
say(texts["user_title"] == "Tercera | vía" and texts["rejected"] is None and row["pick"] == ""
    and row["title"] == "Tercera | vía", "перемонтаж с выбранным заголовком, описание к нему")
say(press("m:1:9") == "этого варианта уже нет", "устаревшая кнопка варианта — подсказка, а не сбой")
say(press("m:1:zz") == "не понял кнопку", "чужой код кнопки — подсказка, а не переделка")

print("7в+. Кнопки 27.11: одобрить, новый заголовок, новое описание")
mem_snap = open(writing._memory_path("rusorama"), encoding="utf-8").read()
tid = jobs.montage_add(url="https://www.instagram.com/reel/BTN/", chat=GROUP, thread=str(MONT))
texts.clear()
texts.update(next_title="KIM | Y PUTIN",
             next_caption="🧐 KIM Y PUTIN\n\nDescripción primera.\n🤔 ¿Tú qué harías?")
orders.process(tid)
first = jobs.montage_get(tid)
say(first["status"] == "done" and first["facts"] == "РАЗБОР-1" and first["redo"] == "",
    "новый заказ готов, разбор сохранён")

uploads.clear()
renders.clear()
sent.clear()
note = press(f"m:{tid}:c")
row = jobs.montage_get(tid)
mem = writing.memory("rusorama")
say(note == "пишу новое описание" and row["status"] == "queued" and row["redo"] == "caption",
    f"«🔄 Описание» — заказ в очереди на новое описание: {note}")
say(any(s.startswith(f"🔄 #{tid}: пишу новое описание — поменяю подпись") for s in sent),
    "в теме сказано: подпись поменяю, ролик тот же")
say(mem["rejected"][-1]["title"] == "🧐 KIM Y PUTIN" and mem["rejected"][-1].get("what") == "caption"
    and mem["rejected"][-1]["caption"] == "Descripción primera.\n🤔 ¿Tú qué harías?",
    f"в отвергнутое — описание, с пометкой «только описание»: {mem['rejected'][-1]}")
say("- описание к заголовку «🧐 KIM Y PUTIN»: Descripción primera. 🤔 ¿Tú qué harías?"
    in writing._taste(mem), "модель видит: не зашло именно описание, заголовок был хорош")
texts["next_caption"] = "🧐 KIM Y PUTIN\n\nDescripción segunda.\n🙃 ¿Y si fuera al revés?"
api.clear()
sent.clear()
marks.clear()
orders.process(tid)
row = jobs.montage_get(tid)
edits = [p for m, p in api if m == "editMessageCaption"]
say(texts["redo"] == "caption" and texts["facts"] == "РАЗБОР-1" and texts["keep"] == "🧐 KIM Y PUTIN"
    and texts["user_title"] == "KIM | Y PUTIN" and texts["rejected"] == (first["title"], first["caption"]),
    "новое описание — по прошлому разбору, заголовок и первая строка поста — прежние")
say(edits == [{"chat_id": GROUP, "message_id": first["stock_msg"], "caption": texts["next_caption"]}],
    f"подпись поменяна у того же видео в запасах: {edits}")
say(not uploads and not renders and not [m for m, _ in api if m == "deleteMessage"],
    "без скачивания, перемонтажа и новой загрузки")
say(row["status"] == "done" and row["stock_msg"] == first["stock_msg"] and row["redo"] == ""
    and row["caption"] == texts["next_caption"], "в заказе — новое описание, видео то же")
say(any(s.startswith(f"✅ #{tid}") and "Описание у видео в запасах заменил" in s for s in sent)
    and marks and f"m:{tid}:ok" in (marks[-1][1] or ""), "«готово» с теми же четырьмя кнопками")

real_call = telegram_bot._call
telegram_bot._call = lambda method, params=None, **k: (
    {"ok": False, "description": "Bad Request: message to edit not found"}
    if method == "editMessageCaption" else real_call(method, params, **k))
press(f"m:{tid}:c")
sent.clear()
marks.clear()
orders.process(tid)
telegram_bot._call = real_call
row = jobs.montage_get(tid)
say(row["status"] == "done" and row["caption"] == texts["next_caption"] and row["redo"] == ""
    and any("не переделал" in s and "подпись у видео" in s and "всё осталось как было" in s for s in sent)
    and marks and f"m:{tid}:c" in (marks[-1][1] or ""),
    "видео в запасах уже нет (опубликовали) — честная ошибка, описание прежнее, кнопки снова")

before = jobs.montage_get(tid)
texts.update(next_title="NUEVO | TÍTULO", next_caption="🆕 NUEVO TÍTULO\n\nDescripción segunda.")
sent.clear()
note = press(f"m:{tid}:t")
mem = writing.memory("rusorama")
say(note == "перемонтирую" and jobs.montage_get(tid)["redo"] == "title"
    and any("новый заголовок и перемонтирую — описание оставлю" in s for s in sent),
    "«🔄 Заголовок» — перемонтаж с новым заголовком, описание остаётся")
say(mem["rejected"][-1]["title"] == "🧐 Kim y putin" and not mem["rejected"][-1].get("what"),
    f"в отвергнутое — заголовок: {mem['rejected'][-1]}")
api.clear()
hints_before = len(hints)
heard_before = len(heard)
orders.process(tid)
row = jobs.montage_get(tid)
say(len(heard) == heard_before and rendered_subs[-1] == SUBS,
    "новый заголовок — те же субтитры: речь заново не распознаём и не переводим")
say(texts["redo"] == "title" and texts["user_title"] == "" and texts["board"] == []
    and texts["facts"] == "РАЗБОР-1" and texts["keep"] == "Descripción segunda.\n🙃 ¿Y si fuera al revés?",
    f"новый заголовок пишется по прошлому разбору, к прежнему описанию: {texts['keep']!r}")
say(renders and renders[-1][0] == "NUEVO | TÍTULO" and row["title"] == "NUEVO | TÍTULO"
    and row["stock_msg"] not in (0, before["stock_msg"])
    and ("deleteMessage", before["stock_msg"]) in [(m, p.get("message_id")) for m, p in api],
    "перемонтировано с новым заголовком, прежнее видео в запасах заменено")
say(looks[-2:] == [(0.0, 0.1, 1.0, 0.9), MARKS] and len(hints) == hints_before,
    f"новый заголовок — та же обрезка и место, модель второй раз не спрашиваем: {looks[-2:]}")

approved = jobs.montage_get(tid)
started.clear()
sent.clear()
api.clear()
note = press(f"m:{tid}:ok")
mem = writing.memory("rusorama")
say(note == "одобрено — запомнил как удачное" and jobs.montage_get(tid)["status"] == "done"
    and not started and not sent and any(m == "editMessageReplyMarkup" for m, _ in api),
    "«✅ Одобрить» — всплывашка, кнопки убраны, ничего не переделывается")
say((mem["accepted"][-1]["title"], mem["accepted"][-1]["caption"])
    == ("🆕 NUEVO TÍTULO", "Descripción segunda."),
    f"одобренное — в принятое памяти шаблона: {mem['accepted'][-1]}")

jobs.montage_set(tid, facts="")
sent.clear()
press(f"m:{tid}:c")
say(any("пишу новое описание и перемонтирую с тем же заголовком" in s for s in sent),
    "заказ до 27.11 (без сохранённого разбора) — описание через перемонтаж, честно сказано")
uploads.clear()
orders.process(tid)
row = jobs.montage_get(tid)
say(texts["redo"] == "caption" and texts["user_title"] == approved["title"] and texts["board"] == [b"PNG1", b"PNG2"]
    and texts["keep"] == "🆕 NUEVO TÍTULO" and uploads and row["facts"] == "РАЗБОР-1",
    "…ролик смотрится заново, заголовок прежний, разбор теперь сохранён")
with open(writing._memory_path("rusorama"), "w", encoding="utf-8") as f:
    f.write(mem_snap)

writing.remember("t2", "rejected", "Uno | dos", "Texto A", what="caption")
writing.remember("t2", "accepted", "UNO | DOS", "Texto B")
mem = writing.memory("t2")
say([(e["title"], e["caption"]) for e in mem["rejected"]] == [("Uno dos", "Texto A")]
    and [(e["title"], e["caption"]) for e in mem["accepted"]] == [("Uno dos", "Texto B")],
    "отвергнутое описание остаётся, когда тот же заголовок приняли с другим описанием")
writing.remember("t2", "accepted", "Uno dos", "Texto B")
writing.remember("t2", "rejected", "UNO DOS")
mem = writing.memory("t2")
say(not mem["accepted"] and [(e["title"], e["caption"]) for e in mem["rejected"]] == [("Uno dos", "Texto A")],
    f"отвергли сам заголовок — он уходит из принятого целиком: {mem}")

before = jobs.montage_get(1)
press("m:1")
texts["fail"] = True
sent.clear()
marks.clear()
orders.process(1)
row = jobs.montage_get(1)
say(row["status"] == "done" and row["stock_msg"] == before["stock_msg"] and row["error"],
    "перемонтаж не вышел — заказ готов, прежнее видео на месте")
say(any("не переделал" in s and "осталось" in s for s in sent) and marks[-1][1] and "m:1" in marks[-1][1],
    "под ошибкой снова кнопки — можно попробовать ещё")

telegram_bot.set_shelf(GROUP, "stock", None)
sent.clear()
tid = jobs.montage_add(url="https://www.instagram.com/reel/NEW/", chat=GROUP, thread=str(MONT))
orders.process(tid)
say(jobs.montage_get(tid)["status"] == "failed" and any("Запасы» не назначены" in s for s in sent),
    "без запасов — честная ошибка, а не тишина")

print("7д. Свой заголовок и своё описание (01.12: «если меня совершенно не устраивает, что написал дипсик»)")
mem_snap = open(writing._memory_path("rusorama"), encoding="utf-8").read()
telegram_bot.set_shelf(GROUP, "stock", STOCK, "Запасы")
own_id = jobs.montage_add(url="https://www.instagram.com/reel/OWN/", chat=GROUP, thread=str(MONT))
texts.clear()
texts.update(next_title="KIM | Y PUTIN", next_caption="🧐 KIM Y PUTIN\n\nDescripción de DeepSeek.\n🤔 ¿Tú qué harías?")
orders.process(own_id)
first = jobs.montage_get(own_id)
marks.clear()
orders._say_buttons(first, "✅ тест", orders._buttons(own_id))
say(f"m:{own_id}:mt" in (marks[-1][1] or "") and f"m:{own_id}:mc" in (marks[-1][1] or ""),
    "под «готово» — «✍️ Свой заголовок» и «✍️ Своё описание»")

sent.clear()
note = press(f"m:{own_id}:mt")
say(note.startswith("жду твой заголовок") and jobs.montage_get(own_id)["status"] == "done"
    and any(s.startswith(f"✍️ #{own_id}: напиши свой заголовок") for s in sent)
    and not [m for m, _ in api if m == "editMessageReplyMarkup"],
    f"«✍️ Свой заголовок» — просит написать, заказ не трогает, кнопки на месте: {note}")
sent.clear()
telegram_bot._handle(msg(text="мне кажется, норм", **{"from": {"id": 43}}))
say(jobs.montage_get(own_id)["status"] == "done" and not sent,
    "сообщение другого человека в теме — не его заголовок, бот молчит")
before_orders = len(jobs.montage_unfinished(GROUP))
telegram_bot._handle(msg(text="https://www.instagram.com/reel/NEXT1/", entities=[]))
say(len(jobs.montage_unfinished(GROUP)) == before_orders + 1 and jobs.montage_get(own_id)["status"] == "done",
    "ссылка во время ожидания — новый заказ, а не заголовок")
api.clear()
sent.clear()
telegram_bot._handle(msg(text="Mi título | propio"))
row = jobs.montage_get(own_id)
mem = writing.memory("rusorama")
say(row["status"] == "queued" and row["pick"] == "Mi título | propio" and row["redo"] == "own",
    f"свой заголовок — заказ на перемонтаж с ним: {row['pick']!r}, {row['redo']!r}")
say(mem["accepted"][-1]["title"] == "Mi título propio" and mem["accepted"][-1].get("own") == "title"
    and mem["accepted"][-1]["caption"] == "Descripción de DeepSeek.\n🤔 ¿Tú qué harías?"
    and mem["rejected"][-1]["title"] == "🧐 Kim y putin",
    f"память: свой заголовок — в принятое с пометкой, прежний — в отвергнутое: {mem['accepted'][-1]}")
say("ЗАГОЛОВОК НАПИСАЛ САМ ЧЕЛОВЕК" in writing._taste(mem) and "Mi título propio" in writing._taste(mem),
    "модель видит: этот заголовок написал сам человек")
say(("editMessageReplyMarkup", 777) in [(m, p.get("message_id")) for m, p in api]
    and any(f"перемонтирую с твоим заголовком «Mi título propio»" in s for s in sent),
    "кнопки под прежним «готово» убраны, в теме — «перемонтирую с твоим заголовком»")
texts.clear()
renders.clear()
api.clear()
orders.process(own_id)
row = jobs.montage_get(own_id)
say(not texts, "модель не звали: ни заголовок, ни описание не писались заново")
say(renders and renders[-1][0] == "MI TÍTULO | PROPIO" and row["title"] == "MI TÍTULO | PROPIO"
    and row["caption"] == "MI TÍTULO PROPIO\n\nDescripción de DeepSeek.\n🤔 ¿Tú qué harías?"
    and row["stock_msg"] not in (0, first["stock_msg"]),
    f"перемонтировано с твоим заголовком, описание прежнее: {row['caption']!r}")
sent.clear()
telegram_bot._handle(msg(text="ещё один заголовок"))
say(jobs.montage_get(own_id)["pick"] == "" and not sent, "ответ уже принят — следующее сообщение не заголовок")

done_msg = 778
api.clear()
telegram_bot._handle_callback({"id": "cb", "data": f"m:{own_id}:mc", "from": {"id": 42},
                               "message": {"message_id": done_msg, "chat": {"id": int(GROUP), "type": "supergroup"},
                                           "message_thread_id": MONT, "is_topic_message": True}})
sent.clear()
telegram_bot._handle(msg(text="Muy largo. " * 60))
say(any("длинновато" in s for s in sent) and jobs.montage_get(own_id)["caption"].endswith("harías?"),
    "длинное описание — просит сократить, подпись не тронута, ждёт дальше")
api.clear()
sent.clear()
marks.clear()
telegram_bot._handle(msg(text="Mi descripción propia.\n¿Tú qué piensas? #extra"))
row = jobs.montage_get(own_id)
edits = [p for m, p in api if m == "editMessageCaption"]
mem = writing.memory("rusorama")
want = "MI TÍTULO PROPIO\n\nMi descripción propia.\n¿Tú qué piensas?\n\n#extra"
say(edits == [{"chat_id": GROUP, "message_id": row["stock_msg"], "caption": want}] and row["caption"] == want,
    f"своё описание — подписью к тому же видео как есть, заголовок прежний: {edits}")
say(mem["accepted"][-1].get("own") == "caption" and mem["accepted"][-1]["caption"].startswith("Mi descripción propia")
    and mem["rejected"][-1].get("what") == "caption",
    "память: своё описание — в принятое с пометкой, прежнее — в отвергнутое")
say(("editMessageReplyMarkup", done_msg) in [(m, p.get("message_id")) for m, p in api]
    and marks and f"m:{own_id}:ok" in (marks[-1][1] or "") and "твоё" in marks[-1][0],
    "кнопки под прежним «готово» убраны, новое сообщение — с кнопками")

press(f"m:{own_id}:mt")
press(f"m:{own_id}:ok")
sent.clear()
telegram_bot._handle(msg(text="Otro título"))
say(jobs.montage_get(own_id)["pick"] == "" and not sent, "нажал другую кнопку — свой заголовок уже не ждём")
press(f"m:{own_id}:mc")
import time  # noqa: E402
for k in orders._OWN:
    orders._OWN[k] = orders._OWN[k][:2] + (time.time() - orders.OWN_WAIT_SEC - 1,) + orders._OWN[k][3:]
caption_was = jobs.montage_get(own_id)["caption"]
telegram_bot._handle(msg(text="Descripción tardía"))
say(jobs.montage_get(own_id)["caption"] == caption_was and not orders._OWN,
    "через 15 минут ответа уже не ждём")
writing.remember("t3", "accepted", "Mío propio", "Mi texto", own="title")
for i in range(8):
    writing.remember("t3", "accepted", f"Normal {i}", f"Texto {i}")
taste = writing._taste(writing.memory("t3"))
say("Mío propio" in taste and "Normal 7" in taste and "Normal 3" not in taste
    and taste.count("\n- ") + taste.startswith("- ") <= writing.MEMORY_SHOW + 1,
    "написанное человеком модель видит всегда, даже после 8 одобренных; всего — 5 примеров")
with open(writing._memory_path("rusorama"), "w", encoding="utf-8") as f:
    f.write(mem_snap)
telegram_bot.set_shelf(GROUP, "stock", None)

print("7г. Память шаблона: о чём канал, принятое и отвергнутое")
mem = writing.memory("rusorama")
say([e["title"] for e in mem["rejected"]] == ["Putin en pekín", "Tercera vía"] and not mem["accepted"]
    and mem["rejected"][0]["caption"] == "Kim recibe a Putin. #rusia",
    "выбранный, а потом отвергнутый заголовок — только в отвергнутом (последнее слово человека)")
# Подставной Telegram у всех видео отдаёт один file_unique_id — у настоящего он свой.
jobs.montage_set(1, out_file="UNIQ1")
job = {"tg": json.dumps({"file": "UNIQ1", "chat": GROUP, "msg": 5}),
       "caption": "Tercera vía\n\nTexto que el humano corrigió antes de publicar.\n\n#rusia #mundo"}
telegram_bot.shelve(job, False)
say(not writing.memory("rusorama")["accepted"], "вышло не во все сети — в принятое пока не пишем")
telegram_bot.shelve(job, True)
mem = writing.memory("rusorama")
say([(e["title"], e["caption"]) for e in mem["accepted"]]
    == [("Tercera vía", "Texto que el humano corrigió antes de publicar.")]
    and [(e["title"], e["caption"]) for e in mem["rejected"]]
    == [("Putin en pekín", "Kim recibe a Putin. #rusia"), ("Tercera vía", "Kim recibe a Putin. #rusia")],
    f"видео монтажа вышло — принят текст, КАК ОПУБЛИКОВАН (правленый, без хэштегов); "
    f"отвергнутое прежнее описание под тем же заголовком осталось: {mem['accepted']}")
telegram_bot.shelve(dict(job, tg=json.dumps({"file": "CHUZHOE", "chat": GROUP, "msg": 6})), True)
say(len(writing.memory("rusorama")["accepted"]) == 1, "чужое видео (не из монтажа) память не трогает")

asked.clear()
vision.ask, vision.ask_text = fake_ask, fake_ask_text
answers.update(look=LOOK_OK, write=[dict(GOOD)])
REAL_WRITE(tpl, "", "", b"PNG", "")
prompt = asked[-1][1]
say("О канале: канал о политике" in prompt and "Что человек принял раньше" in prompt
    and "«Tercera vía» — Texto que el humano corrigió" in prompt
    and "Что человек отверг" in prompt and "\n- «Putin en pekín» — Kim recibe a Putin." in prompt,
    "модель видит принятое (как образец вкуса) и отвергнутое (так не писать)")

telegram_bot.apply_setup({"montage_template": "rusorama",
                          "montage_about": "Ironía sobre la diplomacia mundial, sin tomar partido"})
item = next(t for t in telegram_bot.montage_templates()["montage_templates"] if t["id"] == "rusorama")
say(item["about"].startswith("Ironía") and item["accepted"] == 1 and item["rejected"] == 2,
    f"окно: «О чём канал» сохраняется, счётчик принятого и отвергнутого: {item}")
asked.clear()
answers.update(write=[dict(GOOD)])
REAL_WRITE(tpl, "", "", b"PNG", "")
say("О канале: Ironía sobre la diplomacia" in asked[-1][1] and "канал о политике" not in asked[-1][1],
    "«О чём канал» из окна — в запросе вместо описания из шаблона")
telegram_bot.apply_setup({"montage_template": "rusorama", "montage_about": tpl["texts"]["about"]})
say(writing.memory("rusorama")["about"] == "", "вернули как в шаблоне — своё описание не хранится")

for i in range(35):
    writing.remember("rusorama", "accepted", f"Titular {i}", f"Texto {i}")
mem = writing.memory("rusorama")
say(len(mem["accepted"]) == writing.MEMORY_KEEP and mem["accepted"][0]["title"] == "Titular 5"
    and mem["accepted"][-1]["title"] == "Titular 34",
    f"скользящее окно: хранится {writing.MEMORY_KEEP} последних, старые выпали")
asked.clear()
answers.update(write=[dict(GOOD)])
REAL_WRITE(tpl, "", "", b"PNG", "")
shown = [i for i in range(35) if f"«Titular {i}»" in asked[-1][1]]
say(shown == [30, 31, 32, 33, 34], f"модель видит {writing.MEMORY_SHOW} последних: {shown}")
vision.ask, vision.ask_text = saved_vision

writing.set_about("rusorama", "Свой канал")
writing.forget("rusorama")
mem = writing.memory("rusorama")
say(not mem["accepted"] and not mem["rejected"] and mem["about"] == "Свой канал",
    "«Очистить память» — принятое и отвергнутое стёрты, «О чём канал» осталось")
with open(writing._memory_path("rusorama"), "w", encoding="utf-8") as f:
    f.write("{битый")
say(writing.memory("rusorama") == {"about": "", "accepted": [], "rejected": []},
    "битый файл памяти — пустая память, а не сбой монтажа")

print("8. Отправка видео файлом")
import importlib  # noqa: E402
tb = importlib.reload(telegram_bot)
tb.load_settings = lambda: {"token": "1:T", "owner": "42"}
tb.api_base = lambda: "http://api"
video = os.path.join(tmp, "v.mp4")
with open(video, "wb") as f:
    f.write(os.urandom(3 * 1024 * 1024 + 17))
captured = {}


class Resp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"ok": true, "result": {"message_id": 1}}'


def fake_open(req, timeout=None):
    body = b"".join(req.data)
    captured.update(length=int(req.headers["Content-length"]), body=body, url=req.full_url)
    return Resp()


tb.urllib.request.urlopen = fake_open
res = tb.send_video(video, "descripción", chat_id=GROUP, thread=STOCK, width=1080, height=1920,
                    duration=12)
body = captured.get("body", b"")
say(res.get("ok") and captured["length"] == len(body), "Content-Length совпадает с телом")
say(b'name="message_thread_id"\r\n\r\n9' in body and "descripción".encode() in body
    and b'name="supports_streaming"' in body and captured["url"].endswith("/sendVideo"),
    "в запросе тема, описание, потоковое видео")

print("9. Настоящий рендер")
for _part in (common, placing, framing, media, subtitles, rendering, writing, orders):
    importlib.reload(_part)
import stream  # noqa: E402
ff = stream.ffmpeg_exe()
if not ff:
    print("  — ffmpeg на ПК нет, пропускаю")
else:
    fp = os.path.join(os.path.dirname(ff), "ffprobe.exe")
    fp = fp if os.path.exists(fp) else shutil.which("ffprobe")
if ff:
    src = os.path.join(tmp, "src.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=2",
                    "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", src], check=True)
    import struct  # noqa: E402
    board = media.shots(src, ff, media.probe(src, None, ff))
    sizes = [struct.unpack(">II", b[16:24]) for b in board if b[:4] == b"\x89PNG"]
    say(len(board) == media.SHOTS and set(sizes) == {(640, 360)},
        f"кадры для модели — {media.SHOTS} отдельных картинок в полный размер: {sizes}")
    one = media.shots(src, ff, {"w": 640, "h": 360, "duration": 0})
    say(len(one) == 1 and one[0][:4] == b"\x89PNG", "длина неизвестна — всё равно кадр, а не пустота")
    # 27.11: «ffmpeg не уложился в 5 мин» на раскадровке ронял весь монтаж.
    keep = media.BOARD_FRAME_SEC
    media.BOARD_FRAME_SEC = 0.001
    try:
        stuck = media.shots(src, ff, media.probe(src, None, ff))
        say(stuck == [], "каждый кадр завис — пусто, но без исключения: монтаж идёт дальше")
    except Exception as e:
        say(False, f"зависшая раскадровка уронила монтаж: {e}")
    media.BOARD_FRAME_SEC = keep
    try:
        media._run([ff, "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=600", "-f", "null", "-"],
                     1, step="проба")
        say(False, "таймаут не сработал")
    except common.MontageError as e:
        say("(проба)" in str(e) and "завис" in str(e), f"в ошибке видно, какой шаг завис: «{e}»")
    out = os.path.join(tmp, "out.mp4")
    # ffprobe не обязателен: 26.11 его не было, и монтаж не начался вовсе.
    info = rendering.render(src, "KIM JONG-UN RECIBE PERSONALMENTE | A VLADIMIR PUTIN", tpl, out, (ff, fp))
    meta = media.probe(out, fp, ff)
    say(media.probe(out, None, ff) == media.probe(out, None, ff) and
        media.probe(out, None, ff)["w"] == 1080, "сведения о ролике и без ffprobe — по выводу ffmpeg")
    turned = os.path.join(tmp, "turned.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-display_rotation", "90", "-i", src, "-c", "copy",
                    turned], check=False)
    if os.path.exists(turned):
        got = media.probe(turned, None, ff)
        say((got["w"], got["h"]) == (360, 640), f"повёрнутый ролик — размер с поворотом: {got}")
    wide_px = os.path.join(tmp, "sar.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-i", src, "-vf", "setsar=4/3", "-c:v", "libx264",
                    "-an", wide_px], check=True)
    got = media.probe(wide_px, None, ff)
    say((got["w"], got["h"]) == (853, 360) and not got["audio"],
        f"широкий пиксель и ролик без звука: {got}")
    say(meta["w"] == 1080 and meta["h"] == 1920 and meta["audio"] and 1.8 < meta["duration"] < 2.3,
        f"вышло 1080x1920 со звуком, {meta['duration']:.1f} с")
    say(not os.path.exists(out + ".parts"), "рабочая папка рендера убрана")
    # 29.11: белые поля над и под съёмкой вышли в готовый ролик.
    white = os.path.join(tmp, "white.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=2",
                    "-vf", "pad=640:460:0:40:white", "-c:v", "libx264", "-pix_fmt", "yuv420p", white],
                   check=True)
    info = rendering.render(white, "EL GESTO | QUE MANDA", tpl, out, (ff, fp))
    black = os.path.join(tmp, "black.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=2",
                    "-vf", "pad=640:460:0:40:black", "-c:v", "libx264", "-pix_fmt", "yuv420p", black],
                   check=True)
    same = framing.detect_content(black, ff, media.probe(black, None, ff))
    # По краю — клетка внутрь (там серая полоса сжатия), как всегда было у чёрных полей.
    say(info["crop"] and info["crop"] == same and 40 <= info["crop"][3] <= 56
        and 336 <= info["crop"][1] <= 360,
        f"белые полосы у исходника — срезаны так же, как чёрные: crop {info['crop']}")
    tall = os.path.join(tmp, "tall.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=360x760:r=25:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", tall], check=True)
    plain = rendering.render(tall, "EL GESTO | QUE MANDA", tpl, out, (ff, fp))
    info = rendering.render(tall, "EL GESTO | QUE MANDA", tpl, out, (ff, fp),
                          marks=lambda: {"text": [], "faces": [[0.3, 0.02, 0.6, 0.15]]})
    say(not plain["shifted"] and info["shifted"] and info["video"][3] > plain["video"][3]
        and not info["face_hit"],
        f"высокий ролик, лицо наверху — опущен из-под заголовка: y {plain['video'][3]} → {info['video'][3]}")
    info = rendering.render(tall, "EL GESTO | QUE MANDA", tpl, out, (ff, fp),
                          marks=lambda: {"text": [[0.1, 0.6, 0.9, 0.66]], "faces": [[0.3, 0.3, 0.6, 0.42]]})
    say(info["text_left"] == 0 and not info["face_hit"] and info["trim"] == (0.0, 0.0),
        f"высокий ролик, субтитры под лицом — текст под плашкой, лицо в окне: y {info['video'][3]}")
    short = rendering.render(src, "EL GESTO | QUE MANDA", tpl, out, (ff, fp),
                           marks=lambda: {"text": [[0.1, 0.86, 0.9, 0.93]], "faces": []})
    say(short["trim"] == (0.0, 0.16) and short["crop"] == (640, 304, 0, 0) and short["text_left"] == 0,
        f"горизонтальный ролик, субтитры снизу — нижняя полоса срезана: crop {short['crop']}")
    middle = rendering.render(src, "EL GESTO | QUE MANDA", tpl, out, (ff, fp),
                            marks=lambda: {"text": [[0.1, 0.45, 0.9, 0.55]], "faces": []})
    say(middle["crop"] is None and rendering.layout_note(middle).endswith("он поверх самой съёмки."),
        f"текст посреди невысокого ролика — не режем, в «готово» сказано: {middle['text_left']}")
    # Размытая копия ролика вместо полей: по точкам не видно, режем по подсказке модели.
    blurry = os.path.join(tmp, "blurry.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=2",
                    "-filter_complex", "[0:v]split[a][b];[a]scale=-2:1280,crop=720:1280,boxblur=24:2[bg];"
                    "[b]scale=720:-2[fg];[bg][fg]overlay=0:(H-h)/2", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", blurry], check=True)
    plain = rendering.render(blurry, "EL GESTO | QUE MANDA", tpl, out, (ff, fp))
    info = rendering.render(blurry, "EL GESTO | QUE MANDA", tpl, out, (ff, fp),
                          hint=lambda: (0.0, 0.34, 1.0, 0.66))
    say(plain["crop"] is None and info["crop"] and 380 <= info["crop"][1] <= 405
        and 437 <= info["crop"][3] <= 452,
        f"размытый фон вокруг — срезан по подсказке модели: crop {info['crop']} (съёмка 405 в 437)")
    # 04.12: субтитры — на кадре, в своё время и на своём месте.
    def gray(path, at):
        raw = subprocess.run([ff, "-v", "error", "-ss", str(at), "-i", path, "-frames:v", "1",
                              "-vf", "format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        return [raw[y * 1080:(y + 1) * 1080] for y in range(1920)]

    def bright(rows, y1, y2):
        return max((max(r) for r in rows[y1:y2] if r), default=0)

    said = [[0.2, 0.9, "Le diste a la señorita Huang acceso a tu teléfono, ¿verdad que sí?"],
            [1.2, 1.8, "¿Primera pista, Sherlock?"]]
    info = rendering.render(src, "EL GESTO | QUE MANDA", tpl, out, (ff, fp), subs=said)
    vw, vh, vx, vy = info["video"]
    under = (vy + vh + 10, min(vy + vh + 150, 1440))     # до глобуса
    say(info["subs"] >= 2 and info["subs_at"] == "под видео"
        and bright(gray(out, 0.5), *under) > 200 and bright(gray(out, 1.0), *under) < 60
        and bright(gray(out, 1.5), *under) > 200,
        f"широкий ролик — субтитры под ним, на чёрном поле, только пока звучит фраза: {info['subs']} кусков")
    info = rendering.render(tall, "EL GESTO | QUE MANDA", tpl, out, (ff, fp), subs=said)
    say(info["subs_at"] == "на видео" and info["subs"] >= 2,
        f"высокий ролик — места под ним нет: субтитры на нижней части ролика")
    # 04.12, голубь: склейки и своё место ролика в каждой сцене.
    cut = os.path.join(tmp, "cut.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x404040:s=360x760:r=25:d=2",
                    "-f", "lavfi", "-i", "color=c=0xA0A0A0:s=360x760:r=25:d=2", "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1,drawbox=x=0:y=690:w=360:h=40:c=white:t=fill",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", cut], check=True)
    cuts = framing.scene_cuts(cut, ff, media.probe(cut, None, ff))
    say(len(cuts) == 1 and abs(cuts[0] - 2.0) < 0.1, f"склейка найдена на своём месте: {cuts}")
    flick = os.path.join(tmp, "flick.mp4")
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x404040:s=360x760:r=25:d=3",
                    "-vf", "drawbox=x=0:y=0:w=360:h=380:c=white:t=fill:enable='lt(mod(t,0.24),0.12)'",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", flick], check=True)
    cuts = framing.scene_cuts(flick, ff, media.probe(flick, None, ff))
    say(cuts == [], f"мелькание (скачки пачкой) — не склейки: {cuts}")
    flat = copy.deepcopy(tpl)
    flat["video"]["crop_bars"] = False
    two = {"text": [], "faces": [[0.3, 0.02, 0.6, 0.12]], "frames": 2,
           "by_frame": [{"at": 1.0, "faces": [[0.3, 0.02, 0.6, 0.12]], "main": []},
                        {"at": 3.0, "faces": [], "main": [0.4, 0.9, 0.6, 0.96]}]}
    info = rendering.render(cut, "EL GESTO | QUE MANDA", flat, out, (ff, fp), marks=lambda: two)
    say(info["scenes"] == 2 and bright(gray(out, 1.0), 600, 1400) < 100
        and bright(gray(out, 3.0), 600, 1400) > 240,
        f"две сцены: в первой ролик по лицу наверху, во второй поднят — белая полоса внизу кадра видна")
    one = dict(two, by_frame=two["by_frame"][:1])
    info = rendering.render(cut, "EL GESTO | QUE MANDA", flat, out, (ff, fp), marks=lambda: one)
    say(info["scenes"] == 1 and bright(gray(out, 3.0), 600, 1400) < 240,
        "разобран кадр одной сцены — место одно на весь ролик, как раньше")
    with_face = json.loads(json.dumps(two))
    with_face["by_frame"][1]["faces"] = [[0.3, 0.62, 0.6, 0.7]]     # с полосой влезли бы вместе
    info = rendering.render(cut, "EL GESTO | QUE MANDA", flat, out, (ff, fp), marks=lambda: with_face)
    say(bright(gray(out, 3.0), 600, 1400) < 240,
        "в кадре есть лицо — «главное» не в счёт, окно по лицу (подкаст 04.12: человек со столом "
        "поднимал ролик, вылезали чужие субтитры)")
    # 16.12: чужой текст посреди кадра — размыт, но только в сцене, где он есть.
    lined = os.path.join(tmp, "lined.mp4")
    stripes = ",".join(f"drawbox=x=100:y={y}:w=440:h=4:c=white:t=fill" for y in range(160, 200, 8))
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x404040:s=640x360:r=25:d=2",
                    "-f", "lavfi", "-i", "color=c=0x707070:s=640x360:r=25:d=2", "-filter_complex",
                    f"[0:v][1:v]concat=n=2:v=1,{stripes}", "-c:v", "libx264", "-pix_fmt", "yuv420p", lined],
                   check=True)
    words = [0.15, 0.44, 0.85, 0.56]
    seen = {"text": [words + [0.5]], "faces": [], "frames": 2,
            "by_frame": [{"at": 1.0, "faces": [], "main": [], "text": []},
                         {"at": 3.0, "faces": [], "main": [], "text": [words]}]}

    def spread(path, at, y1, y2):          # перепад яркости поперёк полос надписи
        col = [r[540] for r in gray(path, at)[y1:y2]]
        return max(col) - min(col)

    info = rendering.render(lined, "EL GESTO | QUE MANDA", flat, out, (ff, fp), marks=lambda: seen)
    vw, vh, vx, vy = info["video"]
    band = (vy + int(0.46 * vh), vy + int(0.53 * vh))
    say(len(info["blurs"]) == 1 and abs(info["blurs"][0][4] - 2.0) < 0.1 and info["text_left"] == 0
        and spread(out, 1.0, *band) > 150 and spread(out, 3.0, *band) < 40,
        f"текст посреди кадра — размыт только в своей сцене: {info['blurs']}, перепад "
        f"{spread(out, 1.0, *band)} → {spread(out, 3.0, *band)}")
    off = copy.deepcopy(flat)
    off["video"]["blur_text"] = False
    info = rendering.render(lined, "EL GESTO | QUE MANDA", off, out, (ff, fp), marks=lambda: seen)
    say(info["blurs"] == [] and spread(out, 3.0, *band) > 150, "в шаблоне blur_text: false — не размываем")
    if fp:
        kinds = subprocess.run([fp, "-v", "error", "-show_entries", "stream=codec_type", "-of",
                                "csv=p=0", out], capture_output=True, text=True).stdout.split()
        say(sorted(kinds) == ["audio", "video"], f"в файле только видео и звук, без глав исходника: {kinds}")

shutil.rmtree(tmp, ignore_errors=True)
print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
