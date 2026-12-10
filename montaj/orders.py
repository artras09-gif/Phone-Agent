"""Монтаж — очередь заказов и разговор в теме «Монтаж»."""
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

from . import common, framing, media, rendering, subtitles, writing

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
    from . import linkfetch

    home = _home()
    if not home or not linkfetch.health_due():
        return
    say = _say_to(home[0], home[1])
    error = linkfetch.health(os.path.join(common.WORK_DIR, "health"), say=say)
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
    from . import linkfetch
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
    work = os.path.join(common.WORK_DIR, f"task{task_id}")
    try:
        title, stock, texts, note = _make(row, work, say)
    except Exception as e:
        if isinstance(e, linkfetch.FetchError):
            error, text = f"{e.kind}: {e.detail}", "не скачал. " + linkfetch.explain(e)
        elif isinstance(e, common.MontageError):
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
    lines = [f"✅ #{task_id} в «{stock}»: {writing._plain(title)}"]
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
    tpl = common.load_template(row["tpl"] or None)
    font = common.Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    if not writing._clean_title(text, font):
        say(f"✍️ #{row['id']}: в заголовке не осталось букв, которые есть в шрифте видео — "
            "напиши его ещё раз, словами.")
        return False
    if row["tpl"]:
        try:
            writing.remember(row["tpl"], "rejected", writing._post_parts(row["title"], row["caption"])[0],
                     theme=row["theme"])
            writing.remember(row["tpl"], "accepted", text, writing._head_rest(row["title"], row["caption"])[1],
                     row["theme"], own="title")
        except OSError as e:
            print(f"[монтаж] память шаблона: {e}", flush=True)
    jobs.montage_set(row["id"], status="queued", pick=text, redo="own", error="")
    say(f"🔄 #{row['id']}: перемонтирую с твоим заголовком «{writing._plain(text)}» — описание оставлю, "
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
    head, _ = writing._head_rest(row["title"], row["caption"])
    limit = postspec.LIMITS["threads"]
    caption = writing._clean_caption(text, 10 ** 6, head=head, max_tags=OWN_TAGS)
    if writing._utf16(caption) > limit:
        say(f"✍️ #{row['id']}: длинновато — вместе с заголовком {writing._utf16(caption)} знаков, а в пост "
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
            writing.remember(row["tpl"], "rejected", row["title"], row["caption"], row["theme"], what="caption")
            writing.remember(row["tpl"], "accepted", row["title"], caption, row["theme"], own="caption")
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

    font = common.Font.get(os.path.join(tpl["dir"], tpl["title"]["font"]))
    head = writing._clean_title(title, font, upper=bool(tpl["texts"].get("post_title_upper")))
    caption = writing._clean_caption(rest, postspec.LIMITS["threads"], head=head, max_tags=OWN_TAGS)
    return {"title": writing._clean_title(title, font), "caption": caption, "variants": [],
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
                writing.remember(row["tpl"], "accepted", row["title"], row["caption"], row["theme"])
            elif title or redo == "title":
                old = writing._post_parts(row["title"], row["caption"])[0]       # без описания
                writing.remember(row["tpl"], "rejected", old, theme=row["theme"])
                if title:
                    writing.remember(row["tpl"], "accepted", title, theme=row["theme"])
            else:
                writing.remember(row["tpl"], "rejected", row["title"], row["caption"], row["theme"],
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
        text = f"перемонтирую с заголовком «{writing._plain(title)}» — прежнее видео в запасах заменю."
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

    head, _ = writing._head_rest(row["title"], row["caption"])
    texts = writing.write_texts(tpl, "", user_title=row["title"], rejected=(row["title"], row["caption"]),
                        redo="caption", facts=row["facts"], keep=head)
    res = tb._call("editMessageCaption", {"chat_id": stock[0], "message_id": row["stock_msg"],
                                          "caption": texts["caption"]}, timeout=30)
    if not res.get("ok"):
        raise common.MontageError(f"подпись у видео в «{stock[2]}» не поменял (Telegram: {tb._why(res)}) — "
                           "может, его уже опубликовали или удалили")
    jobs.montage_set(row["id"], status="done", done_at=time.time(), caption=texts["caption"],
                     pick="", redo="")
    return row["title"], stock[2], texts, "Описание у видео в запасах заменил — ролик тот же."


def _make(row, work, say):
    from . import linkfetch
    import scheduler
    import telegram_bot as tb

    stock = tb.shelf_home("stock")
    if not stock:
        raise common.MontageError("«Запасы» не назначены — некуда класть готовое. Назови тему "
                           "«Запасы» и положи в неё что-нибудь — или /here запасы в ней.")
    # Тот же выбор, что видно в окне: выбранный шаблон удалили — основной.
    tpl = common.load_template(tb.montage_templates()["montage_template"] or None)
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
        if common.REDO_WORDS.match(user_title):
            user_title = ""
    else:
        path = tb._download(row["file_id"], work)
        if not path:
            raise common.MontageError("не смог взять видео из Telegram"
                               + (f": {tb.DOWNLOAD['why']}" if tb.DOWNLOAD.get("why") else ""))
        source, author = row["note"], ""
    # Заголовок, выбранный кнопкой под «✅ готово», — как свой заголовок
    # человека; переделка — модели показываем, что не зашло.
    # «Заголовок» — свой заголовок человека тоже меняем, «Описание» — заголовок
    # прежний; разбор ролика берём из прошлого раза, если он есть.
    user_title = row["pick"] or {"title": "", "caption": row["title"]}.get(redo, user_title)
    rejected = (row["title"], row["caption"]) if redo else None
    head, rest = writing._head_rest(row["title"], row["caption"])
    keep = {"title": rest, "caption": head}.get(redo, "")
    facts = row["facts"] if redo in ("title", "caption") and row["facts"] else None
    why = scheduler.looks_like_video(path)
    if why:
        raise common.MontageError(f"скачалось не видео: {why}")

    meta = media.probe(path, tools[1], tools[0])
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
            got["shots"] = media.shots(path, tools[0], meta)
        return got["shots"]

    def ask(kind, fn):
        def once():
            if kind not in asked:
                asked[kind] = fn(path, tools[0], meta)
            return asked[kind]
        return once

    marks = ask("marks", lambda *a: framing.marks_hint(frames()))
    # Речь (04.12) — для субтитров и для разбора ролика. Не вышло — ролик всё
    # равно монтируется, только без субтитров и с пометкой в «готово».
    speech, subs, sub_note = [], [], ""
    if (tpl.get("subtitles") or {}).get("font"):
        try:
            speech = ask("speech", lambda p, f, m: subtitles.transcribe(p, f, m, work, say))()
        except common.MontageError as e:
            sub_note = f"⚠️ Субтитры не сделал: {e}."
    if own:
        texts = _own_texts(tpl, row["pick"], keep, row)
    else:
        board = [] if facts else frames()
        people = framing.who_hint(board) if board else ""
        texts = writing.write_texts(tpl, source, author, board, user_title, rejected, redo=redo or "all",
                            facts=facts, keep=keep, people=people, speech=subtitles.speech_text(speech))
    title, caption = texts["title"], texts["caption"]
    voice = texts.get("voice") or asked.get("voice") or ""
    if speech and voice:
        asked["voice"] = voice
    if speech and voice in subtitles.NOT_VOICE:
        sub_note = ("🎵 Субтитры не делал: в ролике песня или музыка, а не речь." if voice == "song"
                    else "Субтитры не делал: распознанный текст не похож на речь.")
    elif speech:
        try:
            subs = ask("subs", lambda *a: subtitles.translate_subs(
                speech, tpl, texts.get("facts") or row["facts"] or ""))()
        except common.MontageError as e:
            sub_note = f"⚠️ Субтитры не сделал: {e}."

    out = os.path.join(work, "montage.mp4")
    cap = None if tb.max_download_mb() >= 2000 else common.CLOUD_UPLOAD_MB
    info = rendering.render(path, title, tpl, out, tools, meta, cap_mb=cap,
                  hint=ask("frame", framing.frame_hint), marks=marks, subs=subs)
    texts["frame"] = json.dumps(asked) if any(asked.values()) else ""
    size_mb = os.path.getsize(out) / 1024 / 1024
    if cap and size_mb > 49.5:
        raise common.MontageError(f"готовое видео {size_mb:.0f} МБ, а через облако Telegram бот "
                           "отправляет до 50 МБ. Впиши api_id и api_hash во вкладке «Бот» — "
                           "свой сервер примет до 2 ГБ.")

    width, height = tpl["size"]
    res = tb.send_video(out, caption, chat_id=stock[0], thread=stock[1], width=width,
                        height=height, duration=int(meta["duration"]))
    if not res.get("ok"):
        raise common.MontageError(f"Telegram не принял видео в «{stock[2]}»: {tb._why(res)}")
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
    note = "\n".join(n for n in (rendering.layout_note(info), sub_note, note) if n)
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
    from . import iglogin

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
    from . import linkfetch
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
        tmp = os.path.join(common.WORK_DIR, "incoming")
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
        for url in urls[:common.MAX_LINKS]:
            twin = jobs.montage_twin(url)
            if twin and not common.REDO_WORDS.match(note):
                state = {"done": "уже смонтирован и лежит в запасах",
                         "running": "монтируется прямо сейчас",
                         "queued": "уже в очереди"}[twin["status"]]
                say(f"Этот ролик {state} — #{twin['id']}. Смонтировать ещё раз — пришли "
                    "ссылку со словом «заново».")
                continue
            task = enqueue(url=url, note=note, chat=chat_id, thread=topic,
                           msg=msg.get("message_id"))
            say(f"🎬 Взял в монтаж: #{task}. Готовое положу в запасы.")
        if len(urls) > common.MAX_LINKS:
            say(f"Больше {common.MAX_LINKS} ссылок за раз не беру — остальные пришли следующим сообщением.")
        return
    if video and tb._is_video(msg, video):
        task = enqueue(file_id=video["file_id"], note=text, chat=chat_id, thread=topic,
                       msg=msg.get("message_id"))
        say(f"🎬 Взял в монтаж: #{task}. Готовое положу в запасы.")
