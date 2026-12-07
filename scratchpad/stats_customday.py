"""Статистика за свой день (просьба 2026-12-07: «выбирать кастомную дату в
формате 05.12.2026»; потом — «только даты в течение месяца»).

Без телефона: бот принимает день за последний месяц и отказывает понятно;
кнопка «📅 Своя дата» и ответ датой; палец по графику доходит до нужного дня
при неверном расчёте шага; Facebook и Threads берут число дня из подсказки
графика (подставные экраны), а не вышло — так и пишут, без числа за другой
период.
"""
import datetime as dt
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config     # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_customday_")
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")
config.LOG_DIR = os.path.join(tmp, "logs")
os.makedirs(config.QUEUE_DIR)

import accstats        # noqa: E402
import adb             # noqa: E402
import device          # noqa: E402
import human           # noqa: E402
import telegram_bot    # noqa: E402
import ui              # noqa: E402

ok = True
TODAY = dt.date.today()
YESTERDAY = TODAY - dt.timedelta(days=1)
W, H = 1080, 2400


def check(text, good):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


def node(text="", desc="", bounds=(0, 0, 100, 100), clickable=False, selected=False):
    return ui.Node({"text": text, "content-desc": desc, "clickable": "true" if clickable else "false",
                    "selected": "true" if selected else "false", "class": "android.view.View",
                    "enabled": "true", "bounds": "[%d,%d][%d,%d]" % bounds})


def en(day):
    return f"{day:%b} {day.day}"


human.pause = lambda *a, **k: None
device.back = lambda *a, **k: None
adb.shell = lambda *a, **k: ""
adb.screen_size = lambda: (W, H)

print("--- бот: какие даты принимаются ---")
d = lambda k: (TODAY - dt.timedelta(days=k))      # noqa: E731
check("дата 2 дня назад — ISO", telegram_bot.stats_date(f"{d(2):%d.%m.%Y}") == (d(2).isoformat(), ""))
check("вчера — «за вчера» (1)", telegram_bot.stats_date(f"{d(1):%d.%m.%Y}") == (1, ""))
check("ровно 30 дней назад — можно", telegram_bot.stats_date(f"{d(30):%d.%m.%Y}") == (d(30).isoformat(), ""))
day, why = telegram_bot.stats_date(f"{d(31):%d.%m.%Y}")
check("31 день назад — отказ «больше месяца» с самой ранней датой",
      day is None and "больше месяца" in why and f"{d(30):%d.%m.%Y}" in why)
day, why = telegram_bot.stats_date(f"{TODAY:%d.%m.%Y}")
check("сегодня — отказ", day is None and "сегодня" in why.lower())
day, why = telegram_bot.stats_date(f"{TODAY + dt.timedelta(days=3):%d.%m.%Y}")
check("будущее — отказ", day is None and why)
check("без года и короткий год", telegram_bot.stats_date(f"{d(3):%d.%m}")[0] == d(3).isoformat()
      and telegram_bot.stats_date(f"{d(3):%d.%m.%y}")[0] == d(3).isoformat())
check("несуществующая дата — отказ", telegram_bot.stats_date("31.02.2026")[1].startswith("Такой даты нет"))
check("текста без даты — не дата", telegram_bot.stats_date("за неделю") == (None, ""))
check("в просьбе сказано про месяц", "последний месяц" in telegram_bot.STATS_DATE_ASK)

print("--- бот: кнопка «📅 Своя дата» и ответ датой ---")
buttons = [b["callback_data"] for row in json.loads(telegram_bot._stats_markup())["inline_keyboard"] for b in row]
check("кнопка есть под выбором периода", "s:date" in buttons)
sent, snapped = [], []
telegram_bot.send = lambda text, **k: sent.append((text, k))
telegram_bot._snap_stats = lambda days=None, say=None: snapped.append(days)
telegram_bot._ask_stats_date("42", None, "7")
check("просьба — ответом (force_reply: в группе бот с приватностью увидит)",
      sent and json.loads(sent[-1][1]["markup"]).get("force_reply") is True)
check("чужое сообщение не перехвачено", not telegram_bot.take_stats_date("42", "8", f"{d(2):%d.%m.%Y}"))
check("старая дата — отказ, ждём дальше",
      telegram_bot.take_stats_date("42", "7", f"{d(40):%d.%m.%Y}") and not snapped
      and "больше месяца" in sent[-1][0])
check("верная дата — съёмка за неё",
      telegram_bot.take_stats_date("42", "7", f"{d(2):%d.%m.%Y}") and snapped == [d(2).isoformat()])
check("после неё больше не ждём", not telegram_bot.take_stats_date("42", "7", f"{d(3):%d.%m.%Y}"))
telegram_bot._ask_stats_date("42", None, "7")
check("команда вместо даты — ожидание снято", not telegram_bot.take_stats_date("42", "7", "/stats")
      and ("42", "7") not in telegram_bot._DATE_WAIT)

print("--- accstats: свой день ---")
check("custom_day и подпись периода", accstats.custom_day(d(5).isoformat()) == d(5)
      and accstats.period_word(d(5).isoformat()) == f"{d(5):%d.%m.%Y}")
check("период отчёта — один день", accstats.report_span(d(5).isoformat()) == (d(5), d(5)))
check("Facebook без панели не выдаёт сумму рилсов за свой день",
      accstats._fb_period([{"views": 5}], d(5)) == ("", ""))


def chart(span, last_x, true_pitch, toggles=True):
    """Подставной график: дата под пальцем; касание той же точки прячет подсказку."""
    state = {"x": None, "reads": 0}

    def date_at(x):
        k = round((last_x - x) / true_pitch)
        return YESTERDAY - dt.timedelta(days=min(max(k, 0), span - 1))

    def read(x):
        state["reads"] += 1
        same = toggles and state["x"] == x
        state["x"] = None if same else x
        return None if same else (date_at(x), "7")
    return read, state


print("--- палец по графику к дню ---")
for span, err_pitch, err_x in ((28, 1.0, 0), (28, 0.7, 25), (28, 1.4, -30), (90, 0.8, 15), (7, 1.3, 40)):
    true_pitch = (1000 - 200) / (span - 1)
    all_good = True
    for k in range(0, span, max(1, span // 9)):
        want = YESTERDAY - dt.timedelta(days=k)
        read, state = chart(span, 1000, true_pitch)
        pitch = true_pitch * err_pitch
        got = accstats._walk_chart(want, 1000 + err_x - k * pitch, pitch, 150, 1010, read)
        all_good &= got is not None and got[0] == want
    check(f"{span} дней, шаг ошибочен в {err_pitch}×, сдвиг {err_x} px — каждый день находится", all_good)
read, _ = chart(28, 1000, 30)
check("дня нет на графике — None, а не соседний день",
      accstats._walk_chart(YESTERDAY - dt.timedelta(days=60), 200, 30, 150, 1010, read) is None)

print("--- Facebook: число дня из подсказки панели ---")
BOX = (50, 600, 1030, 900)
fb = {"x": None, "tree_tip": True}


def fb_date(x, span):
    inset = max(30, (BOX[2] - BOX[0]) // 30)
    first, last = BOX[0] + inset, BOX[2] - inset
    k = round((last - x) / ((last - first) / (span - 1)) * 1.15)       # шаг на деле на 15 % больше
    return YESTERDAY - dt.timedelta(days=min(max(k, 0), span - 1))


def fb_tree(span):
    nodes = [node(desc="Total views, chart", bounds=BOX)]
    if fb["x"] is not None and fb["tree_tip"]:
        day = fb_date(fb["x"], span)
        nodes.append(node(desc=f"{en(day)}, {day.day * 3}", bounds=(400, 520, 700, 580)))
    return nodes


adb.tap = lambda x, y: fb.update(x=x)
want = d(12)
ui.dump = lambda *a, **k: fb_tree(28)
got = accstats._fb_pick_day(want, W, H)
check(f"{want:%d.%m}: подсказка в дереве — дата и число", got == (want, str(want.day * 3)))
fb.update(x=None, tree_tip=False)
held = []


def fake_hold(x, y, package, path, ask, who, today=None, hold_ms=None):
    held.append(who)
    open(path, "wb").write(b"x" * 20000)
    return fb_date(x, 28), "9", path


accstats._hold_tip = fake_hold
got = accstats._fb_pick_day(want, W, H)
check("подсказки в дереве нет — держим палец, читает модель",
      got == (want, "9") and held and accstats.FB_TIP["shot"])
fb.update(x=None, tree_tip=True)

# Вся панель: кнопка, вкладка, период, график — одно подставное дерево.
picked = []


def dash_tree():
    tree = fb_tree(28) + [
        node("Dashboard", bounds=(40, 700, 300, 780), clickable=True),
        node(desc="Analytics, 1 of 4", bounds=(300, 200, 500, 260), clickable=True),
        node("Select date range", bounds=(40, 300, 500, 360), clickable=True),
        node(desc=f"Last 28 days, {en(d(28))} - {en(YESTERDAY)}", bounds=(40, 400, 900, 460), clickable=True),
        node("Views", bounds=(40, 480, 200, 520), selected=True),
        node("1,234", bounds=(40, 540, 200, 580))]
    return tree


ui.dump = lambda *a, **k: dash_tree()
ui.tap_node = lambda n: picked.append(accstats._label(n))
adb.current_app = lambda: (accstats.FB_PACKAGE, "")
adb.screenshot = lambda path: open(path, "wb").write(b"x" * 20000)
folder = os.path.join(tmp, "fb")
accstats._snap = lambda folder, name, package=None: (os.makedirs(folder, exist_ok=True), open(
    os.path.join(folder, name + ".png"), "wb").write(b"png"), os.path.join(folder, name + ".png"))[2]
accstats.FB_TIP["shot"] = None
path = accstats._fb_dashboard(folder, W, H, want)
notes = accstats._notes_in(folder)
check("панель: выбран период 28 дней", any(p.startswith("Last 28 days") for p in picked))
check("панель: число дня и дата в отчёте",
      path and notes.get("facebook_views") == str(want.day * 3) and notes.get("facebook_when") == f"{want:%d.%m}")
check("панель: подпись «за ДД.ММ»", f"за {want:%d.%m}: {want.day * 3}" in notes.get("facebook", ""))
fb["tree_tip"] = False
accstats._hold_tip = lambda *a, **k: None
folder = os.path.join(tmp, "fb2")
path = accstats._fb_dashboard(folder, W, H, want)
notes = accstats._notes_in(folder)
check("подсказка не встала — без числа и с причиной",
      path and not notes.get("facebook_views") and "выбрать не вышло" in notes.get("facebook", ""))
fb["tree_tip"] = True

print("--- Threads: число дня из подсказки (палец держится) ---")
SHOWN = 30
TH_LAST, TH_LEFT = 1000 - int(W * 0.012), 60 + int(W * 0.012)


def th_date(x):
    k = round((TH_LAST - x) / ((TH_LAST - TH_LEFT) / (SHOWN - 1)) * 0.85)
    return YESTERDAY - dt.timedelta(days=min(max(k, 0), SHOWN - 1))


th_tree = [node(text=en(d(SHOWN)), bounds=(60, 1500, 160, 1540)),
           node(text=en(d(15)), bounds=(480, 1500, 580, 1540)),
           node(text=en(YESTERDAY), bounds=(900, 1500, 1000, 1540)),
           node(text="2K", bounds=(10, 1200, 60, 1240)),
           node(text="View insights", bounds=(40, 600, 400, 660), clickable=True),
           node(text="Views", bounds=(40, 800, 200, 840)),
           node(text="812", bounds=(40, 860, 200, 900))]
holds = []


def th_hold(x, y, package, path, ask, who, today=None, hold_ms=None):
    holds.append(x)
    open(path, "wb").write(b"x" * 20000)
    return th_date(x), "41", path


accstats._hold_tip = th_hold
ui.dump = lambda *a, **k: th_tree
accstats._th_pick = lambda want: SHOWN if want == SHOWN else None
adb.current_app = lambda: ("com.instagram.barcelona", "")
want = d(17)
folder = os.path.join(tmp, "th")
os.makedirs(folder)
path = accstats._shot_threads(folder, W, H, want.isoformat())
notes = accstats._notes_in(folder)
check(f"{want:%d.%m}: период 30 дней, число из подсказки",
      path and path.endswith("threads.png") and os.path.isfile(path)
      and notes.get("threads_views") == "41" and notes.get("threads_when") == f"{want:%d.%m}")
check("подпись «за ДД.ММ — число из подсказки»", notes.get("threads", "").startswith(f"за {want:%d.%m}"))
check(f"удержаний немного ({len(holds)})", 1 <= len(holds) <= accstats.YT_TRIES)
accstats._hold_tip = lambda *a, **k: None
folder = os.path.join(tmp, "th2")
os.makedirs(folder)
path = accstats._shot_threads(folder, W, H, want.isoformat())
notes = accstats._notes_in(folder)
check("подсказка не прочлась — снимок периода, без числа, причина названа",
      path and not notes.get("threads_views") and "выбрать не вышло" in notes.get("threads", "")
      and "последние 30 дней" in notes.get("threads", ""))

print("\n--- палец по графику: края (живьём 07.12) ---")
# График: точки от x=200 (14.11) с шагом 40 px до x=1000; левее 200 подсказки нет.
first_day = dt.date(2026, 11, 14)


def chart_read(x, touched):
    touched.append(x)
    if x < 200:
        return None
    return first_day + dt.timedelta(days=round((x - 200) / 40)), "5"


touched = []
got = accstats._walk_chart(dt.date(2026, 11, 10), 60, 40, 200, 1000, lambda x: chart_read(x, touched))
check(f"дня нет на графике — сразу честное «нет»: {accstats.WALK['why']} ({len(touched)} касаний)",
      got is None and "только с 14.11" in accstats.WALK["why"] and len(touched) <= 3)
touched = []
got = accstats._walk_chart(dt.date(2026, 11, 20), 60, 40, 0, 1000, lambda x: chart_read(x, touched))
check(f"первое касание мимо графика — шаг на день внутрь, а не на пиксель: {touched}",
      got is not None and got[0] == dt.date(2026, 11, 20) and touched[1] - touched[0] >= 40)

print("\n--- неделя и месяц суммой подсказок (живьём 07.12) ---")
# Точки 30.11..06.12 с шагом 100 от x=150; касание мимо точек подсказку НЕ
# меняет (так у Facebook): чтение у края возвращает прежний день.
pts = {dt.date(2026, 11, 30) + dt.timedelta(days=i): 150 + 100 * i for i in range(7)}
vals = {d: str(1000 * (i + 1)) for i, d in enumerate(sorted(pts))}
shown_tip = [None]


def fb_read(x):
    near = min(pts, key=lambda d: abs(pts[d] - x))
    if abs(pts[near] - x) <= 40:
        shown_tip[0] = near
    return (shown_tip[0], vals[shown_tip[0]]) if shown_tip[0] else None


shown_tip[0] = dt.date(2026, 12, 1)                     # с прошлого касания висит 01.12
total, why = accstats._chart_sum(dt.date(2026, 11, 30), dt.date(2026, 12, 6), 250, 100, 41, 1278, fb_read)
check(f"старая подсказка у края не «доказывает», что 30.11 нет; сумма всех 7 дней: {total} {why}",
      total == sum(1000 * (i + 1) for i in range(7)))

print("\n--- таблица: как в примере пользователя ---")
check("«1.1M» -> 1.100.000, «2.7K» -> 2.700, «438,934» -> 438.934",
      [accstats._fmt_views(accstats._full_views(t)) for t in ("1.1M", "2.7K", "438,934")]
      == ["1.100.000", "2.700", "438.934"])
f = tempfile.mkdtemp(prefix="pa_tbl_")
for k, v in {"want": "2026-11-30..2026-12-06", "instagram_views": "438 934", "instagram_when": "30.11–06.12",
             "tiktok_views": "2.7K", "tiktok_when": "29.11–05.12",
             "youtube_views": "33 468", "youtube_when": "30 days"}.items():
    accstats._note(f, k, v)
t = accstats.numbers_table(f, "📊 Просмотры")
check("число целиком, даты полностью, TikTok на день раньше — допустимо: " + t,
      "| Instagram | 438.934 | 30.11-06.12 |" in t and "| TikTok    |   2.700 | 29.11-05.12 |" in t)
check("число за другой период («30 days») — «нет» в клетке, объяснение строкой",
      "| YouTube   |     нет | 30.11-06.12 |" in t and "не за 30.11-06.12" in t)

print("ВСЁ СХОДИТСЯ" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
