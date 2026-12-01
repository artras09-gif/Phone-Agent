"""«Аналитика» TikTok без подписей и Instagram без дерева (2026-10-31, второй
телефон: TikTok 47.5, Android 15, 1280x2772).

В дереве «Аналитики» и её календаря нет ни одной подписи, поэтому экран
узнаётся по устройству, «Custom» и числа календаря — по пикселям снимка,
период и просмотры — моделью зрения. Instagram открывается на ленте с
видео, дерево не снимается — кнопка профиля находится по снимку панели.

Без телефона: узлы — как в живом дереве, снимки экрана нарисованы по тем же
местам, что на живых снимках.
"""
import datetime as dt
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config  # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_blind_")
config.BASE = tmp
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")
config.SERIAL = None

import accstats  # noqa: E402
import adb       # noqa: E402
import device    # noqa: E402
import human     # noqa: E402
import ui        # noqa: E402

ok = True


def say(good, text):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


class N:
    def __init__(self, text="", desc="", b=(0, 0, 0, 0), clickable=False, cls="android.view.ViewGroup"):
        self.text, self.desc, self.bounds, self.clickable, self.cls = text, desc, b, clickable, cls
        self.rid, self.enabled, self.selected, self.pkg = "", True, False, ""


class Today(dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 10, 31)                      # суббота; у TikTok «сегодня» — 30-е


accstats.dt = types.SimpleNamespace(date=Today, timedelta=dt.timedelta,
                                    datetime=dt.datetime, time=dt.time)
human.pause = lambda *a, **k: None
taps, swipes, backs = [], [], []
adb.tap = lambda x, y: taps.append((int(x), int(y)))
adb.shell = lambda cmd, *a, **k: swipes.append(cmd) or ""
adb.current_app = lambda: ("com.zhiliaoapp.musically", "")
device.back = lambda: backs.append(1)
W, H = 1280, 2772
heading = N("TikTok Studio", b=(461, 181, 819, 253))
studio_home = [heading, N("Posts", b=(85, 301, 619, 431)),
               N("LIVE", b=(685, 301, 1195, 431))]
x, y = accstats._tt_studio_card_point(studio_home, W, H, heading)
say(1080 < x < 1210 and 500 < y < 620,
    f"Studio: касание попадает в заголовок видимой карточки Analytics: {(x, y)}")
old_dump, old_tap = ui.dump, ui.tap_node
menu = N(desc="Options", b=(1124, 132, 1280, 314), clickable=True)
settings = N("Settings and activity", b=(180, 150, 840, 250))
frames = iter([[menu], [menu], [settings]])
clicked = []
ui.dump = lambda **kw: next(frames)
ui.tap_node = clicked.append
say(accstats._ig_open_settings(W, H) and clicked == [menu, menu],
    "Instagram: повтор касания, когда первая попытка оставила профиль")
ui.dump, ui.tap_node = old_dump, old_tap

old_period, old_snap = accstats._ig_period, accstats._snap
state = {"screen": "profile", "taps": 0}
insights = N("Insights", b=(70, 530, 1140, 680), clickable=True)
views_card = [N("Views", b=(70, 470, 280, 520)), N("812", b=(70, 530, 280, 600))]


def ig_screen(**kw):
    return {"profile": [menu], "settings": [settings, insights], "insights": views_card}[state["screen"]]


def ig_tap(n):
    if n is menu:
        state["taps"] += 1
        if state["taps"] == 2:
            state["screen"] = "settings"
    elif n is insights:
        state["screen"] = "insights"


def ig_period(days, w, h):
    assert days == 1 and state["screen"] == "insights"
    available = Today.today() - dt.timedelta(days=2)
    accstats.IG_PICKED["span"] = (available, available)
    return "выбран день"


ui.dump, ui.tap_node = ig_screen, ig_tap
accstats._ig_period, accstats._snap = ig_period, lambda folder, name: os.path.join(folder, name + ".png")
ig_folder = os.path.join(tmp, "ig_settings_retry")
path = accstats._shot_instagram(ig_folder, W, H, days=1)
ig_notes = accstats._notes_in(ig_folder)
say(path and state["taps"] == 2 and ig_notes.get("instagram_views") == "812"
    and ig_notes.get("instagram_when") == "29.10",
    "Instagram: после повтора открывает Insights и сохраняет число за доступный день")
ui.dump, ui.tap_node = old_dump, old_tap
accstats._ig_period, accstats._snap = old_period, old_snap
HSV = "android.widget.HorizontalScrollView"

# ------------------------------------------------------ устройство экрана
print("\n--- «Аналитика» без подписей узнаётся по устройству ---")
ANALYTICS = [N(b=(0, 0, 1280, 2772), cls="android.widget.FrameLayout"),
             N(b=(0, 301, 1280, 431), cls=HSV),
             N(b=(0, 301, 1280, 431), cls="android.widget.LinearLayout")]
ANALYTICS += [N(b=(x1, 301, x2, 431)) for x1, x2 in ((52, 357), (357, 638), (638, 888),
                                                         (888, 1133), (1133, 1280))]
ANALYTICS += [N(b=(357, 424, 638, 431)),                  # черта под «Overview»
              N(b=(0, 432, 1280, 433)),
              N(b=(26, 460, 1254, 590), cls=HSV),
              N(b=(26, 616, 1254, 2548))]
say(accstats._tt_blind_row(ANALYTICS, W, H) == (26, 460, 1254, 590), "ряд периодов — второй горизонтальный ряд")
say(accstats._tt_tab_mark(ANALYTICS, W, H) == (357, 638), "выбранная вкладка — по черте под ней")
say(not accstats._tt_analytics_open(ANALYTICS, H), "по подписям «Аналитику» не узнать — их нет")
home = [N(b=(461, 181, 819, 253), text="TikTok Studio"), N(b=(0, 1900, 1280, 2100), cls=HSV),
        N(b=(0, 2300, 1280, 2450), cls=HSV)]
say(accstats._tt_blind_row(home, W, H) is None, "главная TikTok Studio (ряды внизу) за «Аналитику» не принимается")
say(accstats._tt_update([N(desc=" disabled,Update", b=(52, 2476, 1228, 2632))])[1] is False
    and accstats._tt_update([N(desc=" Update", b=(52, 2590, 1228, 2746))])[1] is True,
    "«Update» в дереве: погашена / горит")

# ------------------------------------------------------ рисованный экран
WHITE, PAGE, DIM = (255, 255, 255), (244, 244, 244), (118, 118, 118)


class Screen:
    def __init__(self, w=W, h=H, fill=PAGE):
        self.w, self.h = w, h
        self.px = bytearray(bytes((*fill, 255)) * (w * h))

    def box(self, x1, y1, x2, y2, rgb):
        line = bytes((*rgb, 255)) * (x2 - x1)
        for y in range(y1, y2):
            i = (y * self.w + x1) * 4
            self.px[i:i + len(line)] = line

    def raw(self):
        return self.w, self.h, memoryview(self.px)


COL = W / 7


def calendar(selected=None, label=False):
    """Календарь «Custom», как на живом снимке 31.10: шторка с 748, дни
    недели, «October 2026», октябрь с 1-го (четверг); 30-е — сегодня (серое
    в кольце), 31-е серое; selected — красный круг."""
    s = Screen()
    s.box(0, 0, W, 748, DIM)                             # затемнённая «Аналитика»
    s.box(0, 748, W, H, WHITE)
    s.box(540, 813, 740, 855, (0, 0, 0))                 # «Custom»
    s.box(1160, 815, 1215, 852, (0, 0, 0))               # крестик
    for c in range(7):                                   # Sun … Sat
        s.box(int((c + 0.5) * COL) - 30, 968, int((c + 0.5) * COL) + 30, 998, (150, 150, 150))
    s.box(0, 1048, W, 1050, (225, 225, 225))             # черта под днями недели
    s.box(470, 1099, 810, 1137, (0, 0, 0))               # «October 2026»
    col, y = 4, 1249
    for d in range(1, 32):
        cx = int((col + 0.5) * COL)
        if d == selected:
            s.box(cx - 60, y - 40, cx + 60, y + 78, (254, 44, 85))
        else:
            s.box(cx - 20, y, cx + 20, y + 38, (170, 170, 170) if d >= 30 else (0, 0, 0))
        col += 1
        if col == 7:
            col, y = 0, y + 162
    if label:
        s.box(0, 2420, W, 2422, (225, 225, 225))         # черта над подписью
        s.box(580, 2480, 700, 2520, (0, 0, 0))           # «Oct 29» — по центру столбца
    s.box(52, 2590, 1228, 2746, (254, 44, 85))           # «Update»
    return s


UPDATE = [N(desc=" Update", b=(52, 2590, 1228, 2746))]
ui.dump = lambda *a, **k: UPDATE
SCREEN = {"s": calendar()}
accstats._raw_screen = lambda: SCREEN["s"].raw()

print("\n--- календарь по пикселям ---")
cells, frame = accstats._tt_blind_cells(W, H)
say(len(cells) == 31 and cells[0]["head"] and cells[0]["col"] == 4,
    f"31 число октября, 1-е — четверг, сразу после заголовка: {len(cells)}")
kinds = "".join(c["kind"] for c in cells)
say(kinds == "d" * 29 + "gg", "29 доступных, 30-е и 31-е серые")
dated = accstats._tt_blind_dates(cells)
say(dated and dated[0][0] == dt.date(2026, 10, 1) and dated[-1][0] == dt.date(2026, 10, 31),
    "даты сошлись по дням недели")
say(accstats._tt_blind_today(dated) == dt.date(2026, 10, 30),
    "сегодня у TikTok — 30-е (его часовой пояс на день позади ПК)")
SCREEN["s"] = calendar(selected=29, label=True)
cells, _ = accstats._tt_blind_cells(W, H)
say(len(cells) == 31 and cells[28]["kind"] == "r",
    "выбранное 29-е — красное; подпись «Oct 29» под чертой числом не считается")
broken = [c for i, c in enumerate(cells) if i != 10]
say(accstats._tt_blind_dates(broken) == [], "пропало число — даты не сходятся, ничего не выбираем")
only_red = [dict(c, kind="d" if c["kind"] == "g" else c["kind"]) for c in cells]
for c in only_red:
    c["head"] = False
say(accstats._tt_blind_dates(only_red, known=dt.date(2026, 10, 29))[28][0] == dt.date(2026, 10, 29),
    "без серых и заголовка — опора на выбранный день")
ui.dump = lambda *a, **k: []
say(accstats._tt_blind_cells(W, H) == ([], None), "нет «Update» в дереве — календаря нет, ничего не разбираем")
ui.dump = lambda *a, **k: UPDATE

print("\n--- выбор дня: прочерки — на день раньше ---")
SCREEN["s"] = calendar()
picked, seen = [], iter([{"период": "Oct 29 - Oct 29", "просмотры": ""},
                         {"период": "Oct 28 - Oct 28", "просмотры": "909"}])
real_pick, real_seen, real_cal = accstats._tt_blind_pick, accstats._tt_blind_seen, accstats._tt_blind_calendar
accstats._tt_blind_pick = lambda a, b, w, h: picked.append((a, b)) or True
accstats._tt_blind_seen = lambda waits=2: next(seen)
accstats._tt_blind_calendar = lambda w, h: True
say(accstats._tt_blind_range(1, W, H) and picked == [(dt.date(2026, 10, 29),) * 2, (dt.date(2026, 10, 28),) * 2],
    f"29-е без данных («-») — выбрано 28-е: {picked}")
picked.clear()
seen = iter([{}])
accstats._tt_blind_range(1, W, H)
say(picked == [(dt.date(2026, 10, 29),) * 2], "модели зрения нет — судить не по чему, остаётся 29-е")
accstats._tt_blind_pick, accstats._tt_blind_seen, accstats._tt_blind_calendar = real_pick, real_seen, real_cal

taps.clear()
accstats._wide_band = lambda test, low=0.7: 2668
accstats._tt_blind_pick(dt.date(2026, 10, 29), dt.date(2026, 10, 29), W, H)
say(len(taps) == 3 and taps[0] == taps[1] and taps[0][0] == int(4.5 * COL)
    and abs(taps[0][1] - (1249 + 4 * 162 + 19)) <= 4 and taps[-1] == (W // 2, 2668),
    f"29-е — дважды по месту клетки, потом «Update»: {taps}")

print("\n--- 1-е число: календарь открылся на декабре прошлого года (живьём 01.12.2026) ---")


def month_view(first_col, ndays):
    """Один месяц, все числа чёрные (как на снимке 01.12: «чисел 31, чёрных 31»)."""
    s = Screen()
    s.box(0, 0, W, 748, DIM)
    s.box(0, 748, W, H, WHITE)
    s.box(540, 813, 740, 855, (0, 0, 0))
    s.box(1160, 815, 1215, 852, (0, 0, 0))
    for c in range(7):
        s.box(int((c + 0.5) * COL) - 30, 968, int((c + 0.5) * COL) + 30, 998, (150, 150, 150))
    s.box(0, 1048, W, 1050, (225, 225, 225))
    s.box(470, 1099, 810, 1137, (0, 0, 0))               # заголовок месяца
    col, y = first_col, 1249
    for d in range(1, ndays + 1):
        cx = int((col + 0.5) * COL)
        s.box(cx - 20, y, cx + 20, y + 38, (0, 0, 0))
        col += 1
        if col == 7:
            col, y = 0, y + 162
    s.box(52, 2590, 1228, 2746, (254, 44, 85))
    return s


real_today = Today.__dict__["today"]
Today.today = classmethod(lambda cls: cls(2026, 12, 1))
far, end = month_view(1, 31), month_view(0, 30)          # дек. 2025 — с понедельника, нояб. 2026 — с вс
SCREEN["s"] = far
cells, _ = accstats._tt_blind_cells(W, H)
say(len(cells) == 31 and accstats._tt_blind_dates(cells) == [],
    "декабрь 2025-го: 31 чёрное число, даты не сходятся (как на живом телефоне)")


def swipe_to_end(cmd, *a, **k):
    swipes.append(cmd)
    SCREEN["s"] = end
    return ""


adb.shell = swipe_to_end
swipes.clear()
say(accstats._tt_blind_to_end(W, H) and SCREEN["s"] is end and len(swipes) == 2
    and int(swipes[0].split()[3]) < 1249 and int(swipes[0].split()[5]) < int(swipes[0].split()[3]),
    f"долистал до конца: палец у верха списка и вверх, {len(swipes)} свайпа — дальше не меняется")
SCREEN["s"] = far
picked = []
accstats._tt_blind_pick = lambda a, b, w, h: picked.append((a, b)) or True
accstats._tt_blind_seen = lambda waits=2: {"период": "Nov 30 - Nov 30", "просмотры": "2,5K"}
say(accstats._tt_blind_range(1, W, H) and picked == [(dt.date(2026, 11, 30),) * 2],
    f"серой «сегодня» нет — вчера = последний день календаря, 30 нояб.: {picked}")
accstats._tt_blind_pick, accstats._tt_blind_seen = real_pick, real_seen
SCREEN["s"] = far
taps.clear()
say(accstats._tt_blind_pick(dt.date(2026, 11, 1), dt.date(2026, 11, 30), W, H) and len(taps) == 3
    and taps[0][0] == int(0.5 * COL) and abs(taps[0][1] - (1249 + 19)) <= 4
    and taps[1][0] == int(1.5 * COL) and abs(taps[1][1] - (1249 + 4 * 162 + 19)) <= 4
    and taps[2] == (W // 2, 2668),
    f"месяц из декабря 2025-го: долистал, 1 и 30 нояб., «Update»: {taps}")
Today.today = real_today
adb.shell = lambda cmd, *a, **k: swipes.append(cmd) or ""
SCREEN["s"] = calendar()

print("\n--- период и просмотры со снимка — моделью ---")
import vision  # noqa: E402
png = os.path.join(tmp, "a.png")
open(png, "wb").write(b"png")
vision.ask = lambda *a, **k: '```json\n{"период": "Oct 28 - Oct 28", "просмотры": "3,846"}\n```'
say(accstats._tt_read(png) == {"период": "Oct 28 - Oct 28", "просмотры": "3 846"}, "прочитано и приведено")
vision.ask = lambda *a, **k: '{"период": "Key metrics", "просмотры": "-"}'
say(accstats._tt_read(png) == {"период": "", "просмотры": ""}, "не дата и прочерк — пусто, не выдумка")

print("\n--- Instagram: нижняя панель по снимку ---")
s = Screen(fill=WHITE)
s.box(0, 600, W, 2550, (40, 30, 20))                 # лента с видео
for k in range(4):
    cx = int((k + 0.5) * W / 5)
    s.box(cx - 30, 2617, cx + 30, 2667, (0, 0, 0))    # значки
s.box(390, 2742, 890, 2748, (60, 60, 60))             # полоска жестов
SCREEN["s"] = s
y = accstats._tab_row(W, H, 5)
say(y is not None and abs(y - 2642) <= 4, f"панель найдена на y={y} (живьём 2642)")
s2 = Screen(fill=WHITE)
s2.box(0, 600, W, 2700, (40, 30, 20))
SCREEN["s"] = s2
say(accstats._tab_row(W, H, 5) is None, "панели нет — None, вслепую не жмём")

print("\n--- TikTok: своё окно «доступ к камере» публикацию не стопорит ---")
overlay = [N("Allow TikTok to access your camera and microphone"), N("Open settings", clickable=True),
           N("CAMERA"), N("CREATE")]
say(ui.handle_permission(overlay, strict=True, app="TikTok", access=False) is False,
    "access=False — не повод останавливаться")
try:
    ui.handle_permission(overlay, strict=True, app="TikTok")
    say(False, "строго — остановка с текстом")
except ui.NeedsPermission as e:
    say("TikTok" in str(e) and "Instagram" not in str(e), f"текст про TikTok, а не про Instagram: {str(e)[:70]}…")

print("\n--- «Остановить» прерывает все отчёты подряд (2026-11-02) ---")
import abort  # noqa: E402
ran = []
accstats.take_request = lambda: None
accstats.reports_due = lambda now=None: [("day", "main"), ("week", "main"), ("month", "main")]


def fake_run(kind, part="main", log=None):
    ran.append(kind)
    if kind == "day":
        abort.request()                      # нажали посреди отчёта за вчера
    return {}


real_report_run = accstats.report_run
accstats.report_run = fake_run
abort.clear()
accstats.collect_all()
say(ran == ["day"], f"после кнопки неделя и месяц не начались: {ran}")
accstats.report_run = real_report_run

collected = []
device.unlock = device.ensure_awake = lambda *a, **k: True
device.keep_awake = lambda *a, **k: None
adb.screen_size = lambda: (W, H)
accstats.save = lambda *a, **k: None


def fake_collect(net, log=None, **k):
    collected.append(net)
    abort.request()
    return {"followers": 1, "videos": [], "why": ""}


accstats.collect = fake_collect
abort.clear()
log = []
accstats._collect_all(["tiktok", "shorts", "reels"], log=log, folder=tempfile.mkdtemp(prefix="pa_stop_"))
say(collected == ["tiktok"] and any("остановлено" in s for s in log),
    f"после кнопки следующую сеть не начинает: {collected}")
abort.clear()

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
