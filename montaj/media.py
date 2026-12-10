"""Монтаж — ffmpeg: запуск, сведения о ролике, кадры для модели."""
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
                             creationflags=common.LOW_PRIORITY | common.NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        said = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-2:]
        what = f" ({step})" if step else ""
        tail = f": {' / '.join(said)}" if said else ""
        limit = f"{timeout // 60} мин" if timeout >= 60 else f"{timeout} с"
        raise common.MontageError(f"ffmpeg завис{what} — не уложился в {limit}{tail}") from e
    except OSError as e:
        raise common.MontageError(f"ffmpeg не запустился: {e}") from e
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
        raise common.MontageError("в файле нет видео")
    size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", video.group(0))
    if not size:
        raise common.MontageError("не понял размер кадра ролика")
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
            raise common.MontageError("нет ни ffprobe, ни ffmpeg — не понять, что за ролик")
        return _probe_ffmpeg(path, ffmpeg)
    res = _run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path], 120)
    try:
        data = json.loads(res.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise common.MontageError("в файле нет видео")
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
        raise common.MontageError("не понял размер кадра ролика")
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
        except common.MontageError:
            continue
        if res.stdout[:4] == b"\x89PNG":
            png = Shot(res.stdout)
            png.at = round(at, 3)
            out.append(png)
    return out
