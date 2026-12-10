"""Instagram и Facebook — только через Meta Business Suite, без телефона.

Экраны сняты живьём 10.12.2026 на 25080RABDG (MBS 581, по-английски): «Home»
с двумя карточками аккаунтов, «More» → «Insights», переключатель аккаунта
(значок сети ▾ → шторка «Facebook» / «Instagram»), список дат «Date Range
Presets» и календарь «Custom».

Проверяет: имя и подписчики обеих сетей с «Home»; просмотры нужной сети за
вчера, прошлую неделю (только календарём), прошлый месяц, свой день и год;
долгую загрузку «Insights» (на живом — дольше 20 с); что приложения Instagram
и Facebook не открываются вовсе; честную причину, когда MBS нет или он не
дал нужную сеть.
"""
import datetime as dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import config  # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_mbs_")
config.BASE = tmp
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")
config.SERIAL = None

import accstats  # noqa: E402
import jobs      # noqa: E402
import ui        # noqa: E402

jobs._SCHEMA_READY = False
W, H = 1280, 2772
TODAY = dt.date(2026, 12, 10)
YEST = TODAY - dt.timedelta(days=1)
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
ok = True


def check(what, cond):
    global ok
    print(("  ок  " if cond else "  ОШИБКА  ") + what)
    ok = ok and bool(cond)


def node(b, text="", desc="", clickable=False):
    return ui.Node({"bounds": "[%d,%d][%d,%d]" % b, "text": text, "content-desc": desc,
                    "class": "android.view.View", "package": accstats.MBS_PACKAGE,
                    "clickable": str(clickable).lower(), "enabled": "true", "selected": "false"})


def md(d):
    return f"{MON[d.month - 1]} {d.day}"


def span_text(a, b):
    return f"{md(a)}, {a.year}" if a == b else f"{md(a)} - {md(b)}, {b.year}"


class Phone:
    """Meta Business Suite на подставном телефоне: экран — по состоянию."""

    def __init__(self, accounts=("Facebook", "Instagram"), loading=0, broken_switch=False, neterr=0):
        self.neterr = neterr              # сколько входов в «Insights» кончатся «Network error»
        self.stuck = loading >= 1000      # загрузка висит, пока не погасить экран
        self.kicks = 0
        self.accounts = accounts
        self.loading = loading            # сколько снимков дерева «Insights» ещё крутит загрузку
        self.broken_switch = broken_switch
        self.reset()
        self.opened = []                  # какие приложения открывали

    def reset(self):
        self.screen = "home"
        self.acc = "Facebook"
        self.span = (YEST - dt.timedelta(days=29), YEST)       # «Last 30 days» по умолчанию
        self.wait = 0
        self.cal = None                   # показанный месяц календаря
        self.picked = []

    def views(self):
        a, b = self.span
        base = 1000 if self.acc == "Facebook" else 7
        return base * ((b - a).days + 1) + b.day

    def dump(self, *a, **k):
        s = self.screen
        tabs = [node((52, 2564, 241, 2707), desc="Home", clickable=True),
                node((1039, 2564, 1228, 2707), desc="More", clickable=True)]
        if s == "home":
            out = [node((52, 353, 276, 577), desc="Facebook profile picture", clickable=True)] * \
                ("Facebook" in self.accounts) + \
                [node((224, 353, 448, 577), desc="Instagram profile picture", clickable=True)] * \
                ("Instagram" in self.accounts)
            x = 52
            for kind, name, count in (("Facebook", "Tras el velo", "10,316"),
                                      ("Instagram", "tras_el_velo_", "3,388")):
                if kind in self.accounts:
                    out += [node((x, 835, x + 569, 967), clickable=True),
                            node((x + 65, 835, x + 327, 901), text=name),
                            node((x, 901, x + 390, 967), text=f"{count} Followers")]
                    x += 608
            return out + tabs
        if s == "more":
            return [node((52, 175, 1202, 283), text="More"),
                    node((26, 977, 1254, 1133), clickable=True),
                    node((195, 1027, 357, 1084), text="Insights")] + tabs
        if s == "neterr":
            return [node((447, 1402, 833, 1467), text="Network error"),
                    node((0, 1506, 1280, 1644), text="Please make sure you have a stable network connection and try again.")]
        if s == "insights":
            if self.wait > 0:
                self.wait -= 0 if self.stuck else 1
                return []                 # крутится загрузка — в дереве пусто
            n = self.views()
            return [node((26, 158, 169, 301), desc="Back", clickable=True),
                    node((182, 184, 478, 275), text="Insights"),
                    node((890, 171, 1033, 288), clickable=True),
                    node((1033, 171, 1241, 288), clickable=True),
                    node((52, 340, 1228, 496), text=f"Your {self.acc} views increased by 100% in the last 30 days"),
                    node((52, 561, 621, 951), desc=f"Views, {n:,}, 100%", clickable=True),
                    node((660, 990, 1228, 1380), desc="Follows, 3.4K, ––", clickable=True)]
        if s == "switch":
            return [node((0, 132, 1280, 2720), clickable=True),
                    node((458, 2122, 823, 2187), text="Account type")] + \
                [node((52, 2291 + 169 * i, 1228, 2460 + 169 * i), desc=k, clickable=True)
                 for i, k in enumerate(self.accounts)]
        if s == "presets":
            y = YEST
            rows = [("Yesterday", y, y), ("Last 7 days", y - dt.timedelta(days=6), y),
                    ("Last 28 days", y - dt.timedelta(days=27), y),
                    ("Last 30 days", y - dt.timedelta(days=29), y),
                    ("Last week", dt.date(2026, 11, 29), dt.date(2026, 12, 5)),   # вс–сб, не наша неделя
                    ("Last month", dt.date(2026, 11, 1), dt.date(2026, 11, 30)),
                    ("Custom", *self.span)]
            return [node((0, 132, 1280, 2720), clickable=True)] + \
                [node((52, 1303 + 156 * i, 1228, 1433 + 156 * i), desc=f"{name}, {span_text(a, b)}",
                      clickable=True) for i, (name, a, b) in enumerate(rows)]
        if s == "custom":
            m = self.cal
            first = m.replace(day=1)
            days = ((first + dt.timedelta(days=32)).replace(day=1) - first).days
            return [node((300, 700, 500, 780), text=MON[m.month - 1]),
                    node((520, 700, 700, 780), text=str(m.year)),
                    node((80, 700, 200, 780), desc="Previous", clickable=True),
                    node((1080, 700, 1200, 780), desc="Next", clickable=True)] + \
                [node((100 + 150 * (d % 7), 1200 + 120 * (d // 7), 240 + 150 * (d % 7), 1300 + 120 * (d // 7)),
                      text=str(d), clickable=True) for d in range(1, days + 1)] + \
                [node((900, 2500, 1200, 2620), desc="Confirm", clickable=True)]
        return []

    def tap(self, n):
        label = accstats._label(n)
        s = self.screen
        if label == "Home":
            self.screen = "home"
        elif label == "More":
            self.screen = "more"
        elif s == "more" and n.bounds[1] == 977 and self.neterr > 0:
            self.neterr -= 1
            self.screen = "neterr"
        elif s == "more" and n.bounds[1] == 977:
            self.screen, self.wait = "insights", self.loading
        elif s == "insights" and n.bounds[0] == 1033:
            self.screen = "switch"
        elif s == "insights" and n.bounds[0] == 890:
            self.screen = "presets"
        elif s == "switch" and label in self.accounts:
            self.acc = label if not self.broken_switch else "Facebook"
            self.screen, self.wait = "insights", 2
        elif s == "presets" and label.startswith("Custom"):
            self.screen, self.cal, self.picked = "custom", self.span[1].replace(day=1), []
        elif s == "presets" and "," in label:
            self.span = accstats._mbs_range_of(label.split(",", 1)[1])
            self.screen, self.wait = "insights", 1
        elif s == "custom" and label in ("Previous", "Next"):
            step = -1 if label == "Previous" else 1
            m = self.cal.month - 1 + step
            self.cal = dt.date(self.cal.year + m // 12, m % 12 + 1, 1)
        elif s == "custom" and label.isdigit():
            self.picked.append(self.cal.replace(day=int(label)))
        elif s == "custom" and label == "Confirm":
            self.span = (min(self.picked), max(self.picked))
            self.screen, self.wait = "insights", 1

    def kick(self):
        """Экран выкл/вкл: зависшая загрузка «Insights» уходит заново (живьём — за 3 с)."""
        self.kicks += 1
        if self.screen == "insights":
            self.wait = 0

    def back(self):
        self.screen = {"neterr": "more", "presets": "insights", "switch": "insights", "custom": "presets",
                       "insights": "more"}.get(self.screen, "home")


phone = Phone()
accstats.SPAN_TODAY = TODAY
ui.dump = lambda *a, **k: phone.dump()
ui.tap_node = lambda n, *a, **k: phone.tap(n)
accstats.human.pause = lambda *a, **k: None
accstats.abort.sleep = lambda *a, **k: None
accstats.adb.screen_size = lambda *a, **k: (W, H)
accstats.adb.current_app = lambda *a, **k: (accstats.MBS_PACKAGE, "")
accstats.adb.shell = lambda *a, **k: ""
accstats._installed = lambda pkg: pkg in INSTALLED
accstats._app_version = lambda pkg: "581.0.0.119.104"
INSTALLED = {accstats.MBS_PACKAGE, "com.instagram.android", "com.facebook.katana"}


def open_app(pkg, *a, **k):
    phone.opened.append(pkg)
    if pkg == accstats.MBS_PACKAGE:
        phone.reset()


accstats.device.open_app = open_app
accstats.device.stop_app = lambda *a, **k: None
accstats.device.finish_app = lambda *a, **k: None
accstats.device.go_home = lambda *a, **k: None
accstats.device.wait_for_app = lambda pkg, **k: pkg in INSTALLED
accstats.device.back = lambda *a, **k: phone.back()
accstats.device.lock = lambda *a, **k: phone.kick()
accstats.device.unlock = lambda *a, **k: True
accstats._snap = lambda folder, name, package=None: os.path.join(folder, name + ".png")


def fresh(name):
    folder = os.path.join(tmp, name)
    os.makedirs(folder, exist_ok=True)
    return folder


def run(net, days, name, **phone_kw):
    global phone
    phone = Phone(**phone_kw)
    folder = fresh(name)
    log = []
    res = accstats.collect(net, log, shots=True, days=days, folder=folder)
    return res, accstats._notes_in(folder), log


def want(acc, a, b):
    base = 1000 if acc == "Facebook" else 7
    return accstats._fmt_views(base * ((b - a).days + 1) + b.day)


print("Instagram за вчера")
res, said, log = run("reels", 1, "ig_day", loading=25)
check(f"подписчики и имя с «Home»: {res['followers']}, {res.get('account')}",
      res["followers"] == 3388 and res.get("account") == "tras_el_velo_")
check(f"число Instagram за вчера, не Facebook: {said.get('instagram_views')!r}",
      said.get("instagram_views") == want("Instagram", YEST, YEST)
      and said.get("instagram_when") == f"{YEST:%d.%m}")
check("долгая загрузка «Insights» дождана", res.get("shot"))
res, said, log = run("reels", 1, "ig_stuck", loading=10 ** 6)
check(f"зависшая загрузка — экран выкл/вкл, и число есть: {said.get('instagram_views')!r}, касаний {phone.kicks}",
      said.get("instagram_views") == want("Instagram", YEST, YEST) and phone.kicks >= 1)
check(f"приложения Instagram и Facebook не открывались: {phone.opened}",
      set(phone.opened) == {accstats.MBS_PACKAGE})
check(f"в заметке — Meta Business Suite и Instagram: {said.get('instagram')!r}",
      "Meta Business Suite" in said.get("instagram", "") and "Instagram" in said.get("instagram", ""))

print("\nFacebook за вчера")
res, said, log = run("facebook", 1, "fb_day")
check(f"подписчики Facebook: {res['followers']}, {res.get('account')}",
      res["followers"] == 10316 and res.get("account") == "Tras el velo")
check(f"число Facebook: {said.get('facebook_views')!r}", said.get("facebook_views") == want("Facebook", YEST, YEST))
check("приложение Facebook не открывалось", accstats.FB_PACKAGE not in phone.opened)

print("\nпериоды")
week = accstats.report_span("week", TODAY)
for net, days, a, b, what in (
        ("reels", "week", *week, "прошлая неделя пн–вс — календарём (готовая «Last week» — вс–сб)"),
        ("facebook", "week", *week, "Facebook, прошлая неделя"),
        ("reels", "month", dt.date(2026, 11, 1), dt.date(2026, 11, 30), "прошлый месяц — готовым пунктом"),
        ("reels", "2026-12-05", dt.date(2026, 12, 5), dt.date(2026, 12, 5), "свой день"),
        ("facebook", "2026-11-20", dt.date(2026, 11, 20), dt.date(2026, 11, 20), "свой день прошлого месяца"),
        ("reels", accstats.ALL_TIME, YEST - dt.timedelta(days=364), YEST, "год — 365 дней по вчера"),
        ("facebook", accstats.ALL_TIME, YEST - dt.timedelta(days=364), YEST, "Facebook, год")):
    res, said, log = run(net, days, f"p_{net}_{days}")
    name = accstats.SHOT_FILES[net]
    acc = accstats.MBS_NETS[net]
    check(f"{acc}: {what}: {said.get(name + '_views')!r} за {said.get(name + '_when')!r}",
          said.get(name + "_views") == want(acc, a, b) and phone.span == (a, b))

print("\nкогда не выходит")
INSTALLED.discard(accstats.MBS_PACKAGE)
res, said, log = run("reels", 1, "no_mbs")
check(f"нет MBS — Instagram так и говорит: {res['why']!r}", "Meta Business Suite не установлен" in res["why"])
check(f"и в приложение Instagram не идёт: {phone.opened}", "com.instagram.android" not in phone.opened)
check("Facebook без MBS пропускается молча", accstats._has_app("facebook") is False)
INSTALLED.add(accstats.MBS_PACKAGE)
check("Facebook с MBS снимается", accstats._has_app("facebook") is True)

res, said, log = run("reels", 1, "only_fb", accounts=("Facebook",))
check(f"в MBS нет Instagram — причина, без чужих чисел: {said.get('instagram')!r}",
      not said.get("instagram_views") and "Instagram" in said.get("instagram", ""))
res, said, log = run("reels", 1, "bad_switch", broken_switch=True)
check(f"переключатель не переключил — число Facebook не выдано за Instagram: {said.get('instagram')!r}",
      not said.get("instagram_views"))
import statnav  # noqa: E402
asked = []
statnav.find_stats = lambda *a, **k: asked.append(a) or None
res, said, log = run("facebook", 1, "neterr_once", neterr=1)
check(f"разовый «Network error» — вошёл ещё раз и снял: {said.get('facebook_views')!r}",
      said.get("facebook_views") == want("Facebook", YEST, YEST))
res, said, log = run("reels", 1, "neterr_always", neterr=99)
check(f"Meta не отдаёт статистику — так и сказано: {said.get('instagram')!r}",
      "Network error" in said.get("instagram", "") and not said.get("instagram_views"))
check(f"модель дорогу не ищет — дорога верная: {len(asked)}", not asked)
res = accstats.collect("reels", None, shots=False)
check(f"без снимков — только подписчики: {res['followers']}", res["followers"] == 3388 and not res.get("shot"))

print("\nВСЁ СОШЛОСЬ" if ok else "\nЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
