"""Статистика Facebook без телефона (экраны сняты живьём 2026-11-04, второй
телефон, Facebook 585 по-английски, личный профиль без профессионального режима).

Проверяет: плитки «Reel number 1, 246 plays» — одно видео с 246 просмотрами
(не номер рилса и не повтор числа под плиткой), свой профиль и имя в шапке,
просмотры за период по снимкам (нет снимка — честно «всё время»), путь к
«Post details» свежего рилса, строку «Facebook — …» в цифрах и в альбоме,
пропуск телефона без Facebook.
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config  # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_fbstats_")
config.BASE = tmp
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")
config.SERIAL = None

import accstats  # noqa: E402
import jobs      # noqa: E402
import ui        # noqa: E402

jobs._SCHEMA_READY = False
PKG = "com.facebook.katana"
ok = True


def check(what, cond):
    global ok
    print(("  ок  " if cond else "  ОШИБКА  ") + what)
    ok = ok and bool(cond)


def node(b, desc="", text="", cls="android.view.ViewGroup", clickable=False, selected=False):
    return ui.Node({"bounds": "[%d,%d][%d,%d]" % b, "content-desc": desc, "text": text,
                    "class": cls, "package": PKG, "clickable": str(clickable).lower(),
                    "selected": str(selected).lower(), "enabled": "true"})


def bar(selected=5):
    names = ["Home, tab 1 of 6", "Reels, tab 2 of 6, 1 new", "Friends, tab 3 of 6",
             "Marketplace, tab 4 of 6", "Notifications, tab 5 of 6, 4 new", "Profile, tab 6 of 6"]
    return [node((i * 214, 2538, (i + 1) * 214, 2720), desc=d, cls="android.app.ActionBar$Tab",
                 clickable=True, selected=i == selected) for i, d in enumerate(names)]


H, W = 2772, 1280
PROFILE = [
    node((1123, 770, 1266, 913), desc="Edit cover photo", cls="android.widget.Button", clickable=True),
    node((443, 1131, 849, 1219), desc="Dan Morris", text="Dan Morris"),
    node((443, 1131, 830, 1219), text="Dan Morris", cls="android.widget.Button", clickable=True),
    node((1136, 1123, 1241, 1227), desc="Open profile switcher", cls="android.widget.Button", clickable=True),
    node((575, 1221, 706, 1303), desc="1 post", cls="android.widget.Button"),
    node((39, 1355, 624, 1472), desc="Add to story", cls="android.widget.Button", clickable=True),
    node((650, 1355, 1241, 1472), desc="Edit profile", cls="android.widget.Button", clickable=True),
    node((81, 2351, 506, 2468), desc="Add friend", cls="android.widget.Button", clickable=True),
    node((39, 2576, 173, 2693), desc="All, 1 of 3", cls="android.widget.TabWidget", clickable=True, selected=True),
    node((458, 2576, 656, 2693), desc="Reels, 3 of 3", cls="android.widget.TabWidget", clickable=True),
] + bar()
REELS = [
    node((39, 1453, 173, 1570), desc="All, 1 of 3", cls="android.widget.TabWidget", clickable=True),
    node((458, 1453, 656, 1570), desc="Reels, 3 of 3", cls="android.widget.TabWidget", clickable=True, selected=True),
    node((0, 1778, 425, 2534), desc="Create reel", cls="android.widget.Button"),
    node((95, 2225, 330, 2286), desc="Create reel", text="Create reel"),
    node((427, 1778, 853, 2537), desc="Reel number 1, 246 plays", cls="android.widget.Button", clickable=True),
    node((428, 1778, 852, 2533), desc="Reel number 1, 246 plays", cls="android.widget.ImageView"),
    node((519, 2450, 591, 2499), desc="246", text="246"),
    node((853, 1778, 1279, 2537), desc="Reel number 2, 1.2K plays", cls="android.widget.Button", clickable=True),
] + bar()

cfg = accstats.NETS["facebook"]
print("Facebook: профиль и плитки")
check("свой профиль узнан", accstats._own_state(PROFILE, cfg, H) is True)
check("чужой профиль (Add friend + Message в шапке) — не свой",
      accstats._own_state([node((100, 900, 600, 1000), desc="Add friend", clickable=True),
                           node((650, 900, 1200, 1000), desc="Message", clickable=True)], cfg, H) is False)
check(f"имя в шапке: {accstats._fb_name(PROFILE)!r}", accstats._fb_name(PROFILE) == "Dan Morris")
tab = accstats._pick(PROFILE, cfg["steps"][0]["find"], H, bottom=True)
check("«Профиль» — шестая вкладка нижней панели", tab is not None and tab.desc.startswith("Profile, tab"))
check("вкладка Reels профиля под нижней панелью — сперва не берётся",
      accstats._pick(PROFILE, cfg["grid_tab"], H, top_only=True) is None)
check("после подтяжки — берётся вкладка профиля, а не «Reels» нижней панели",
      (accstats._pick(REELS, cfg["grid_tab"], H, top_only=True) or node((0, 0, 1, 1))).desc == "Reels, 3 of 3")
got = accstats.parse_profile(REELS, H, cfg["tile_re"])
check(f"просмотры рилсов: {[v['views'] for v in got['videos']]}",
      [v["views"] for v in got["videos"]] == [246, 1200])
check("без образца было бы неверно (номер рилса за просмотры) — образец нужен",
      [v["views"] for v in accstats.parse_profile(REELS, H)["videos"]] != [246, 1200])
tiles = accstats._fb_tiles(REELS, H)
check("свежий рилс для статистики — первая плитка", tiles and tiles[0].desc.startswith("Reel number 1"))

print("\nпросмотры за период — по своим снимкам")
now = time.time()
vids = [{"views": 246, "title": ""}]
views, when = accstats._fb_period(vids, 1, now)
check(f"снимков ещё нет — сумма за всё время, так и сказано: {views} / {when[:40]}…",
      views == "246" and when.startswith("всё время"))
accstats.save("facebook", {"followers": None, "videos": [{"views": 200, "title": ""}]}, at=now - 24 * 3600)
views, when = accstats._fb_period(vids, 1, now)
check(f"за сутки: 246 − 200 = {views} ({when})", views == "46" and "–" in when)
views, _ = accstats._fb_period([{"views": 30, "title": ""}] + vids, 1, now)
check(f"вышел новый рилс — он целиком в прибавку: {views}", views == "76")
views, when = accstats._fb_period(vids, None, now)
check("без периода — всё время", views == "246" and "всё время" in when)
cut = accstats._fb_cutoff("week", now)
first, _ = accstats.report_span("week")
check("неделя считается от снимка в её первый день",
      abs(cut - time.mktime(first.timetuple())) < 2 * 86400)

print("\nснимок «Post details»")
folder = os.path.join(tmp, "shots")
viewer = [node((39, 2386, 373, 2480), desc="View insights", cls="android.widget.Button", clickable=True),
          node((117, 2411, 347, 2457), desc="View insights", text="View insights")]
details = [node((493, 173, 787, 237), desc="Post details", text="Post details"),
           node((39, 1581, 627, 1787), desc="Views, 246"),
           node((653, 1581, 1241, 1787), desc="Interactions, 3")]
screens = {"now": REELS}
taps, backs = [], []


def tap_node(n):
    taps.append(n.desc)
    screens["now"] = viewer if n.desc.startswith("Reel number") else details


accstats.ui.dump = lambda **k: screens["now"]
accstats.ui.tap_node = tap_node
accstats.device.back = lambda: backs.append(1)
accstats.human.pause = lambda *a: None
accstats.time.sleep = lambda s: None
import vision  # noqa: E402
vision.ask = lambda *a, **k: "{}"       # модель не настоящая: подсказку под пальцем «не видит»
accstats.adb.current_app = lambda: (PKG, "")
accstats._wait_clean = lambda **k: None


def fake_shot(path):
    with open(path, "wb") as f:
        f.write(b"x" * 20_000)


accstats.adb.screenshot = fake_shot
swipes = []
accstats.adb.shell = lambda cmd, **k: swipes.append(cmd) or ""      # к телефону — никогда
path = accstats._shot_facebook(folder, W, H, 1, vids)
said = accstats._notes_in(folder)
check(f"рилс → View insights → снимок: {taps}", path and taps == ["Reel number 1, 246 plays", "View insights"])
check(f"подпись снимка: {said.get('facebook')!r}", "246 просмотров за всё время" in said.get("facebook", ""))
check("назад дважды — к профилю", len(backs) == 2)
text = accstats.numbers_text(folder)
check(f"цифры текстом: {text!r}", text.startswith("Facebook — 46"))
items = accstats.shots_in(folder)
check("в альбоме — «Facebook — статистика»",
      any(t.startswith("Facebook — статистика") for _, t in items))
check("снимок только из Facebook", accstats._snap_app("facebook") == PKG
      and accstats._snap_app("facebook_tiles") == PKG)

screens["now"] = [node((0, 1778, 425, 2534), desc="Create reel", cls="android.widget.Button")] + bar()
check("рилсов нет — снимка нет, без касаний", accstats._shot_facebook(os.path.join(tmp, "e"), W, H, 1, []) is None)

print("\nпрофессиональный режим: Creator Dashboard → Analytics")
import datetime as dt  # noqa: E402
yest = dt.date.today() - dt.timedelta(days=1)
mon = yest.strftime("%b") + f" {yest.day}"
PRO = [node((39, 1494, 535, 1611), desc="Dashboard", cls="android.widget.Button", clickable=True)] + REELS
WELCOME = [node((653, 2525, 1241, 2642), desc="Explore on your own", cls="android.widget.Button", clickable=True)]
DASH = [node((39, 301, 316, 431), desc="Analytics, 1 of 4", cls="android.widget.Button", clickable=True)]
ANALYTICS = [
    node((1144, 145, 1261, 262), desc="Select date range", cls="android.widget.Button", clickable=True),
    node((78, 441, 507, 502), desc="Views", text="Views", selected=True),
    node((78, 528, 102, 584), desc="57", text="57", selected=True),
    node((600, 836, 701, 957), desc=f"{mon}, 12"),
]
first7 = yest - dt.timedelta(days=6)
RANGES = [node((0, 1955, 1280, 2130), clickable=True, cls="android.widget.RadioButton",
               desc=f"Last 7 days, {first7:%b} {first7.day} - {mon}"),
          node((0, 2305, 1280, 2480), clickable=True, cls="android.widget.RadioButton",
               desc="Last 28 days, Oct 7 - Nov 3")]
flow = {"Dashboard": WELCOME, "Analytics, 1 of 4": ANALYTICS, "Select date range": RANGES}
taps.clear()
backs.clear()


def tap_pro(n):
    taps.append(n.desc)
    screens["now"] = flow.get(n.desc, ANALYTICS)


def back_pro():
    backs.append(1)
    if screens["now"] is WELCOME:
        screens["now"] = DASH


accstats.ui.tap_node = tap_pro
accstats.device.back = back_pro
screens["now"] = PRO
f2 = os.path.join(tmp, "pro")
path = accstats._shot_facebook(f2, W, H, 1, vids)
said = accstats._notes_in(f2)
check(f"панель → (шторка «назад») → Analytics, период за вчера не выбирается: {taps}",
      path and taps == ["Dashboard", "Analytics, 1 of 4"])
check("панель обновлена протяжкой вниз", any(c.startswith("input swipe") for c in swipes))
check("в шторке приветствия ничего не нажато", "Explore on your own" not in taps)
check(f"за вчера — подпись точки графика: {said.get('facebook_views')} за {said.get('facebook_when')}",
      said.get("facebook_views") == "12" and said.get("facebook_when") == f"{yest:%d.%m}")
check("сказано, что считает с включения режима", "профессионального режима" in said.get("facebook", ""))
# 01.12 на втором ПК: с подсказки прочлось 56 125 за день при итоге периода
# куда меньше — день больше всего периода быть не может: не берём.
ANALYTICS[-1] = node((600, 836, 701, 957), desc=f"{mon}, 56,125")
screens["now"] = PRO
over_folder = os.path.join(tmp, "over")
accstats._shot_facebook(over_folder, W, H, 1, vids)
over = accstats._notes_in(over_folder)
check(f"день больше итога за период на экране (57) — не взят: {over.get('facebook_views')!r}, "
      f"{over.get('facebook_source')!r}",
      over.get("facebook_views") != "56 125" and "ошибка чтения" in over.get("facebook_source", "")
      and "56 125" in over.get("facebook_miss", ""))
old_day = yest - dt.timedelta(days=3)
ANALYTICS[-1] = node((600, 836, 701, 957), desc=f"{old_day:%b} {old_day.day}, 129")
ANALYTICS[2] = node((78, 528, 102, 584), desc="570", text="570", selected=True)   # итог больше дня
screens["now"] = PRO
late_folder = os.path.join(tmp, "late")
accstats._shot_facebook(late_folder, W, H, 1, vids)
late = accstats._notes_in(late_folder)
ANALYTICS[2] = node((78, 528, 102, 584), desc="57", text="57", selected=True)
check("задержка Facebook: 129 за реальный день вместо прибавки между замерами",
      late.get("facebook_views") == "129" and late.get("facebook_when") == f"{old_day:%d.%m}"
      and late.get("facebook_end") == old_day.isoformat()
      and "за вчера ещё не показаны" in accstats.numbers_text(late_folder))
ANALYTICS[-1] = node((600, 836, 701, 957), desc=f"{mon}, 0")
screens["now"] = PRO
zero_folder = os.path.join(tmp, "zero")
accstats._shot_facebook(zero_folder, W, H, 1, vids)
check("нулевой день не подменяется прибавкой; пояснение задержки очищено",
      accstats._notes_in(zero_folder).get("facebook_views") == "0"
      and not accstats._notes_in(zero_folder).get("facebook_source"))
check("резервный подсчёт явно подписан оценкой",
      "оценка прироста по снимкам" in accstats.numbers_text(folder))
screens["now"] = PRO
taps.clear()
f3 = os.path.join(tmp, "pro2")
accstats._shot_facebook(f3, W, H, 2, vids)
check("за 2 дня 7-дневное число не выдаётся за 2 дня",
      accstats._notes_in(f3).get("facebook_views") != "57")
screens["now"] = PRO
f4 = os.path.join(tmp, "pro3")
accstats._shot_facebook(f4, W, H, "month", vids)
check("месяц: у Facebook только «последние 28 дней» — число не подменяется",
      accstats._notes_in(f4).get("facebook_views") != "57")

# Живьём 2026-11-12, второй телефон: панель открылась со старым — график из
# одной точки «Nov 5, 129», а список периодов кончался 5 ноября. Протяжка вниз
# дала график до вчера; касание у правого края — подсказку «Nov 11, 7».
print("\nустаревшая панель: обновить и взять последний день графика")
old_day = yest - dt.timedelta(days=6)
old = f"{old_day:%b} {old_day.day}"
HEAD = [node((1144, 145, 1261, 262), desc="Select date range", cls="android.widget.Button", clickable=True),
        node((78, 441, 507, 502), desc="Views", text="Views", selected=True),
        node((78, 528, 150, 584), desc="294", text="294", selected=True)]
STALE = HEAD + [node((622, 836, 723, 957), desc=f"{old}, 129"), node((623, 1298, 724, 1339), desc=old)]
CHART = node((61, 810, 1244, 1298), desc=f"Total views, {old_day:%B} {old_day.day} to {yest:%B} {yest.day}. "
                                         "Ranges from 7 to 132.")
FRESH = HEAD + [CHART]
TIPPED = FRESH + [node((1082, 836, 1205, 957), desc=f"{mon}, 7")]
OLD_RANGES = [node((0, 1955, 1280, 2130), clickable=True, cls="android.widget.RadioButton",
                   desc=f"Last 7 days, Oct 30 - {old}")]
flow.update({"Analytics, 1 of 4": STALE, "Select date range": OLD_RANGES})
touched = []


def phone(cmd, **k):
    touched.append(cmd)
    if cmd.startswith("input swipe") and screens["now"] is STALE:
        screens["now"] = FRESH
    elif cmd.startswith("input tap") and screens["now"] is FRESH:
        x, y = map(int, cmd.split()[2:4])
        # Как живьём 13.11: подсказку даёт касание по последней точке, а у
        # самого края графика (x2 - 4) — ничего.
        if 1180 < x < 1230 and 810 < y < 1298:
            screens["now"] = TIPPED
    return ""


def back_stale():
    backs.append(1)
    if screens["now"] is WELCOME:
        screens["now"] = DASH
    elif screens["now"] is OLD_RANGES:
        screens["now"] = FRESH


accstats.adb.shell = phone
accstats.device.back = back_stale
screens["now"] = PRO[:1] + REELS
taps.clear()
f5 = os.path.join(tmp, "stale")
path = accstats._shot_facebook(f5, W, H, 1, vids)
said = accstats._notes_in(f5)
check(f"старая точка не выдана за вчера: {said.get('facebook_views')} за {said.get('facebook_when')}",
      path and said.get("facebook_views") == "7" and said.get("facebook_when") == f"{yest:%d.%m}"
      and not said.get("facebook_source"))
tap_x = [int(c.split()[2]) for c in touched if c.startswith("input tap")]
check(f"касание — по последней точке графика, а не у самого края: {tap_x}",
      tap_x and all(1180 < x < 1230 for x in tap_x))
check("период из списка за вчера не выбирался", "Select date range" not in taps)
screens["now"] = PRO[:1] + REELS
taps.clear()
f6 = os.path.join(tmp, "stale_week")
accstats._shot_facebook(f6, W, H, "week", vids)
said = accstats._notes_in(f6)
check(f"неделя: устаревший пункт списка не выбран, так и сказано: {said.get('facebook')!r}",
      "Select date range" in taps and not any(t.startswith("Last 7 days") for t in taps)
      and "устарел" in said.get("facebook", ""))

# Живьём 2026-11-19, второй телефон: касание по графику подсказку не вызвало,
# и в отчёт ушла «оценка прироста по снимкам рилсов». Подсказка видна, только
# пока палец ЛЕЖИТ на графике: держим, снимаем экран, читаем моделью.
print("\nподсказка — только пока палец лежит")
held = []


def phone_hold(cmd, **k):
    if cmd.startswith("input swipe") and screens["now"] is STALE:
        screens["now"] = FRESH
    elif cmd.startswith("input swipe") and screens["now"] is FRESH:
        held.append(cmd)                                 # удержание; касания подсказку не дают
    return ""


import json      # noqa: E402
import vision    # noqa: E402

real_shot, real_ask = accstats.adb.screenshot, vision.ask
accstats.adb.shell = phone_hold
accstats.adb.screenshot = lambda path: open(path, "wb").write(b"x" * 20_000)
vision.ask = lambda png, prompt, **kw: json.dumps({"день": yest.day, "месяц": yest.month, "просмотры": "24"})
screens["now"] = PRO[:1] + REELS
taps.clear()
f_hold = os.path.join(tmp, "hold")
path = accstats._shot_facebook(f_hold, W, H, 1, vids)
said = accstats._notes_in(f_hold)
check(f"число за вчера — из подсказки под пальцем: {said.get('facebook_views')} за {said.get('facebook_when')}",
      said.get("facebook_views") == "24" and said.get("facebook_when") == f"{yest:%d.%m}"
      and not said.get("facebook_source"))
hold_ms = [int(c.split()[-1]) for c in held]
check(f"палец держали, а не касались: {held[:1]}", hold_ms and min(hold_ms) >= 2000)
check("в отчёт — снимок с подсказкой", path and path.endswith("facebook.png") and os.path.getsize(path) == 20_000)
vision.ask = lambda png, prompt, **kw: "{}"
screens["now"] = PRO[:1] + REELS
f_none = os.path.join(tmp, "hold_none")
accstats._shot_facebook(f_none, W, H, 1, vids)
said = accstats._notes_in(f_none)
check("и под пальцем подсказки нет — честная оценка по снимкам с пометкой",
      "оценка прироста" in said.get("facebook_source", ""))
tip_year = FRESH + [node((1082, 836, 1205, 957), desc=f"{yest:%b} {yest.day}, {yest.year}")]
screens["now"] = tip_year
accstats.adb.shell = lambda cmd, **k: ""
day, shown, _ = accstats._fb_last_day(W, H)
check(f"подпись «{yest:%b} {yest.day}, {yest.year}» без числа — не «{yest.year} просмотров»: {shown!r}",
      shown != str(yest.year))
accstats.adb.screenshot, vision.ask = real_shot, real_ask

# Живьём 2026-11-12, первый телефон: Страница «Tras el velo» без рилсов. Кнопки
# «Dashboard» в профиле нет — панель стоит вкладкой нижней панели.
print("\nСтраница: панель — вкладка нижней панели")
PAGE = [node((466, 2309, 814, 2385), desc="No reels yet"),
        node((256, 2538, 512, 2720), desc="Creator Dashboard, tab 2 of 5", cls="android.app.ActionBar$Tab",
             clickable=True),
        node((1024, 2538, 1280, 2720), desc="Profile, tab 5 of 5", cls="android.app.ActionBar$Tab",
             clickable=True, selected=True)]
ZERO = HEAD[:1] + [node((61, 810, 1244, 1298), desc="Total views, October 15 to November 11. Stayed at 0 throughout.")]
ZERO_TIP = ZERO + [node((1083, 836, 1206, 957), desc=f"{mon}, 0")]
flow.update({"Creator Dashboard, tab 2 of 5": DASH, "Analytics, 1 of 4": ZERO})


def phone_page(cmd, **k):
    if cmd.startswith("input tap") and screens["now"] is ZERO:
        screens["now"] = ZERO_TIP
    return ""


accstats.adb.shell = phone_page
screens["now"] = PAGE
taps.clear()
f7 = os.path.join(tmp, "page")
path = accstats._shot_facebook(f7, W, H, 1, [])
said = accstats._notes_in(f7)
check(f"без рилсов и без кнопки «Dashboard» — через вкладку: {taps}",
      path and taps[:2] == ["Creator Dashboard, tab 2 of 5", "Analytics, 1 of 4"])
check(f"ноль за вчера — это число, а не «не снял»: {accstats.numbers_text(f7)!r}",
      said.get("facebook_views") == "0" and said.get("facebook_when") == f"{yest:%d.%m}")

print("\nтелефон без Facebook")
answers = {}
accstats.adb.shell = lambda cmd, **k: answers.get(cmd.split()[-1], "")
check("Facebook нет — сеть пропускается", accstats._has_app("facebook") is False)
answers[accstats.MBS_PACKAGE] = "package:/data/app/base.apk"   # Facebook — через MBS (10.12)
check("Facebook есть — снимается", accstats._has_app("facebook") is True)
check("TikTok проверкой не пропускается никогда", accstats._has_app("tiktok") is True)
check("Facebook в списке сетей статистики", "facebook" in accstats.SHOTS and "facebook" in config.FEED_APPS)

print("\nВСЁ СОШЛОСЬ" if ok else "\nЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
