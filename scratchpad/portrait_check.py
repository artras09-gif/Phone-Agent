"""Портрет канала: ищем в ленте похожее на свои посты. Без сети и телефона.

Жалоба 2026-12-11: тема на 74eed241 «монтаж, моушендизайн», а постились
разборы аниме — в ссылки шли уроки CapCut. Проверяем:
  * портрет строится по своим РАЗНЫМ постам за 30 дней, без мусора и ссылок,
    хранится до новой публикации или оценки, а сбой модели оставляет старый;
  * в разборе кадра вместо «по теме» спрашивается «похоже» 0-10, из него —
    «по теме» порогом; мусор вместо числа выбрасывается;
  * вердикт и ключ темы идут от сходства, без портрета — всё как раньше;
  * ссылка — только от `LINK_MIN_SIMILAR`, без оценки — не берётся;
  * подборка с 👍/👎, нажатие пишет оценку, повтор снимает её.
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config     # noqa: E402

tmp = tempfile.mkdtemp(prefix="portrait-")
config.DB_PATH = os.path.join(tmp, "test.db")
config.INTERESTS = os.path.join(tmp, "interests.json")

import interests     # noqa: E402
import jobs          # noqa: E402
import session       # noqa: E402
import telegram_bot  # noqa: E402
import vision        # noqa: E402

ok = True


def say(good, text):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


jobs.DEVICE = "phoneA"
now = time.time()


def post(caption, device="phoneA", days_ago=1, status="done"):
    with jobs.connect() as con:
        con.execute("INSERT INTO jobs (video_path, caption, status, done_at, device) "
                    "VALUES ('v.mp4', ?, ?, ?, ?)",
                    (caption, status, now - days_ago * 86400, device))


print("портрет: какие посты берутся")
jobs.init() if hasattr(jobs, "init") else None
post("Как Тодзи обошёл Шесть глаз 👁️ Годжо видит всё https://t.me/x?start=ad #магическаябитва")
post("Как Тодзи обошёл Шесть глаз 👁️ Годжо видит всё")          # та же, другая сеть
post("Тренировка Сайтамы 💪 Сто отжиманий каждый день", days_ago=2)
post("ывпвапавпавп", days_ago=2)                                   # мусор
post("Почему Юдзи может ранить Махито? Разбираем душу", days_ago=3)
post("Урок Liquid Blob в After Effects, магия фигур", days_ago=50)  # старое
post("Чужой телефон: рецепт борща со свёклой", device="phoneB")
post("Не вышло: ролик про котов в коробке", status="failed")
posts = interests.portrait_posts()
say(len(posts) == 3, f"3 разных своих поста за 30 дней: {len(posts)}")
say(not any("http" in p or "#" in p for p in posts), "без ссылок и хэштегов")
say(not any("After Effects" in p or "борща" in p or "котов" in p for p in posts),
    "без старого, чужого телефона и несостоявшегося")

calls = []


def fake_build(posts, liked=(), disliked=(), timeout=90):
    calls.append((list(posts), list(liked), list(disliked)))
    return {"портрет": "разборы аниме: Магическая битва, Ванпанчмен",
            "не_похоже": "уроки монтажа"}


vision.build_portrait = fake_build
p1 = interests.portrait()
say(p1 and p1["портрет"].startswith("разборы аниме") and len(calls) == 1,
    "портрет построен одним вопросом")
say(os.path.exists(interests.portrait_path()), "и сохранён рядом с interests.json")
interests.portrait()
say(len(calls) == 1, "второй раз — из файла, без модели")

with jobs.connect() as con:
    con.execute("INSERT INTO links (url, app, likes, caption, at, device) "
                "VALUES ('https://t/1', 'tiktok', 9000, 'Годжо против Сукуны: разбор', ?, 'phoneA')",
                (now,))
    con.execute("INSERT INTO links (url, app, likes, caption, at, device) "
                "VALUES ('https://t/2', 'tiktok', 9000, 'Урок переходов в CapCut', ?, 'phoneA')",
                (now,))
    ids = [r[0] for r in con.execute("SELECT id FROM links ORDER BY id")]
jobs.rate_link(ids[0], 1)
jobs.rate_link(ids[1], -1)
interests.portrait()
say(len(calls) == 2 and calls[-1][1] == ["Годжо против Сукуны: разбор"]
    and calls[-1][2] == ["Урок переходов в CapCut"],
    "оценки 👍/👎 — повод пересобрать, и они уходят модели")


def broken(*a, **k):
    raise vision.VisionError("нет связи")


vision.build_portrait = broken
post("Как спрятали Дыхание Солнца: Тандзиро и танец", days_ago=0)
p3 = interests.portrait()
say(p3 and p3["портрет"].startswith("разборы аниме"), "модель упала — остаётся прежний портрет")

with jobs.connect() as con:
    con.execute("DELETE FROM jobs")
post("Один пост про Годжо и Бесконечность")
say(interests.portrait() is None, "меньше трёх постов — портрета нет, работает тема")

print("\nразбор кадра: «похоже» вместо «по теме»")
config.FRAME_QUESTIONS = True
vision.provider = lambda: vision.API
prompts, answers = [], []
vision.ask = lambda png, prompt, **kw: (prompts.append(prompt), answers.pop(0))[1]
portrait = {"портрет": "разборы аниме", "не_похоже": "уроки монтажа"}
answers.append('{"тема": "Годжо с синим светом", "категория": "аниме", "реклама": false, '
               '"язык": "ru", "похоже": 9, "лента": true, "экран": "лента"}')
d = vision.describe_frame(b"png", topics="монтаж", portrait=portrait)
say("похоже: целое число 0-10" in prompts[-1] and "разборы аниме" in prompts[-1]
    and "уроки монтажа" in prompts[-1], "в вопросе портрет и «не похоже»")
say("по_теме: true, только если" not in prompts[-1], "старого вопроса про тему нет")
say(d.get("похоже") == 9 and d.get("по_теме") is True, f"9/10 -> по теме: {d.get('похоже')}, {d.get('по_теме')}")
answers.append('{"тема": "урок CapCut", "категория": "обучение", "реклама": false, '
               '"язык": "ru", "похоже": "3", "лента": true}')
d = vision.describe_frame(b"png", portrait=portrait)
say(d.get("похоже") == 3 and d.get("по_теме") is False, "«3» строкой -> 3, не по теме")
answers.append('{"тема": "кот", "категория": "животные", "реклама": false, '
               '"язык": "ru", "похоже": "очень", "лента": true}')
d = vision.describe_frame(b"png", portrait=portrait)
say("похоже" not in d and "по_теме" not in d, "мусор вместо числа выброшен")
answers.append('{"тема": "кот", "категория": "животные", "реклама": false, '
               '"язык": "ru", "по_теме": true, "лента": true}')
d = vision.describe_frame(b"png", topics="коты", portrait=None)
say("по_теме: true, только если" in prompts[-1] and d.get("по_теме") is True
    and "похоже" not in d, "без портрета — прежний вопрос про тему")

print("\nвердикт")
taste = interests.load()
taste["тема"] = "монтаж"
taste["язык"] = "ru"
judged = []
judge = lambda theme, topic: judged.append(topic) or True   # noqa: E731
taste_p = dict(taste, портрет=portrait)
v = interests.classify({"тема": "Годжо", "язык": "ru", "похоже": 8, "по_теме": True},
                       taste_p, {}, judge)
say(v[0] == "интересно" and "похоже на посты 8/10" in v[1] and not judged,
    f"8/10 и язык -> интересно, судья по теме не зовётся: {v[0]} ({v[1]})")
v = interests.classify({"тема": "урок монтажа", "язык": "ru", "похоже": 3, "по_теме": False},
                       taste_p, {}, judge)
say(v[0] == "мимо" and v[2].get("тема") is False, f"3/10 -> мимо: {v[0]} ({v[1]})")
v = interests.classify({"тема": "урок монтажа", "язык": "ru"}, taste_p, {}, judge)
say(v[0] == "мимо" and "не оценено" in v[1], f"без оценки -> не по теме: {v[1]}")
v = interests.classify({"тема": "урок монтажа", "язык": "ru", "по_теме": True}, taste, {}, judge)
say(v[0] == "интересно" and judged, "без портрета — тема и судья, как раньше")
taste_empty = dict(interests.load(), портрет=portrait)
v = interests.classify({"тема": "Годжо", "язык": "", "похоже": 7}, taste_empty, {}, None)
say(v[0] == "интересно" and v[2].get("тема") is True, "портрет работает и без темы в настройках")
say(interests.topic_key(taste_p) == "портрет канала" and interests.topic_key(taste) == "монтаж",
    "ключ темы в базе: свой у портрета")
say(interests.matched_none(dict(interests.load(), портрет=portrait)) == {"тема": False},
    "пустая карта совпадений знает про портрет")
t = interests.tuning("tiktok", taste_empty, rows=[("ru", False)] * 12)
say("похожее на посты" in t["текст"] and t["усиление"] == 2.0,
    f"настройка ленты считает сходство: {t['текст']}")

print("\nссылка — только на почти как наши посты")
log = []
st = {"portrait": True, "similar": 7}
say(session._save_link(st, {"share_selectors": ["x"]}, 1080, 2400, log, "tiktok") is False
    and "7/10" in log[-1], f"7/10 — не беру: {log[-1]}")
st = {"portrait": True, "similar": None}
say(session._save_link(st, {}, 1080, 2400, log, "tiktok") is False
    and "не оценено" in log[-1], "без оценки — не беру")
st = {"portrait": True, "similar": 8}
session._save_link(st, {}, 1080, 2400, log, "tiktok")
say("не заведено" in log[-1], "8/10 — дальше обычные проверки")
st = {"portrait": False, "similar": None}
session._save_link(st, {}, 1080, 2400, log, "tiktok")
say("не заведено" in log[-1], "без портрета — как раньше")

print("\nподборка с 👍/👎")
sent = []
telegram_bot.send = lambda text, **kw: sent.append((text, kw.get("markup"))) or True
rows = jobs.links(limit=10)
telegram_bot._send_links(rows, "Понравилось", mark=False)
text, markup = sent[-1]
kb = json.loads(markup)["inline_keyboard"]
flat = [b for row in kb for b in row]
say("1. " in text and "2. " in text and len(flat) == 4,
    f"ссылки пронумерованы, кнопок 4: {len(flat)}")
say(any(b["text"] == "✅👍 2" or b["text"] == "✅👍 1" for b in flat),
    "уже поставленная оценка видна галочкой")
link_id = rows[-1]["id"]
jobs.rate_link(link_id, 0)                 # оценка с прошлого шага — снять
telegram_bot._send_links(jobs.links(limit=10), "Понравилось", mark=False)
kb = json.loads(sent[-1][1])["inline_keyboard"]
flat = [b for row in kb for b in row]
calls_api = []
telegram_bot._call = lambda method, params=None, **kw: calls_api.append((method, params)) or {"ok": True}
cq = {"id": "1", "message": {"reply_markup": {"inline_keyboard": kb}}}
before = next(b for b in flat if b["callback_data"].startswith(f"lk:{link_id}:-1"))
note = telegram_bot._rate_button(cq, before["callback_data"], "1", 5)
rating = jobs.connect().execute("SELECT rating FROM links WHERE id=?", (link_id,)).fetchone()[0]
say(rating == -1 and "👎" in note, f"👎 записан: {rating}, «{note}»")
new_kb = json.loads(calls_api[-1][1]["reply_markup"])["inline_keyboard"]
mine = [b["text"] for row in new_kb for b in row if b["callback_data"].startswith(f"lk:{link_id}:")]
say(calls_api[-1][0] == "editMessageReplyMarkup" and any(t.startswith("✅👎") for t in mine)
    and not any(t.startswith("✅👍") for t in mine), f"кнопки перерисованы: {mine}")
cq = {"id": "2", "message": {"reply_markup": {"inline_keyboard": new_kb}}}
note = telegram_bot._rate_button(cq, before["callback_data"], "1", 5)
rating = jobs.connect().execute("SELECT rating FROM links WHERE id=?", (link_id,)).fetchone()[0]
say(rating == 0 and "снята" in note, "повторное нажатие снимает оценку")

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
