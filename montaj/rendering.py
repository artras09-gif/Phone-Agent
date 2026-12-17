"""Монтаж — рендер ролика по шаблону."""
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

from . import common, framing, media, placing, subtitles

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
    meta = meta or media.probe(src, ffprobe, ffmpeg)
    width, height = tpl["size"]
    fps = int(tpl.get("fps", 30))
    try:
        crop = (framing.detect_content(src, ffmpeg, meta, hint)
                if tpl["video"].get("crop_bars", True) else None)
    except common.MontageError:
        crop = None                 # поля не нашлись — монтируем без обрезки, а не падаем
    seen = marks() if marks is not None else None
    overlay = faces = []
    part = 1.0
    trim = (0.0, 0.0, False)
    if seen:
        # Каждая рамка — с одного кадра: на виду текста в среднем на кадр.
        part = 1 / max(1, int(seen.get("frames") or 1))
        share = [[*t[:4], t[4] if len(t) > 4 else 1.0] for t in seen.get("text") or []]
        overlay = framing.in_crop(share, meta, crop)
        faces = framing.in_crop(seen.get("faces") or [], meta, crop)
        # Полосу с текстом режем только у невысокого ролика: высокий и так
        # заходит под плашки, а срез сдвигал картинку вниз и резал головы
        # (проба 03.12, Наполеон) — там текст прячет `place_marks`.
        cw, ch = (crop[0], crop[1]) if crop else (meta["w"], meta["h"])
        if placing.fit_video(cw, ch, tpl)[1] <= tpl["video"]["max_height"]:
            trim = framing.text_trim(overlay, faces)
        if trim[0] or trim[1]:
            cw, ch, cx, cy = crop if crop else (meta["w"], meta["h"], 0, 0)
            cut_t, cut_b = int(ch * trim[0]) // 2 * 2, int(ch * trim[1]) // 2 * 2
            crop = (cw, (ch - cut_t - cut_b) // 2 * 2, cx, cy + cut_t)
            overlay = framing.in_crop(share, meta, crop)
            faces = framing.in_crop(seen.get("faces") or [], meta, crop)
            overlay = [t for t in overlay if t[3] - t[1] > 0.01]     # полоса от срезанного — не текст
    # Лица и главное по кадрам — со временем кадра: для места в каждой сцене.
    # Главное — только в кадре без лиц: где люди, окно держат лица (подкаст
    # 04.12: «главное» — человек со столом — поднимало ролик, и из-под плашки
    # вылезали чужие субтитры).
    by_frame = []
    for f in (seen or {}).get("by_frame") or []:
        try:
            people = framing.in_crop(f.get("faces") or [], meta, crop)
            main = framing.in_crop([f["main"]], meta, crop) if f.get("main") and not people else []
            words = [t for t in framing.in_crop(f.get("text") or [], meta, crop) if t[3] - t[1] > 0.01]
            by_frame.append({"at": float(f["at"]), "faces": people, "main": main[0] if main else (),
                             "text": words})
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    mains = [f["main"] for f in by_frame if f["main"]]
    cut_memo = []

    def cuts():                     # склейки — один проход ffmpeg на весь рендер
        if not cut_memo:
            cut_memo.append(framing.scene_cuts(src, ffmpeg, meta, crop))
        return cut_memo[0]
    cw, ch = (crop[0], crop[1]) if crop else (meta["w"], meta["h"])
    vw, vh, vx, vy = placing.fit_video(cw, ch, tpl)
    size, lines = placing.layout_title(title, tpl)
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

    accent = placing.hook_lines(title, size, lines, tpl) if (t.get("accent") == "first_line"
                                                     and len(lines) > 1) else 0
    bases = framing.title_baselines(len(lines), size, placing.title_top(vh, vy, tpl), tpl)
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
        placed = framing.place_marks(vy, vh, overlay, faces, *window, part=part, mains=mains)
        layout = [(0.0, placed)]
        if len(by_frame) > 1 and cuts():
            layout = framing.place_scenes(cuts(), by_frame, vy, vh, overlay, *window, part, placed)
        shifted = any(p["y"] != vy for _, p in layout)
        scenes = [(a, p["y"], p["grow"]) for a, p in layout]
        vy = scenes[0][1]
        # По сценам — худшее: сколько текста на виду, лицо под плашкой.
        left = max(p["left"] for _, p in layout)
        hit = any(p["hit"] for _, p in layout)
        blocked = any(p["blocked"] for _, p in layout) or (trim[2] and left > 0)
    # Чужой текст, что остался на виду, — размыть, пока он на экране (16.12:
    # «по максимуму лишний текст убирать», где резать нельзя — размыть).
    # Под плашкой размытие не видно, так что размываем всё, что нашла модель.
    blurs, too_big = [], 0
    if tpl["video"].get("blur_text", True) and any(f["text"] for f in by_frame):
        blurs, too_big = framing.blur_spans(by_frame, cuts() if len(by_frame) > 1 else [],
                                            meta.get("duration") or 0)
        if blurs or too_big:
            left = left if too_big else 0.0       # закрыто всё, кроме слишком больших рамок
            blocked = blocked and left > 0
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
        sfont = common.Font.get(os.path.join(tpl["dir"], st["font"]))
        ssize, most = int(st.get("size", 56)), int(st.get("max_lines", 2))
        step = round(ssize * float(st.get("line_height", 1.2)))
        pieces = subtitles.sub_pieces(subs, sfont, ssize, int(st.get("max_width", 940)), most,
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
             f"[0:v]{src_chain}scale={vw}:{vh}:flags=lanczos,setsar=1,fps={fps}"
             + ("[v]" if not blurs else f",split={len(blurs) + 1}[r0]"
                + "".join(f"[c{i}]" for i in range(len(blurs))))]
    for i, (x1, y1, x2, y2, a, b) in enumerate(blurs):
        # Кусок ролика под надписью — размытой копией поверх, только в её время.
        bx, by = int(x1 * vw) // 2 * 2, int(y1 * vh) // 2 * 2
        bw = max(8, (int(x2 * vw) - bx) // 2 * 2)
        bh = max(8, (int(y2 * vh) - by) // 2 * 2)
        bw, bh = min(bw, vw - bx), min(bh, vh - by)
        sigma = max(4, min(24, bh // 3))
        graph += [f"[c{i}]crop={bw}:{bh}:{bx}:{by},gblur=sigma={sigma}:steps=3[k{i}]",
                  f"[r{i}][k{i}]overlay=x={bx}:y={by}:enable='between(t,{a:.2f},{b:.2f})'"
                  + ("[v]" if i + 1 == len(blurs) else f"[r{i + 1}]")]
    graph += [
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
    res = media._run(cmd, max(600, int(meta["duration"] * 30)), cwd=work, step="рендер")
    if res.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) < 1024:
        tail = res.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise common.MontageError("ffmpeg не смонтировал: " + (" / ".join(tail) or f"код {res.returncode}"))
    shutil.rmtree(work, ignore_errors=True)
    return {"size": size, "lines": lines, "video": (vw, vh, vx, vy), "meta": meta,
            "crop": crop, "plates": len(plates), "shifted": shifted, "trim": trim[:2],
            "text_left": round(left, 1), "blocked": blocked, "face_hit": hit,
            "subs": len(pieces), "subs_at": sub_at, "scenes": len(scenes), "blurs": blurs}


def layout_note(info):
    """Пометка в «✅ готово», если чужой текст на видео закрыть не вышло."""
    if not info or info.get("text_left", 0) < 20:    # ник или значок в углу — не в счёт
        return ""
    why = ("мешало лицо, его не закрываю" if info.get("blocked")
           else "он поверх самой съёмки")
    return f"⚠️ Чужой текст на видео закрыл не весь — {why}."
