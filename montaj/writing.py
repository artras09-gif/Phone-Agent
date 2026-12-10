"""Монтаж — заголовок и описание моделью, память шаблона."""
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

from . import common, subtitles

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
# Разбор ролика и текст поста — с размышлением модели (10.12: на том же
# разборе deepseek-flash без него писал общими словами за 2 с, с ним — с мыслью
# и деталью за ~30 с; deepseek-v4-pro — не лучше, но 141 с). Запас токенов —
# на размышление, иначе ответ обрывается и уходит второй запрос.
THINK_ROOM = 5
THINK_TIMEOUT = 300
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
        if about == str(common.load_template(tpl_id)["texts"].get("about") or "").strip():
            about = ""
    except (common.MontageError, OSError, ValueError, KeyError):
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
    font = common.Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    source = source.strip()
    look, voice = None, ""
    if facts is None:
        board = [board] if isinstance(board, bytes) else list(board or [])
        board = [b for b in board if b]
        speech = (speech or "").strip()
        known = bool(source or user_title)
        if not known and not board:
            raise common.MontageError("у ролика нет ни подписи, ни кадра — не из чего писать заголовок")
        if board:
            hint = (f"Подпись автора ролика: «{source[:1500]}»" if source else "Подписи у ролика нет.")
            if speech:
                # Не «что говорят»: слова песни под нарезкой модель сверяла с
                # кадрами и не понимала ролик (04.12, голубь).
                hint += (f"\nЗвук ролика, распознан автоматически — это может быть речь людей, а может "
                         f"быть песня: «{speech}»")
            who = (f"Кто в кадре — отдельный разбор крупных кадров: {people}\n" if people else "")
            look, why = _model_json(lambda: vision.ask(
                board, LOOK.format(source=hint, count=len(board), people=who),
                max_tokens=900 * THINK_ROOM, temperature=0.2, timeout=THINK_TIMEOUT, shrink=1,
                think=True), (0,) if known else common.TEXT_PAUSES)
            if look is None and not known:
                raise common.MontageError(f"модель не разобрала ролик ({why})")
        if look and not known and str(look.get("sure", "")).strip().lower() == "low":
            unclear = str(look.get("unclear") or "").strip()
            raise common.MontageError("по кадрам не понял, о чём ролик" + (f" ({unclear})" if unclear else "")
                               + ", а подписи у него нет. Пришли ссылку ещё раз и рядом свой "
                               "заголовок — или видео файлом с парой слов в подписи: по ним напишу.")
        # Песня под нарезку (04.12, голубь): слова трека — не то, что говорят
        # в ролике; ни в субтитры, ни в разбор для заголовка.
        voice = str((look or {}).get("voice") or "").strip().lower() if speech else ""
        voice = voice if voice in ("speech", "song", "none") else ""
        if voice in subtitles.NOT_VOICE:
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
        data, why = _model_json(lambda: vision.ask_text(prompt + extra, 1500 * THINK_ROOM, 0.8,
                                                        THINK_TIMEOUT, think=True),
                                common.TEXT_PAUSES)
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
    raise common.MontageError(f"модель не написала заголовок и описание ({why})")


def template_list():
    """Шаблоны для списка в окне: id, имя, «о канале» и сколько в памяти
    принятого и отвергнутого. Битый template.json в список не попадает."""
    items = []
    for name in common.templates():
        try:
            tpl = common.load_template(name)
        except Exception:
            continue
        mem = memory(name)
        items.append({"id": name, "name": tpl.get("name") or name,
                      "about": mem["about"] or str(tpl.get("texts", {}).get("about") or ""),
                      "accepted": len(mem["accepted"]), "rejected": len(mem["rejected"])})
    return items
