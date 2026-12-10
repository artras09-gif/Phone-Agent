"""Монтаж — раскладка: перенос заголовка, место ролика и строк."""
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

from . import common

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
    font = common.Font.get(os.path.join(tpl["dir"], t["font"]))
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
    font = common.Font.get(os.path.join(tpl["dir"], t["font"]))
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
