"""Монтаж — речь и субтитры: whisper, перевод, разбивка на строки."""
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

from . import common, media, placing, writing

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
    from . import linkfetch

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
                    raise common.MontageError(f"модель {name} скачалась битой: контрольная сумма не сошлась")
                os.replace(part, path)
            except common.MontageError:
                raise
            except Exception as e:                   # сеть, диск, обрыв посреди файла
                raise common.MontageError(f"модель распознавания речи не скачал: {e}") from e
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
        res = media._run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path,
                    "-map", "0:a:0", "-vn", "-af", "aresample=16000," + whisper, "-f", "null", "-"],
                   max(600, int(meta["duration"] * 6)), cwd=work, step="распознавание речи")
        if res.returncode == 0:
            break
    if res.returncode != 0:
        tail = res.stderr.decode("utf-8", "replace").strip().splitlines()[-2:]
        raise common.MontageError("речь не распознал: " + (" / ".join(tail) or f"код {res.returncode}"))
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
            data, why = writing._model_json(lambda: vision.ask_text(prompt + extra, 4000, 0.3, 120), (0, 20))
            lines = data.get("lines") if data else None
            if isinstance(lines, list) and len(lines) == len(part):
                break
            got = len(lines) if isinstance(lines, list) else 0
            why = why or f"{got} строк вместо {len(part)}"
            extra = f"\n\nВ прошлом ответе было {got} строк, а фраз {len(part)}: нужна строка на каждую."
            lines = None
        if lines is None:
            raise common.MontageError(f"субтитры не перевёл ({why})")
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
            if cur and len(placing._wrap(cur + [w], font, size, width, glue)) > max_lines:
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
            if all(len(placing._wrap(p, font, size, width, glue)) <= max_lines for p in pieces):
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
    lines = placing._wrap(words, font, size, width, glue)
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
