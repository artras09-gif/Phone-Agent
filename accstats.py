"""Аналитика аккаунтов во всех трёх сетях — как «Аналитика по каналу» в
YouTube Studio (просьба 2026-10-17: «статистику я имел в виду как на фото из
всех соцсетей» — на фото: просмотры, подписчики, самый популярный контент).

API у сетей для этого либо нет, либо нужна регистрация приложения и вход через
браузер. Зато на телефоне все три аккаунта уже открыты, и в профиле видно
главное: подписчиков и просмотры последних видео. Агент раз в день заходит в
профиль каждой сети (только смотрит — ничего не нажимает, кроме вкладок),
снимает цифры и кладёт снимок в базу. Отчёт сравнивает снимки: сколько
прибавилось за сутки и за 28 дней, что смотрят больше всего.

Числа берутся из дерева экрана; не нашлись — спрашиваем модель зрения по
снимку экрана. Живьём селекторы НЕ проверены: телефона под рукой не было.
"""
import datetime as dt
import json
import os
import re
import shutil
import tempfile
import threading
import time

import abort
import adb
import config
import device
import human
import jobs
import ui

TITLES = {"tiktok": "TikTok", "reels": "Instagram", "shorts": "YouTube", "facebook": "Facebook",
          "threads": "Threads"}

# Как дойти до своего профиля. Шаг — {"find": [варианты подписи], "bottom":
# только нижняя панель, "exact": подпись целиком}. ТОЧНО и ВНИЗУ — не каприз:
# у кнопки автора ролика в ленте TikTok описание «Профиль iramsfoodstory», и
# поиск по вхождению открыл ЧУЖОЙ профиль (живьём 2026-10-17).
NETS = {
    "tiktok": {
        "package": "com.zhiliaoapp.musically",
        "steps": [{"find": ["Профиль", "Profile", "Perfil"], "bottom": True, "exact": True}],
        # Лента играет видео — дерево экрана не снимается (живьём 2026-10-17).
        # Касание по центру ставит на паузу, тогда кнопки видны. Не помогло —
        # «Профиль» стоит справа в нижней панели (доли экрана, снято живьём).
        "pause_xy": [0.5, 0.42],
        # 0.92 было впритык к верху панели; 13.11 над ней встал круглый значок
        # ИИ-помощника Tako, и касание открыло его чат вместо профиля. Сама
        # вкладка «Profile» на Redmi — 0.924…0.981 высоты (снято живьём 13.11).
        "tap_xy": [[0.9, 0.955]],
        # Свой профиль — не только «Изменить профиль»: на втором телефоне
        # пользователя (2026-10-30, английский TikTok другой версии) этой
        # подписи не нашлось, и свой профиль был принят за чужой. Признаки,
        # которых нет на чужом профиле, сняты живьём на Redmi: «Поделиться
        # профилем», «Добавить друзей», глазок «Просмотры профиля», вкладка
        # «Приватные видео», «Создать историю».
        "own": ["Изменить профиль", "Edit profile", "Редактировать профиль", "Editar perfil",
                "Поделиться профилем", "Share profile", "Compartir perfil",
                "Добавить друзей", "Add friends", "Añadir amigos", "Agregar amigos",
                "Просмотры профиля", "Profile views", "Visitas al perfil",
                "Приватные видео", "Private videos", "Vídeos privados", "Videos privados",
                "Создать историю", "Create story", "Crear historia"],
        "own_exact": ["Изменить", "Edit", "Editar"],
        # Экраны, которые точно не профиль, хоть на них и есть «Edit»: у чата
        # ИИ-помощника Tako так подписана кнопка нового чата, и 13.11 его
        # открытый чат сошёл за свой профиль — снялся без подписчиков, а ☰
        # открыл меню чата, где нет TikTok Studio.
        "not_profile": ["TikTok Tako", "Ask anything", "Спросите что угодно"],
        # Кнопки ЧУЖОГО профиля: есть хоть одна — профиль не мой, что бы
        # ещё на нём ни было.
        "other": ["Подписаться", "Follow", "Seguir", "Сообщение", "Message", "Mensaje",
                  "Подписаться в ответ", "Follow back", "Seguir también"],
    },
    "reels": {
        "package": "com.instagram.android",
        "steps": [{"find": ["Профиль", "Profile", "Perfil"], "bottom": True, "exact": True}],
        # В сетке «Публикации» просмотров нет — они на вкладке Reels профиля.
        "grid_tab": ["Reels"],
        # Лента открывается с играющим видео, и дерево экрана не снимается
        # («could not get idle state», живьём 31.10 на Android 15) — тогда
        # профиль: пятая из пяти кнопок нижней панели, найденной по снимку.
        "tab_of": [4, 5],
        "own": ["Редактировать профиль", "Изменить профиль", "Edit profile", "Editar perfil"],
    },
    "shorts": {
        "package": "com.google.android.youtube",
        "steps": [{"find": ["Вы", "You", "Tú"], "bottom": True, "exact": True},
                  {"find": ["Перейти на канал", "View channel", "Ваш канал", "Your channel",
                            "Ver canal", "Tu canal"]}],
        "grid_tab": ["Shorts"],
        # Живьём 2026-10-17 на своём канале — «Аналитика» и «Параметры канала».
        "own": ["Параметры канала", "Channel settings", "Аналитика", "Analytics",
                "Управление видео", "Управлять видео", "Manage videos", "Настроить канал",
                "Customize channel", "Изменить канал", "Edit channel",
                # Телефон пользователя — на испанском (его снимки 2026-10-18).
                "Configuración del canal", "Estadísticas", "Gestionar vídeos",
                "Personalizar canal", "Editar canal"],
    },
    # Facebook (2026-11-04, второй телефон, Facebook 585 по-английски, личный
    # профиль Dan Morris без профессионального режима). «Профиль» — шестая
    # вкладка нижней панели, но панель прячется, пока лента прокручена, а на
    # «Главной» с видео дерева нет вовсе — тогда протяжка вниз и касание по
    # месту вкладки. Свой профиль — «Edit profile» и «Add to story». Плитки —
    # вкладка «Reels» профиля (All · Photos · Reels), она под нижней панелью:
    # профиль сперва подтягивается вверх. У плитки описание «Reel number 1,
    # 246 plays» — просмотры только из «plays», номер рилса — не число.
    "facebook": {
        "package": "com.facebook.katana",
        "optional": True,
        "steps": [{"find": ["Profile, tab", "Профиль, вкладка", "Perfil, pestaña"], "bottom": True}],
        "reveal_swipe": True,
        "tap_xy": [[0.917, 0.948]],
        "own": ["Edit profile", "Редактировать профиль", "Изменить профиль", "Editar perfil",
                "Add to story", "Добавить в историю", "Agregar a historia", "Añadir a historia",
                "Edit cover photo", "Open profile switcher"],
        "other": ["Add friend", "Добавить в друзья", "Agregar", "Message", "Сообщение",
                  "Enviar mensaje", "Follow", "Подписаться", "Seguir"],
        "grid_tab": ["Reels, 3 of", "Reels, 3 из", "Reels"],
        "grid_scroll": True,
        "tile_re": r"(?:reel number|рилс(?: номер)?|reel n\.?º?)\s*\d+,\s*(.+?)\s*(?:plays?|воспроизведени\w*|просмотр\w*|reproducciones?)",
    },
    # Threads (2026-11-13): свой профиль читает `_read_threads`, статистику —
    # `_shot_threads`; общий путь «дойти до профиля и снять плитки» не для него.
    "threads": {
        "package": "com.instagram.barcelona",
        "optional": True,
    },
}


def _pick(nodes, words, h, bottom=False, exact=False, top_only=False):
    """Кнопка по подписи: точно или по вхождению, в нужной полосе экрана."""
    found = []
    for n in nodes or []:
        if not n.clickable:
            continue
        labels = [x.strip() for x in (n.desc, n.text) if x and x.strip()]
        hit = any((lab.lower() == w.lower()) if exact else (w.lower() in lab.lower())
                  for lab in labels for w in words)
        cy = (n.bounds[1] + n.bounds[3]) / 2
        if hit and (not bottom or cy > h * 0.86) and (not top_only or cy < h * 0.85):
            found.append(n)
    return found[0] if found else None


def _tab_row(w, h, count):
    """y середины нижней панели из count кнопок, найденной ПО СНИМКУ: строки
    внизу экрана, где у первых count-1 кнопок (они через равные промежутки)
    значок отличается от фона между ними. Последнюю не смотрим: у Instagram
    это аватарка, она любого цвета. None — панели не видно."""
    shot = _raw_screen()
    if shot is None or shot[0] != w:
        return None
    sw, sh, px = shot

    def lum(x, y):
        i = (y * sw + x) * 4
        return (px[i] * 3 + px[i + 1] * 6 + px[i + 2]) // 10

    step = sw / count
    rows = []
    for y in range(sh - 1, int(sh * 0.8), -2):
        gaps = [lum(int(step * (k + 1)), y) for k in range(count - 1)]
        if max(gaps) - min(gaps) > 25:
            continue                              # между значками не ровный фон
        bg = sum(gaps) // len(gaps)
        if all(any(abs(lum(x, y) - bg) > 90 for x in range(int(step * (k + 0.3)), int(step * (k + 0.7)), 3))
               for k in range(count - 1)):
            rows.append(y)
    bands = _runs(rows, 6)
    bands = [(a, b) for a, b in bands if 0.008 * sh < b - a < 0.05 * sh]
    return (bands[-1][0] + bands[-1][1]) // 2 if bands else None


def _settled(wait=20.0):
    """Дерево экрана, когда сетка догрузилась: у Instagram вместо плиток
    сперва серые заглушки (`clips_grid_shimmer…`, живьём держались ~16 с), и
    чисел в них нет."""
    end = time.monotonic() + wait
    while True:
        nodes = ui.dump(retries=2, tolerant=True)
        loading = any("shimmer" in (n.rid or "").lower() or "loading" in (n.rid or "").lower()
                      for n in nodes or [])
        if not loading or time.monotonic() > end:
            return nodes
        time.sleep(1.0)


def _account_name(nodes, w, h):
    """Имя аккаунта в шапке своего профиля («ontwos.studio», «Ease.motion»).

    Живьём 2026-10-22: касание пришлось во всплывшее уведомление о личном
    сообщении, и Instagram переключился на ЛИЧНЫЙ аккаунт — статистика
    снялась с него. Имя в подписи альбома делает такую подмену видной."""
    # Самая верхняя подпись по центру — заголовок шапки (логин). У Instagram
    # ниже, но раньше в дереве, стоит отображаемое имя («easyease.studio» при
    # логине «ontwos.studio»), поэтому — по высоте, а не по порядку.
    names = [n for n in nodes or [] if (n.text or "").strip() and 0 < n.bounds[1] < h * 0.12
             and w * 0.2 < (n.bounds[0] + n.bounds[2]) / 2 < w * 0.8
             and len(n.text.strip()) <= 40 and not n.text.strip().isdigit()]
    return min(names, key=lambda n: n.bounds[1]).text.strip() if names else ""


def _fb_name(nodes):
    """Имя в шапке профиля Facebook: подпись в одной строке с кнопкой
    «Open profile switcher» (шапка у Facebook ниже обложки, не вверху)."""
    switch = next((n for n in nodes or [] if "profile switcher" in (n.desc or "").lower()
                   or "сменить профиль" in (n.desc or "").lower()), None)
    if switch is None:
        return ""
    cy = (switch.bounds[1] + switch.bounds[3]) / 2
    names = [n for n in nodes or [] if (n.text or "").strip() and n.bounds[2] <= switch.bounds[0]
             and n.bounds[1] < cy < n.bounds[3] and len(n.text.strip()) <= 60]
    return names[0].text.strip() if names else ""


def _sized(n):
    x1, y1, x2, y2 = n.bounds
    return x2 > x1 and y2 > y1


def _own_state(nodes, cfg, h=None):
    """Свой ли профиль: True, False или None — не понять (экран ещё грузится).

    Свои признаки сильнее: у чужого профиля «Изменить профиль» или глазка
    «Просмотры профиля» не бывает никогда, а «Подписаться» на своём бывает —
    в рекомендуемых аккаунтах под шапкой. Поэтому кнопки чужого профиля
    смотрим только в шапке (верхние 45 % экрана)."""
    labels = [(n.text or n.desc or "").strip().lower() for n in nodes or [] if _sized(n)]
    if any(lab in [w.lower() for w in cfg.get("not_profile", [])] for lab in labels):
        return False
    words = [w.lower() for w in cfg.get("own", [])]
    if any(w in f"{n.text} {n.desc}".lower() for n in nodes or [] for w in words):
        return True
    if any(lab in [w.lower() for w in cfg.get("own_exact", [])] for lab in labels):
        return True
    other = [w.lower() for w in cfg.get("other", [])]
    top = (h or 10 ** 6) * 0.45
    if any((n.text or n.desc or "").strip().lower() in other
           for n in nodes or [] if _sized(n) and n.bounds[1] < top):
        return False
    return None


def _is_own(nodes, cfg):
    return bool(_own_state(nodes, cfg))


def _seen_buttons(nodes, h, limit=6):
    """Короткие подписи кнопок верхней части экрана — чтобы по сообщению бота
    было видно, что открылось, без журнала с другого компьютера."""
    out = []
    for n in nodes or []:
        label = (n.text or n.desc or "").strip().replace("\n", " ")
        if n.clickable and label and len(label) <= 30 and n.bounds[1] < h * 0.6 \
                and label not in out:
            out.append(label)
    return out[:limit]


NAV_WORDS = {"главная", "home", "интересное", "discover", "друзья", "friends", "создать",
             "create", "входящие", "inbox", "профиль", "profile", "вы", "you", "подписки",
             "subscriptions", "поиск", "search", "reels", "shorts", "inicio", "amigos",
             "crear", "bandeja de entrada", "perfil", "tú", "suscripciones", "buscar"}
# «Follower» / «subscriber» — в единственном числе (10.12: TikTok «16 Follower»
# на 25080RABDG, и подписчики TikTok не снимались вовсе).
FOLLOWERS = re.compile(r"подписчик|followers?\b|subscribers?\b|фолловер|seguidor(?:es)?\b|suscriptor(?:es)?\b", re.I)
# «просмотрел» (фраза «ваш профиль просмотрел 1 человек») — НЕ просмотры видео.
VIEWS_WORD = re.compile(r"просмотр(?:а|ов)?\b|views?\b|воспроизведени|plays?\b", re.I)
JUST_NUMBER = re.compile(r"^\s*▶?\s*\d[\d   .,]*\s*(тыс\.?|млн\.?|млрд\.?|[kmbкм]\.?)?\s*$", re.I)


def parse_count(text):
    """«1,2 тыс.» -> 1200, «15.3K» -> 15300, «7 подписчиков» -> 7. None — нет числа."""
    import session
    return session._parse_count(text)


# ---------------------------------------------------------------- разбор

def _center(n):
    x1, y1, x2, y2 = n.bounds
    return (x1 + x2) / 2, (y1 + y2) / 2


def _tiles_by_re(nodes, tile_re):
    """Плитки, у которых просмотры — в описании по образцу (Facebook: «Reel
    number 1, 246 plays»). Отдельные числа под плитками — те же просмотры
    ещё раз, их не берём."""
    pat = re.compile(tile_re, re.I)
    seen, out = set(), []
    for n in _reading_order([n for n in nodes or [] if _sized(n)]):
        m = pat.search((n.desc or n.text or "").strip())
        views = parse_count(m.group(1)) if m else None
        # Та же плитка дважды: кнопка и картинка в ней, рамки на пиксель разные.
        key = tuple(round(c / 40) for c in _center(n))
        if views is None or key in seen:
            continue
        seen.add(key)
        out.append({"views": views, "title": ""})
    return out[:12]


def parse_profile(nodes, height=2400, tile_re=None):
    """Подписчики и просмотры видео с экрана профиля.

    Подписчики: узел с «подписчик/followers» — число в нём самом («7
    подписчиков») или ближайшее число над ним / слева (TikTok и Instagram
    пишут число отдельной строкой над подписью).
    Видео: числа в сетке ниже шапки — по порядку чтения, сверху вниз, слева
    направо (первым — свежее, если не закреплено). Подпись рядом — название.
    tile_re — у плиток просмотры в описании по образцу (Facebook).
    """
    followers, label_y = None, None
    for n in nodes:
        text = f"{n.text} {n.desc}".strip()
        if not FOLLOWERS.search(text):
            continue
        own = parse_count(FOLLOWERS.split(text)[0])
        label_y = _center(n)[1]
        if own is not None:
            followers = own
            break
        cx, cy = _center(n)
        near = [(abs(_center(m)[0] - cx) + abs(_center(m)[1] - cy), m) for m in nodes
                if m is not n and JUST_NUMBER.match(m.text or "")
                and _center(m)[1] <= cy + 5 and abs(_center(m)[1] - cy) < 250]
        if near:
            followers = parse_count(min(near, key=lambda x: x[0])[1].text)
            break

    top = (label_y or 0) + 60
    # Верх нижней панели — по её подписям; там значки («5» у «Входящих»),
    # это не просмотры. Подписей не видно — нижние 10 % экрана.
    nav = [n.bounds[1] for n in nodes if (n.text or n.desc or "").strip().lower() in NAV_WORDS
           and _center(n)[1] > height * 0.8]
    bottom = min(nav) - 10 if nav else height * 0.9
    videos = []
    for n in nodes:
        text = (n.text or n.desc or "").strip()
        # Длинное — фраза («ваш профиль просмотрел 1 человек»), а не подпись
        # под плиткой.
        has_word = bool(VIEWS_WORD.search(text))
        if not text or len(text) > (200 if has_word else 80) \
                or _center(n)[1] < top or _center(n)[1] > bottom:
            continue
        if JUST_NUMBER.match(text) or (VIEWS_WORD.search(text) and re.search(r"\d", text)):
            views = parse_count(VIEWS_WORD.split(text)[0] if VIEWS_WORD.search(text) else text)
            if views is None:
                continue
            # YouTube: «Воспроизвести короткое видео "ывпвапавпавп, 2 просмотра"».
            quoted = re.search(r'"([^"]+)"', text)
            inner = quoted.group(1) if quoted else text
            title = inner.rsplit(",", 1)[0].strip() if VIEWS_WORD.search(inner) and "," in inner else ""
            videos.append((round(_center(n)[1] / 40), _center(n)[0], views, title))
    videos.sort()
    seen, out = set(), []
    for row, x, views, title in videos:
        key = (row, round(x / 40))
        if key in seen:
            continue
        seen.add(key)
        out.append({"views": views, "title": title})
    if tile_re:
        out = _tiles_by_re(nodes, tile_re)
    return {"followers": followers, "videos": out[:12]}


def _ask_vision(png_path, net):
    """Запасной путь: спросить модель по снимку экрана. {} — не вышло."""
    try:
        import vision
        with open(png_path, "rb") as f:
            png = f.read()
        answer = vision.ask(
            png, f"Это мой профиль в {TITLES[net]}. Ответь ТОЛЬКО JSON без пояснений: "
                 '{"подписчики": число, "просмотры": [числа просмотров видео в сетке по '
                 "порядку сверху вниз, слева направо]}. «1,2 тыс.» пиши как 1200.",
            max_tokens=200, temperature=0.0)
        m = re.search(r"\{.*\}", answer or "", re.S)
        data = json.loads(m.group(0)) if m else {}
        views = [int(v) for v in data.get("просмотры", []) if str(v).isdigit()]
        followers = data.get("подписчики")
        return {"followers": int(followers) if str(followers).isdigit() else None,
                "videos": [{"views": v, "title": ""} for v in views][:12]}
    except Exception:
        return {}


# --------------------------------------------------------------- сбор

def _posted_recently(net, minutes=30, package=None):
    """Может ли приложение сети ещё догружать ролик — тогда закрывать его нельзя.

    Раньше хватало «публиковал за последние полчаса», и 13.11 YouTube на втором
    телефоне так и не снялся дважды подряд: пост вышел, загрузка давно
    закончилась, а программа всё не решалась перезапустить YouTube и не могла
    дойти до профиля. Теперь недавняя публикация — только повод проверить
    уведомление о загрузке: его нет — ролик ушёл, перезапускать можно."""
    try:
        with jobs.connect() as con:
            row = con.execute("SELECT COUNT(*) c FROM jobs WHERE done_at>? "
                              "AND (',' || targets || ',') LIKE ?" + jobs._mine()[0],
                              (time.time() - minutes * 60, f"%,{net},%") + jobs._mine()[1]).fetchone()
        if not (row and row["c"]):
            return False
    except Exception:
        return True                  # не знаем — бережём загрузку
    if not package:
        return True
    try:
        return device.upload_progress(package) is not None
    except (adb.AdbError, OSError):
        return True


def _read_profile(net, cfg, result):
    """Дойти до профиля и снять цифры в `result`. Ранний выход — причина в result."""
    def check_stopped():
        if abort.requested():
            raise RuntimeError("остановлено")

    def open_profile_app():
        check_stopped()
        device.open_app(cfg["package"])

    open_profile_app()
    if not device.wait_for_app(cfg["package"], timeout=25):
        result["why"] = "приложение не открылось"
        return result
    human.pause(3, 4)
    w, h = adb.screen_size()

    def find(step, wait):
        end = time.monotonic() + wait
        nodes = []
        while True:
            check_stopped()
            nodes = ui.dump(retries=1, tolerant=True)
            check_stopped()
            node = _pick(nodes, step["find"], h, step.get("bottom"), step.get("exact"))
            if node is not None or time.monotonic() > end:
                return node, nodes
            abort.sleep(0.7)

    def reveal(step):
        """Facebook прячет нижнюю панель, пока лента прокручена: короткая
        протяжка вниз её возвращает. Дерева нет (на «Главной» играет видео) —
        касание по месту вкладки сразу после протяжки, пока панель видна.
        (узел, дерево) или (None, дерево); «tapped» вместо узла — нажато по месту."""
        nodes = []
        for _ in range(2):
            check_stopped()
            adb.swipe(w // 2, int(h * 0.40), w // 2, int(h * 0.62), 260)
            human.pause(0.6, 0.9)
            nodes = ui.dump(retries=1, tolerant=True)
            check_stopped()
            node = _pick(nodes, step["find"], h, step.get("bottom"), step.get("exact"))
            if node is not None:
                return node, nodes
            if len(nodes or []) < 8 and cfg.get("tap_xy"):
                x, y = cfg["tap_xy"][0]
                adb.tap(int(x * w), int(y * h))
                return "tapped", nodes
        return None, nodes

    def walk():
        for i, step in enumerate(cfg["steps"]):
            node, nodes = find(step, 8)
            if node is None and i == 0 and cfg.get("reveal_swipe"):
                node, nodes = reveal(step)
                if node == "tapped":
                    human.pause(2.5, 3.5)
                    continue
            tries = 0
            while node is None and tries < 3:
                check_stopped()
                tries += 1
                if ui.dismiss_popup(nodes):
                    pass
                elif len(nodes or []) < 8 and cfg.get("pause_xy"):
                    px, py = cfg["pause_xy"]
                    adb.tap(int(px * w), int(py * h))      # играет видео — пауза, дерево оживёт
                elif nodes and i == 0:
                    # Приложение вернулось на чужой экран (профиль автора, открытое
                    # видео) — там нижней панели нет. Назад, к главному экрану.
                    device.back()
                    human.pause(1.2, 1.8)
                    if adb.current_app()[0] != cfg["package"]:
                        open_profile_app()
                        device.wait_for_app(cfg["package"], timeout=15)
                human.pause(1.5, 2)
                node, nodes = find(step, 5)
            if node is not None:
                ui.tap_node(node)
            elif i < len(cfg.get("tap_xy", [])) and len(nodes or []) < 8:
                # Вслепую — только когда дерева нет вовсе (видео не встаёт на
                # паузу): на любом другом экране так можно попасть не туда.
                x, y = cfg["tap_xy"][i]
                adb.tap(int(x * w), int(y * h))
            elif i == 0 and cfg.get("tab_of") and len(nodes or []) < 8 \
                    and (y := _tab_row(w, h, cfg["tab_of"][1])) is not None:
                check_stopped()
                adb.tap(int((cfg["tab_of"][0] + 0.5) * w / cfg["tab_of"][1]), y)
            else:
                return False
            human.pause(2.5, 3.5)
        return True

    def restart():
        check_stopped()
        device.stop_app(cfg["package"])
        human.pause(1, 1.5)
        open_profile_app()
        device.wait_for_app(cfg["package"], timeout=25)
        human.pause(3, 4)

    def arrived():
        """Свой ли профиль на экране: (True/False/None, дерево)."""
        check_stopped()
        nodes = ui.dump(retries=2, tolerant=True)
        own = _own_state(nodes, cfg, h)
        last = cfg["steps"][-1]
        # ~40 с, а не 4 круга (~10 с): за VPN профиль грузится минутами, пока
        # сторож (`_StallWatch`, 15 с тишины) не погасит и не включит экран.
        for k in range(14):
            check_stopped()
            if own is not None:
                break
            if k == 2:
                # Касание по кнопке профиля не дошло (живьём 31.10 на втором
                # телефоне: после «Profile» осталась лента с чужим роликом) —
                # нажать ещё раз, прежде чем перезапускать приложение.
                again = _pick(nodes, last["find"], h, last.get("bottom"), last.get("exact"))
                if again is not None:
                    ui.tap_node(again)
                    human.pause(2, 3)
            # Ни своих, ни чужих признаков — профиль ещё грузится.
            human.pause(1.5, 2.2)
            nodes = ui.dump(retries=2, tolerant=True)
            own = _own_state(nodes, cfg, h)
        return own, nodes

    # Приложение открылось на своём прошлом экране (видео, создание ролика)
    # и до профиля не дошло — живьём 2026-10-30 на Redmi: «YouTube: не нашёл
    # кнопку профиля», а TikTok остался на чужом ролике и вместо своего
    # профиля показал «Профиль Dumpling maker». Перезапускаем приложение, оно
    # встаёт на главную, и ещё раз. Но не сразу после публикации в эту сеть:
    # закрыть приложение значит оборвать догрузку ролика.
    recent = _posted_recently(net, package=cfg["package"])
    restarted = False
    if not walk():
        if recent:
            result["why"] = "не нашёл кнопку профиля (приложение не перезапускаю: недавно публиковал)"
        else:
            restart()
            restarted = True
            if not walk():
                result["why"] = "не нашёл кнопку профиля"
    own, nodes = (None, ui.dump(retries=2, tolerant=True)) if result["why"] else arrived()
    if not result["why"] and not own and not restarted and not recent:
        restart()
        if walk():
            own, nodes = arrived()
        else:
            result["why"] = "не нашёл кнопку профиля"
    if not result["why"] and not own:
        # Чужой профиль (или не профиль вовсе) — его цифры в отчёт не
        # пускаем: лучше «не снял», чем чужие миллионы подписчиков.
        seen = _seen_buttons(nodes, h)
        result["why"] = ("открылся не мой профиль — цифры не беру"
                         + (f" (на экране: {', '.join('«' + s + '»' for s in seen)})"
                            if seen else " (экран не прочитался)"))
    if not result["why"]:
        result["account"] = _account_name(nodes, w, h) or _fb_name(nodes)
    if not result["why"] and cfg.get("grid_tab"):
        tab = _pick(nodes, cfg["grid_tab"], h, top_only=True)   # не нижняя панель
        for _ in range(2 if cfg.get("grid_scroll") else 0):
            check_stopped()
            if tab is not None:
                break
            # Вкладки профиля ниже края или под нижней панелью (Facebook) —
            # подтянуть профиль вверх, медленно, без разгона.
            adb.shell(f"input swipe {w // 2} {int(h * 0.75)} {w // 2} {int(h * 0.4)} 700", check=False)
            human.pause(1.5, 2)
            nodes = ui.dump(retries=2, tolerant=True)
            tab = _pick(nodes, cfg["grid_tab"], h, top_only=True)
        chosen = tab is not None and any(
            n.selected and n.bounds == tab.bounds for n in nodes or [])
        check_stopped()
        if tab is not None and not chosen:
            ui.tap_node(tab)
            human.pause(2.5, 3.5)
        nodes = _settled()
        if any("context_menu" in (n.rid or "") for n in nodes or []):
            # Повторное касание вкладки Reels открывает меню сортировки
            # (живьём 2026-10-17) — закрыть, сетка под ним та же.
            device.back()
            human.pause(1, 1.5)
            nodes = _settled()
    if result["why"]:
        return result
    found = parse_profile(nodes, h, cfg.get("tile_re"))
    readable = sum(1 for n in nodes or [] if (n.text or n.desc or "").strip()) >= 8
    # Модель — только если экран не читается вовсе. Прочитали, а видео нет —
    # это честный ноль (живьём: у TikTok видео не оказалось), и модель по
    # снимку могла бы «увидеть» просмотры, которых нет.
    # Экран читается, а подписчиков в дереве нет (10.12: шапка канала YouTube
    # 2026 — подпись «… subscribers» рисуется без текста) — со снимка берём
    # ТОЛЬКО подписчиков, видео — из дерева.
    if not readable or (found["followers"] is None and _vision_set_up()):
        shot = os.path.join(tempfile.gettempdir(), f"pa_profile_{net}.png")
        try:
            adb.screenshot(shot)
            seen = _ask_vision(shot, net)
            found["followers"] = found["followers"] if found["followers"] is not None \
                else seen.get("followers")
            if not readable:
                found["videos"] = found["videos"] or seen.get("videos", [])
        except Exception:
            pass
        finally:
            try:
                os.remove(shot)
            except OSError:
                pass
    result.update(found)
    if result["followers"] is None and not result["videos"] and not readable:
        # Экран прочитан, а цифр нет — новый пустой канал (живьём: Ease.motion
        # без подписчиков и видео), это не сбой.
        result["why"] = result["why"] or "цифр на экране профиля не нашёл"


# Плитки профиля (2026-10-22, снимок человека — вкладка Reels его Instagram:
# «надо чтобы мог собирать плитки вот этих экранов, где просмотры видны»).
# Под каждой плиткой — просмотры видео с самого начала, это и есть
# «за всё время». Снимаем свой профиль на вкладке с видео — один первый экран
# (2026-10-29: «плитки не обязательно полностью фоткать, можно просто первый
# экран с плитками один раз и всё»; раньше был второй снимок, пролистав).
TILE_FILES = {"tiktok": "tiktok_tiles", "shorts": "youtube_tiles", "reels": "instagram_tiles",
              "facebook": "facebook_tiles"}
TILE_TITLES = {"tiktok": "TikTok — плитки профиля", "shorts": "YouTube — плитки канала (Shorts)",
               "reels": "Instagram — плитки профиля (Reels)",
               "facebook": "Facebook — плитки профиля (Reels)"}


def _tile_keys(nodes, h, tile_re=None):
    return {(v.get("title") or "", v.get("views"))
            for v in parse_profile(nodes, h, tile_re).get("videos") or []}


def _shot_tiles(net, folder, w, h, videos):
    """Снимок плиток своего профиля — один, первый экран. Список путей
    (пустой — не снялось)."""
    cfg = NETS[net]
    nodes = ui.dump(retries=2, tolerant=True)
    tab = _pick(nodes, cfg["grid_tab"], h, top_only=True) if cfg.get("grid_tab") else None
    pulled = tab is not None and tab.bounds[1] > h * 0.3
    if pulled:
        # Сетка низко (у Instagram сверху блок «подпишитесь на кого-нибудь», у
        # YouTube — шапка канала: живьём 2026-10-22 влез один ряд плиток) —
        # подтянуть её наверх, чтобы плитки вошли в кадр. Медленно — без разгона.
        dy = tab.bounds[1] - int(h * 0.15)
        adb.shell(f"input swipe {w // 2} {int(h * 0.8)} {w // 2} {int(h * 0.8) - dy} 900", check=False)
        human.pause(2, 2.5)
        nodes = ui.dump(retries=2, tolerant=True)
    first = _snap(folder, TILE_FILES[net])
    out = [first] if first else []
    seen = _tile_keys(nodes, h, cfg.get("tile_re"))
    for _ in range(2 if pulled else 0):                # обратно наверх профиля
        adb.shell(f"input swipe {w // 2} {int(h * 0.3)} {w // 2} {int(h * 0.85)} 300", check=False)
        human.pause(0.6, 0.9)
    views = [v for _, v in seen if isinstance(v, int)] or \
        [v.get("views") for v in videos or [] if isinstance(v.get("views"), int)]
    if out and views:
        _note(folder, TILE_FILES[net],
              f"видно {len(views)} видео, просмотров на них {_fmt(sum(views))}")
    return out


# Где модели можно самой искать дорогу: только в аккаунтах, которые хоть раз
# уже давали статистику. 20.11 на Redmi Instagram был переключён на ЛИЧНЫЙ
# аккаунт (у него статистики нет — «снят профиль»), и без этого правила
# модель пошла бы бродить по его настройкам. Имён аккаунтов в коде нет:
# список копится сам из удачных снимков.

def _stat_accounts_path():
    return os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics", "stat_accounts.json")


def _stat_accounts():
    try:
        with open(_stat_accounts_path(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    # Первый запуск с этой версией — собрать из прошлых снимков.
    import glob
    root = os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics")
    data = {}
    for path in glob.glob(os.path.join(root, "*", "notes.json")) + \
            glob.glob(os.path.join(root, "*", "*", "notes.json")):
        said = _notes_in(os.path.dirname(path))
        for net, name in SHOT_FILES.items():
            who = said.get(name + "_account")
            if who and _real_stats(said, name) and who not in data.setdefault(net, []):
                data[net].append(who)
    return data


def _real_stats(said, name):
    """Число снято с НАСТОЯЩЕГО экрана статистики, а не посчитано по плиткам
    профиля. У личного Instagram экрана статистики нет («снят профиль»), но
    в отчёте за месяц у него было число — сумма плиток (живьём 10.2026)."""
    note = said.get(name) or ""
    return (bool(said.get(name + "_views")) and "снят профиль" not in note
            and "нет «Статистики»" not in note)


def _remember_stat_account(net, folder):
    said = _notes_in(folder)
    who = said.get(SHOT_FILES[net] + "_account")
    if not (who and _real_stats(said, SHOT_FILES[net])):
        return
    data = _stat_accounts()
    if who in data.get(net, []) and os.path.isfile(_stat_accounts_path()):
        return
    if who not in data.setdefault(net, []):
        data[net].append(who)
    try:
        os.makedirs(os.path.dirname(_stat_accounts_path()), exist_ok=True)
        with open(_stat_accounts_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass


def _nav_allowed(net, folder):
    who = _notes_in(folder).get(SHOT_FILES[net] + "_account")
    return bool(who) and who in _stat_accounts().get(net, [])


def _route_broke(net, folder, shot):
    """Жёсткий маршрут не дошёл до статистики: снимка нет — или он есть,
    числа на нём нет, и модель говорит, что это вообще не экран статистики
    (интерфейс поменялся, маршрут привёл не туда). Прочерки на настоящей
    статистике — не поломка: TikTok просто ещё не посчитал день.

    Только для аккаунтов, у которых статистика уже бывала (`_nav_allowed`)."""
    if not _nav_allowed(net, folder):
        return False
    if not shot or _notes_in(folder).get(SHOT_FILES[net] + "_fallback"):
        return True                     # нет снимка — или маршрут сам снял запасной экран
    if _notes_in(folder).get(SHOT_FILES[net] + "_views") or not _vision_set_up():
        return False
    import statnav
    seen = statnav.look(shot, statnav.GOALS[net][0], net)
    return bool(seen) and not seen.get("статистика")


def _restart_for(net, cfg, allowed=()):
    """Откуда модель начинает искать: свой профиль, у YouTube — Studio.
    allowed — аккаунты, с которых можно начинать: открылся другой (приложение
    переключили на личный) — False, искать не начинаем."""
    package = _stats_package(net)
    try:
        device.finish_app(package, check_upload=False)
        if net == "shorts":
            device.open_app(STUDIO)
            human.pause(3, 4)
            return adb.current_app()[0] == STUDIO
        probe = {"followers": None, "videos": [], "why": ""}
        (_read_threads if net == "threads" else _read_profile)(net, cfg, probe)
        return not probe["why"] and (not probe.get("account") or probe["account"] in allowed)
    except (adb.AdbError, RuntimeError):
        return False


def _any_range(period):
    """Даты периода с экрана в любом виде: «18 нояб – 24 нояб», «Nov 30 - Dec 6,
    2026», «Nov 30, 2026 - Dec 6, 2026» -> (первый, последний) или None."""
    text = str(period or "")
    return _range_of(text) or _mbs_range_of(text)


def _period_when(period):
    """Период с экрана — в «18.11» / «12.11–18.11»; не дата — как написан."""
    if str(period or "").strip().lower().rstrip(".") in YESTERDAY_WORDS:
        return f"{dt.date.today() - dt.timedelta(days=1):%d.%m}"
    shown = _any_range(period)
    return _span(*shown) if shown else (period or "")


YESTERDAY_WORDS = ("вчера", "yesterday", "ayer")


def _day_accept(period, today=None):
    """Подпись периода — ровно один день, вчера или позавчера (TikTok
    досчитывает день с опозданием)."""
    if str(period or "").strip().lower().rstrip(".") in YESTERDAY_WORDS:
        return True
    shown = _range_of(period or "")
    if not shown or shown[0] != shown[1]:
        return False
    today = today or dt.date.today()
    return 1 <= (today - shown[1]).days <= 2


def _self_nav(net, cfg, folder, log=None, days=None):
    """Жёсткий маршрут сломался — запомненный путь или модель (`statnav`).
    Путь к снимку или None."""
    import statnav
    name = SHOT_FILES[net]
    package = _stats_package(net)
    broke = _notes_in(folder).get(name + "_fallback") or "маршрут не дошёл до статистики"
    # Снимок модели — отдельным файлом: не нашла — в альбоме остаётся то,
    # что снял маршрут (лучше, чем ничего), а не пустое место.
    got = statnav.find_stats(
        net, package, snap=lambda: _snap(folder, name + "_nav", package),
        start=lambda: _restart_for(net, cfg, _stat_accounts().get(net, [])),
        ver=_notes_in(folder).get(name + "_ver", ""), log=log)
    if not got:
        _note(folder, name + "_navfail", f"маршрут сломался ({broke}); путь к статистике не нашёл: "
                                          + (statnav.LAST.get("why") or "причина в журнале"))
        return None
    day = custom_day(days)
    span = report_span(days) if days in ("week", "month") else None
    accept = _day_accept if days == 1 else \
        (lambda period: _range_of(period) == (day, day)) if day else \
        (lambda period: _any_range(period) == span) if span else None
    if accept is not None and not accept(got["period"]):
        # Дошла, но период по умолчанию (7 дней) — выбрать нужный день там же.
        # Неделя и месяц — так же, диапазоном (08.12: модель принесла «28 days»
        # вместо прошлой недели, и в таблице было «нет»).
        yesterday = dt.date.today() - dt.timedelta(days=1)
        better = statnav.pick_day(
            net, package, snap=lambda: _snap(folder, name + "_day", package),
            accept=accept, day=_span(*span) if span else
            (f"{day:%d.%m.%Y}" if day else f"вчера, {yesterday:%d.%m}"),
            ver=_notes_in(folder).get(name + "_ver", ""), log=log, remember=day is None and not span,
            goal=statnav.RANGE_GOAL.format(first=f"{span[0]:%d.%m.%Y}", last=f"{span[1]:%d.%m.%Y}")
            if span else None)
        if better:
            try:
                os.remove(got["path"])
            except OSError:
                pass
            got = dict(better, how=f"{got['how']}, {better['how']}")
    path = os.path.join(folder, name + ".png")
    os.replace(got["path"], path)
    # Число маршрута с запасного экрана (за 7 дней) больше не годится.
    for key in ("_views", "_when", "_miss", "_why", "_fallback", "_navfail", "_odd"):
        _note(folder, name + key, "")
    _views_note(folder, name, _num(got["views"]), _period_when(got["period"]))
    missed = accept is not None and not accept(got["period"])
    _note(folder, name, f"{got['how']}" + (f" — {got['period']}" if got["period"] else "")
          + (f" (за {period_word(days)} выбрать не вышло — показан этот период)" if missed else ""))
    _note(folder, name + "_how", f"маршрут сломался — {got['how']}")
    return path


def collect(net, log=None, shots=False, days=None, folder=None, tiles=True):
    """Снять цифры профиля одной сети. {"followers", "videos", "why"}.
    days — период снимков статистики: 1 (вчера) или 2 дня, None — как в
    приложении. folder — куда класть снимки (по умолчанию — папка дня),
    tiles — снимать ли ещё и плитки профиля."""
    cfg = NETS[net]
    say = log.append if log is not None else (lambda s: None)
    result = {"followers": None, "videos": [], "why": ""}
    # «Остановить» обрывает съёмку на ближайшем касании (`abort.guarded`):
    # раньше паузы обрывались, а шаги до конца сети шли вслепую, без ожиданий.
    abort.guard()
    try:
        if net in MBS_NETS:
            folder = (folder or shots_dir()) if shots else None
            _collect_mbs(net, result, folder, days, log, shots)
            if shots:
                _remember_stat_account(net, folder)
                if _notes_in(folder).get(SHOT_FILES[net]):
                    say(f"  {TITLES[net]}: {_notes_in(folder)[SHOT_FILES[net]]}")
        else:
            (_read_threads if net == "threads" else _read_profile)(net, cfg, result)
        if abort.requested():
            # После «Остановить» паузы обрываются, и дальше шаги шли бы
            # вслепую, без ожиданий — не начинаем, а сразу на рабочий стол.
            result["why"] = result["why"] or "остановлено"
            return result
        # Снимки — только со СВОЕГО открытого профиля: иначе «☰ справа вверху»
        # нажалось бы на любом экране, где агент застрял.
        if shots and not result["why"] and net in SHOTS and net not in MBS_NETS:
            folder = folder or shots_dir()
            # Имя аккаунта — до снимков: по нему YouTube Studio выбирает канал
            # в окне «Accounts» (см. `_yt_enter`).
            if result.get("account"):
                _note(folder, SHOT_FILES[net] + "_account", result["account"])
            _track_version(folder, net, log)
            for key in ("_fallback", "_how", "_navfail"):      # от прошлой попытки
                _note(folder, SHOT_FILES[net] + key, "")
            try:
                w, h = adb.screen_size()
                if tiles and net in TILE_FILES:
                    try:
                        result["tiles"] = _shot_tiles(net, folder, w, h, result["videos"])
                    except (adb.AdbError, RuntimeError, OSError) as e:
                        result["tiles"] = []
                        say(f"  {TITLES[net]}: плитки снять не вышло — {str(e)[:80]}")
                result["shot"] = _shot_facebook(folder, w, h, days, result["videos"], log) \
                    if net == "facebook" else SHOTS[net](folder, w, h, days)
            except (adb.AdbError, RuntimeError, OSError) as e:
                result["shot"] = None
                say(f"  {TITLES[net]}: снимок статистики не вышел — {str(e)[:80]}")
            except Exception as e:
                # Ошибка в коде одной сети не роняет весь отчёт (01.12: int("") в
                # TikTok — и «за всё время» не приходило ничего, ни по одной сети).
                result["shot"] = None
                say(f"  {TITLES[net]}: снимок статистики не вышел — сбой {type(e).__name__}: {str(e)[:80]}")
            if not abort.requested() and _route_broke(net, folder, result.get("shot")):
                # Сначала тот же маршрут ещё раз, с перезапуска: 08.12 на Русораме
                # Instagram в общем прогоне не дошёл, а отдельно — дошёл (1.576);
                # модель же принесла «30 days» вместо недели.
                first = _notes_in(folder).get(SHOT_FILES[net] + "_fallback") \
                    or _notes_in(folder).get(SHOT_FILES[net]) or "маршрут не дошёл до статистики"
                say(f"  {TITLES[net]}: маршрут не дошёл ({first}) — пробую ещё раз")
                if _restart_for(net, cfg, _stat_accounts().get(net, [])):
                    for key in ("_fallback", "_how", "_navfail", "_views", "_when", "_miss"):
                        _note(folder, SHOT_FILES[net] + key, "")
                    try:
                        w, h = adb.screen_size()
                        again = _shot_facebook(folder, w, h, days, result["videos"], log) \
                            if net == "facebook" else SHOTS[net](folder, w, h, days)
                        result["shot"] = again or result.get("shot")
                    except (adb.AdbError, RuntimeError, OSError):
                        pass
            if not abort.requested() and _route_broke(net, folder, result.get("shot")):
                broke = _notes_in(folder).get(SHOT_FILES[net] + "_fallback") \
                    or _notes_in(folder).get(SHOT_FILES[net]) or ""
                got = _self_nav(net, cfg, folder, log, days)
                if got and broke:
                    _note(folder, SHOT_FILES[net] + "_how",
                          _notes_in(folder).get(SHOT_FILES[net] + "_how", "") + f" (маршрут: {broke})")
                if got:
                    result["shot"] = got
            _remember_stat_account(net, folder)
            note = _notes_in(folder).get(SHOT_FILES[net])
            if note:
                say(f"  {TITLES[net]}: {note}")
    except (adb.AdbError, RuntimeError) as e:
        result["why"] = str(e)[:120]
    except abort.Stopped:
        result["why"] = "остановлено"
    except Exception as e:              # остальные сети снимаются дальше
        result["why"] = f"сбой {type(e).__name__}: {e}"[:120]
    finally:
        abort.unguard()             # закрыть приложение и уйти домой — уже можно
        device.finish_app(MBS_PACKAGE if net in MBS_NETS else cfg["package"], log)
        try:
            device.go_home()
        except Exception:
            pass
    if shots and net in SHOTS and not result.get("shot"):
        # Сеть не снялась — причину человеку, а не молчаливая дыра в альбоме
        # (2026-10-30: «бот почему-то TikTok не присылает стату», а почему —
        # было только в журнале на другом компьютере).
        folder = folder or shots_dir()
        why = (result["why"] or _notes_in(folder).get(SHOT_FILES[net])
               or "снимок статистики не вышел")
        try:
            _note(folder, SHOT_FILES[net] + "_why", why)
        except OSError:
            pass
    elif shots and net in SHOTS:
        # Снимок есть, а числа нет — тоже сказать: 30.10 TikTok просто
        # пропал из строки «Просмотры», и не было видно почему.
        folder = folder or shots_dir()
        said = _notes_in(folder)
        try:
            if not said.get(SHOT_FILES[net] + "_views"):
                _note(folder, SHOT_FILES[net] + "_miss",
                      said.get(SHOT_FILES[net]) or "на снимке не нашёл просмотров")
        except OSError:
            pass
    say(f"  {TITLES[net]}: подписчики {result['followers']}, видео {len(result['videos'])}"
        + (", снимок есть" if result.get("shot") else "")
        + (f", плиток {len(result['tiles'])}" if result.get("tiles") else "")
        + (f" — {result['why']}" if result["why"] else ""))
    return result


# ------------------------------------------------------- снимки экранов
#
# «Где сбор статистики скриншотами, как я просил?» (2026-10-17): человеку нужны
# не только цифры, а сами экраны статистики — как его снимок YouTube Studio.
# Снимаем родные экраны аналитики: YouTube Studio → «Аналитика», TikTok →
# ☰ → TikTok Studio → «Статистика»; у личного Instagram аналитики нет —
# снимаем профиль. Пути сняты живьём 2026-10-18 на Redmi.

STUDIO = "com.google.android.apps.youtube.creator"


def shots_dir(day=None):
    day = day or dt.date.today()
    return os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics", day.isoformat())


def report_dir(kind, first):
    """Снимки отчёта сами по себе («day», «week», «month») — отдельно от снятых
    по /stats: сеть, что не успела посчитать период, переснимается, а снимки
    остальных ждут её в той же папке."""
    return os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics", kind, first.isoformat())


# Чьё приложение должно быть на снимке. Живьём 2026-10-22: касание по
# «Все время» вверху экрана YouTube Studio пришлось во всплывшее уведомление
# Instagram — открылась ЛИЧНАЯ ПЕРЕПИСКА, и она легла в альбом под подписью
# «YouTube Studio». Альбом уходит в Telegram, бывает — в общий чат. Поэтому
# снимок сохраняется, только если на экране то приложение, которое снимаем.
SNAP_APPS = {"tiktok": "com.zhiliaoapp.musically", "instagram": "com.instagram.android",
             "youtube_tiles": "com.google.android.youtube"}


def _snap_app(name):
    if name.startswith("youtube"):
        return SNAP_APPS["youtube_tiles"] if "tiles" in name else STUDIO
    if name.startswith("facebook"):
        return NETS["facebook"]["package"]
    if name.startswith("threads"):
        return NETS["threads"]["package"]
    return SNAP_APPS.get(name.split("_")[0])


# Всплывашки внутри приложения: «КОЧЕР подписался(ась) на вас · Добавить в
# ответ» поверх плиток TikTok (живьём 2026-10-22, альбом пользователя). Сами
# уходят за несколько секунд — ждём, ничего не нажимая.
BANNER = re.compile(r"подписал(ся|ась|ся\(ась\))? на вас|followed you|started following|"
                    r"te sigue|comenz[óo] a seguirte|empez[óo] a seguirte|понравил|liked your|"
                    r"прокомментировал|commented|упомянул|mentioned you|отметил", re.I)


def _screen_sample():
    """Грубая выборка пикселей экрана (каждый 16-й в каждой 12-й строке) и
    доля почти чёрных среди них в нижних двух третях. None — не снялось."""
    shot = _raw_screen()
    if shot is None:
        return None
    w, h, px = shot
    sample = bytes(px[(y * w + x) * 4 + c] for y in range(0, h, 12) for x in range(0, w, 16)
                   for c in (0, 1, 2))
    low = [(y * w + x) * 4 for y in range(h // 3, h, 12) for x in range(0, w, 16)]
    dark = sum(1 for i in low if px[i] < 24 and px[i + 1] < 24 and px[i + 2] < 24) / max(1, len(low))
    return sample, dark


def _wait_clean(tiles=False, limit=10.0):
    """Перед снимком: всплывашка приложения ушла и экран перестал меняться
    (превью догрузились). Плитки — ещё и не почти сплошь чёрные: Instagram
    рисует сетку чёрными квадратами, пока не придут превью (живьём 22.10)."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        nodes = ui.dump(retries=1, tolerant=True)
        h = max((n.bounds[3] for n in nodes or []), default=2400) or 2400
        if not any(BANNER.search(f"{n.text} {n.desc}") and n.bounds[1] < h * 0.25 for n in nodes or []):
            break
        time.sleep(1.0)
    prev = _screen_sample()
    while prev is not None and time.monotonic() < end:
        time.sleep(1.0)
        cur = _screen_sample()
        if cur is None:
            break
        same = sum(1 for a, b in zip(prev[0], cur[0]) if abs(a - b) < 12) / max(1, len(cur[0]))
        prev = cur
        if same > 0.985 and not (tiles and cur[1] > 0.85):
            break


def _snap(folder, name, package=None):
    """Снимок экрана в папку дня. None — не снят: в том числе если на экране
    оказалось чужое приложение (тогда — пояснение к снимку)."""
    want = package or _snap_app(name)
    front = adb.current_app()[0]
    if want and front != want:
        _note(folder, name.rstrip("2"), f"снимок не сделан: на экране оказалось другое приложение "
                                        f"({front or 'неизвестно'}) — чужой экран не отправляю")
        return None
    try:
        _wait_clean(tiles="tiles" in name)
    except (adb.AdbError, RuntimeError, OSError):
        pass                       # не дождались — снимаем как есть
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{name}.png")
    adb.screenshot(path)
    if adb.current_app()[0] != front:
        # Пока снимали, на экран вылезло другое — снимку не верим.
        os.remove(path)
        return None
    return path if os.path.isfile(path) and os.path.getsize(path) > 10_000 else None


# ---------------------------------------------------- цифры со снимков
#
# «Нужно, чтобы бот дублировал цифрами в чате стату, которая на фото»
# (2026-10-29), и следом: «стату проще просто instagram - 100 TikTok - 200 и
# тд без этого мусора». Поэтому от каждой сети — одно число: просмотры за
# период снимка. TikTok и Instagram — из дерева экрана (у TikTok подпись
# «Просмотры публика…», под ней «3,645»), YouTube Studio — моделью
# зрения (DeepSeek): у него всё нарисовано на холсте, в дереве ни одной цифры.
#
# Раньше YouTube читало распознавание Windows через PowerShell с закодированной
# командой. 29.10 Касперский счёл за это exe трояном (UDS:Trojan.Win32.PyPower.ox)
# и лечил ПК с перезагрузкой: так ведут себя загрузчики вирусов. PowerShell для
# этого больше не зовём.

NUMBER = re.compile(r"^[−\-+]?\$?\d[\d\s  .,]*%?[KMКМkм]?$|^-{2}$")
TT_VIEWS = re.compile(r"^(просмотры публ|post views|video views|visualizaciones de (pub|v[ií]deo))", re.I)
IG_VIEWS = ("Просмотры", "Views", "Visualizaciones")
YT_TOOLTIP = re.compile(r"(\d{1,2}\s*[^\W\d_]+\.?\s*\d{4}\s*(г\.?)?|[^\W\d_]+\.?\s*\d{1,2},?\s*\d{4})"
                        r"\s*[:：]\s*(\d[\d\s  .,]*)$")
# Живьём 30.10 на снимках 28 дней и 48 часов deepseek-flash прочёл подсказку и
# итог верно при ужатии в 1, 2 и 3 раза, за 1-2 с. Берём 2 — с запасом на
# мелкую подсказку.
YT_ASK = ("Это скриншот YouTube Studio, экран просмотров. Перепиши с экрана ровно как "
          "написано, ничего не считая: «подсказка» — плашка над графиком с датой и числом "
          "(вида «28 окт. 2026 г.: 17»), «итог» — общее число просмотров за период "
          "(у подписи «Просмотры»). Чего на экране нет — null. Ответь ТОЛЬКО JSON без "
          'пояснений: {"подсказка": "...", "итог": "..."}')
YT_SHRINK = 2


def _num(text):
    """«3,645» -> «3 645»; остальное как есть."""
    text = (text or "").strip().replace("‎", "")
    if re.fullmatch(r"[−\-+]?\$?\d{1,3}(,\d{3})+", text):
        text = text.replace(",", " ")
    return text


def _value_below(nodes, label, dx=60, dy=60):
    """Число прямо под подписью (в её ширину) или None."""
    return next((n for n in nodes if n is not label and NUMBER.match((n.text or "").strip())
                 and 0 <= n.bounds[1] - label.bounds[3] <= dy
                 and label.bounds[0] - dx <= n.bounds[0] <= label.bounds[2]), None)


def _tt_views(nodes, h, top=0.2):
    """«Просмотры публикаций» из «Основных метрик» TikTok Studio: «3 645» или "".
    top — выше этой доли экрана не смотрим; на главной TikTok Studio карточка
    «Post views» стоит выше, чем на «Аналитике»."""
    texts = [n for n in nodes or [] if (n.text or "").strip() and n.bounds[3] > n.bounds[1]
             and not n.clickable and h * top < n.bounds[1] < h * 0.75]
    for label in texts:
        if TT_VIEWS.match(label.text.strip().replace("‎", "")):
            value = _value_below(texts, label, dy=25)
            if value is not None:
                return _num(value.text)
    return ""


def _ig_views(nodes, h):
    """«Просмотры» с «Обзора» статистики Instagram: число под подписью
    (живьём 29.10 — «Просмотры» / «113») или ""."""
    texts = [n for n in nodes or [] if (n.text or "").strip() and n.bounds[3] > n.bounds[1]
             and h * 0.15 < n.bounds[1] < h * 0.6]
    for label in texts:
        if label.text.strip() in IG_VIEWS:
            value = _value_below(texts, label, dx=30)
            if value is None:
                # Новый экран (08.12): «Views» и число под ним — по центру, и
                # число шире подписи — слева от неё.
                cx = (label.bounds[0] + label.bounds[2]) // 2
                value = next((n for n in texts if NUMBER.match(n.text.strip())
                              and not n.text.strip().endswith("%")
                              and 0 <= n.bounds[1] - label.bounds[3] <= 80
                              and n.bounds[0] <= cx <= n.bounds[2]), None)
            if value is not None:
                return _num(value.text)
    return ""


# Почему модель зрения не дала число — последняя причина по сети:
# {"YouTube": "модель зрения не ответила: 429 ..."}. 19.11 в 22:15 разом
# пропали TikTok, YouTube и Threads — ровно те, что читает модель, — а в
# чате было «числа нет, снимок в альбоме: за вчера», без настоящей причины.
VISION_MISS = {}


def _vision_miss(who, why):
    VISION_MISS[who] = why
    print(f"  {who}: число со снимка не прочитал — {why}", flush=True)


def _yt_read(png_path):
    """Что модель зрения прочла на снимке просмотров YouTube Studio:
    {"подсказка": ..., "итог": ...}. {} — зрения нет или ответ не JSON."""
    try:
        import vision
        with open(png_path, "rb") as f:
            png = f.read()
        answer = vision.ask(png, YT_ASK, max_tokens=120, temperature=0.0, shrink=YT_SHRINK)
    except Exception as e:
        _vision_miss("YouTube", f"модель зрения не ответила: {str(e)[:80]}")
        return {}
    m = re.search(r"\{.*\}", answer or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        _vision_miss("YouTube", "модель ответила не по форме")
        return {}
    return data


def _yt_views(seen):
    """Просмотры по прочитанному со снимка YouTube Studio: (число, день) — из
    подсказки над графиком («27 окт. 2026 г.: 60» — за этот день) или итог
    за период («733», день None). Нечего — ("", None).

    Ответ модели сверяем с тем, как YouTube пишет дату и число: на что-то
    другое — пусто, а не выдумка в чате."""
    m = YT_TOOLTIP.search(str(seen.get("подсказка") or "").strip())
    if m:
        return _num(m.group(3)), _day_of(m.group(1))
    total = str(seen.get("итог") or "").strip()
    if NUMBER.match(total) and not total.startswith("-"):
        return _num(total), None
    return "", None


def _day_over(day_views, total):
    """Число за день больше итога за весь период на том же экране — значит,
    модель прочла подсказку графика неверно (01.12 на втором ПК: Facebook
    56 125 и Threads 7 342 за 30.11, а за 7 дней у Threads всего 22).
    total — узел с итогом. Причина или "" — число похоже на правду."""
    one = parse_count(day_views) if day_views else None
    whole = parse_count(total.text) if total is not None else None
    if one is None or whole is None or one <= whole:
        return ""
    return (f"с графика прочитано {day_views} — больше, чем за весь период на экране "
            f"({total.text.strip()}): ошибка чтения, не беру")


def _views_note(folder, name, views, when):
    """Запомнить просмотры сети и за что они (when — «28.10», «19.10–25.10», «28 дней»)."""
    if views:
        _note(folder, name + "_views", views)
        _note(folder, name + "_when", when or "")
        _note(folder, name + "_odd", _odd_views(folder, name, views, when))


# ------------------------------------------------- сверка числа с прошлым
#
# Модель (или новая раскладка экрана) может прочесть не то число: итог за
# 28 дней вместо дня, подписчиков вместо просмотров. Само по себе такое
# число выглядит нормально — видно только на фоне прошлых дней.

ODD_TIMES = 20        # во столько раз больше обычного — подозрительно
ODD_FLOOR = 100       # меньше этого — не шум поднимать


def _as_int(text):
    # «2.7K» — это 2700, а не 27: по таким «27» считалось «обычное» и
    # пугало «в 28 раз больше обычного» (2026-12-07).
    full = _full_views(text)
    if full is not None:
        return full
    digits = re.sub(r"[^\d]", "", str(text or ""))
    return int(digits) if digits else None


def _past_days(folder, name, limit=14):
    """Прошлые просмотры сети за отдельные дни: {«18.11»: число} из других
    папок статистики этого телефона (кроме `folder`) — только того же
    аккаунта: 21.11 канал YouTube с 4 424 сравнился с ~30
    другого канала и получил ложное «в 147 раз больше»."""
    root = os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics")
    who = _notes_in(folder).get(name + "_account") or ""
    found = {}
    import glob
    for path in glob.glob(os.path.join(root, "*", "notes.json")) + \
            glob.glob(os.path.join(root, "*", "*", "notes.json")):
        if os.path.normcase(os.path.dirname(path)) == os.path.normcase(folder):
            continue
        said = _notes_in(os.path.dirname(path))
        if (said.get(name + "_account") or "") != who:
            continue
        when, value = said.get(name + "_when") or "", _as_int(said.get(name + "_views"))
        if value is not None and re.fullmatch(r"\d\d\.\d\d", when):
            found[when] = value
    return dict(sorted(found.items(), key=lambda kv: kv[0][3:] + kv[0][:2])[-limit:])


def _odd_views(folder, name, views, when):
    """«в 40 раз больше обычного (обычно ~30) — проверь снимок» или ""."""
    value = _as_int(views)
    if value is None or not re.fullmatch(r"\d\d\.\d\d", when or ""):
        return ""
    past = [v for day, v in _past_days(folder, name).items() if day != when]
    if len(past) < 3:
        return ""
    usual = sorted(past)[len(past) // 2]
    if value >= ODD_FLOOR and value > ODD_TIMES * max(usual, 1):
        return f"в {value // max(usual, 1)} раз больше обычного (обычно ~{usual}) — проверь снимок"
    return ""


# ------------------------------------------------- версии приложений
#
# Сбор ломается почти всегда после обновления приложения. Версия при каждом
# снимке — и видно, ПОСЛЕ ЧЕГО сломалось, а не гадать.

def _stats_package(net):
    return STUDIO if net == "shorts" else MBS_PACKAGE if net in MBS_NETS else NETS[net]["package"]


def _app_version(package):
    try:
        out = adb.shell(f"dumpsys package {package}", check=False, timeout=20)
    except adb.AdbError:
        return ""
    m = re.search(r"versionName=(\S+)", out or "")
    return m.group(1) if m else ""


def _versions_path():
    return os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics", "versions.json")


def _track_version(folder, net, log=None):
    """Записать версию приложения статистики сети; обновилось — отметить."""
    ver = _app_version(_stats_package(net))
    if not ver:
        return ""
    name = SHOT_FILES[net]
    path = _versions_path()
    try:
        with open(path, encoding="utf-8") as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = {}
    was = known.get(net, "")
    _note(folder, name + "_ver", ver)
    if was and was != ver:
        _note(folder, name + "_upd", f"{was} → {ver}")
        if log is not None:
            log.append(f"  {TITLES[net]}: приложение обновилось {was} → {ver}")
    if was != ver:
        known[net] = ver
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(known, f, ensure_ascii=False)
    return ver


NET_ORDER = ("reels", "tiktok", "shorts", "facebook", "threads")


def _numbers(folder, nets=None):
    """Разбор заметок папки для цифр: (заметки, [(сеть, просмотры, период)] с
    числом, [(сеть, почему не снял)], [(сеть, почему числа нет)], общий период)."""
    said = _notes_in(folder)
    rows = [(net, said.get(SHOT_FILES[net] + "_views"), said.get(SHOT_FILES[net] + "_when") or "")
            for net in NET_ORDER if nets is None or net in nets]
    failed = [(net, said.get(SHOT_FILES[net] + "_why")) for net, views, _ in rows
              if not views and said.get(SHOT_FILES[net] + "_why")]
    missed = [(net, said.get(SHOT_FILES[net] + "_miss")) for net, views, _ in rows
              if not views and not said.get(SHOT_FILES[net] + "_why")
              and said.get(SHOT_FILES[net] + "_miss")]
    rows = [row for row in rows if row[1]]
    whens = [when for _, _, when in rows if when]
    top = max(set(whens), key=whens.count) if whens else ""
    common = top if whens.count(top) > 1 or len(set(whens)) == 1 else ""
    return said, rows, failed, missed, common


def numbers_text(folder, nets=None):
    """Просмотры со снимков папки, по строке на сеть: «Instagram — 113».
    Период в скобках — только у сети, у которой он не тот, что у остальных
    (за вчера TikTok даёт позавчера); нет общего — у всех. Или ""."""
    said, rows, failed, missed, common = _numbers(folder, nets)
    # Facebook — всегда с периодом и источником резервного расчёта; Threads —
    # всегда с периодом: дня у него нет, и «0» без «за 7 дней» читалось бы как вчера.
    def full(views):                      # «2.7K» -> «2.700», как в таблице (07.12)
        n = _full_views(views)
        return _fmt_views(n) if n is not None else views

    return "\n".join([f"{TITLES[net]} — {full(views)}"
                      + (f" (за {when})" if when and (when != common or net in ("facebook", "threads"))
                         else "")
                      + (f" · {said['facebook_source']}" if net == "facebook"
                         and said.get("facebook_source") else "")
                      + (f" — за день не прочитал: {said['threads_daywhy']}" if net == "threads"
                         and said.get("threads_daywhy") and "дн" in when else "")
                      + (f" ⚠ {said[SHOT_FILES[net] + '_odd']}" if said.get(SHOT_FILES[net] + "_odd")
                         else "")
                      + (f" · {said[SHOT_FILES[net] + '_how']}" if said.get(SHOT_FILES[net] + "_how")
                         else "")
                      for net, views, when in rows]
                     + [f"{TITLES[net]} — не снял: {why}" for net, why in failed]
                     + [f"{TITLES[net]} — числа нет, снимок в альбоме: {why}" for net, why in missed]
                     + [f"ℹ {TITLES[net]} обновился: {said[SHOT_FILES[net] + '_upd']}"
                        for net in ("reels", "tiktok", "shorts", "facebook", "threads")
                        if (nets is None or net in nets) and said.get(SHOT_FILES[net] + "_upd")]
                     + [f"⚠ {TITLES[net]}: {said[SHOT_FILES[net] + '_navfail']}"
                        for net in ("reels", "tiktok", "shorts", "facebook", "threads")
                        if (nets is None or net in nets) and said.get(SHOT_FILES[net] + "_navfail")])


# ------------------------------------------------- цифры таблицей (2026-11-25)
#
# «Нормальное форматирование, когда он присылает стату: табличка аккуратная с
# ячейками для каждой соцсети, датой, на какое время эта стата актуальна».
# Раньше (29.10) просили «просто Instagram — 100, TikTok — 200, без мусора» —
# поэтому в таблице только сеть, число и день, за который оно; пояснения —
# короткими строками под ней. Таблица — моноширинный блок Telegram (<pre>):
# только так столбцы ровные и на телефоне, и на компьютере. Ширина — около 30
# знаков: шире блок на телефоне переносится и ломает клетки.

PERIOD_CELL = 10             # шире — период уходит строкой под таблицу


def _short_period(when):
    """Период для клетки: «02.11–08.11» -> «02-08.11» (тот же месяц); «всё
    время; за период посчитаю…» -> «всё время». (клетка, остаток для строки
    под таблицей)."""
    when = str(when or "").strip()
    m = re.fullmatch(r"(\d{2})\.(\d{2})[–-](\d{2})\.(\d{2})", when)
    if m:
        cell = (f"{m.group(1)}-{m.group(3)}.{m.group(2)}" if m.group(2) == m.group(4)
                else f"{m.group(1)}.{m.group(2)}-{m.group(3)}.{m.group(4)}")
        return cell, ""
    head, _, rest = when.partition(";")
    head = head.strip()
    if len(head) <= PERIOD_CELL:
        return head, rest.strip()
    return "см. ниже", when


def _grid(header, rows, right=()):
    """Таблица рамкой из + - |: header и rows — списки клеток; right — номера
    столбцов с числами (по правому краю). Рамка из обычных знаков, а не ┌─┐:
    рамочных символов нет в части моноширинных шрифтов телефонов, и тогда
    столбцы разъезжаются — ровно то, от чего таблица."""
    widths = [max(len(str(r[i])) for r in [header] + rows) for i in range(len(header))]

    def line(cells):
        return "|" + "|".join(
            " " + (str(c).rjust(w) if i in right else str(c).ljust(w)) + " "
            for i, (c, w) in enumerate(zip(cells, widths))) + "|"

    rule = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    return "\n".join([rule, line(header), rule] + [line(r) for r in rows] + [rule])


def _taken_at(folder, nets):
    """Когда сняты снимки этих сетей — по времени файлов: datetime или None."""
    stamps = []
    for net in nets:
        path = os.path.join(folder, f"{SHOT_FILES[net]}.png")
        try:
            stamps.append(os.path.getmtime(path))
        except OSError:
            pass
    return dt.datetime.fromtimestamp(max(stamps)) if stamps else None


def _when_span(when, taken=None):
    """Период строки как (первый, последний) день или None — не понять.
    «05.12», «30.11–06.12», «N дней» (последние N по вчера от снимка)."""
    when = str(when or "").strip().removeprefix("за ").strip()
    today = (taken.date() if taken else dt.date.today())

    def day_of(dd, mm):
        d = dt.date(today.year, int(mm), int(dd))
        return d.replace(year=d.year - 1) if d > today else d

    try:
        m = re.fullmatch(r"(\d{2})\.(\d{2})", when)
        if m:
            d = day_of(*m.groups())
            return d, d
        m = re.fullmatch(r"(\d{2})\.(\d{2})\s*[–-]\s*(\d{2})\.(\d{2})", when)
        if m:
            last = day_of(m.group(3), m.group(4))
            first = day_of(m.group(1), m.group(2))
            if first > last:
                first = first.replace(year=first.year - 1)
            return first, last
    except ValueError:
        return None
    m = re.fullmatch(r"(?:последние\s+)?(\d+)\s*(дн\w*|days?|días?)\.?", when, re.I)
    if m and int(m.group(1)) <= 31:
        last = today - dt.timedelta(days=1)
        return last - dt.timedelta(days=int(m.group(1)) - 1), last
    return None


def _date_cell(first, last):
    """«05.12» или «30.11-06.12» — как в примере пользователя (07.12)."""
    return f"{first:%d.%m}" if first == last else f"{first:%d.%m}-{last:%d.%m}"


def _span_ok(net, got, want):
    """Подходит ли период строки к запрошенному. TikTok считает с отставанием
    на день — его день позавчера и неделя «на день раньше» принимаются, как
    и раньше (правило: TikTok за позавчера)."""
    if got == want:
        return True
    if net == "tiktok":
        one = dt.timedelta(days=1)
        return got in ((want[0] - one, want[1] - one), (want[0], want[1] - one))
    return False


def numbers_table(folder, head, nets=None):
    """Те же цифры, что `numbers_text`, — таблицей для Telegram (HTML).
    head — первая строка (заголовок отчёта). "" — цифр нет совсем.

    Стиль — по примеру пользователя (2026-12-07): все сети по порядку, число
    целиком с точками («438.934», без «2.7K»), в клетке даты всегда датой
    («05.12», «30.11-06.12»). Число не за тот период, что просили, в клетку
    не попадает: там «нет», а что было на экране — строкой под таблицей."""
    import html

    said, rows, failed, missed, common = _numbers(folder, nets)
    if not rows and not failed and not missed:
        return ""
    shown = [net for net, _, _ in rows] + [net for net, _ in failed + missed]
    taken = _taken_at(folder, shown)
    want = None
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)\.\.(\d{4}-\d\d-\d\d)", said.get("want") or "")
    if m:
        want = (dt.date.fromisoformat(m.group(1)), dt.date.fromisoformat(m.group(2)))
    planned = _date_cell(*want) if want else (_short_period(common)[0] or "-")

    cells, notes = {}, []
    for net, views, when in rows:
        full = _full_views(views)
        number = _fmt_views(full) if full is not None else str(views)
        span = _when_span(when, taken)
        if want and (span is None or not _span_ok(net, span, want)):
            cells[net] = ["нет", planned]
            # Почему нужный период не взялся — из заметки сети (08.12: было
            # только «не беру», и не понять, что сломалось).
            why = re.search(r"за [^;]*выбрать не вышло[^;]*", said.get(SHOT_FILES[net]) or "")
            notes.append(f"{TITLES[net]}: " + (why.group(0).strip() + "; " if why else "")
                         + f"на экране {number} за {when or 'неизвестный период'} — "
                         f"не за {planned}, в таблицу не беру")
            continue
        if span is not None:
            cell = _date_cell(*span)
        else:
            days = re.fullmatch(r"(?:последние\s+)?(\d+)\s*дн\w*", when.strip(), re.I)
            if days:
                cell = "год" if int(days.group(1)) >= 365 else f"{days.group(1)} дн."
            else:
                cell, rest = _short_period(when or common)
                cell = cell or "-"
                if rest:
                    notes.append(f"{TITLES[net]}: {rest}")
        cells[net] = [number, cell]
    for net, _ in failed + missed:
        cells[net] = ["нет", planned]
    table = [[TITLES[net]] + cells[net] for net in NET_ORDER if net in cells]

    out = [f"<b>{html.escape(head)}</b>"]
    if taken:
        out.append(f"🕒 Актуально на {taken:%d.%m} {taken:%H:%M}")
    out.append("<pre>" + html.escape(_grid(["Сеть", "Просм.", "Дата"], table, right=(1,)))
               + "</pre>")
    for net, views, when in rows:
        extra = []
        if net == "facebook" and said.get("facebook_source") and cells[net][0] != "нет":
            extra.append(said["facebook_source"])
        if net == "threads" and said.get("threads_daywhy") and "дн" in when:
            extra.append(f"за день не прочитал: {said['threads_daywhy']}")
        if said.get(SHOT_FILES[net] + "_how"):
            extra.append(said[SHOT_FILES[net] + "_how"])
        if extra:
            notes.append(f"{TITLES[net]}: " + "; ".join(extra))
        if said.get(SHOT_FILES[net] + "_odd") and cells[net][0] != "нет":
            notes.append(f"⚠ {TITLES[net]}: {said[SHOT_FILES[net] + '_odd']}")
    notes += [f"{TITLES[net]} — не снял: {why}" for net, why in failed]
    notes += [f"{TITLES[net]} — числа нет, снимок в альбоме: {why}" for net, why in missed]
    notes += [f"ℹ {TITLES[net]} обновился: {said[SHOT_FILES[net] + '_upd']}"
              for net in NET_ORDER if (nets is None or net in nets)
              and said.get(SHOT_FILES[net] + "_upd")]
    notes += [f"⚠ {TITLES[net]}: {said[SHOT_FILES[net] + '_navfail']}"
              for net in NET_ORDER if (nets is None or net in nets)
              and said.get(SHOT_FILES[net] + "_navfail")]
    if (nets is None or "facebook" in nets) and said.get("facebook_mbs"):
        notes.append(f"⚠ Facebook: {said['facebook_mbs']}")
    if (nets is None or "facebook" in nets) and said.get("facebook_mbsnav"):
        notes.append(f"ℹ Facebook: {said['facebook_mbsnav']}")
    if notes:
        out.append("\n".join(html.escape(n) for n in notes))
    return "\n".join(out)


def _installed(package):
    return bool((adb.shell(f"pm path {package}", check=False) or "").strip())


def _has_app(net):
    """Есть ли на телефоне приложение сети, которой может и не быть (Facebook).
    Обязательные сети — всегда «да»: их отсутствие — сбой, о нём скажут."""
    cfg = NETS.get(net) or {}
    if net == "facebook":
        # Facebook снимается через Meta Business Suite: нет его — Facebook
        # пропускаем молча (Instagram о нём скажет).
        cfg = dict(cfg, package=MBS_PACKAGE)
    if not cfg.get("optional"):
        return True
    try:
        return _installed(cfg["package"])
    except adb.AdbError:
        return True


def _label(n):
    return (n.text or n.desc or "").strip()


def _clickable_at(nodes, label):
    """Самая мелкая нажимаемая область, внутри которой стоит подпись (сама
    подпись часто не нажимается). Нет такой — сама подпись."""
    cx, cy = _center(label)
    boxes = [n for n in nodes if n.clickable and n.bounds[0] <= cx <= n.bounds[2]
             and n.bounds[1] <= cy <= n.bounds[3]]
    return min(boxes, key=lambda n: (n.bounds[2] - n.bounds[0]) * (n.bounds[3] - n.bounds[1])) \
        if boxes else label


def _reading_order(nodes):
    """Узлы по порядку чтения: строками сверху вниз, в строке слева направо.
    Строка — узлы, чьи середины по высоте почти совпадают (у обведённой
    «сегодня» клетка на пару пикселей больше соседних)."""
    rows = []
    for n in sorted(nodes, key=lambda n: _center(n)[1]):
        tall = n.bounds[3] - n.bounds[1]
        if rows and abs(_center(rows[-1][0])[1] - _center(n)[1]) < max(8, tall / 3):
            rows[-1].append(n)
        else:
            rows.append([n])
    return [n for row in rows for n in sorted(row, key=lambda n: _center(n)[0])]


def _raw_screen():
    """Снимок экрана пикселями, без PIL: (ширина, высота, RGBA-байты) или None.
    `screencap` без `-p` отдаёт заголовок (12 байт, с Android 10 — 16) и
    сырые пиксели."""
    import struct
    data = adb.exec_out("screencap", timeout=30)
    if len(data) < 16:
        return None
    w, h, fmt = struct.unpack_from("<III", data, 0)
    head = len(data) - w * h * 4
    if head not in (12, 16) or fmt not in (1, 2, 5):
        return None
    px = memoryview(data)[head:]
    if fmt == 5:                                          # BGRA — переставить
        px = bytearray(px)
        px[0::4], px[2::4] = px[2::4], px[0::4]
    return w, h, px


def _wide_band(test, low=0.7):
    """Кнопка во всю ширину внизу экрана, найденная ПО ЦВЕТУ: y её середины
    или None (нет такой — значит, и кнопка не горит).

    Дереву экрана внизу верить нельзя: на Redmi оно обрезано по высоте окна
    приложения (2177 из 2400, `dumpsys window`: app=1080x2177), а TikTok
    рисует «Обновить» ниже — в дереве от неё полоска в 27 пикселей не там."""
    shot = _raw_screen()
    if shot is None:
        return None
    w, h, px = shot
    xs = range(w // 20, w - w // 20, 6)
    band = []
    for y in range(h - 1, int(h * low), -2):
        row = y * w * 4
        hits = sum(1 for x in xs if test(px[row + 4 * x], px[row + 4 * x + 1], px[row + 4 * x + 2]))
        if hits > 0.6 * len(xs):
            band.append(y)
        elif band:
            break
    if not band or band[0] - band[-1] < h * 0.015:
        return None
    return (band[0] + band[-1]) // 2


# ------------------------------------------------------- период снимков
#
# «Надо выбор, чтобы он мог показать стату за один день или за два дня»
# (2026-10-22). Как выбирается период, снято живьём на Redmi:
# - TikTok Studio → «Аналитика»: «7 дней · 28 · 60 · 365 · Другое». «Другое» —
#   календарь; один день — два касания по одной дате, затем «Обновить».
#   Даты у TikTok сдвинуты: выбрал 21 окт. — показывает 20-е, тот же
#   последний полный день, которым кончаются его «7 дней». Поэтому конец
#   диапазона — вчера. Чисел в дереве нет, только клетки: сегодня — та
#   единственная, что на пару пикселей больше (обведена кольцом).
# - Instagram «Статистика»: «30 дней ▾» → «Пользовательский диапазон» →
#   календарь с числами; одно касание — один день, два — диапазон,
#   «Применить». Последний доступный день — позавчера (21 окт. 22-го ещё
#   серое). Выбор Instagram запоминает — обычный снимок возвращает 30 дней.
# - YouTube Studio: периоды 7/28/90/365 дней, короче нет. Ближе всего —
#   «В реальном времени»: 48 часов по часам и лучшие видео за них.
#
# «Мне каждый день нужно, чтобы он отправлял стату за полный прошлый день»
# (2026-10-28). Поэтому 1 день — это ВЧЕРА, а не «последний доступный».
# Живьём на Redmi 28.10 в 23:15:
# - Instagram: 27-е (вчера) выбирается, с 28-го серые. Одно касание и
#   «Применить» дают один день (снимок 24.10 — «23 окт.» на графике).
# - TikTok вчерашнего дня не даёт: «7 дней» подписаны «21 окт - 27 окт», но
#   на графике последняя точка — 26-е, а выбор 27-го показывает «26 окт - 26
#   окт» (календарь сдвинут на день, см. _tt_span). 22.10 в 12:23 было так
#   же (20-е). Сегодняшнюю клетку выбрать нельзя. Поэтому TikTok — последний
#   показанный им день, с подписью, какой именно.
# - YouTube Studio: дня в чипах нет. Зато касание последней точки графика
#   «Просмотры» за 28 дней показывает подсказку «27 окт. 2026 г.: 60» —
#   число за день. Подсказка нарисована на холсте, в дереве её нет: дату
#   на снимке видно, а проверить её программе нечем. График за 7 дней на
#   Redmi не рисуется вовсе (дважды 28.10), поэтому 28.

# «Собери стату за всё время» (2026-10-22). Периода «всё время» нет у двух
# из трёх: TikTok Studio показывает самое большее 365 дней, Instagram — 90.
# Поэтому к «всему времени» прилагаются плитки профиля: под каждым видео там
# его просмотры с самого начала.
ALL_TIME = -1
# «Каждый день стата за вчера, каждую неделю за прошедшую неделю и каждый
# месяц за прошедший месяц» (2026-10-29): «month» — прошлый календарный месяц.
# «week» — прошлая неделя пн–вс, в какой день ни снимай (2026-12-07:
# «исключительно за прошедшую неделю, не затрагивая текущую»). Facebook,
# Threads и YouTube Studio такой недели сами не выбирают — у них она
# считается суммой дневных подсказок графика (`_chart_sum`).
PERIOD_WORDS = {1: "вчера", 2: "2 дня", ALL_TIME: "год", "week": "неделю",
                "month": "прошлый месяц"}
MONTH_NAMES = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август",
               "сентябрь", "октябрь", "ноябрь", "декабрь")
# «Сегодня» для периодов на время планового отчёта: догоняющий отчёт за неделю
# во вторник снимает ту же неделю пн–вс, что и в понедельник.
SPAN_TODAY = None


def report_span(kind, today=None):
    """(первый, последний) день периода: «day» — вчера, «week» — 7 дней по
    вчера, «month» — прошлый месяц."""
    day = custom_day(kind)
    if day:
        return day, day
    today = today or SPAN_TODAY or dt.date.today()
    if kind == "week":
        # Прошлая неделя пн–вс, в какой бы день ни снимали (2026-12-07:
        # «исключительно за прошедшую неделю, не затрагивая текущую»). Раньше —
        # 7 дней по вчера: во вторник или по кнопке в среду в отчёт попадали
        # дни текущей недели.
        last = today - dt.timedelta(days=today.weekday() + 1)
        return last - dt.timedelta(days=6), last
    if kind == "month":
        last = today.replace(day=1) - dt.timedelta(days=1)
        return last.replace(day=1), last
    day = today - dt.timedelta(days=1)
    return day, day


# Свой день (2026-12-07: «выбирать кастомную дату в формате 05.12.2026»).
# Из бота и в файле просьбы — строкой «2026-12-05», внутри съёмки — датой.
# Вчера своим днём не бывает: это «за вчера» со всеми его поправками.

def custom_day(days):
    """Дата своего дня или None — период другой."""
    if isinstance(days, dt.date):
        return days
    if isinstance(days, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", days):
        try:
            return dt.date.fromisoformat(days)
        except ValueError:
            return None
    return None


def period_word(days):
    """«вчера», «неделю», «05.12.2026» — для «за … выбрать не вышло»."""
    day = custom_day(days)
    return f"{day:%d.%m.%Y}" if day else PERIOD_WORDS.get(days, "")


def notes(day=None):
    """Пояснения к снимкам: {"tiktok": "за 19 окт", ...}."""
    return _notes_in(shots_dir(day))


def _notes_in(folder):
    try:
        with open(os.path.join(folder, "notes.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _note(folder, name, text):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "notes.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[name] = text
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _fallback(folder, name, text):
    """Маршрут не дошёл до статистики и снял запасной экран (главную Studio,
    профиль). Это ПОЛОМКА, а не результат: отметка `<сеть>_fallback` включает
    поиск пути (`_route_broke`).

    25.11 TikTok переделал TikTok Studio: маршрут снял главную «за 7 дней»,
    назвал это результатом, и самопочинка молчала — снимок ведь был, и на
    нём действительно статистика, только не та."""
    _note(folder, name, text)
    _note(folder, name + "_fallback", text)


def _span(first, last):
    """«19.10» или «19.10–20.10»; год и больше — с годами («10.12.2025–09.12.2026»:
    10.12 без них читалось как «10.12–09.12», непонятно)."""
    if (last - first).days > 300:
        return f"{first:%d.%m.%Y}–{last:%d.%m.%Y}"
    return f"{first:%d.%m}" if first == last else f"{first:%d.%m}–{last:%d.%m}"


# Месяц по началу слова: «окт», «Oct», «oct.», «ene» — RU/EN/ES (телефон
# пользователя на испанском).
MONTHS = (("янв", 1), ("фев", 2), ("мар", 3), ("апр", 4), ("мая", 5), ("май", 5),
          ("июн", 6), ("июл", 7), ("авг", 8), ("сен", 9), ("окт", 10), ("ноя", 11),
          ("дек", 12), ("jan", 1), ("ene", 1), ("feb", 2), ("mar", 3), ("apr", 4),
          ("abr", 4), ("may", 5), ("jun", 6), ("jul", 7), ("aug", 8), ("ago", 8),
          ("sep", 9), ("set", 9), ("oct", 10), ("nov", 11), ("dec", 12), ("dic", 12))


def _day_of(text):
    """Дата из подписи периода: «27 окт», «Oct 27», «27 oct.». Год — ближайший
    прошедший. None — в подписи нет даты."""
    m = re.search(r"(\d{1,2})\.?\s*([^\W\d_]{3,})|([^\W\d_]{3,})\.?\s*(\d{1,2})\b", text or "")
    if not m:
        return None
    day, word = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
    month = next((n for start, n in MONTHS if word.lower().startswith(start)), None)
    today = dt.date.today()
    try:
        out = dt.date(today.year, month, int(day)) if month else None
    except ValueError:
        return None
    if out and out > today:
        out = dt.date(today.year - 1, month, int(day))
    return out


def _day_note(folder, name, day, shown, late):
    """Пояснение к снимку «за вчера»; late — почему день на снимке раньше
    вчерашнего. Последний день на снимке — отметкой `<name>_end`: по ней
    отчёт решает, переснимать ли сеть позже."""
    yesterday = dt.date.today() - dt.timedelta(days=1)
    if day is not None:
        _note(folder, name + "_end", day.isoformat())
    if day == yesterday:
        return f"за вчера, {day:%d.%m}"
    if day is not None and day < yesterday:
        return f"за {day:%d.%m} — {late}"
    return f"за {shown}" if shown else "за вчера"


def _range_note(folder, name, want, got, late):
    """Пояснение к снимку за неделю или месяц. want — (первый, последний)
    нужный, got — показанный (или None — не прочесть). late — почему
    показанный кончается раньше."""
    if got is None:
        return f"за {_span(*want)}"
    _note(folder, name + "_end", got[1].isoformat())
    if got == want:
        return f"за {_span(*got)}"
    if got[0] == want[0] and got[1] < want[1]:
        return f"за {_span(*got)} — {late}"
    return f"за {_span(*got)} (просил {_span(*want)})"


def _range_of(text):
    """(первый, последний) из подписи «19 окт - 25 окт» или «26 окт». None — не дата."""
    ends = [_day_of(part) for part in re.split(r"\s[-–]\s", text or "", maxsplit=1)]
    if not ends or any(d is None for d in ends):
        return None
    return ends[0], ends[-1]


TT_TITLE = "TikTok Studio"
# Плашка над метриками давнего дня: данные ещё готовятся.
TT_PROCESSING = re.compile(r"обработк\w* данных|возвращайтесь через|processing data|"
                           r"data is (being )?process|check back|procesando|vuelve en", re.I)
TT_OTHER = ["Другое", "Custom", "Personalizado", "Personalizar", "Otro", "Otros"]
# «7 дн.» на Redmi, а в английском TikTok Studio бывает «Last 7 days» — поэтому
# не с начала строки (2026-10-30: на втором телефоне «Аналитика» открывалась,
# но программа её не узнавала и снимала главную TikTok Studio).
TT_CHIP = re.compile(r"(^|\s)(7|28|60|365)\s*(дн|day|día|dia)", re.I)
# Карточка «Аналитика» на главной TikTok Studio. На Redmi её подписи в дереве
# нет (жмём по месту), на английском телефоне — «Analytics».
TT_ANALYTICS = ["Analytics", "Аналитика", "Статистика", "Análisis", "Analíticas", "Estadísticas"]
TT_OVERVIEW = ["Overview", "Обзор", "Resumen", "Descripción general", "Visión general"]


def _tt_analytics_open(nodes, h):
    """Открыта ли «Аналитика» TikTok Studio: вверху переключатель периода
    («7 дн.», «Last 7 days», «Другое»), подпись дат или вкладка «Обзор»."""
    for n in nodes or []:
        label = _label(n)
        if not _sized(n) or n.bounds[1] > h * 0.4 or not label or len(label) > 30:
            continue
        if TT_CHIP.search(label) or label in TT_OTHER or TT_RANGE.match(label) \
                or label in TT_OVERVIEW:
            return True
    return False
# «14 окт - 20 окт», «Oct 14 - Oct 20», «14 oct - 20 oct».
TT_RANGE = re.compile(r"^(\d{1,2}[^-–\d]{1,10}|[^-–\d]{2,10}\d{1,2})\s[-–]\s"
                      r"(\d{1,2}[^-–\d]{1,10}|[^-–\d]{2,10}\d{1,2})$")


def _tiktok_red(r, g, b):
    """Фирменный красный TikTok (#FE2C55) — горящая «Обновить». Бледно-розовая
    (не выбрана дата) сюда не подходит."""
    return r > 200 and g < 110 and 40 < b < 150


DAY_NUMBER = re.compile(r"^\d{1,2}$")
TT_CAL = {"why": ""}        # что было в календаре, когда его не разобрали


def _tt_numbered(nodes, w):
    """Календарь, где в клетках написаны числа (другая версия TikTok, 2026-10-30:
    на втором телефоне дни не выбирались, а на Redmi клетки без подписей).
    Сегодня — ПОСЛЕДНЕЕ сегодняшнее число (выше — прошлые месяцы), и перед
    ним должно стоять вчерашнее. ([], None) — не так."""
    nums = [n for n in nodes or [] if DAY_NUMBER.match(_label(n)) and 1 <= int(_label(n)) <= 31
            and 0 < n.bounds[2] - n.bounds[0] <= w / 7 + 8 and n.bounds[3] > n.bounds[1]]
    if len(nums) < 20:
        return [], None
    nums = _reading_order(nums)
    today = dt.date.today()
    found = [i for i, n in enumerate(nums) if int(_label(n)) == today.day]
    if not found or found[-1] == 0:
        return [], None
    at = found[-1]
    if int(_label(nums[at - 1])) != (today - dt.timedelta(days=1)).day:
        return [], None
    return nums, at


def _tt_describe(nodes, w):
    """Коротко — что в календаре, для причины в сообщении бота."""
    blank = [n for n in nodes or [] if not _label(n) and 0.05 * w < n.bounds[2] - n.bounds[0] < w / 6
             and n.bounds[3] > n.bounds[1]]
    sizes = sorted({(n.bounds[2] - n.bounds[0], n.bounds[3] - n.bounds[1]) for n in blank},
                   key=lambda s: -sum(1 for n in blank if (n.bounds[2] - n.bounds[0],
                                                          n.bounds[3] - n.bounds[1]) == s))[:3]
    nums = [n for n in nodes or [] if DAY_NUMBER.match(_label(n)) and _sized(n)]
    return (f"в календаре клеток без подписи {len(blank)} "
            f"({', '.join(f'{a}×{b}' for a, b in sizes) or '—'}), чисел {len(nums)}, "
            f"ширина экрана {w}")


def _tt_cells(w):
    """Клетки календаря TikTok по порядку дат и номер сегодняшней в нём.
    ([], None) — календарь не разобран."""
    nodes = []
    for _ in range(5):
        nodes = ui.dump(retries=2, tolerant=True)
        cells = [n for n in nodes or [] if not _label(n)
                 and 0.07 * w < n.bounds[2] - n.bounds[0] < w / 7 - 6
                 and abs((n.bounds[2] - n.bounds[0]) - (n.bounds[3] - n.bounds[1])) <= 8]
        if len(cells) >= 20:
            break
        numbered = _tt_numbered(nodes, w)
        if numbered[1] is not None:
            return numbered
        time.sleep(1.0)
    else:
        TT_CAL["why"] = _tt_describe(nodes, w)
        return [], None
    cells = _reading_order(cells)
    sizes = {}
    for c in cells:
        sizes[c.bounds[2] - c.bounds[0]] = sizes.get(c.bounds[2] - c.bounds[0], 0) + 1
    usual = max(sizes, key=sizes.get)
    odd = [i for i, c in enumerate(cells) if abs(c.bounds[2] - c.bounds[0] - usual) >= 3]
    # Проверка, что «другая» клетка и правда сегодня: она стоит в столбце
    # сегодняшнего дня недели (неделя с воскресенья или с понедельника).
    wd = dt.date.today().weekday()
    if len(odd) == 1 and int(_center(cells[odd[0]])[0] // (w / 7)) in ((wd + 1) % 7, wd):
        return cells, odd[0]
    numbered = _tt_numbered(nodes, w)
    if numbered[1] is None:
        TT_CAL["why"] = (f"сегодняшняя клетка не нашлась (особых по размеру: {len(odd)}); "
                         + _tt_describe(nodes, w))
    return numbered


def _tt_to_end(w):
    """Календарь TikTok — к последнему месяцу. True — дошли до конца.

    Живьём 01.12.2026: текущего месяца в календаре ещё не было (последний
    день — 30 нояб.), и TikTok открыл его на декабре 2025-го, наполовину
    свёрнутым: список месяцев в дереве 107 px высотой, у клеток перевёрнутые
    рамки — ни одной даты не разобрать. Свайп, начатый внутри этой полосы,
    разворачивает календарь; дальше листаем, пока экран не перестанет
    меняться."""
    last = None
    for _ in range(18):
        nodes = ui.dump(retries=2, tolerant=True) or []
        sig = tuple(n.bounds for n in nodes)
        if sig == last:
            return True
        last = sig
        rv = max((n for n in nodes if n.cls.endswith("RecyclerView") and n.bounds[3] > n.bounds[1]),
                 key=lambda n: (n.bounds[2] - n.bounds[0]) * (n.bounds[3] - n.bounds[1]), default=None)
        if rv is None:
            return False
        top, bottom = rv.bounds[1], rv.bounds[3]
        y1, y2 = ((top + bottom) // 2, 500) if bottom - top < 300 else (bottom - 80, top + 80)
        adb.shell(f"input swipe {w // 2} {y1} {w // 2} {y2} 250", check=False)
        human.pause(0.8, 1.0)
    return False


def _tt_pick_range(days, w):
    """В открытом календаре TikTok выбрать `days` последних дней и нажать
    «Обновить». True — выбрано."""
    _tt_to_end(w)
    for back in (1, 2):              # конец — вчера; не выбирается — позавчера
        for k in (back + days - 1, back):     # начало, конец (день — дважды та же дата)
            cells, today = _tt_cells(w)      # после касания календарь сдвигается
            if today is not None:
                if today - k < 0:
                    return False
                hit = cells[today - k]
            else:
                # Сегодняшней клетки нет — 1-е число, календарь кончается
                # вчерашним днём (01.12.2026). Клетку ищем по дате.
                want = dt.date.today() - dt.timedelta(days=k)
                hit = next((c for d, c in _tt_map(w) if d == want), None)
                if hit is None:
                    return False
            ui.tap_node(hit)
            human.pause(1.0, 1.4)
        y = _wide_band(_tiktok_red)
        if y is not None and adb.current_app()[0] != SNAP_APPS["tiktok"]:
            return False                     # по цвету — только внутри TikTok
        if y is not None:
            adb.tap(w // 2, y)
            human.pause(4, 5)
            return True
    return False


# Неделя и месяц в календаре TikTok (2026-10-29). Открывается он на текущем
# месяце, прошлый — выше, листается. Чисел и названий месяцев в дереве нет,
# только клетки: внешние во всю ширину столбца (154x110 на Redmi) — у каждой
# даты, и выбранной, и сегодняшней. Месяцы разделены заголовком — пустым
# промежутком больше шага строк. Неделя — с воскресенья. Даты клеток
# находятся по сегодняшнему кольцу или по началу месяца после промежутка и
# сходятся, только если каждая дата стоит в столбце своего дня недели, а
# каждое 1-е число — первым после промежутка.
def _tt_map(w):
    """Даты клеток календаря TikTok на экране: [(дата, клетка)] по порядку или
    [] — не разобрать (или разбор неоднозначен).

    Дата клетки — по строке и столбцу, а не по счёту: живьём 29.10 после
    касания первой даты календарь сам пролистался, а у выбранной клетки
    сменился размер — по порядку счёт съехал бы на ней."""
    nodes = ui.dump(retries=2, tolerant=True) or []
    # Клетки — от выбранного кружка (78 px) до внешней (154); крестик
    # «закрыть» (66 px) — мимо.
    boxes = [n for n in nodes if not _label(n) and 0.07 * w < n.bounds[2] - n.bounds[0] <= w / 7 + 6
             and 60 < n.bounds[3] - n.bounds[1] < 140]
    slots, rows = {}, []                              # (строка, столбец) -> клетка
    for n in sorted(boxes, key=lambda n: -(n.bounds[2] - n.bounds[0])):   # внешние — первыми
        cx, cy = _center(n)
        row = next((r for r in rows if abs(r - cy) < 25), None)
        if row is None:
            rows.append(cy)
            row = cy
        slots.setdefault((row, int(cx // (w / 7))), n)
    rows.sort()
    if len(slots) < 7:
        return []
    pitch = min((b - a for a, b in zip(rows, rows[1:])), default=0)
    # Неделя каждой строки. Через заголовок месяца неделя та же, если месяц
    # начался не в воскресенье: «27–30 сент.» и «1–3 окт.» — одна неделя.
    week, heads = {}, []                              # heads — строки сразу после заголовка
    for i, row in enumerate(rows):
        if not i:
            week[row] = 0
            continue
        gap = pitch and row - rows[i - 1] > 1.5 * pitch
        start = min(c for r, c in slots if r == row)
        if gap:
            heads.append(row)
        week[row] = week[rows[i - 1]] + (0 if gap and start > 0 else 1)
    today = dt.date.today()
    sundays = []                                      # гипотезы: воскресенье недели №0
    inner = [n for n in boxes if n.bounds[2] - n.bounds[0] < w / 7 - 6
             and abs((n.bounds[2] - n.bounds[0]) - (n.bounds[3] - n.bounds[1])) <= 8]
    sizes = {}
    for c in inner:
        sizes[c.bounds[2] - c.bounds[0]] = sizes.get(c.bounds[2] - c.bounds[0], 0) + 1
    usual = max(sizes, key=sizes.get) if sizes else 0
    ring = [c for c in inner if abs(c.bounds[2] - c.bounds[0] - usual) >= 3
            and int(_center(c)[0] // (w / 7)) == (today.weekday() + 1) % 7]
    for c in ring:                                    # сегодня — в своём столбце
        row = next(r for r in rows if abs(r - _center(c)[1]) < 25)
        sundays.append(today - dt.timedelta(days=7 * week[row] + (today.weekday() + 1) % 7))
    # По 1-му числу: первым в первой строке или первым после заголовка.
    # Этот месяц, прошлый, позапрошлый.
    for row in [rows[0]] + heads:
        col = min(c for r, c in slots if r == row)
        month = today.replace(day=1)
        for _ in range(3):
            sundays.append(month - dt.timedelta(days=7 * week[row] + col))
            month = (month - dt.timedelta(days=1)).replace(day=1)

    def date_of(row, col, sunday):
        return sunday + dt.timedelta(days=7 * week[row] + col)

    found = set()
    for sunday in sundays:
        if sunday.weekday() != 6:
            continue
        firsts = {(r, c) for (r, c) in slots if date_of(r, c, sunday).day == 1}
        need = {(r, min(c for rr, c in slots if rr == r)) for r in heads}
        if not need <= firsts or any(r not in heads and r != rows[0] for r, _ in firsts):
            continue                                  # 1-е число — только после заголовка
        found.add(sunday)
    if len(found) != 1:
        return []
    sunday = found.pop()
    return sorted(((date_of(r, c, sunday), n) for (r, c), n in slots.items()), key=lambda p: p[0])


def _tt_pick_dates(first, last, w):
    """В открытом календаре TikTok выбрать first..last, листая к нужному
    месяцу, и нажать «Обновить». True — нажато."""
    _tt_to_end(w)
    for target in (first, last):
        for _ in range(8):
            seen = _tt_map(w)
            hit = next((c for d, c in seen if d == target), None)
            if hit is not None:
                ui.tap_node(hit)
                human.pause(1.0, 1.4)
                break
            # Нужная дата раньше видимых (или не разобрать) — листать к прошлому.
            back = not seen or target < seen[0][0]
            y1, y2 = (1000, 1500) if back else (1500, 1000)
            adb.shell(f"input swipe {w // 2} {y1} {w // 2} {y2} 600", check=False)
            human.pause(1.2, 1.5)
        else:
            return False
    y = _wide_band(_tiktok_red)
    if y is None or adb.current_app()[0] != SNAP_APPS["tiktok"]:
        return False                                  # по цвету — только внутри TikTok
    adb.tap(w // 2, y)
    human.pause(4, 5)
    return True


def _tt_range_text(nodes, h):
    """Подпись периода под «Основные метрики»: «19 окт - 19 окт» -> «19 окт»."""
    for n in nodes or []:
        text = _label(n)
        if _sized(n) and n.bounds[1] < h * 0.4 and TT_RANGE.match(text):
            a, _, b = re.split(r"\s([-–])\s", text, maxsplit=1)
            return a if a.strip() == b.strip() else text
    return ""


def _tt_other(nodes, w, h):
    """Видимая «Другое» («Custom») в ряду периодов или None. У TikTok в дереве
    есть и невидимые копии подписей с рамкой [0,0][0,0]: живьём 30.10
    программа брала такую и жала в угол экрана — календарь не открывался."""
    return next((n for n in nodes or [] if _label(n) in TT_OTHER and _sized(n)
                 and n.bounds[1] < h * 0.3 and n.bounds[0] < w), None)


def _tt_chips(nodes, h):
    """Видимые готовые периоды («7 дней», «28 days»…) вверху «Аналитики»."""
    return [n for n in nodes or [] if TT_CHIP.search(_label(n)) and len(_label(n)) <= 30
            and _sized(n) and n.bounds[1] < h * 0.35]


def _tt_find_other(w, h):
    """«Другое» на «Аналитике», целиком на экране: (узел или None, дерево).

    Ряд периодов шире экрана, и «Другое» стоит последней, обрезанная краем
    («Cu…» на английском телефоне, 30.10; с новой версией — и на Redmi).
    Касание в обрезок у края — лотерея, поэтому ряд сначала сдвигаем влево."""
    nodes = ui.dump(retries=2, tolerant=True)
    other = _tt_other(nodes, w, h)
    chips = _tt_chips(nodes, h)
    if chips and (other is None or other.bounds[2] >= w - 2):
        y = int(_center(other or chips[0])[1])
        adb.shell(f"input swipe {int(w * 0.8)} {y} {int(w * 0.25)} {y} 350", check=False)
        human.pause(1, 1.4)
        nodes = ui.dump(retries=2, tolerant=True)
        other = _tt_other(nodes, w, h)
    return other, nodes


def _tt_close(h):
    """Закрыть календарь «назад» — только если он открыт. Пока открыт, ряда
    периодов в дереве нет (живьём 30.10). «Назад» на самой «Аналитике»
    уводил на главную TikTok Studio — и снималась она, без цифры.
    У «Аналитики» без подписей календарь узнаётся по «Update» в дереве."""
    nodes = ui.dump(retries=2, tolerant=True)
    wide = max((n.bounds[2] for n in nodes or []), default=0)
    if _tt_update(nodes)[0] is not None or not (
            _tt_analytics_open(nodes, h) or _tt_blind_row(nodes, wide, h)):
        device.back()
        human.pause(1, 1.5)


def _tt_period(days, w, h, blind=False):
    """На «Аналитике» TikTok выбрать период. Подпись периода («19 окт»; "" —
    выбран, но подписи не прочитать) или None — не вышло. blind — «Аналитика»
    без подписей: всё по снимку, подпись потом читает модель."""
    span = days in ("week", "month") or custom_day(days) is not None
    if blind:
        if span:
            return _tt_span(days, w, h, blind=True)
        if not _tt_blind_calendar(w, h):
            TT_CAL["why"] = "«Аналитика» без подписей: календарь «Custom» не открылся"
            return None
        if not _tt_blind_range(days, w, h):
            _tt_close(h)
            return None
        return ""
    other, nodes = _tt_find_other(w, h)
    chips = _tt_chips(nodes, h)
    if other is None and len(chips) == 1 and not span:
        # Периоды не рядом, а выпадающим списком («Last 7 days ▾»), и
        # «Custom» — внутри него. Открываем список и берём «Custom» оттуда.
        # Готовых периодов на экране несколько — это ряд, а не список:
        # касание выбрало бы период, и «назад» увело бы с «Аналитики».
        drop = chips[0]
        if drop is not None:
            ui.tap_node(_clickable_at(nodes, drop))
            human.pause(1.5, 2)
            nodes = ui.dump(retries=2, tolerant=True)
            other = next((n for n in nodes or [] if _label(n) in TT_OTHER and _sized(n)), None)
            if other is None:
                device.back()                         # закрыть список
                human.pause(1, 1.5)
    if other is None:
        seen = ", ".join(f"«{s}»" for s in _seen_buttons(nodes, h, limit=5))
        TT_CAL["why"] = "нет «Custom» среди периодов" + (f" (на экране: {seen})" if seen else "")
        return None
    if span:
        return _tt_span(days, w, h)
    ui.tap_node(_clickable_at(nodes, other))
    human.pause(2, 2.5)
    if not _tt_pick_range(days, w):
        _tt_close(h)
        return None
    return _tt_range_text(ui.dump(retries=2, tolerant=True), h)


def _tt_want(days):
    """Какой период нужен от TikTok. Неделя по вчера — на день раньше:
    вчерашний день TikTok ещё не посчитал (последний у него — позавчера), и
    7 его дней — по позавчера (01.12: 23–29.11). Неделя, что кончилась раньше
    (плановый отчёт пн–вс, TikTok-часть назавтра), и месяц — как есть."""
    first, last = report_span(days)
    if days == "week" and last >= dt.date.today() - dt.timedelta(days=1):
        return first - dt.timedelta(days=1), last - dt.timedelta(days=1)
    return first, last


def _tt_span(days, w, h, blind=False):
    """Неделя или месяц в TikTok Studio. Подпись периода или None.

    Календарь TikTok сдвинут на день: выбрал 19–25 окт. — показал «18 окт -
    24 окт» (живьём 29.10; так же и с одним днём). Поэтому выбираем на день
    позже и сверяем подпись; сдвига нет — выбираем ещё раз, как есть.
    Выбрать можно самое позднее вчера."""
    first, last = _tt_want(days)
    yesterday = dt.date.today() - dt.timedelta(days=1)
    text = None
    # Свой день — сначала как есть (07.12, 10.11): за давний день TikTok
    # пишет «Data is processing» и убирает ряд периодов, второй раз календарь
    # не открыть, — а сдвига у давних дней нет, и «на день позже» навсегда
    # оставляло чужой день. У свежего дня сдвиг есть, но и ряд на месте —
    # вторая попытка «на день позже» проходит.
    order = (0, 1) if custom_day(days) else (1, 0)
    for shift in order:
        pick = (first + dt.timedelta(days=shift), min(last + dt.timedelta(days=shift), yesterday))
        if blind:
            if not _tt_blind_calendar(w, h):
                return text
            if not _tt_blind_pick(*pick, w, h):
                _tt_close(h)
                return text
            text = _tt_blind_label()
        else:
            other, nodes = _tt_find_other(w, h)
            if other is None:
                return text
            ui.tap_node(_clickable_at(nodes, other))
            human.pause(2, 2.5)
            if not _tt_pick_dates(*pick, w):
                _tt_close(h)
                return text
            text = _tt_range_text(ui.dump(retries=2, tolerant=True), h)
        got = _range_of(text)
        if got is None or got[0] == first:
            return text                               # нужный день встал (или подписи нет)
    return text


def _tt_longest(w, h, blind=False):
    """«Всё время» в TikTok Studio — самый длинный из готовых периодов (365
    дней). Ряд периодов листается вбок: длинный может быть за краем. Подпись
    периода или None."""
    if blind:
        # Без подписей: ряд дотянут до конца, «365 days» — второй с конца.
        if not _tt_blind_chip(w, h, last=2):
            return None
        human.pause(4, 5)
        return "365 дней"
    for _ in range(3):
        nodes = ui.dump(retries=2, tolerant=True)
        chips = [n for n in nodes or [] if TT_CHIP.match(_label(n)) and _sized(n) and n.bounds[1] < h * 0.35]
        # Число — вторая группа: первая — «начало строки или пробел» (с 30.10
        # TT_CHIP ищет и «Last 7 days»), int("") ронял весь отчёт за год.
        top = max(chips, key=lambda n: int(TT_CHIP.match(_label(n)).group(2)), default=None)
        if top is not None and TT_CHIP.match(_label(top)).group(2) == "365":
            ui.tap_node(_clickable_at(nodes, top))
            human.pause(4, 5)
            return _tt_range_text(ui.dump(retries=2, tolerant=True), h) or "365 дней"
        if not chips:
            return None
        y = _center(chips[0])[1]
        adb.shell(f"input swipe {int(w * 0.8)} {y} {int(w * 0.25)} {y} 350", check=False)
        human.pause(1, 1.4)
    return None


# ------------------------------------------ «Аналитика» TikTok без подписей
# TikTok 47.5 (второй телефон, Android 15, 31.10): в дереве «Аналитики» и её
# календаря нет НИ ОДНОЙ подписи — только рамки блоков. Поэтому:
# - «Аналитика» узнаётся по устройству экрана: вверху два горизонтальных ряда
#   во всю ширину — вкладки (Inspiration · Overview · …) и под ними периоды;
# - «Custom» — крайний правый текст ряда периодов на снимке, когда ряд
#   дотянут влево до конца;
# - числа календаря — по пикселям: семь столбцов с воскресенья, доступные
#   дни чёрные, сегодняшний (в кольце) и будущие серые, выбранный — красный
#   круг. Даты идут подряд, и каждая сверяется со своим днём недели;
# - период и просмотры читает модель зрения по снимку, как у YouTube Studio.
# Выбор «Oct 29» показал «Oct 28 - Oct 28» — тот же сдвиг на день, что на Redmi.
TT_UPDATE = ["Update", "Обновить", "Actualizar"]
TT_ASK = ("Это скриншот TikTok Studio, раздел «Аналитика» (Analytics). Перепиши с экрана "
          "ровно как написано, ничего не считая: «период» — даты под заголовком «Основные "
          "метрики» / «Key metrics» (вида «Oct 28 - Oct 28» или «22 окт - 28 окт»), «просмотры» "
          "— большое число в карточке «Просмотры публикаций» / «Post views» (вида «909» или "
          "«3.8K»). Чего на экране нет — null. Ответь ТОЛЬКО JSON без пояснений: "
          '{"период": "...", "просмотры": "..."}')


def _tt_rows(nodes, w, h):
    """Горизонтальные ряды вверху «Аналитики» без подписей, сверху вниз:
    [рамка вкладок, рамка периодов]. В ряду вкладок — не меньше четырёх
    вкладок; [] — это не «Аналитика».

    Ряда периодов может и не быть: у аккаунта, чью статистику TikTok ещё
    считает, под вкладками сразу плашка «Data is processing. Check back in
    1-2 days», а вместо чисел прочерки (живьём 12.11, первый телефон). Тогда
    рамка одна — и это всё равно «Аналитика», а не «не открылась»."""
    rows = sorted((n for n in nodes or [] if n.cls.endswith("HorizontalScrollView") and _sized(n)
                   and n.bounds[2] - n.bounds[0] > 0.8 * w and n.bounds[1] < h * 0.3
                   and 0.025 * h < n.bounds[3] - n.bounds[1] < 0.08 * h),
                  key=lambda n: n.bounds[1])
    if not rows:
        return []
    x1, y1, x2, y2 = rows[0].bounds
    tabs = [n for n in nodes if _sized(n) and n.bounds[1] >= y1 and n.bounds[3] <= y2
            and 0.1 * w < n.bounds[2] - n.bounds[0] < 0.5 * w
            and n.bounds[3] - n.bounds[1] > 0.5 * (y2 - y1)]
    return [n.bounds for n in rows] if len(tabs) >= 4 else []


def _tt_blind_rows(nodes, w, h):
    """Ряды «Аналитики» без подписей: (рамка вкладок, рамка периодов) или
    None."""
    rows = _tt_rows(nodes, w, h)
    return (rows[0], rows[1]) if len(rows) >= 2 else None


def _tt_bare(nodes, w, h):
    """«Аналитика» без подписей и без ряда периодов (см. `_tt_rows`).

    Один ряд вкладок бывает и у главной TikTok Studio — «Posts · LIVE» на
    втором телефоне (живьём 12.11 она так и была принята за «Аналитику»).
    Главную выдаёт заголовок «TikTok Studio»: он в дереве есть, а у
    «Аналитики» без подписей нет ни одной подписи."""
    if _tt_analytics_open(nodes, h) or len(_tt_rows(nodes, w, h)) != 1:
        return False
    return not any(_label(n) == TT_TITLE and n.bounds[1] < h * 0.15 for n in nodes or [])


def _tt_blind_row(nodes, w, h):
    """Ряд периодов «Аналитики» без подписей: рамка (x1, y1, x2, y2) или None."""
    rows = _tt_blind_rows(nodes, w, h)
    return rows[1] if rows else None


def _tt_tab_mark(nodes, w, h):
    """Черта под выбранной вкладкой «Аналитики» без подписей: (x1, x2) или None."""
    rows = _tt_blind_rows(nodes, w, h)
    if not rows:
        return None
    _, y1, _, y2 = rows[0]
    mark = next((n for n in nodes if _sized(n) and y1 <= n.bounds[1] and n.bounds[3] <= y2
                 and n.bounds[3] - n.bounds[1] <= 12 and n.bounds[2] - n.bounds[0] > 0.1 * w), None)
    return (mark.bounds[0], mark.bounds[2]) if mark else None


def _tt_update(nodes):
    """«Update» календаря в дереве (его подпись есть и у TikTok без подписей):
    (узел, горит ли) или (None, False)."""
    for n in nodes or []:
        parts = [p.strip() for p in _label(n).split(",")]
        if parts[-1] in TT_UPDATE:
            return n, "disabled" not in (p.lower() for p in parts)
    return None, False


def _ink(r, g, b):
    """Чем закрашен пиксель календаря: "r" — красный круг выбранного дня,
    "d" — тёмное число (доступный день), "g" — серое (сегодня, будущие,
    дни недели), "" — фон, кольцо сегодняшнего дня, подсветка диапазона."""
    if r > 200 and g < 120 and b < 160:
        return "r"
    top, low = max(r, g, b), min(r, g, b)
    if top < 100:
        return "d"
    if top < 200 and low > 100 and top - low < 25:
        return "g"
    return ""


def _runs(xs, gap):
    """Отрезки подряд идущих x (с разрывами меньше gap): [(начало, конец)]."""
    out = []
    for x in sorted(xs):
        if out and x - out[-1][1] < gap:
            out[-1][1] = x
        else:
            out.append([x, x])
    return [tuple(r) for r in out]


def _tt_chip_runs(row, w):
    """Тексты ряда периодов на снимке: отрезки x [(начало, конец)] слева
    направо. Снимаем, пока два снимка подряд не совпадут: ряд мог ещё ехать."""
    x1, y1, x2, y2 = row
    last = None
    for _ in range(4):
        shot = _raw_screen()
        if shot is None or shot[0] != w:
            return []
        sw, _, px = shot
        xs = set()
        for yy in range(y1 + (y2 - y1) // 4, y2 - (y2 - y1) // 4, 2):
            row_at = yy * sw * 4
            for x in range(x1, x2, 2):
                i = row_at + 4 * x
                if max(px[i], px[i + 1], px[i + 2]) < 150:
                    xs.add(x)
        runs = _runs(xs, int(0.035 * w))
        if runs == last:
            return runs
        last = runs
        human.pause(0.3, 0.4)
    return last or []


def _tt_blind_chip(w, h, last=1):
    """В ряду периодов без подписей нажать last-й с конца текст: 1 —
    «Custom», 2 — «365 days». True — нажато.

    Последний обрезан краем — ряд листаем ОДИН раз и внутри него: живьём
    31.10 второй свайп по уже долистанному ряду перелистнул саму страницу на
    вкладку «Content». Если вкладка всё же сменилась — возвращаемся."""
    nodes = ui.dump(retries=2, tolerant=True)
    row = _tt_blind_row(nodes, w, h)
    mark = _tt_tab_mark(nodes, w, h)
    if row is None:
        return False
    x1, y1, x2, y2 = row
    y = (y1 + y2) // 2
    for attempt in range(2):
        runs = _tt_chip_runs(row, w)
        if len(runs) < 3:              # «28 days · 60 days · 365 days · Custom»
            return False
        if runs[-1][1] < x2 - 0.02 * w or attempt:
            a, b = runs[-last]
            adb.tap((a + b) // 2, y)
            return True
        adb.shell(f"input swipe {int(x1 + 0.65 * (x2 - x1))} {y} {int(x1 + 0.2 * (x2 - x1))} {y} 500",
                  check=False)
        human.pause(0.8, 1.1)
        now = _tt_tab_mark(ui.dump(retries=2, tolerant=True), w, h)
        if mark and now and now != mark:
            tabs_y = (_tt_blind_rows(nodes, w, h)[0][1] + _tt_blind_rows(nodes, w, h)[0][3]) // 2
            adb.tap((mark[0] + mark[1]) // 2, tabs_y)
            human.pause(2, 2.5)
    return False


def _tt_blind_calendar(w, h):
    """Открыть календарь «Custom» на «Аналитике» без подписей. True — открыт
    (в дереве появилась «Update»)."""
    for _ in range(2):
        if not _tt_blind_chip(w, h):
            return False
        for _ in range(3):
            human.pause(1, 1.3)
            if _tt_update(ui.dump(retries=2, tolerant=True))[0] is not None:
                return True
    return False


def _tt_blind_cells(w, h):
    """Числа открытого календаря по пикселям: (клетки по порядку дат, рамка
    списка (верх, низ)). Клетка — {"x", "y", "col", "kind", "head"}: kind —
    "d", "g" или "r" (как в _ink), head — первая клетка после заголовка
    месяца (значит, 1-е число). ([], None) — календаря на экране нет."""
    upd, _ = _tt_update(ui.dump(retries=2, tolerant=True))
    shot = _raw_screen()
    if upd is None or shot is None or shot[0] != w:
        return [], None
    sw, sh, px = shot
    bottom = min(upd.bounds[1], sh) - 4
    # Верх шторки — первая сплошь белая строка: выше неё затемнённый экран.
    top = next((y for y in range(int(sh * 0.15), int(sh * 0.7), 4)
                if all(min(px[(y * sw + x) * 4: (y * sw + x) * 4 + 3]) > 245
                       for x in range(sw // 20, sw - sw // 20, sw // 20))), None)
    if top is None:
        return [], None

    def line(y):
        """Тонкая светло-серая черта во всю ширину (разделитель шторки)."""
        at = [(y * sw + x) * 4 for x in range(sw // 20, sw - sw // 20, sw // 40)]
        return all(205 <= max(px[i:i + 3]) <= 248 and max(px[i:i + 3]) - min(px[i:i + 3]) < 12
                   for i in at)
    # Под списком, над «Update», после выбора появляется подпись «Oct 29» —
    # её отделяет черта; числом она быть не должна (живьём 31.10 сбивала даты).
    bottom = next((y for y in range(bottom, (top + bottom) // 2, -1) if line(y)), bottom)
    col_w = w / 7
    bands, cur = [], None
    for y in range(top, bottom, 2):
        row_at = y * sw * 4
        hits = {}
        for x in range(0, sw, 3):
            i = row_at + 4 * x
            k = _ink(px[i], px[i + 1], px[i + 2])
            if k:
                hits[x] = k
        if hits:
            if cur is None:
                cur = {"y1": y, "y2": y, "hits": {}}
            cur["y2"] = y
            for x, k in hits.items():
                cur["hits"].setdefault(x, set()).add(k)
        elif cur is not None:
            bands.append(cur)
            cur = None
    if cur is not None:
        bands.append(cur)
    cells, started, after_head, list_top = [], False, False, None
    for band in bands:
        runs = _runs(band["hits"], int(0.04 * w))
        cols = [int(((a + b) / 2) // col_w) for a, b in runs]
        dated = runs and len(set(cols)) == len(cols) and all(
            b - a < 0.8 * col_w and abs((a + b) / 2 - (c + 0.5) * col_w) < 0.3 * col_w
            for (a, b), c in zip(runs, cols))
        kinds = [set().union(*(band["hits"][x] for x in band["hits"] if a <= x <= b)) for a, b in runs]
        if not started:
            # Строка дней недели: все семь столбцов, серым. Выше — заголовок.
            if dated and len(runs) == 7 and all(k == {"g"} for k in kinds):
                started, list_top = True, band["y2"]
            continue
        if not dated:
            after_head = True                     # заголовок месяца (или подпись внизу)
            continue
        for (a, b), c, k in zip(runs, cols, kinds):
            cells.append({"x": int((c + 0.5) * col_w), "y": (band["y1"] + band["y2"]) // 2,
                          "col": c, "kind": "r" if "r" in k else "d" if "d" in k else "g",
                          "head": after_head})
            after_head = False
    return cells, (list_top, bottom) if started else None


def _sun_col(day):
    """Столбец дня в календаре с воскресенья: 0 — вс, 6 — сб."""
    return (day.weekday() + 1) % 7


def _tt_blind_dates(cells, known=None):
    """Даты клеток: [(дата, клетка)] или [] — не сходится.

    Опора — сегодняшний день TikTok (первая серая клетка: его часовой пояс
    бывает на день позади), выбранная клетка (known — её дата) или 1-е число
    после заголовка месяца. Проверка: каждая дата — в столбце своего дня
    недели, а клетка после заголовка — 1-е число."""
    if not cells:
        return []
    today = dt.date.today()
    anchors = []
    grey = next((i for i, c in enumerate(cells) if c["kind"] == "g"), None)
    if grey is not None:
        anchors += [(grey, today + dt.timedelta(days=d)) for d in (0, -1, 1)]
    red = next((i for i, c in enumerate(cells) if c["kind"] == "r"), None)
    if known is not None and red is not None:
        anchors.append((red, known))
    for i, c in enumerate(cells):
        if c["head"]:
            month = today.replace(day=1)
            for _ in range(3):
                anchors.append((i, month))
                month = (month - dt.timedelta(days=1)).replace(day=1)
    for at, day in anchors:
        dates = [day - dt.timedelta(days=at - j) for j in range(len(cells))]
        if all(_sun_col(d) == c["col"] and (not c["head"] or d.day == 1)
               for d, c in zip(dates, cells)):
            return list(zip(dates, cells))
    return []


def _tt_blind_today(dated):
    """Сегодняшний день TikTok — дата первой серой клетки, или None."""
    return next((d for d, c in dated if c["kind"] == "g"), None)


def _tt_blind_describe(cells):
    if not cells:
        return "календарь без подписей: чисел на снимке не нашёл"
    kinds = {k: sum(1 for c in cells if c["kind"] == k) for k in "dgr"}
    return (f"календарь без подписей: чисел {len(cells)} (чёрных {kinds['d']}, серых {kinds['g']}, "
            f"выбранных {kinds['r']}), даты по дням недели не сошлись")


def _tt_blind_to_end(w, h):
    """Календарь без подписей — к последнему месяцу, как `_tt_to_end`: 1-го
    числа TikTok открывает его на декабре прошлого года (живьём 01.12.2026 —
    «чисел 31, чёрных 31», даты не сошлись). Листаем, пока числа на снимке
    не перестанут меняться. Палец — у самого верха списка: свёрнутый
    календарь листается только там. True — дошли до конца."""
    last = None
    for _ in range(18):
        cells, frame = _tt_blind_cells(w, h)
        if frame is None:
            return False
        sig = [(c["x"], c["y"], c["kind"]) for c in cells]
        if sig == last:
            return True
        last = sig
        a, b = frame
        y1 = a + int(0.02 * h)
        adb.shell(f"input swipe {w // 2} {y1} {w // 2} {max(60, y1 - (b - a))} 250", check=False)
        human.pause(0.8, 1.0)
    return False


def _tt_blind_pick(first, last, w, h):
    """В календаре без подписей выбрать first..last, листая к нужному месяцу,
    и нажать «Update». True — нажато."""
    _tt_blind_to_end(w, h)
    known = None
    for target in (first, last):
        for _ in range(6):
            cells, frame = _tt_blind_cells(w, h)
            dated = _tt_blind_dates(cells, known)
            hit = next((c for d, c in dated if d == target), None)
            if hit is not None and hit["kind"] != "g":
                adb.tap(hit["x"], hit["y"])
                human.pause(1.0, 1.4)         # после касания календарь сам листается
                known = target
                break
            if hit is not None or not dated or frame is None:
                TT_CAL["why"] = (f"день {target:%d.%m} в календаре не выбирается" if hit is not None
                                 else _tt_blind_describe(cells))
                return False
            # Нужный день раньше видимых — листать к прошлому, позже — вперёд.
            a, b = frame
            y1, y2 = (a + (b - a) // 3, b - (b - a) // 4)
            if target > dated[-1][0]:
                y1, y2 = y2, y1
            adb.shell(f"input swipe {w // 2} {y1} {w // 2} {y2} 600", check=False)
            human.pause(1.2, 1.5)
        else:
            TT_CAL["why"] = f"день {target:%d.%m} в календаре не нашёл"
            return False
    _, lit = _tt_update(ui.dump(retries=2, tolerant=True))
    y = _wide_band(_tiktok_red)
    if not lit or y is None or adb.current_app()[0] != SNAP_APPS["tiktok"]:
        TT_CAL["why"] = "дни выбраны, а «Update» не загорелась"
        return False
    adb.tap(w // 2, y)
    human.pause(4, 5)
    return True


def _tt_blind_range(days, w, h):
    """Последние `days` дней в календаре без подписей: конец — вчерашний для
    TikTok день, не выбирается — позавчерашний. True — выбрано и обновлено."""
    _tt_blind_to_end(w, h)
    cells, _ = _tt_blind_cells(w, h)
    dated = _tt_blind_dates(cells)
    today = _tt_blind_today(dated)
    if today is None and dated and dated[-1][0] >= dt.date.today() - dt.timedelta(days=2):
        # Серой клетки нет — 1-е число, календарь кончается вчерашним днём.
        today = dated[-1][0] + dt.timedelta(days=1)
    if today is None:
        TT_CAL["why"] = _tt_blind_describe(cells)
        return False
    kind = {d: c["kind"] for d, c in dated}
    picked = False
    for back in (1, 2):
        end = today - dt.timedelta(days=back)
        if kind.get(end) != "d":
            continue
        if picked and not _tt_blind_calendar(w, h):
            return True                                # остаётся выбранное раньше
        if not _tt_blind_pick(end - dt.timedelta(days=days - 1), end, w, h):
            return picked
        picked = True
        # Вместо чисел прочерки — этот день TikTok ещё не посчитал (живьём
        # 31.10 в 6 утра по телефону: «Oct 29 - Oct 29», всюду «-»). Тогда —
        # на день раньше. Подписи у такой «Аналитики» нет, смотрит модель.
        seen = _tt_blind_seen()
        if not seen or seen.get("просмотры"):         # {} — модели нет: судить не по чему
            return True
    if not picked:
        TT_CAL["why"] = f"вчера и позавчера в календаре не выбираются (сегодня у TikTok {today:%d.%m})"
    return picked


def _tt_read(png_path):
    """Период и «Просмотры публикаций» со снимка «Аналитики» моделью зрения:
    {"период": «Oct 28 - Oct 28», "просмотры": «909»}. Не похожее на дату
    или число — пусто, а не выдумка в чате. {} — зрения нет."""
    try:
        import vision
        with open(png_path, "rb") as f:
            png = f.read()
        answer = vision.ask(png, TT_ASK, max_tokens=120, temperature=0.0, shrink=YT_SHRINK)
    except Exception as e:
        _vision_miss("TikTok", f"модель зрения не ответила: {str(e)[:80]}")
        return {}
    m = re.search(r"\{.*\}", answer or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        _vision_miss("TikTok", "модель ответила не по форме")
        return {}
    period = str(data.get("период") or "").strip()
    views = str(data.get("просмотры") or "").strip()
    return {"период": period if TT_RANGE.match(period) else "",
            "просмотры": _num(views) if NUMBER.match(views) and not views.startswith("-") else ""}


def _tt_blind_seen(waits=2):
    """Что сейчас на «Аналитике» без подписей — моделью по снимку экрана:
    {"период", "просмотры"}. Прочерк вместо числа бывает и пока данные
    грузятся — тогда подождать и посмотреть ещё (waits раз)."""
    shot = os.path.join(tempfile.gettempdir(), "pa_tt_period.png")
    seen = {}
    try:
        for attempt in range(waits + 1):
            adb.screenshot(shot)
            seen = _tt_read(shot)
            if seen.get("просмотры") or not seen or attempt == waits:
                break
            human.pause(3, 4)
    except (adb.AdbError, OSError):
        pass
    finally:
        try:
            os.remove(shot)
        except OSError:
            pass
    return seen


def _tt_blind_label():
    """Подпись периода с экрана моделью зрения (для недели и месяца, где по
    ней проверяется сдвиг календаря). "" — не прочлась."""
    period = _tt_blind_seen(waits=0).get("период", "")
    a, _, b = period.partition(" - ")
    return a if a.strip() == b.strip() else period


def _menu_icon(nodes, w, h):
    """☰ в правом верхнем углу профиля: крайний правый значок.

    Не обязательно «нажимаемый»: живьём 2026-10-22 у TikTok ☰ — простой
    ImageView, а нажимаемой рядом оказалась «Просмотры профиля» (следы) —
    её брать нельзя. Поэтому — самый правый узел размером со значок."""
    icons = [n for n in nodes or [] if n.bounds[0] > w * 0.82 and 0 < n.bounds[1] < h * 0.12
             and w * 0.04 < n.bounds[2] - n.bounds[0] < w * 0.16
             and 0 < n.bounds[3] - n.bounds[1] < h * 0.08]
    if not icons:
        return None
    right = max(n.bounds[2] for n in icons)
    return min((n for n in icons if n.bounds[2] >= right - 4),
               key=lambda n: (not n.clickable, n.bounds[2] - n.bounds[0]))


TT_STUDIO_TABS = ("posts", "live", "tools", "инструменты", "трансляция", "публикации",
                  "herramientas", "en vivo", "publicaciones")


def _tt_studio_card_point(nodes, w, h, title):
    # В новом Studio карточка рисуется без узлов, ниже вкладок Posts/LIVE.
    # Отсчёт от заголовка попадал в полоску вкладок, не открывая аналитику.
    # 25.11 на Redmi по-русски: вкладки «Инструменты / Трансляция», и строка
    # «Статистика ›» сразу под ними — та же раскладка, но русских подписей в
    # списке не было, и касание уходило во вкладку «Инструменты».
    tabs = {str(_label(n)).casefold(): n for n in nodes or []
            if _sized(n) and _label(n).casefold() in TT_STUDIO_TABS
            and h * 0.08 < n.bounds[1] < h * 0.19}
    if title is not None and len(tabs) >= 2:
        return int(w * 0.90), max(n.bounds[3] for n in tabs.values()) + int(h * 0.043)
    below = (title.bounds[3] if title else int(h * 0.081)) + int(h * 0.062)
    return w // 2, below


def _tt_shot_bare(folder, days):
    """Снимок «Аналитики», на которой нет выбора периода (см. `_tt_rows`).

    До 12.11 такой экран считался «Аналитика не открылась»: программа шла
    назад и снимала главную TikTok Studio за 7 дней. Период выбрать нечем,
    поэтому число, если оно есть, подписываем тем периодом, что на экране,
    а прочерки — так и называем: статистики ещё нет."""
    path = _snap(folder, "tiktok")
    if path:
        seen = _tt_read(path)
        shown = _range_of(seen.get("период", ""))
        when = _span(*shown) if shown else ""
        views = seen.get("просмотры", "")
        if views:
            _note(folder, "tiktok", "в «Аналитике» TikTok Studio нет выбора периода"
                  + (f" — показано {when}" if when else ""))
            _views_note(folder, "tiktok", views, (when or "обычный период")
                        + (f", а не {period_word(days)}: выбора периода нет" if days else ""))
        else:
            _note(folder, "tiktok", "TikTok Studio ещё не посчитал статистику аккаунта: в «Аналитике» "
                  "нет выбора периода, вместо чисел прочерки" + (f" (период {when})" if when else ""))
    for _ in range(3):                                      # обратно к профилю
        device.back()
        human.pause(0.8, 1.2)
    return path


TT_ERROR = re.compile(r"something went wrong|что-то пошло не так|algo sali[oó] mal", re.I)
TT_RETRY = re.compile(r"^(retry|повторить|повторить попытку|reintentar)$", re.I)


def _tt_retry_error(h, tries=3):
    """«Something went wrong · Retry» вместо «Аналитики» (07.12, месяц на
    втором телефоне: период выбрался, а данные TikTok не отдал, и в альбом ушёл
    снимок ошибки). Жмём «Retry» и ждём, до трёх раз. True — ошибки нет."""
    for _ in range(tries):
        nodes = ui.dump(retries=2, tolerant=True) or []
        if not any(TT_ERROR.search(_label(n)) for n in nodes):
            return True
        retry = next((n for n in nodes if TT_RETRY.match(_label(n).strip()) and _sized(n)), None)
        if retry is None:
            return False
        ui.tap_node(_clickable_at(nodes, retry))
        human.pause(4, 6)
    return not any(TT_ERROR.search(_label(n)) for n in ui.dump(retries=2, tolerant=True) or [])


def _shot_tiktok(folder, w, h, days=None, again=False):
    """С своего профиля: ☰ → TikTok Studio → «Статистика» → снимок."""
    menu = _menu_icon(ui.dump(retries=2, tolerant=True), w, h)
    if menu is None:
        _note(folder, "tiktok", "не нашёл меню ☰ в профиле")
        return None
    ui.tap_node(menu)
    human.pause(1.5, 2.2)
    studio = None
    for attempt in range(3):
        # Меню догружается не сразу (08.12: «в меню профиля нет TikTok
        # Studio», а в соседних прогонах пункт был) — ждём и смотрим ещё; не
        # появился — меню закрыть и открыть заново.
        for _ in range(3):
            studio = _pick(ui.dump(retries=2, tolerant=True), [TT_TITLE], h, exact=True) or \
                next((n for n in ui.dump(retries=1, tolerant=True) if _label(n) == TT_TITLE), None)
            if studio is not None:
                break
            human.pause(1.5, 2)
        if studio is not None or attempt == 2:
            break
        device.back()
        human.pause(1.5, 2)
        menu = _menu_icon(ui.dump(retries=2, tolerant=True), w, h)
        if menu is None:
            break
        ui.tap_node(menu)
        human.pause(2, 3)
    if studio is None:
        device.back()
        _note(folder, "tiktok", "в меню профиля нет TikTok Studio")
        return None
    ui.tap_node(studio)
    human.pause(4, 5)

    def studio_title():
        return next((n for n in ui.dump(retries=2, tolerant=True)
                     if _label(n) == TT_TITLE and n.bounds[1] < h * 0.15), None)

    # Карточка «Аналитика»: на английском телефоне подписана («Analytics»),
    # на Redmi подписи в дереве нет — тогда по месту, сразу под заголовком.
    # Главная Studio догружается: пока внизу нет карточек (у второго телефона
    # «Join», «More ways to get paid»), касание по «Аналитике» пропадает —
    # живьём 05.11 вместо неё снялась главная, а по загруженной то же
    # касание открыло «Аналитику» сразу.
    end = time.monotonic() + 10
    home = ui.dump(retries=2, tolerant=True)
    while time.monotonic() < end and sum(1 for n in home or [] if _label(n) and _sized(n)) < 6:
        human.pause(1, 1.5)
        home = ui.dump(retries=2, tolerant=True)
    title = studio_title()

    def open_card(screen, heading, arrow=True):
        card = next((n for n in screen or [] if _label(n) in TT_ANALYTICS
                     and _sized(n) and n.bounds[1] < h * 0.45), None)
        if card is not None and arrow:
            # С 25.11 «Статистика» — заголовок карточки со стрелкой «›»
            # справа, а под ним цифры за 7 дней (вкладки «Инструменты /
            # Трансляция»). Середина карточки — это цифры, касание по ним
            # аналитику не открывало. Стрелка — в строке заголовка у правого края.
            adb.tap(int(w * 0.9), card.center[1])
        elif card is not None:
            ui.tap_node(_clickable_at(screen, card))
        else:
            adb.tap(*_tt_studio_card_point(screen, w, h, heading))

    def wait_open(title):
        # Ждём, а не смотрим один раз: на медленном телефоне или в плохой сети
        # «Аналитика» грузится дольше, и программа принимала её за «не открылась».
        nodes, start = [], time.monotonic()
        end, again = start + 16, True
        while time.monotonic() < end:
            human.pause(2, 2.5)
            nodes = ui.dump(retries=2, tolerant=True)
            if _tt_analytics_open(nodes, h) or _tt_blind_row(nodes, w, h) or _tt_bare(nodes, w, h):
                break
            if again and time.monotonic() - start > 6 and (title := studio_title()) is not None:
                again = False                  # всё ещё главная — стрелка не сработала
                open_card(nodes, title, arrow=False)      # тогда — по самой карточке
        return nodes

    def opened(nodes):
        return _tt_analytics_open(nodes, h) or _tt_blind_row(nodes, w, h) or _tt_bare(nodes, w, h)

    open_card(home, title)
    nodes = wait_open(title)
    # Главная Studio догрузилась пустой (07.12, второй телефон: между «Posts /
    # LIVE» и баннером ничего, карточки статистики нет) — касание уходило в
    # пустоту, и вместо «Аналитики» снималась главная. Обновляем экран
    # протяжкой вниз, ждём саму карточку и пробуем снова.
    for _ in range(2):
        if opened(nodes) or studio_title() is None:
            break
        adb.swipe(w // 2, int(h * 0.3), w // 2, int(h * 0.75), 450)
        end = time.monotonic() + 20
        home = ui.dump(retries=2, tolerant=True)
        while time.monotonic() < end and not any(_label(n) in TT_ANALYTICS for n in home or []):
            human.pause(1.5, 2)
            home = ui.dump(retries=2, tolerant=True)
        open_card(home, studio_title())
        nodes = wait_open(studio_title())
    if not opened(nodes) and studio_title() is not None and not again:
        # Обновление не помогло (08.12: главная так и осталась пустой) —
        # выйти из Studio и зайти заново через меню профиля, один раз.
        device.back()
        human.pause(2, 3)
        if _menu_icon(ui.dump(retries=2, tolerant=True), w, h) is None:
            device.back()                      # ещё и шторка меню — к профилю
            human.pause(1.5, 2)
        return _shot_tiktok(folder, w, h, days, again=True)
    # Вкладки есть, а ряда периодов нет: либо он ещё едет, либо его не будет
    # вовсе (статистику аккаунта TikTok ещё считает). Даём ему время — ~40 с:
    # 10.12 за VPN тут висели серые заготовки, пока сторож (`_StallWatch`) не
    # погасит и не включит экран; по 3 кругам это сходило за «прочерки».
    for _ in range(14):
        if not _tt_bare(nodes, w, h):
            break
        human.pause(2, 2.5)
        nodes = ui.dump(retries=2, tolerant=True)
    if _tt_bare(nodes, w, h):
        return _tt_shot_bare(folder, days)
    blind = not _tt_analytics_open(nodes, h) and _tt_blind_row(nodes, w, h) is not None
    if blind:
        human.pause(2, 3)              # рамки есть сразу, числа приходят позже
    if not _tt_analytics_open(nodes, h) and not blind:
        # Под заголовком оказалось не то (у других аккаунтов сверху бывает
        # баннер). Главная TikTok Studio — тоже статистика: просмотры,
        # подписчики и лайки за 7 дней. Снимаем её, а не что попало.
        seen = ", ".join(f"«{s}»" for s in _seen_buttons(nodes, h, limit=4))
        if studio_title() is None:
            device.back()
            human.pause(1.5, 2)
        if studio_title() is None:
            _note(folder, "tiktok", "«Аналитика» в TikTok Studio не открылась"
                  + (f" (на экране: {seen})" if seen else ""))
            return None
        path = _snap(folder, "tiktok")
        if path:
            _fallback(folder, "tiktok", "главная TikTok Studio, 7 дней (раздел «Аналитика» не открылся"
                      + (f"; на его месте: {seen}" if seen else "") + ")")
            # Цифра с главной — за 7 дней, так и подписываем: без неё TikTok
            # пропадал из сообщения с цифрами вовсе (2026-10-30).
            _views_note(folder, "tiktok", _tt_views(ui.dump(retries=2, tolerant=True), h, top=0.08),
                        "7 дней — аналитика не открылась" + (f": {seen}" if seen else ""))
        device.back()
        return path
    span = _tt_range_text(nodes, h)
    picked = None
    if days == ALL_TIME:
        picked = _tt_longest(w, h, blind)
    elif days:
        TT_CAL["why"] = ""
        picked = _tt_period(days, w, h, blind)
    _tt_retry_error(h)
    path = _snap(folder, "tiktok")
    nodes = ui.dump(retries=2, tolerant=True) if path else []
    shown_text, views = _tt_range_text(nodes, h), _tt_views(nodes, h)
    if path and blind:
        # В дереве ни подписи периода, ни числа — читает модель по снимку.
        # «-» вместо числа — данные ещё не пришли: подождать и снять ещё раз.
        seen = _tt_read(path)
        for _ in range(2):
            if seen.get("просмотры"):
                break
            human.pause(3, 4)
            path = _snap(folder, "tiktok") or path
            seen = _tt_read(path)
        period = seen.get("период", "")
        a, _, b = period.partition(" - ")
        shown_text = a if a.strip() == b.strip() else period
        views = seen.get("просмотры", "")
        span = span or shown_text
        if picked == "":
            picked = shown_text
    note = f"за {span}" if span else ""
    if days == ALL_TIME:
        note = (f"за {picked}"
                if picked else "период 365 дней выбрать не вышло" + (f" — показано {span}" if span else ""))
    elif days:
        if picked is None:
            note = (f"за {period_word(days)} выбрать не вышло"
                    + (f" ({TT_CAL['why']})" if TT_CAL["why"] else "")
                    + (f" — показано {span}" if span else ""))
        elif days == 1:
            # Выбрал вчера, а TikTok его ещё не посчитал — покажет позавчера
            # (живьём 22.10 в 12:23 и 28.10 в 23:34).
            note = _day_note(folder, "tiktok", _day_of(picked), picked,
                             "TikTok Studio считает с отставанием, вчерашнего дня у него ещё нет")
        elif days in ("week", "month") or custom_day(days):
            note = _range_note(folder, "tiktok", _tt_want(days), _range_of(picked),
                               "последние дни TikTok Studio ещё не посчитал")
        else:
            note = f"за {picked or period_word(days)}"
    if path and custom_day(days) and picked is not None and not views:
        # Давний день (живьём 07.12 — 20.10): день выбран, а вместо чисел
        # прочерки и плашка «Идет обработка данных. Возвращайтесь через 1–2 дня».
        busy = any(TT_PROCESSING.search(_label(n)) for n in nodes or [])
        note += (" — TikTok ещё обрабатывает данные за этот день («возвращайтесь через 1–2 "
                 "дня»), вместо чисел прочерки" if busy else
                 " — TikTok не показал числа за этот день (прочерки)")
    if path and note:
        _note(folder, "tiktok", note)
    if path:
        shown = _range_of(shown_text)
        when = _span(*shown) if shown else ""
        if days == ALL_TIME and picked:
            when = "365 дней"          # подпись с годами («30 нояб 2025 - 29 нояб 2026») — в клетку «год»
        if days and days != ALL_TIME and picked is None:
            # Период не выбрался — число не выдаём за вчера (2026-10-30: «он
            # за 7 дней отправляет всё»), и говорим, что было в календаре.
            when = ((when or "обычный период") + f", а не {period_word(days)}"
                    + (f": {TT_CAL['why']}" if TT_CAL["why"] else ""))
        _views_note(folder, "tiktok", views, when)
    for _ in range(3):                                      # обратно к профилю
        device.back()
        human.pause(0.8, 1.2)
    return path


YT_TABS = ["Обзор", "Overview", "Resumen", "Descripción general", "Visión general"]
YT_REALTIME = re.compile(r"^\s*60\s*(мин|min)", re.I)


def _yt_analytics(w, h):
    """Вкладка «Аналитика» YouTube Studio — средняя внизу. True — открыта.

    Сразу после запуска касание теряется (живьём 2026-10-22 первое попало
    в загрузку и осталась «Главная»), поэтому — с проверкой и повтором.
    Кругов 8 (~45 с), а не 3: 10.12 за VPN вкладка висела на загрузке, пока
    сторож (`_StallWatch`, 15 с) не погасит и не включит экран."""
    for _ in range(8):
        nodes = ui.dump(retries=2, tolerant=True)
        if any(_label(n) in YT_TABS and n.bounds[1] < h * 0.2 for n in nodes or []):
            return True
        bar = [n for n in nodes or [] if n.clickable and n.bounds[1] > h * 0.85
               and n.bounds[0] <= w / 2 <= n.bounds[2] and n.bounds[2] - n.bounds[0] < w / 2]
        if bar:
            ui.tap_node(bar[0])
        else:
            low = [n.bounds[1] for n in nodes or [] if n.clickable and n.bounds[1] > h * 0.85]
            adb.tap(w // 2, (min(low) + 20) if low else int(h * 0.9))
        human.pause(4, 5)
    return False


def _yt_realtime(w, h):
    """С «Обзора» — в карточку «В реальном времени» (48 часов). True — открыта.
    Подписи карточки в дереве нет: это последняя большая карточка страницы,
    а узнаём её по переключателю «60 мин · 48 ч» внутри."""
    for _ in range(2):
        adb.shell(f"input swipe {w // 2} {int(h * 0.75)} {w // 2} {int(h * 0.25)} 400", check=False)
        human.pause(1.2, 1.6)
    nodes = ui.dump(retries=2, tolerant=True)
    cards = [n for n in nodes or [] if n.clickable and n.bounds[2] - n.bounds[0] > w * 0.8
             and n.bounds[3] - n.bounds[1] > h * 0.15 and n.bounds[1] > h * 0.08]
    for card in sorted(cards, key=lambda n: -n.bounds[1])[:2]:
        # По заголовку карточки, а не в случайное место: внутри строки видео.
        adb.tap(w // 2, card.bounds[1] + int(h * 0.03))
        human.pause(3, 4)
        if any(YT_REALTIME.match(_label(n)) for n in ui.dump(retries=2, tolerant=True) or []):
            return True
        device.back()
        human.pause(1.5, 2)
    return False


# Период в YouTube Studio выбирается не на «Обзоре», а внутри карточки
# «Просмотры»: ряд «7 ДН · 28 ДН · 90 ДН · 365 ДН · Окт. · … · 2026 · 2025 ·
# Все время» листается вбок, «Все время» — в самом конце (живьём 2026-10-22).
YT_CHIP = re.compile(r"^\s*\d+\s*(дн|d|day|días?|dias?)\b", re.I)
YT_MONTH = re.compile(r"^\s*28\s*(дн|d|day|días?|dias?)\b", re.I)
YT_WEEK = re.compile(r"^\s*7\s*(дн|d|day|días?|dias?)\b", re.I)


def _yt_views_card(w, h):
    """С «Обзора» YouTube Studio — в карточку «Просмотры». True — нажата."""
    nodes = ui.dump(retries=2, tolerant=True)
    cards = [n for n in nodes or [] if n.clickable and n.bounds[2] - n.bounds[0] > w * 0.6
             and h * 0.08 < n.bounds[1] < h * 0.4 and n.bounds[3] - n.bounds[1] > h * 0.08]
    if not cards:
        return False
    # Первая карточка ряда — «Просмотры». По заголовку, а не в середину:
    # в середине карточки — график.
    card = min(cards, key=lambda n: (n.bounds[1], n.bounds[0]))
    adb.tap(card.bounds[0] + int(w * 0.15), card.bounds[1] + int(h * 0.03))
    human.pause(3, 4)
    return True


def _yt_chart(nodes, w, h):
    """График «Просмотров»: блок во всю ширину под чипами периода, не
    нажимаемый (живьём 28.10 — 44,437–1036,987). Пока график грузится, его
    нет, и на его месте — строки «Самого популярного контента»."""
    boxes = [n for n in nodes or [] if not n.clickable and n.bounds[2] - n.bounds[0] > w * 0.85
             and h * 0.15 < n.bounds[3] - n.bounds[1] < h * 0.4 and h * 0.12 < n.bounds[1] < h * 0.4]
    return min(boxes, key=lambda n: n.bounds[1]) if boxes else None


def _yt_day(w, h):
    """«Просмотры» за 28 дней и касание последней точки графика: в подсказке
    над ним — число за последний посчитанный день. True — подсказка вызвана.

    Касание — только внутрь блока графика, и только когда он устоялся: живьём
    28.10 касание по недогруженной странице попало в строку видео и открыло
    его статистику."""
    if not _yt_views_card(w, h):
        return False
    nodes = ui.dump(retries=2, tolerant=True)
    chip = next((n for n in nodes or [] if YT_MONTH.match(_label(n)) and n.bounds[1] < h * 0.25), None)
    if chip is None:
        return False                                   # не та карточка
    ui.tap_node(chip)                                  # Studio мог запомнить другой период
    human.pause(2, 3)
    chart = None
    for _ in range(10):
        found = _yt_chart(ui.dump(retries=2, tolerant=True), w, h)
        if found is not None and chart is not None and found.bounds == chart.bounds:
            break                                      # два раза подряд на месте
        chart = found
        time.sleep(1.5)
    else:
        return False
    # У самого правого края: точки за 28 дней стоят через ~31 px, последняя —
    # в 2 px от края блока. Живьём 28.10 касание в 21 px от края подсказало
    # 26-е вместо 27-го (подсказка берёт ближайшую точку).
    adb.tap(chart.bounds[2] - 3, (chart.bounds[1] + chart.bounds[3]) // 2)
    human.pause(0.8, 1.2)
    if not any(YT_CHIP.match(_label(n)) for n in ui.dump(retries=2, tolerant=True) or []):
        device.back()                                  # ушли со страницы — вернуться
        human.pause(1.5, 2)
        return False
    return True


# Месяцы в чипах «Просмотров»: «Окт.», «Сент.» (живьём 29.10), по-английски
# и по-испански — «Oct», «Sep», «sept.».
YT_MONTHS = {1: ("янв", "jan", "ene"), 2: ("фев", "feb"), 3: ("мар", "mar"),
             4: ("апр", "apr", "abr"), 5: ("май", "мая", "may"), 6: ("июн", "jun"),
             7: ("июл", "jul"), 8: ("авг", "aug", "ago"), 9: ("сен", "sep", "set"),
             10: ("окт", "oct"), 11: ("ноя", "nov"), 12: ("дек", "dec", "dic")}


# Свой день в YouTube Studio (2026-12-07). Выбрать день Studio не даёт, но
# касание графика «Просмотров» показывает подсказку «5 дек. 2026 г.: 1 572» —
# число за тот день, к которому ближе касание (живьём 07.12: крайняя точка
# 28 дней — вчера, шаг ~31 px). Касаемся по расчёту, читаем дату в подсказке
# и поправляем, пока она не совпадёт. Дальше 28 дней — график 90 дней.
# Так же день берут с графиков Facebook и Threads (`_walk_chart`).
YT_SPANS = (28, 90)
YT_TRIES = 7


WALK = {"why": ""}          # почему `_walk_chart` не дошёл до дня — для отчёта


def _walk_chart(day, x, pitch, lo, hi, read, tries=YT_TRIES, sparse=None, seen=None):
    """Палец по графику к дню `day`. read(x) — касание (или удержание) в x и
    подсказка: (дата, …) или None. Ответ read за `day` или None — подсказка
    так и не встала на него. pitch — шаг дня в px по расчёту; уточняется по
    двум прочитанным подсказкам.

    sparse — график, где точки только у дней с просмотрами (Threads, живьём
    08.12 на Русораме: за 14 дней семь точек — 24, 26, 27, 28.11, 30.11,
    02.12, 04.12; 01.12 на графике нет вовсе). Тогда день, которого нет
    между двумя соседними точками, — ноль: (day, "0", None). Что «нет»,
    проверяется пальцем: соседние дни слева и справа сходятся на 3 px.
    sparse = {"first": первый день окна графика, "last": последний день,
    который точно уже посчитан} — дни у краёв в этих пределах тоже ноль.
    seen — {x: подсказка} уже прочитанного (общий на всю сумму недели)."""
    was = None                                         # (x, дата) прошлого касания
    WALK["why"] = ""
    WALK["zero"] = False
    seen = {} if seen is None else seen
    below = above = None                               # ближайшие (x, дата) слева и справа от дня
    if sparse is not None:
        tries += 12                                    # делим промежуток пополам
        for sx, sgot in seen.items():
            if sgot is None or sgot[0] is None:
                continue
            if sgot[0] == day:
                WALK["x"], WALK["pitch"] = sx, pitch
                return sgot
            if sgot[0] < day and (below is None or sx > below[0]):
                below = (sx, sgot[0])
            if sgot[0] > day and (above is None or sx < above[0]):
                above = (sx, sgot[0])
        if below is not None and above is not None:
            x = (below[0] + above[0]) // 2

    def zero(at):
        WALK["x"], WALK["pitch"], WALK["zero"] = at, pitch, True
        return day, "0", None

    for _ in range(tries):
        x = int(min(max(x, lo), hi))
        if sparse is not None and below is not None and above is not None and above[0] - below[0] <= 3:
            return zero((below[0] + above[0]) // 2)
        if sparse is not None:
            # Повторно в ту же точку не жмём: прочитанное — из памяти суммы.
            got = seen[x] if x in seen else read(x)
            if got is not None and got[0] is not None:
                seen[x] = got                          # «не прочлось» не запоминаем — читать снова
        else:
            got = read(x)                              # плотный график — как раньше
        if sparse is not None and got is not None and got[0] is not None and got[0] != day:
            if got[0] < day and (below is None or x > below[0]):
                below = (x, got[0])
            if got[0] > day and (above is None or x < above[0]):
                above = (x, got[0])
            if x <= lo + 2 and got[0] > day and day >= sparse["first"]:
                return zero(x)                         # до первой точки — просмотров не было
            if x >= hi - 2 and got[0] < day and (day <= sparse["last"] or got[0] < sparse["last"]):
                # После последней точки — тоже. Вчера — только если последняя
                # точка два дня назад и раньше: столько Threads не досчитывает.
                return zero(x)
            if below is not None and above is not None:
                if above[0] - below[0] <= 3:
                    return zero((below[0] + above[0]) // 2)
                was = (x, got[0])
                x = (below[0] + above[0]) // 2
                continue
        if got is None or got[0] is None:
            # Подсказки нет. Касание по той же точке прячет подсказку — рядом,
            # на пиксель. А первое касание мимо (07.12: расчёт для 10.11 ушёл
            # левее графика, и 7 попыток по пикселю так и не вернулись на
            # него) — на день внутрь графика.
            if sparse is not None and below is not None and above is not None and below[0] < x < above[0]:
                # Внутри вилки модель подсказку не прочла (08.12: «03.12: подсказка
                # не встала») — рядом, на пиксель, а не на день в сторону.
                x += 1 if x + 1 < above[0] else -1
            elif sparse is not None and lo + 2 < x < hi - 2:
                x += 1                                 # мимо подсказки — соседний пиксель
            elif sparse is not None and x >= hi - 2 and (below is None or below[0] < x - 3):
                # У правого края пусто — край графика левее, чем думали.
                hi = x - 4
                x = hi
            elif was is not None and x == was[0]:
                x -= 1
            else:
                x += int(max(pitch, 2)) if x - lo < hi - x else -int(max(pitch, 2))
            continue
        if got[0] == day:
            WALK["x"], WALK["pitch"] = x, pitch
            return got
        if was is not None and got[0] == was[1] and abs(x - was[0]) >= max(pitch * 0.6, 3):
            # Касание в другом месте, а подсказка та же — это старая подсказка
            # (касание мимо точек её не меняет; 07.12 у края графика Facebook
            # так «доказалось», что 30.11 нет). Ближе к прошлой точке.
            x = (x + was[0]) // 2
            continue
        # Палец у края, а день на подсказке всё ещё не с той стороны — нужного
        # дня на графике нет (07.12: у Threads данные только с 14.11).
        if x <= lo + 2 and got[0] > day:
            WALK["why"] = f"на графике данные только с {got[0]:%d.%m}"
            return None
        if x >= hi - 2 and got[0] < day:
            WALK["why"] = f"на графике последний день — {got[0]:%d.%m}"
            return None
        if was is not None and was[1] != got[0] and was[0] != x:
            pitch = max(1.0, abs((x - was[0]) / (got[0] - was[1]).days))   # шаг по двум касаниям
        was = (x, got[0])
        step = (got[0] - day).days * pitch
        x = x - int(round(step)) if abs(step) >= 1 else x - (1 if got[0] > day else -1)
    return None


def _full_views(text):
    """Число просмотров целиком: «1.1M» -> 1100000, «2,7 тыс.» -> 2700,
    «438,934» / «438 934» / «438.934» -> 438934. None — не число.

    «Без сокращений типа 2.5K» (2026-12-07): в таблице только полные числа.
    Сокращение раскрывается тем, что на нём написано, — точнее экран не даёт."""
    s = str(text or "").strip().replace("‎", "").replace(" ", " ").replace(" ", " ")
    m = re.fullmatch(r"([\d][\d\s.,]*?)\s*(K|k|M|m|B|b|К|к|М|м|тыс\.?|млн\.?|млрд\.?)?", s)
    if not m:
        return None
    digits, suffix = m.group(1).strip(), (m.group(2) or "").lower().rstrip(".")
    mult = {"k": 1_000, "к": 1_000, "тыс": 1_000, "m": 1_000_000, "м": 1_000_000,
            "млн": 1_000_000, "b": 1_000_000_000, "млрд": 1_000_000_000}.get(suffix, 1)
    try:
        if mult > 1:
            return int(round(float(digits.replace(" ", "").replace(",", ".")) * mult))
        return int(re.sub(r"[\s.,]", "", digits))
    except ValueError:
        return None


def _fmt_views(n):
    """438934 -> «438.934» — как в примере пользователя (07.12)."""
    return f"{int(n):,}".replace(",", ".")


def _chart_sum(first, last, start, pitch, lo, hi, read, x_of=None, sparse=None):
    """Сумма дневных чисел графика с `first` по `last` включительно — палец
    по подсказкам день за днём (`_walk_chart`). (сумма, "") или (None, почему).

    Неделя и месяц там, где приложение даёт только «последние N дней»
    (YouTube, Facebook, Threads): их итог захватывает текущую неделю или
    чужой месяц, а у Facebook ещё и сокращён («1.1M»). Сумма подсказок —
    ровно нужные дни и полными числами (2026-12-07). x_of(day) — где на
    графике день по расчёту; нет — от правого края (вчера) с шагом pitch.
    sparse — график с точками только у дней с просмотрами (`_walk_chart`)."""
    total, x, day = 0, start, first
    seen = {}                                  # прочитанное пальцем — на все дни сразу
    zeros = []
    while day <= last:
        if abort.requested():
            return None, "остановлено"
        guess = x_of(day) if x_of else x
        got = _walk_chart(day, guess, pitch, lo, hi, read, sparse=sparse, seen=seen)
        if got is not None and WALK.get("zero"):
            zeros.append(f"{day:%d.%m}")
        if got is None:
            return None, f"{day:%d.%m}: " + (WALK["why"] or "подсказка не встала на этот день")
        value = _full_views(got[1])
        if value is None:
            return None, f"{day:%d.%m}: в подсказке не число («{got[1]}»)"
        total += value
        pitch = WALK.get("pitch") or pitch
        x = WALK["x"] + pitch                    # следующий день — правее на шаг
        day += dt.timedelta(days=1)
    WALK["zeros"] = zeros
    return total, ""


def _yt_tip(w, h):
    """Дата и число в подсказке над графиком сейчас: (дата, просмотры) или (None, "")."""
    path = os.path.join(tempfile.gettempdir(), "pa_yt_tip.png")
    try:
        adb.screenshot(path)
    except (adb.AdbError, OSError):
        return None, ""
    views, day = _yt_views(_yt_read(path))
    return (day, views) if day else (None, "")


def _yt_chart_ctx(oldest, w, h):
    """«Просмотры» YouTube Studio на графике, где есть день `oldest` (28 или
    90 дней). (дней, (start, pitch, lo, hi, read), "") или (дней, None, почему)."""
    gap = (dt.date.today() - oldest).days
    span = next((n for n in YT_SPANS if gap <= n), YT_SPANS[-1])
    if not _yt_chip(w, h, lambda label: re.match(rf"^\s*{span}\s*(дн|d|day|días?|dias?)\b", label, re.I)):
        return span, None, f"«{span} дней» выбрать не вышло"
    chart = None
    for _ in range(10):
        found = _yt_chart(ui.dump(retries=2, tolerant=True), w, h)
        if found is not None and chart is not None and found.bounds == chart.bounds:
            break                                      # два раза подряд на месте
        chart = found
        time.sleep(1.5)
    else:
        return span, None, "график просмотров не дорисовался"
    x1, y1, x2, y2 = chart.bounds
    y = (y1 + y2) // 2
    # Последняя точка — в 3 px от правого края; первая — левее подписей шкалы
    # (живьём: 28 дней — от ~196 до 1033 при блоке 44–1036).

    def read(x):
        adb.tap(x, y)
        human.pause(0.8, 1.2)
        return _yt_tip(w, h)

    return span, (x2 - 3, (x2 - x1 - 155) / max(span - 1, 1), x1 + 2, x2 - 3, read), ""


def _yt_pick_day(day, w, h):
    """На «Просмотрах» YouTube Studio вызвать подсказку за `day`. (сколько дней
    на графике, "") или (дней, почему не вышло)."""
    span, ctx, why = _yt_chart_ctx(day, w, h)
    if ctx is None:
        return span, why
    if _walk_chart(day, *ctx):
        return span, ""
    return span, WALK["why"] or f"подсказка на графике так и не встала на {day:%d.%m}"


def _yt_sum(first, last, w, h):
    """Просмотры YouTube с `first` по `last` суммой дневных подсказок: (сумма,
    дней на графике, "") или (None, дней, почему)."""
    span, ctx, why = _yt_chart_ctx(first, w, h)
    if ctx is None:
        return None, span, why
    start, pitch, lo, hi, read = ctx
    yesterday = dt.date.today() - dt.timedelta(days=1)
    total, why = _chart_sum(first, last, start - int(round((yesterday - first).days * pitch)),
                            pitch, lo, hi, read)
    return total, span, why


def _yt_chip(w, h, test):
    """«Просмотры» → чип периода, на подписи которого test(подпись) — истина.
    Ряд чипов листается вбок. True — нажат (и график, если он есть, дорисован)."""
    if not _yt_views_card(w, h):
        return False
    for _ in range(4):
        nodes = ui.dump(retries=2, tolerant=True)
        chips = [n for n in nodes or [] if n.bounds[1] < h * 0.25 and n.bounds[3] > n.bounds[1]
                 and 0 < len(_label(n)) <= 12 and n.bounds[1] > h * 0.08]
        hit = next((n for n in chips if test(_label(n))), None)
        if hit is not None:
            ui.tap_node(_clickable_at(nodes, hit))
            human.pause(3, 4)
            # После выбора чипа Studio прокручивает страницу вниз: график и
            # итог «Просмотры» — за верхним краем, на снимке только список
            # видео, и числа за неделю и месяц не было никогда (думали — «не
            # рисуется»; живьём 01.12 вверх страницы — 72 745 за 7 дней и
            # 831 380 за ноябрь). Поэтому — вверх, пока график не на месте.
            for _ in range(4):
                if _yt_chart(ui.dump(retries=2, tolerant=True), w, h) is not None:
                    break
                adb.shell(f"input swipe {w // 2} {int(h * 0.35)} {w // 2} {int(h * 0.85)} 300", check=False)
                time.sleep(1.5)
            return True
        if not chips:
            return False
        y = _center(chips[0])[1]
        adb.shell(f"input swipe {int(w * 0.85)} {y} {int(w * 0.35)} {y} 400", check=False)
        human.pause(1, 1.4)
    return False


def _shot_youtube(folder, w, h, days=None):
    """YouTube Studio → вкладка «Аналитика» (как снимок человека); за 1–2 дня —
    «В реальном времени», 48 часов."""
    if not _installed(STUDIO):
        _note(folder, "youtube", "YouTube Studio не установлен — снята страница канала")
        return _snap(folder, "youtube", "com.google.android.youtube")   # хотя бы страница канала
    try:
        return _shot_youtube_studio(folder, w, h, days)
    finally:
        # Публикации загружаются через YouTube, а не через Studio.
        device.finish_app(STUDIO, check_upload=False)


YT_ACCOUNTS = ("Accounts", "Аккаунты", "Cuentas")
YT_START = ("Get started", "Начать", "Приступить", "Empezar", "Comenzar")


def _yt_enter(account=""):
    """Первый запуск YouTube Studio: окно «Accounts» и приветствие. "" —
    вошли (или входить не пришлось), иначе — что сказать человеку.

    Живьём 12.11 на первом телефоне: Studio ни разу не открывали, и вместо
    вкладок он показал окно «Accounts» (почта, под ней канал «Tras el velo»),
    а после выбора канала — карусель с кнопкой «Get started». Программа
    жала по месту вкладки «Аналитика», ничего не открывалось, и в альбом
    уходил снимок окна с почтой. Канал выбираем тот, что открыт в самом
    YouTube (account); он единственный — его. Каналов несколько, а нашего
    среди них нет — не гадаем."""
    for _ in range(4):
        nodes = ui.dump(retries=2, tolerant=True)
        names = [n for n in nodes or [] if (n.rid or "").endswith("/name") and _sized(n) and _label(n)]
        picker = bool(names) and any((n.rid or "").endswith("/add_account") or _label(n) in YT_ACCOUNTS
                                     for n in nodes)
        start = next((n for n in nodes or [] if n.clickable and _label(n) in YT_START), None)
        if picker:
            mine = [n for n in names if account and _label(n).casefold() == account.casefold()]
            if not mine and len(names) == 1:
                mine = names
            if not mine:
                device.back()
                return ("YouTube Studio спрашивает аккаунт, а канала"
                        + (f" «{account}»" if account else "") + " в списке нет — открой Studio "
                        "на телефоне и выбери канал один раз сам")
            ui.tap_node(_row(nodes, mine[0]))
        elif start is not None:
            ui.tap_node(start)
        else:
            return ""
        human.pause(4, 5)
    return ""


def _shot_youtube_studio(folder, w, h, days):
    # С чистого листа: иначе Studio открывается там, где его бросили
    # (живьём — внутри «Просмотров»), и вкладка «Аналитика» уже нажата.
    # Загрузки идут через приложение YouTube, Studio закрывать можно.
    device.stop_app(STUDIO)
    device.open_app(STUDIO)
    if not device.wait_for_app(STUDIO, timeout=25):
        _note(folder, "youtube", "YouTube Studio не открылся")
        return None
    human.pause(5, 6)
    trouble = _yt_enter(_notes_in(folder).get("youtube_account") or "")
    if trouble:
        _note(folder, "youtube", trouble)                # снимок окна с почтой не шлём
        return None
    if not _yt_analytics(w, h):
        path = _snap(folder, "youtube")
        if path:
            _fallback(folder, "youtube", "вкладка «Аналитика» не открылась — снята главная Studio")
        return path
    human.pause(2, 3)
    note, period = "последние 28 дней", "за 28 дней"         # period — для цифр текстом
    if days == ALL_TIME:
        # «Просто за год считать как за всё время» (2026-12-01): у TikTok
        # дольше года нет — и у YouTube год, чтобы числа были сравнимы.
        if _yt_chip(w, h, lambda label: label.strip().startswith("365")):
            note, period = "последние 365 дней", "за 365 дней"
        else:
            note = "«365 дней» выбрать не вышло — 28 дней"
    elif days == 1:
        if _yt_day(w, h):
            note = ("за вчера: просмотры за последний посчитанный день — число и дата в "
                    "подсказке на графике; график и список — за 28 дней")
            _note(folder, "youtube_end", "chart")
        else:
            note = "за вчера выбрать не вышло — 28 дней"
    elif custom_day(days):
        day = custom_day(days)
        span, why = _yt_pick_day(day, w, h)
        if why:
            note = f"за {day:%d.%m.%Y} выбрать не вышло ({why}) — {span} дней"
            period = f"за {span} дней"
        else:
            note = (f"за {day:%d.%m.%Y}: число и дата — в подсказке на графике; "
                    f"график и список — за {span} дней")
            period = f"за {day:%d.%m}"
            _note(folder, "youtube_end", "chart")
    elif days == "week":
        # Прошлая неделя пн–вс — суммой дневных подсказок: «7D» у Studio —
        # последние 7 дней, в будни это дни текущей недели (2026-12-07).
        first, last = report_span("week")
        total, span, why = None, 28, ""
        if last == dt.date.today() - dt.timedelta(days=1) and _yt_chip(w, h, YT_WEEK.match):
            # Понедельник: «7D» — ровно прошлая неделя (07.12: 13 843 и сумма
            # по дням 13 843). Одно касание вместо семи (просьба 08.12).
            shot = _snap(folder, "youtube")
            views, _ = _yt_views(_yt_read(shot)) if shot else ("", None)
            total, span = _full_views(views), 7
        if total is None:
            total, span, why = _yt_sum(first, last, w, h)
        if total is not None:
            note = (f"за {_span(first, last)}: «7D» Studio — ровно прошлая неделя" if span == 7 else
                    f"за {_span(first, last)}: сумма дневных чисел графика ({span} дней)")
            period = "за " + _span(first, last)
            _note(folder, "youtube_sum", str(total))
        else:
            note = f"за {_span(first, last)} выбрать не вышло ({why}) — {span} дней"
            period = f"за {span} дней"
            _note(folder, "youtube_sum", "")
    elif days == "month":
        first, _ = report_span("month")
        name = f"{MONTH_NAMES[first.month - 1]} {first.year}"
        if _yt_chip(w, h, lambda label: label.lower().startswith(YT_MONTHS[first.month])):
            note, period = f"за {name}", "за " + _span(*report_span("month"))   # даты — в клетку
            _note(folder, "youtube_end", "chip")
        else:
            note = f"за {name} выбрать не вышло — 28 дней"
    elif days:
        note = "последние 48 часов (короче периода в YouTube Studio нет)" \
            if _yt_realtime(w, h) else f"за {period_word(days)} выбрать не вышло — 28 дней"
        period = "за 48 часов" if note.startswith("последние 48") else period
    path = _snap(folder, "youtube")
    if path:
        _note(folder, "youtube", note)
        _note(folder, "youtube_period", period.removeprefix("за "))   # для `_reread`
        views, day = _yt_views(_yt_read(path))
        want = custom_day(days)
        if want and day and day != want:
            # Подсказка на снимке — не тот день: число за чужой день не выдаём.
            _note(folder, "youtube", f"за {want:%d.%m.%Y} выбрать не вышло — подсказка на "
                                     f"снимке за {day:%d.%m}")
            views = ""
        elif want and not day and views:
            views = ""                                 # итог за весь график — не за день
        if days == "week":
            # Неделя — только сумма по дням; итог «28 дней» на снимке — не она.
            summed = _notes_in(folder).get("youtube_sum")
            views, day = (_fmt_views(int(summed)) if summed else ""), None
        _views_note(folder, "youtube", views, f"{day:%d.%m}" if day else period.removeprefix("за "))
    return path


# Живьём 2026-10-18 (Redmi, личный аккаунт): ☰ профиля → «Настройки и
# действия» → внизу раздел «Статистика и инструменты» → «Ваша панель» → в
# блоке «Статистика» строка «Просмотры» → экран «Статистика · Обзор»
# (просмотры, прирост подписчиков, график, просмотры по типу контента) — тот
# же, что «Estadísticas · Resumen» на снимке человека. У профессиональных
# аккаунтов пункт зовётся «Профессиональная панель» или сразу «Статистика».
IG_ENTRY = ["Ваша панель", "Your dashboard", "Tu panel", "Профессиональная панель",
            "Professional dashboard", "Panel profesional", "Panel para profesionales",
            "Статистика", "Insights", "Estadísticas"]
IG_VIEWS = ["Просмотры", "Views", "Visualizaciones"]
IG_INSIGHTS_TITLE = ["Статистика", "Insights", "Estadísticas"]
IG_SHEET_OK = ["Продолжить", "Continue", "Continuar"]
IG_SETTINGS = {"Settings", "Настройки", "Configuración", "Settings and activity",
               "Settings and privacy", "Настройки и действия",
               "Настройки и конфиденциальность", "Configuración y actividad",
               "Configuración y privacidad"}


def _row(nodes, label):
    """Нажимаемая строка списка, внутри которой стоит подпись (сама подпись
    обычно не нажимается, а весь экран-контейнер — слишком большая цель)."""
    rows = [n for n in nodes if n.clickable and n.bounds[1] <= label.bounds[1]
            and n.bounds[3] >= label.bounds[3] and n.bounds[3] - n.bounds[1] < 400]
    return min(rows, key=lambda n: n.bounds[3] - n.bounds[1]) if rows else label


def _find_scrolling(words, w, h, swipes=8):
    """Пункт списка по точной подписи, листая вниз. (узел, дерево) или (None, дерево)."""
    nodes = []
    for _ in range(swipes + 1):
        nodes = ui.dump(retries=2, tolerant=True)
        for word in words:                                # порядок = приоритет
            hit = next((n for n in nodes if (n.text or n.desc).strip() == word
                        and n.bounds[3] > n.bounds[1] and n.bounds[1] > h * 0.08), None)
            if hit is not None:
                return hit, nodes
        adb.shell(f"input swipe {w // 2} {int(h * 0.8)} {w // 2} {int(h * 0.35)} 450", check=False)
        human.pause(1.0, 1.4)
    return None, nodes


IG_DROP = re.compile(r"\d+\s*(дн|day|día|dia)|пользовательск|custom|personaliz", re.I)
IG_CUSTOM = re.compile(r"пользовательск|custom|personaliz", re.I)
IG_MONTH = re.compile(r"^30\s*(дн|day|día|dia)|^(last|últimos|ultimos|последние)\s*30", re.I)
IG_APPLY = ["Применить", "Apply", "Aplicar"]


def _ig_days(nodes, w):
    """Числа календаря Instagram по порядку дат: [(число, клетка или None — серое)]."""
    nums = _reading_order([n for n in nodes or [] if re.fullmatch(r"\d{1,2}", _label(n)) and _sized(n)])
    cells = [n for n in nodes or [] if n.clickable and n.bounds[2] - n.bounds[0] < w / 5]
    out = []
    for n in nums:
        cx, cy = _center(n)
        cell = next((c for c in cells if c.bounds[0] <= cx <= c.bounds[2]
                     and c.bounds[1] <= cy <= c.bounds[3]), None)
        out.append((int(_label(n)), cell))
    return out


# Месяц в заголовке календаря: русский, английский, испанский.
MONTH_WORDS = {1: r"янв|jan|ene", 2: r"фев|feb", 3: r"мар|mar", 4: r"апр|apr|abr", 5: r"ма[йя]|may",
               6: r"июн|jun", 7: r"июл|jul", 8: r"авг|aug|ago", 9: r"сен|sep|set", 10: r"окт|oct",
               11: r"ноя|nov", 12: r"дек|dec|dic"}
MONTH_HEAD = re.compile(r"[^\W\d_]{3,}.*\b20\d\d\b|\b20\d\d\b.*[^\W\d_]{3,}")


def _ig_today(nodes, w):
    """(ряд дат, номер сегодняшнего в нём или None).

    Сегодня — ПОСЛЕДНЕЕ сегодняшнее число на экране. Но если сам сегодняшний
    день ниже края, последним окажется то же число прошлого месяца (30 сент.
    вместо 30 окт.) — поэтому заголовок месяца над ним, если он есть в
    дереве, должен быть этим месяцем."""
    today = dt.date.today()
    seq = _ig_days(nodes, w)
    nums = _reading_order([n for n in nodes or [] if re.fullmatch(r"\d{1,2}", _label(n)) and _sized(n)])

    def head_over(i):
        """Заголовок месяца над i-м числом или None."""
        heads = [n for n in nodes or [] if _sized(n) and n.bounds[3] <= nums[i].bounds[1]
                 and MONTH_HEAD.search(_label(n))]
        return max(heads, key=lambda n: n.bounds[3], default=None)

    now = max((i for i, (d, _) in enumerate(seq) if d == today.day), default=None)
    if now is not None:
        head = head_over(now)
        if head is None or re.search(MONTH_WORDS[today.month], _label(head), re.I):
            return seq, now
    # 1-е число: этого месяца в календаре ещё нет, он кончается вчерашним
    # днём (живьём 01.12.2026: окт. и нояб., последнее — 30). Тогда сегодня —
    # сразу за последней клеткой, если над ней заголовок вчерашнего месяца.
    yesterday = today - dt.timedelta(days=1)
    if seq and seq[-1][0] == yesterday.day:
        head = head_over(len(seq) - 1)
        if head is not None and re.search(MONTH_WORDS[yesterday.month], _label(head), re.I):
            return seq, len(seq)
    return seq, None


def _ig_describe(seq, now=0):
    """Коротко — что было в календаре, для причины в сообщении бота.
    now=None — сегодняшнее число нашлось только под заголовком прошлого месяца."""
    today = dt.date.today()
    if not seq:
        return "чисел в календаре не видно"
    seen = any(d == today.day for d, _ in seq)
    return (f"чисел {len(seq)} (с {seq[0][0]} по {seq[-1][0]}), нажимаемых "
            f"{sum(1 for _, c in seq if c is not None)}, сегодняшнее {today.day} "
            + ("не видно" if not seen else "— только в прошлом месяце" if now is None else "есть"))


def _ig_find_today(w, h):
    """Ряд дат с сегодняшним днём на экране: (ряд, номер сегодня или None).
    Сегодня ниже края (на другом телефоне календарь выше или длиннее) —
    листаем календарь вниз."""
    seq, now = [], None
    for attempt in range(5):
        seq, now = _ig_today(ui.dump(retries=2, tolerant=True), w)
        if now is not None:
            break
        if not seq:
            # Чисел нет — календарь ещё открывается (живьём 31.10: «чисел в
            # календаре не видно» с первого же взгляда). Подождать.
            human.pause(1.2, 1.6)
            continue
        adb.shell(f"input swipe {w // 2} {int(h * 0.65)} {w // 2} {int(h * 0.4)} 500", check=False)
        human.pause(1.2, 1.5)
    if now is None:
        IG_PICKED["cal"] = _ig_describe(seq, now)
    return seq, now


def _ig_pick_range(days, w, h=2400):
    """В календаре Instagram выбрать `days` последних доступных дней.
    (первый, последний) день или None.

    Календарь — сплошной ряд дат: конец прошлого месяца, потом этот. Сегодня
    — ПОСЛЕДНЕЕ вхождение сегодняшнего числа; дата клетки — сегодня минус
    расстояние до неё. Последний доступный день — последняя нажимаемая
    клетка перед сегодня."""
    today = dt.date.today()
    picked = None
    for step in range(2 if days > 1 else 1):
        seq, now = _ig_find_today(w, h)
        if now is None:
            return None
        live = [i for i, (_, cell) in enumerate(seq[:now]) if cell is not None]
        if not live:
            IG_PICKED["cal"] = "перед сегодняшним нет ни одного нажимаемого дня; " + _ig_describe(seq)
            return None
        end = live[-1]
        start = end - (days - 1)
        first = today - dt.timedelta(days=now - start)
        last = today - dt.timedelta(days=now - end)
        if start not in live or seq[start][0] != first.day or seq[end][0] != last.day:
            IG_PICKED["cal"] = "ряд дат не сплошной; " + _ig_describe(seq)
            return None                                # ряд дат не сплошной — не трогаем
        ui.tap_node(seq[start if step == 0 else end][1])
        human.pause(1.0, 1.4)
        picked = (first, last)
    return picked


def _ig_pick_dates(first, last, w):
    """В календаре Instagram выбрать first..last (неделя, месяц). Конец ещё
    серый — последний доступный день. (первый, последний) или None.
    Календарь показывает прошлый месяц целиком (живьём 28.10 — с 31 авг.)."""
    today = dt.date.today()
    got = []
    for step, want in enumerate((first, last)):
        seq, now = _ig_today(ui.dump(retries=2, tolerant=True), w)
        if now is None:
            return None
        live = [i for i, (_, cell) in enumerate(seq[:now]) if cell is not None]
        idx = now - (today - want).days
        if step and live and idx > live[-1]:
            idx = live[-1]
        day = today - dt.timedelta(days=now - idx)
        if idx < 0 or idx not in live or seq[idx][0] != day.day or (got and day < got[0]):
            return None                                # не на экране или ряд не сплошной
        ui.tap_node(seq[idx][1])
        human.pause(1.0, 1.4)
        got.append(day)
    return tuple(got)


# Свой день в календаре Instagram (2026-12-07). Календарь листается назад
# месяцами, над каждым — заголовок «октября 2026»; дни старше 90 дней серые
# (живьём 07.12: с 8 сент.). Сегодняшнего числа на экране после листания нет,
# поэтому дата клетки — по заголовку месяца над ней, а не по счёту от сегодня.
IG_KEEP_DAYS = 90


def _ig_map(nodes, w):
    """Даты календаря Instagram на экране: [(дата, клетка или None — серая)]
    по порядку. Числа выше первого видимого заголовка (месяц уехал за край) —
    мимо: их месяц не узнать."""
    heads = []
    for n in nodes or []:
        label = _label(n)
        year = re.search(r"\b(20\d\d)\b", label) if _sized(n) and MONTH_HEAD.search(label) else None
        month = next((k for k, words in MONTH_WORDS.items() if re.search(words, label, re.I)), None) \
            if year else None
        if month:
            heads.append((n.bounds[3], int(year.group(1)), month))
    out = []
    for num, cell in _ig_days(nodes, w):
        node = cell
        top = None
        if node is None:
            # Серую клетку ищем по самому числу — для неё и нужна только дата.
            node = next((n for n in nodes or [] if _label(n) == str(num) and _sized(n)), None)
        y = node.bounds[1] if node is not None else None
        head = max((h for h in heads if y is not None and h[0] <= y), default=None)
        if head is None:
            continue
        try:
            out.append((dt.date(head[1], head[2], num), cell))
        except ValueError:
            continue
    return sorted(out, key=lambda p: p[0])


def _ig_pick_day(day, w, h):
    """Свой день в открытом календаре Instagram: листаем к его месяцу и жмём
    дважды — начало и конец периода (одно касание оставляет конец прежним).
    (день, день) или None."""
    for _ in range(2):
        hit, seen = None, []
        for _ in range(10):
            seen = _ig_map(ui.dump(retries=2, tolerant=True), w)
            here = next((c for d, c in seen if d == day), "нет")
            if here is None:
                IG_PICKED["cal"] = (f"{day:%d.%m.%Y} в календаре серое — Instagram показывает "
                                    f"статистику только за последние {IG_KEEP_DAYS} дней")
                return None
            if here != "нет":
                hit = here
                break
            if not seen:
                human.pause(1.2, 1.6)              # календарь ещё открывается
                continue
            # Нужный день раньше видимых — палец вниз (к прошлым месяцам).
            y1, y2 = (0.4, 0.75) if day < seen[0][0] else (0.75, 0.4)
            adb.shell(f"input swipe {w // 2} {int(h * y1)} {w // 2} {int(h * y2)} 500", check=False)
            human.pause(1.2, 1.6)
        if hit is None:
            IG_PICKED["cal"] = (f"{day:%d.%m.%Y} в календаре не нашёл; "
                                + (f"видно {seen[0][0]:%d.%m}–{seen[-1][0]:%d.%m}" if seen
                                   else "дат не видно"))
            return None
        ui.tap_node(hit)
        human.pause(1.0, 1.4)
    return day, day


def _ig_period_list(nodes):
    """Открытый список периодов Instagram: его пункты («7 days» … «Custom»)
    или []. Пока список открыт, в дереве только он — без страницы под ним."""
    items = [n for n in nodes or [] if _sized(n) and IG_DROP.search(_label(n))]
    return items if len(items) >= 3 else []


def _ig_calendar_open(nodes, w):
    """Открыт ли календарь своего периода: «Применить» или сетка чисел."""
    return (any(_label(n) in IG_APPLY for n in nodes or [])
            or len(_ig_days(nodes, w)) >= 14)


def _ig_open_calendar(w):
    """После касания «Свой период» дождаться календаря. True — открыт.

    Касание по пункту списка иногда теряется: список остаётся на экране, а
    программа искала числа календаря в нём и писала «чисел в календаре не
    видно» (живьём 12.11, первый телефон: с первого захода не вышло, со
    второго — тот же экран открылся сразу). Список ещё открыт — жмём пункт
    ещё раз."""
    for _ in range(3):
        end = time.monotonic() + 5
        nodes = []
        while time.monotonic() < end:
            nodes = ui.dump(retries=2, tolerant=True)
            if _ig_calendar_open(nodes, w):
                return True
            human.pause(0.8, 1.2)
        again = next((n for n in _ig_period_list(nodes) if IG_CUSTOM.search(_label(n))), None)
        if again is None:
            return False                               # ни списка, ни календаря
        ui.tap_node(_clickable_at(nodes, again))
        human.pause(1.5, 2)
    return _ig_calendar_open(ui.dump(retries=2, tolerant=True), w)


# Новый экран «Views» Instagram (живьём 08.12, второй телефон; приложение не
# обновлялось — экран сменили на стороне Instagram): слева кнопка «Last 7 days
# ▾», справа даты «Dec 1 - Dec 7», по центру «Views» и под ним «315,789».
# Кнопка открывает шторку: «Cancel · Dec 1 - Dec 7 · Update», готовые «Last
# 7/14/30/60 days» и календарь по месяцам («December 2026»), где дни —
# просто надписи. Старый выбор («Custom» в списке справа) там не находился,
# и в отчёт уходило «не нашёл выбор периода».
IG_NEW_CHIP = re.compile(r"^((last|последние|últimos)\s+\d+\s+\w+|custom|свой период|personalizado)$", re.I)
IG_UPDATE = ["Update", "Обновить", "Actualizar"]
IG_CANCEL = ["Cancel", "Отмена", "Cancelar"]


def _ig_new_chip(nodes, w, h):
    """Кнопка периода нового экрана «Views» — по месту, а не по подписи: слева
    в той же строке, где справа даты периода. Подпись бывает любой: «Last 7
    days», «Custom», «Previous month» (08.12: после выбора ноября)."""
    top = [n for n in nodes or [] if _sized(n) and h * 0.08 < n.bounds[1] < h * 0.25]
    dates = next((n for n in top if n.bounds[0] > w * 0.5 and _mbs_range_of(_label(n))), None)
    if dates is not None:
        chip = next((n for n in top if n.bounds[0] < w * 0.5 and _label(n) and not n.clickable
                     and abs(n.bounds[1] - dates.bounds[1]) < 40), None)
        if chip is not None:
            return chip
    return next((n for n in top if IG_NEW_CHIP.match(_label(n)) and n.bounds[0] < w * 0.5), None)


def _ig_new_shown(nodes, h, top, bottom):
    """Даты в строке между top и bottom (по y): «Dec 1 - Dec 7» -> (первый, последний)."""
    for n in nodes or []:
        if top <= n.bounds[1] <= bottom:
            span = _mbs_range_of(_label(n))
            if span:
                return span
    return None


def _ig_new_map(nodes, h, below):
    """Дни календаря в шторке: {дата: узел}. Дата — по заголовку месяца над
    числом («December 2026»)."""
    heads = []
    for n in nodes or []:
        label = _label(n)
        year = re.search(r"\b(20\d\d)\b", label) if MONTH_HEAD.search(label) else None
        month = next((k for k, words in MONTH_WORDS.items() if re.search(words, label, re.I)), None) \
            if year else None
        if month:
            heads.append((n.bounds[3], int(year.group(1)), month))
    out = {}
    for n in nodes or []:
        label = _label(n)
        if not re.fullmatch(r"\d{1,2}", label) or n.bounds[1] < below:
            continue
        head = max((hd for hd in heads if hd[0] <= n.bounds[1]), default=None)
        if head is None:
            # Выше первого видимого заголовка — предыдущий месяц: его
            # заголовок уехал за верх шторки (08.12: дни ноября над
            # «December 2026» без своего «November 2026»).
            first = min(heads, default=None)
            if first is None:
                continue
            year, month = (first[1], first[2] - 1) if first[2] > 1 else (first[1] - 1, 12)
            head = (0, year, month)
        try:
            out[dt.date(head[1], head[2], int(label))] = n
        except ValueError:
            pass
    return out


def _ig_new_pick(first, last, w, h):
    """В шторке нового экрана выбрать first..last (не меньше двух дней — один
    день Instagram здесь не даёт: после касания «Dec 3 -», и «Update» не
    срабатывает) и «Update». Проверка — по датам справа на экране.
    (True, "") или (False, почему)."""
    chip = _ig_new_chip(ui.dump(retries=2, tolerant=True), w, h)
    if chip is None:
        return False, "кнопки периода на экране нет"
    ui.tap_node(chip)
    upd, nodes = _mbs_wait(lambda n: _label(n) in IG_UPDATE, 8)
    if upd is None:
        return False, "шторка выбора дат не открылась"
    head_row = (upd.bounds[1] - 10, upd.bounds[3] + 10)
    below = max((n.bounds[3] for n in nodes if IG_NEW_CHIP.match(_label(n))
                 and n.bounds[1] > upd.bounds[3]), default=upd.bounds[3])

    def tap_day(day):
        for _ in range(12):
            got = _ig_new_map(ui.dump(retries=2, tolerant=True), h, below)
            if day in got:
                y = got[day].center[1]
                # У края списка число прячется под шапкой шторки или под
                # нижней кромкой — касание закрывало шторку (08.12, 30.11
                # после прокрутки). Сначала подтянуть к середине.
                if y < below + 200 or y > h * 0.88:
                    y1, y2 = (0.5, 0.65) if y < below + 200 else (0.65, 0.5)
                    adb.shell(f"input swipe {w // 2} {int(h * y1)} {w // 2} {int(h * y2)} 400",
                              check=False)
                    human.pause(1, 1.4)
                    continue
                ui.tap_node(got[day])
                human.pause(0.8, 1.2)
                return True
            if not got:
                return False
            # Месяцы сверху вниз: нужный день раньше видимых — палец вниз.
            y1, y2 = (0.45, 0.8) if day < min(got) else (0.8, 0.45)
            adb.shell(f"input swipe {w // 2} {int(h * y1)} {w // 2} {int(h * y2)} 500", check=False)
            human.pause(1, 1.4)
        return False

    for day in (first, last):
        if not tap_day(day):
            device.back()
            return False, f"в календаре нет {day:%d.%m.%Y}"
    def head():
        # Шапку ищем каждый раз заново: прокрутка разворачивает шторку, и
        # «Cancel · даты · Update» уезжают вверх (08.12, месяц).
        nodes = ui.dump(retries=2, tolerant=True) or []
        upd = next((n for n in nodes if _label(n) in IG_UPDATE), None)
        return _ig_new_shown(nodes, h, upd.bounds[1] - 10, upd.bounds[3] + 10) if upd else None

    shown = head()
    if shown != (first, last):
        device.back()
        return False, (f"в календаре встало {_span(*shown)}, а не {_span(first, last)}" if shown
                       else "не прочёл, какие даты встали в календаре")
    upd = next((n for n in ui.dump(retries=2, tolerant=True) or [] if _label(n) in IG_UPDATE), upd)
    ui.tap_node(upd)
    human.pause(4, 5)
    on_screen = None
    for _ in range(6):                     # экран перерисовывается не сразу (08.12, месяц)
        nodes = ui.dump(retries=2, tolerant=True) or []
        chip = _ig_new_chip(nodes, w, h)
        on_screen = _ig_new_shown(nodes, h, chip.bounds[1] - 30, chip.bounds[3] + 30) if chip else None
        if on_screen == (first, last):
            return True, ""
        human.pause(1.5, 2)
    return False, f"после «Update» на экране {_span(*on_screen) if on_screen else 'другие даты'}"


def _ig_new_period(days, chip, w, h):
    """Период на новом экране «Views». Пояснение или None (почему — в IG_PICKED).
    Один день — разностью двух периодов: (D-2…D) минус (D-2…D-1); просмотры
    по дням складываются, а числа Instagram здесь пишет целиком."""
    if not days:
        return ""
    if days == ALL_TIME:
        ui.tap_node(chip)
        upd, nodes = _mbs_wait(lambda n: _label(n) in IG_UPDATE, 8)
        presets = [(int(re.search(r"\d+", _label(n)).group()), n) for n in nodes or []
                   if IG_NEW_CHIP.match(_label(n)) and re.search(r"\d+", _label(n))
                   and upd is not None and n.bounds[1] > upd.bounds[3]]
        if not presets:
            device.back()
            IG_PICKED["why"] = "в шторке нет готовых периодов"
            return None
        most, node = max(presets, key=lambda p: p[0])
        ui.tap_node(node)
        human.pause(1, 1.5)
        ui.tap_node(upd)
        human.pause(4, 5)
        IG_PICKED["days"] = most
        return f"последние {most} дней — года статистика Instagram не показывает"
    yesterday = dt.date.today() - dt.timedelta(days=1)
    first, last = (yesterday - dt.timedelta(days=1), yesterday) if days == 2 else \
        report_span(days if days != 1 else "day")
    if first < last:
        ok, why = _ig_new_pick(first, last, w, h)
        if not ok:
            IG_PICKED["why"] = why
            return None
        IG_PICKED["span"] = (first, last)
        return ""
    # Один день.
    base = first - dt.timedelta(days=2)
    ok, why = _ig_new_pick(base, first - dt.timedelta(days=1), w, h)
    small = _full_views(_ig_wait_views(h)) if ok else None
    if ok and small is not None:
        ok, why = _ig_new_pick(base, first, w, h)
    big = _full_views(_ig_wait_views(h)) if ok else None
    if not ok or small is None or big is None or big < small:
        IG_PICKED["why"] = why or "числа за два соседних периода не прочлись"
        return None
    IG_PICKED["span"] = (first, first)
    IG_PICKED["day_views"] = _fmt_views(big - small)
    return (f"за {first:%d.%m}: {_fmt_views(big)} за {_span(base, first)} минус "
            f"{_fmt_views(small)} за {_span(base, first - dt.timedelta(days=1))} "
            "(один день Instagram здесь не выбирает)")


def _ig_period(days, w, h):
    """На «Статистике» Instagram выбрать период. Пояснение к снимку или None —
    не вышло. Без days — вернуть обычные 30 дней (выбор Instagram помнит)."""
    nodes = ui.dump(retries=2, tolerant=True)
    chip = _ig_new_chip(nodes, w, h)
    if chip is not None:
        return _ig_new_period(days, chip, w, h)
    drop = next((n for n in nodes or [] if IG_DROP.search(_label(n))
                 and h * 0.1 < n.bounds[1] < h * 0.35 and n.bounds[0] > w * 0.25), None)
    if drop is None:
        IG_PICKED["why"] = "не нашёл выбор периода"
        return None
    if not days and IG_MONTH.search(_label(drop)):
        return "последние 30 дней"
    for _ in range(3):                                 # и это касание теряется так же
        ui.tap_node(_clickable_at(nodes, drop))
        human.pause(1.5, 2)
        nodes = ui.dump(retries=2, tolerant=True)
        # Повторяем, только если страница осталась как была: сам выбор
        # периода на прежнем месте, а списка нет. По открытому списку второе
        # касание в то же место выбрало бы случайный пункт.
        still = any(n.bounds == drop.bounds and _label(n) == _label(drop) for n in nodes or [])
        if not still or _ig_period_list(nodes):
            break
    if days == ALL_TIME:
        # Готовые периоды («7 дней», «30», «90») — берём самый длинный.
        presets = [(int(re.search(r"\d+", _label(n)).group()), n) for n in nodes or []
                   if IG_DROP.search(_label(n)) and not IG_CUSTOM.search(_label(n))
                   and re.search(r"\d+", _label(n)) and n.bounds[1] > drop.bounds[3]]
        if not presets:
            device.back()
            human.pause(1, 1.5)
            return None
        most, node = max(presets, key=lambda p: p[0])
        ui.tap_node(_clickable_at(nodes, node))
        human.pause(5, 6)
        IG_PICKED["days"] = most
        return f"последние {most} дней — года статистика Instagram не показывает"
    want = IG_CUSTOM if days else IG_MONTH
    option = next((n for n in nodes or [] if want.search(_label(n))
                   and n.bounds[1] > drop.bounds[3]), None)
    if option is None:
        seen = ", ".join(f"«{s}»" for s in _seen_buttons(nodes, 10 ** 6, limit=5))
        IG_PICKED["why"] = "в списке периодов нет своего диапазона" + (f" ({seen})" if seen else "")
        device.back()
        human.pause(1, 1.5)
        return None
    ui.tap_node(_clickable_at(nodes, option))
    human.pause(2, 2.5)
    if not days:
        human.pause(2, 3)
        return "последние 30 дней"
    if not _ig_open_calendar(w):
        IG_PICKED["why"] = "календарь своего периода не открылся"
        if _ig_period_list(ui.dump(retries=2, tolerant=True)):
            device.back()                              # список закрыть, ничего не выбрав
            human.pause(1, 1.5)
        return None
    span = _ig_pick_day(custom_day(days), w, h) if custom_day(days) \
        else _ig_pick_dates(*report_span(days), w) if days in ("week", "month") \
        else _ig_pick_range(days, w, h)
    apply = next((n for n in ui.dump(retries=2, tolerant=True) or []
                  if _label(n) in IG_APPLY and n.clickable), None)
    if span is None or apply is None:
        # Что именно было в календаре — чтобы по одной строке бота с другого
        # телефона было видно, что чинить (30.10, английский Instagram).
        cal = IG_PICKED.get("cal", "")
        IG_PICKED["why"] = (("в календаре не выбрались даты" + (f": {cal}" if cal else ""))
                            if span is None else "нет кнопки «Применить»")
        device.back()                                  # закрыть календарь, ничего не применяя
        human.pause(1, 1.5)
        return None
    ui.tap_node(apply)
    human.pause(5, 6)
    IG_PICKED["span"] = span
    return f"за {_span(*span)}"


IG_PICKED = {}          # какие дни выбраны в последний раз: {"span": (первый, последний)}


def _ig_shown(w, h):
    """Какой период Instagram показывает сейчас: «30 дней», «свой период» или ""."""
    nodes = ui.dump(retries=2, tolerant=True)
    drop = next((n for n in nodes or [] if IG_DROP.search(_label(n))
                 and h * 0.1 < n.bounds[1] < h * 0.35 and n.bounds[0] > w * 0.25), None)
    if drop is None:
        return ""
    label = _label(drop)
    if IG_CUSTOM.search(label):
        return "свой период"
    m = re.search(r"\d+", label)
    return f"{m.group()} дней" if m else label


def _ig_open_settings(w, h):
    """Дождаться настроек: обновление профиля иногда перехватывает касание ☰."""
    for attempt in range(4):
        if abort.requested():
            return False
        nodes = ui.dump(retries=2, tolerant=True)
        if any(_sized(n) and _label(n) in IG_SETTINGS and n.bounds[1] < h * 0.18 for n in nodes):
            return True
        if attempt == 3:
            break
        menu = [n for n in nodes if n.clickable and _sized(n)
                and 0 < n.bounds[1] < h * 0.12 and n.bounds[0] > w * 0.82]
        if menu:
            ui.tap_node(max(menu, key=lambda n: n.bounds[0]))
        human.pause(2, 2.5)
    return False


def _ig_wait_views(h, wait=25.0):
    """Дождаться числа под «Просмотры» на «Обзоре» статистики: оно или "".

    После смены периода страница перерисовывается: сперва серые заглушки, и
    держатся они дольше прежней паузы в 5–6 секунд. Живьём 12.11 (первый
    телефон, неделя): в альбом ушёл снимок одних заглушек, а в чат — «числа
    нет». Снимать можно, когда число уже на экране."""
    end = time.monotonic() + wait
    while True:
        views = _ig_views(ui.dump(retries=2, tolerant=True), h)
        if views or time.monotonic() > end or abort.requested():
            return views
        human.pause(1.5, 2)


def _shot_instagram(folder, w, h, days=None):
    """«Статистика · Обзор» Instagram (как «Estadísticas · Resumen» у человека)."""
    if not _ig_open_settings(w, h):
        _fallback(folder, "instagram", "меню ☰ не открылось — снят профиль")
        return _snap(folder, "instagram")
    entry, nodes = _find_scrolling(IG_ENTRY, w, h)
    if entry is None:
        device.back()
        _fallback(folder, "instagram", "в настройках нет «Статистики» — снят профиль")
        return _snap(folder, "instagram")                    # хотя бы профиль
    ui.tap_node(_row(nodes, entry))
    human.pause(4, 5)
    backs = 2                                                # к настройкам и к профилю
    nodes = ui.dump(retries=2, tolerant=True)
    insights = (entry.text or entry.desc).strip() in IG_INSIGHTS_TITLE
    if not insights:
        # Панель. Первый раз поверх неё шторка «Посмотрите статистику…» с
        # «Продолжить» — закрываем «назад», ничего не принимая. Ссылку
        # «Выключить статистику» не трогаем никогда.
        if any((n.text or n.desc).strip() in IG_SHEET_OK and n.clickable for n in nodes):
            device.back()
            human.pause(1.2, 1.6)
            nodes = ui.dump(retries=2, tolerant=True)
        def views_row(n):
            return (n.text or n.desc).strip() in IG_VIEWS and h * 0.15 < n.bounds[1] < h * 0.6

        views = next((n for n in nodes or [] if views_row(n)), None)
        if views is None:
            # Строки «Insights» панели приходят с сервера — 08.12 на Русораме
            # через 5 с их ещё не было («статистика не открылась»). Ждём.
            views, nodes = _mbs_wait(views_row, 15)
        if views is not None:
            ui.tap_node(views)
            human.pause(6, 7)
            backs = 3
            insights = True
    if insights:
        IG_PICKED.clear()
        note = _ig_period(days, w, h)
        if note is None and days:
            # Не выбралось — так и скажем, и за что число на самом деле
            # (2026-10-30: «Instagram — 79 935» пришло как будто за вчера, а
            # было за 30 дней).
            why, shown = IG_PICKED.get("why", ""), _ig_shown(w, h)
            IG_PICKED["shown"] = shown
            note = (f"за {period_word(days)} выбрать не вышло" + (f" ({why})" if why else "")
                    + f" — показано: {shown or 'обычный период'}")
        elif note is None:
            note = ""
        elif days == 1 and IG_PICKED.get("span"):
            # Вчера ещё серое — выбран последний доступный день, он раньше.
            first, last = IG_PICKED["span"]
            note = _day_note(folder, "instagram", last if first == last else None,
                             _span(first, last), "вчерашний день Instagram ещё не открыл")
        elif (days in ("week", "month") or custom_day(days)) and IG_PICKED.get("span"):
            note = _range_note(folder, "instagram", report_span(days), IG_PICKED["span"],
                               "последний день Instagram ещё не открыл")
        _note(folder, "instagram", note)
    else:
        _fallback(folder, "instagram", "статистика не открылась — снята панель")
    views = _ig_wait_views(h) if insights else ""
    path = _snap(folder, "instagram")
    if path and insights:
        span = IG_PICKED.get("span")
        when = _span(*span) if span else ""
        if days == ALL_TIME and IG_PICKED.get("days"):
            # За год — самый длинный период Instagram (90 дней): так и в клетке.
            when = f"{IG_PICKED['days']} дней"
            if IG_PICKED["days"] < 365:
                _note(folder, "instagram_how", "года Instagram не показывает")
        elif not span and days:
            why = IG_PICKED.get("why", "")
            when = (f"{IG_PICKED.get('shown') or 'обычный период'}, а не {period_word(days)}"
                    + (f": {why}" if why else ""))
        views = _ig_views(ui.dump(retries=2, tolerant=True), h) or views
        if IG_PICKED.get("day_views"):
            # Один день на новом экране — разность двух периодов (см.
            # `_ig_new_period`); на экране — число за три дня, не за день.
            views = IG_PICKED["day_views"]
            _note(folder, "instagram_how", "день — разность двух периодов: Instagram один день не выбирает")
        _views_note(folder, "instagram", views, when)
        if not views:
            _note(folder, "instagram", (_notes_in(folder).get("instagram") or "статистика")
                  + " — Instagram не догрузил числа, на снимке заглушки")
    for _ in range(backs):
        device.back()
        human.pause(0.8, 1.2)
    return path


# ------------------------------------------------------------- Facebook
#
# «Настрой сбор статы с фейсбука» (2026-11-04). Снято живьём на втором
# телефоне: профиль Dan Morris ЛИЧНЫЙ, без профессионального режима — у него
# нет ни «Профессиональной панели», ни статистики аккаунта за период (в меню
# только «Upgrades → Public presence», то есть предложение его включить).
# Meta Business Suite на телефоне стоит, но не залогинен и показывает только
# Страницы. Что есть у личного профиля:
# - вкладка «Reels» профиля: под каждой плиткой «Reel number 1, 246 plays» —
#   просмотры рилса за всё время (это плитки);
# - у своего рилса «View insights» → «Post details»: Views 246, Interactions,
#   Reactions, Comments, Shares, Saves — это снимок статистики.
# Числа за период («за вчера», неделю, месяц) Facebook личному профилю не
# показывает, поэтому они считаются по снимкам: сумма просмотров рилсов
# сейчас минус та, что была на начало периода (сдвиг новых рилсов —
# views_gain). Какие именно часы вышли, пишется в скобках.

FB_INSIGHTS = ["View insights", "Посмотреть статистику", "Статистика", "Ver estadísticas"]
FB_DETAILS = re.compile(r"^(views|просмотры|visualizaciones|reproducciones),\s*(.+)$", re.I)


def _fb_tiles(nodes, h):
    """Плитки рилсов профиля над нижней панелью, по порядку (первая — свежая)."""
    pat = re.compile(NETS["facebook"]["tile_re"], re.I)
    bar = [n.bounds[1] for n in nodes or [] if re.search(r", tab \d+ of \d+|вкладка \d+ из", n.desc or "")]
    top = min(bar) if bar else h * 0.9
    tiles = [n for n in nodes or [] if n.clickable and _sized(n) and pat.search(n.desc or "")
             and _center(n)[1] < top - 40]
    return _reading_order(tiles)


def _fb_wait(test, wait=10.0):
    """Дерево, в котором нашёлся узел test(n), и сам узел — или (дерево, None)."""
    end = time.monotonic() + wait
    nodes = []
    while True:
        nodes = ui.dump(retries=1, tolerant=True)
        node = next((n for n in nodes or [] if _sized(n) and test(n)), None)
        if node is not None or time.monotonic() > end:
            return nodes, node
        time.sleep(0.8)


def _fb_cutoff(days, now):
    """С какого снимка считать прибавку: время, не позже которого он снят.
    None — периода нет (всё время, «как в приложении»)."""
    if days in (1, 2):
        return now - (days * 24 - 4) * 3600              # снимок вчерашнего (позавчерашнего) отчёта
    if days in ("week", "month"):
        first, _ = report_span(days, dt.date.fromtimestamp(now))
        clock = dt.datetime.fromtimestamp(now).time()
        return time.mktime(dt.datetime.combine(first, clock).timetuple()) + 2 * 3600
    return None


def _fb_period(videos, days, now=None):
    """Просмотры рилсов Facebook за период по снимкам: (число, за что) или ("", "")."""
    now = now or time.time()
    if custom_day(days):
        return "", ""                    # за свой день — только подсказка графика панели
    cur = [int(v["views"]) for v in videos or [] if isinstance(v.get("views"), int)]
    if not cur:
        return "", ""
    total = _fmt(sum(cur))
    cutoff = _fb_cutoff(days, now)
    if cutoff is None:
        return total, "всё время, сумма по рилсам"
    with jobs.connect() as con:
        _table(con)
        before = _snapshot(con, "facebook", before=cutoff)
        hint = _posted(con, "facebook", before["at"]) if before else 0
    if not before or not before["videos"]:
        return total, "всё время; за период посчитаю со следующего снимка"
    gain, _ = views_gain(cur, [v["views"] for v in before["videos"]], hint)
    if gain is None:
        return total, "всё время: с прошлым снимком рилсы не сопоставились"
    return _fmt(gain), (f"{dt.datetime.fromtimestamp(before['at']):%d.%m %H:%M} – "
                        f"{dt.datetime.fromtimestamp(now):%d.%m %H:%M}")


# Профессиональный режим (включён пользователем 2026-11-04): на профиле
# кнопка «Dashboard» → «Creator Dashboard» (первый раз поверх — шторка
# «Welcome to the new Creator Dashboard» с «Start with challenges» / «Explore
# on your own»: закрываем «назад», ничего не выбирая) → вкладка «Analytics,
# 1 of 4». Там «Views» за период и график по дням; период — «Select date
# range»: Today · Last 7 / 14 / 28 / 90 days (каждый кончается вчера, своего
# диапазона нет). Над графиком подпись выбранной точки «Nov 3, 0» — день и
# число, по умолчанию последний, то есть вчера. Считает Facebook только с
# включения режима: просмотры рилса до него сюда не попали.
FB_DASHBOARD = ["Dashboard", "Панель", "Профессиональная панель", "Panel"]
FB_ANALYTICS_TAB = re.compile(r"^(analytics|аналитика|estadísticas|análisis), 1 (of|из|de) \d", re.I)
FB_RANGE_BTN = ["Select date range", "Выбрать диапазон дат", "Seleccionar intervalo de fechas"]
FB_RANGES = {7: r"^(last 7 days|последние 7 дней|últimos 7 días),", 28: r"^(last 28 days|последние 28 дней|últimos 28 días),",
             90: r"^(last 90 days|последние 90 дней|últimos 90 días),"}
# Подсказка графика: «Nov 11, 7»; бывает и с годом — «Nov 18, 2026, 24» / «Nov 18, 2026: 24».
FB_POINT = re.compile(r"^([A-Za-zА-Яа-яéñ.]+\s+\d{1,2}|\d{1,2}\s+[A-Za-zА-Яа-яéñ.]+)(?:,?\s*20\d\d)?\s*[,:]\s*([\d.,]+\s*[KMКМ]?)$")
FB_ASK = ("Это снимок аналитики Facebook. Над графиком просмотров всплыла подсказка: дата и число "
          "просмотров за этот день. Ответь ТОЛЬКО JSON: {\"день\": число, \"месяц\": номер месяца "
          "1-12, \"просмотры\": \"число как на экране\"}. Подсказки на снимке нет — {}.")
FB_PACKAGE = "com.facebook.katana"
FB_TIP = {"shot": None}          # снимок с подсказкой последнего удержания — в отчёт
FB_SPAN = re.compile(r",\s*(.+?\d{1,2})\s*[-–]\s*(.+?\d{1,2})$")
# У Страницы (первый телефон, 12.11) кнопки «Dashboard» в профиле нет — панель
# стоит вкладкой нижней панели: «Creator Dashboard, tab 2 of 5».
FB_DASH_TAB = re.compile(r"^((creator|professional) )?dashboard, tab \d|"
                         r"^(панель|профессиональная панель|panel)[^,]*, (вкладка|pestaña) \d", re.I)
# График «Total views» — один узел с описанием «Total views, November 5 to
# November 11. Ranges from 7 to 132…». Под ним — подписи дней оси.
FB_CHART = re.compile(r"^(total views|всего просмотров|visualizaciones totales|total de visualizaciones),", re.I)
FB_AXIS_DAY = re.compile(r"^([^\W\d_]{3,}\.?\s+\d{1,2}|\d{1,2}\s+[^\W\d_]{3,}\.?)$")


def _fb_chart(nodes, w, h):
    """Рамка графика просмотров (x1, y1, x2, y2) или None — график не
    дорисован. По описанию узла; нет его — по ряду подписей дней под ним
    (не меньше двух: одна — это подсказка устаревшего графика из одной
    точки, см. `_fb_refresh`)."""
    box = next((n.bounds for n in nodes or [] if _sized(n) and FB_CHART.match(_label(n))
                and n.bounds[2] - n.bounds[0] > w * 0.6 and n.bounds[3] - n.bounds[1] > h * 0.08), None)
    if box is not None:
        return tuple(box)
    days = [n for n in nodes or [] if _sized(n) and FB_AXIS_DAY.match(_label(n))
            and _day_of(_label(n)) and h * 0.25 < n.bounds[1] < h * 0.7]
    for row in days:
        same = {n.bounds[0] for n in days if abs(n.bounds[1] - row.bounds[1]) < 8}
        if len(same) >= 2:
            top = row.bounds[1]
            return int(w * 0.05), top - int(h * 0.17), w - int(w * 0.03), top
    return None


def _fb_refresh(w, h, wait=10.0):
    """Протянуть «Analytics» вниз и дождаться графика. Дерево после.

    Панель открывается с тем, что запомнила: живьём 12.11 на втором телефоне
    она показывала график из одной точки «Nov 5, 129» и за 38 секунд сама не
    обновилась. Протяжка вниз — и через 2 секунды график до вчерашнего дня."""
    adb.shell(f"input swipe {w // 2} {int(h * 0.35)} {w // 2} {int(h * 0.8)} 400", check=False)
    end = time.monotonic() + wait
    nodes = []
    while time.monotonic() < end:
        human.pause(1.5, 2)
        nodes = ui.dump(retries=2, tolerant=True)
        if _fb_chart(nodes, w, h) is not None:
            break
    return nodes


def _fb_point(tree):
    """Подсказка графика в дереве: совпадение FB_POINT или None. «Nov 18,
    2026» без числа — это дата с годом, а не «2026 просмотров»."""
    return next((m for m in (FB_POINT.match((n.desc or "").strip()) for n in tree or [])
                 if m and not re.fullmatch(r"20\d\d", m.group(2).strip())), None)


# Свой день (2026-12-07): период панели, в который он входит (7, 28 или 90
# дней), и палец по графику к нему — как в YouTube Studio (`_walk_chart`).
FB_DAY_SPANS = (7, 28, 90)
# Пункт списка периодов: «Last 30 days, Nov 8 - Dec 7». Числа дней в коде не
# зашиты (08.12: Facebook сменил «28 дней» на «30 дней», и неделя во вторник
# не нашла своего пункта — в отчёт ушло «нет»): берётся наименьший пункт,
# чьи даты покрывают нужные дни.
FB_OPTION = re.compile(r"^(?:last|последние|últimos)\s+(\d+)\s+(?:days?|дн\w*|días?)\s*,"
                       r"\s*(.+?)\s*[-–]\s*(.+?)\s*$", re.I)
FB_SEL = {"days": None, "last": None}       # что выбрано на панели сейчас


def _fb_options(nodes):
    """Пункты открытого списка периодов: [(узел, дней, первый, последний)]."""
    out = []
    for n in nodes or []:
        m = FB_OPTION.match((n.desc or "").strip()) if n.clickable else None
        if m:
            first, last = _day_of(m.group(2)), _day_of(m.group(3))
            if first and last:
                out.append((n, int(m.group(1)), first, last))
    return out


def _fb_choose_range(rng, cover):
    """Открыть список периодов и выбрать наименьший, что покрывает дни cover
    (первый, последний). (подпись выбранного, "") или ("", почему нет)."""
    ui.tap_node(rng)
    human.pause(1.5, 2)
    opts = _fb_options(ui.dump(retries=2, tolerant=True))
    good = [o for o in opts if o[2] <= cover[0] and o[3] >= cover[1]]
    if not good:
        device.back()                                  # список закрыть, ничего не выбрав
        human.pause(1, 1.5)
        if not opts:
            return "", "список периодов Facebook не открылся"
        newest = max(o[3] for o in opts)
        if newest < cover[1]:
            # Список устарел (живьём 12.11: «Last 7 days, Oct 30 - Nov 5»
            # при вчерашнем 11.11) — его пункты показали бы старый график.
            return "", f"список периодов Facebook устарел: кончается {newest:%d.%m}"
        seen = ", ".join(f"{o[1]} дн. {o[2]:%d.%m}–{o[3]:%d.%m}" for o in opts)
        return "", f"ни один период Facebook не захватывает {_span(*cover)} (есть: {seen})"
    node, days, first, last = min(good, key=lambda o: o[1])
    ui.tap_node(node)
    human.pause(4, 5)
    # Facebook 589 (07.12) после выбора шторку «Date ranges» не закрывает:
    # график под ней, касания по «графику» шли в шторку. Список ещё на
    # экране — закрыть.
    if _fb_options(ui.dump(retries=2, tolerant=True)):
        device.back()
        human.pause(1.5, 2)
    FB_SEL.update(days=days, last=last)
    return node.desc.strip(), ""


def _fb_span_for(oldest):
    """Период панели Facebook (7, 28 или 90 дней), в который входит `oldest`."""
    gap = (dt.date.today() - oldest).days
    return next((n for n in FB_DAY_SPANS if gap <= n), FB_DAY_SPANS[-1])


def _fb_chart_ctx(oldest, w, h):
    """График панели (на нём уже выбран период с днём `oldest`): (x вчера,
    шаг, левая граница, правая, read) или None — графика нет."""
    # График большого периода дорисовывается не сразу (07.12: «90 дней» —
    # «графика нет» при одном взгляде сразу после выбора).
    box, end = None, time.monotonic() + 12
    while box is None and time.monotonic() < end:
        box = _fb_chart(ui.dump(retries=2, tolerant=True), w, h)
        if box is None:
            human.pause(1.5, 2)
    if box is None:
        return None
    span = FB_SEL.get("days") or _fb_span_for(oldest)
    inset = max(30, (box[2] - box[0]) // 30)           # последняя точка — на шаг внутрь (`_fb_last_day`)
    first, last = box[0] + inset, box[2] - inset
    pitch = (last - first) / max(span - 1, 1)
    y = (box[1] + box[3]) // 2

    def read(x):
        adb.tap(x, y)
        human.pause(1, 1.4)
        point = _fb_point(ui.dump(retries=2, tolerant=True))
        if point is not None:
            FB_TIP["shot"] = None     # прежний снимок удержания — за другой день
            return _day_of(point.group(1)), _num(point.group(2))
        got = _hold_tip(x, y, FB_PACKAGE, os.path.join(tempfile.gettempdir(), "pa_fb_tip.png"),
                        FB_ASK, "Facebook")
        if got is None:
            return None
        FB_TIP["shot"] = got[2]
        return got[0], got[1]

    return last, pitch, box[0] + 2, box[2] - 2, read


def _fb_x_of(day, last, pitch):
    """Где на графике день по расчёту: последняя точка — последний день
    выбранного периода (вчера, если он не известен)."""
    end = FB_SEL.get("last") or dt.date.today() - dt.timedelta(days=1)
    return last - int(round((end - day).days * pitch))


def _fb_pick_day(day, w, h):
    """Подсказка графика панели за `day`: (дата, просмотры) или None. Снимок
    с подсказкой, если её пришлось держать пальцем, — в FB_TIP["shot"]."""
    FB_TIP["shot"] = None
    ctx = _fb_chart_ctx(day, w, h)
    if ctx is None:
        return None
    last, pitch, lo, hi, read = ctx
    return _walk_chart(day, _fb_x_of(day, last, pitch), pitch, lo, hi, read)


def _fb_sum(first, last_day, w, h):
    """Просмотры Facebook с `first` по `last_day` суммой дневных подсказок
    графика: (сумма, "") или (None, почему)."""
    FB_TIP["shot"] = None
    ctx = _fb_chart_ctx(first, w, h)
    if ctx is None:
        return None, "графика просмотров на панели нет"
    last, pitch, lo, hi, read = ctx
    total, why = _chart_sum(first, last_day, _fb_x_of(first, last, pitch), pitch, lo, hi, read)
    FB_TIP["shot"] = None             # в альбом — сам график, а не подсказка одного дня
    return total, why


def _fb_last_day(w, h):
    """Последний день графика: касание у правого края вызывает подсказку
    «Nov 11, 7». (день, число, дерево) — день None, если подсказки нет.

    Последняя точка — вчера. Если нет — панель ещё показывает старое:
    обновить и посмотреть ещё раз."""
    yesterday = dt.date.today() - dt.timedelta(days=1)
    day, value, nodes = None, "", []
    FB_TIP["shot"] = None

    for attempt in range(2):
        nodes = ui.dump(retries=2, tolerant=True)
        box = _fb_chart(nodes, w, h)
        point = None
        if box is not None:
            # Живьём 13.11: касание у самого края (x2 - 4) подсказку не
            # вызывало — последняя точка нарисована на шаг левее, — и
            # читалась ОСТАВШАЯСЯ подсказка от прошлого касания («Nov 10, 0»
            # вместо «Nov 12, 9»). Касаемся на шаг дня внутрь. Подсказка ещё и
            # переключается: второе касание по той же точке её прячет, —
            # поэтому не появилась — касаемся ещё раз.
            x = box[2] - max(30, (box[2] - box[0]) // 30)
            for _ in range(2):
                adb.tap(x, (box[1] + box[3]) // 2)
                human.pause(1, 1.4)
                nodes = ui.dump(retries=2, tolerant=True)
                point = _fb_point(nodes)
                if point is not None:
                    break
        else:
            point = _fb_point(nodes)
        if point is not None:
            day, value = _day_of(point.group(1)), _num(point.group(2))
        elif box is not None:
            # 19.11 на втором телефоне: касание подсказку не вызвало, и в отчёт
            # ушла оценка по снимкам рилсов. Подсказка видна, пока палец лежит.
            got = _hold_tip(x, (box[1] + box[3]) // 2, FB_PACKAGE,
                            os.path.join(tempfile.gettempdir(), "pa_fb_tip.png"), FB_ASK, "Facebook")
            if got is not None:
                day, value, FB_TIP["shot"] = got
        if (day is not None and day >= yesterday) or attempt:
            break
        _fb_refresh(w, h)
    return day, value, nodes


def _fb_dashboard(folder, w, h, days):
    """Аналитика профессиональной панели: путь к снимку или None (режима нет
    или не открылась — тогда снимаем по-старому статистику рилса)."""
    button = None
    for k in range(3):
        nodes = ui.dump(retries=2, tolerant=True)
        button = next((n for n in nodes or [] if n.clickable and _label(n) in FB_DASHBOARD
                       and _center(n)[1] < h * 0.9), None) \
            or next((n for n in nodes or [] if n.clickable and FB_DASH_TAB.match((n.desc or "").strip())), None)
        if button is not None or k == 2:
            break
        # Профиль прокручен (после плиток) — кнопка выше края. Вниз, к шапке.
        adb.shell(f"input swipe {w // 2} {int(h * 0.3)} {w // 2} {int(h * 0.85)} 300", check=False)
        human.pause(1, 1.4)
    if button is None:
        return None
    ui.tap_node(button)
    backs = 1
    nodes, tab = _fb_wait(lambda n: n.clickable and bool(FB_ANALYTICS_TAB.match((n.desc or "").strip())), 10)
    if tab is None and any(_label(n) in ("Explore on your own", "Start with challenges") for n in nodes or []):
        device.back()                                     # шторка приветствия — без выбора
        human.pause(1.5, 2)
        nodes, tab = _fb_wait(lambda n: n.clickable and bool(FB_ANALYTICS_TAB.match((n.desc or "").strip())), 8)
    if tab is None:
        _note(folder, "facebook", "панель открылась, а вкладки «Analytics» не нашёл")
        device.back()
        return None
    ui.tap_node(tab)
    backs = 2
    nodes, rng = _fb_wait(lambda n: n.clickable and _label(n) in FB_RANGE_BTN, 12)
    _fb_refresh(w, h)                                    # панель открывается со старым
    yesterday = dt.date.today() - dt.timedelta(days=1)
    # За вчера период не выбираем: последний день есть на графике при любом
    # периоде, а список периодов бывает устаревшим — живьём 12.11 в нём
    # стояло «Today, Nov 6» и «Last 7 days, Oct 30 - Nov 5», и выбранные из
    # него «7 дней» показывали график из одной точки за 5 ноября. Её
    # программа и выдавала «за вчера» с пометкой «данные ещё не показаны».
    day = custom_day(days)
    # Неделя и месяц — период панели, в который входят ВСЕ их дни (2026-12-07):
    # число потом — суммой дневных подсказок ровно за эти дни (`_fb_sum`).
    asked = report_span(days) if days in ("week", "month") else None
    want = {2: 7, ALL_TIME: 90}.get(days) or (
        _fb_span_for(asked[0]) if asked else _fb_span_for(day) if day else None)
    picked, stale = "", ""
    FB_SEL.update(days=None, last=None)
    cover = asked or ((day, day) if day else None)
    if cover is not None:
        if rng is not None:
            picked, stale = _fb_choose_range(rng, cover)
        else:
            stale = "кнопки выбора периода на панели нет"
    elif rng is not None and want:
        ui.tap_node(rng)
        human.pause(1.5, 2)
        opt = next((n for n in ui.dump(retries=2, tolerant=True) or []
                    if n.clickable and re.match(FB_RANGES[want], (n.desc or "").strip(), re.I)), None)
        ends = FB_SPAN.search(opt.desc.strip()) if opt is not None else None
        last = _day_of(ends.group(2)) if ends else None
        if opt is not None and (last is None or last >= yesterday):
            picked = opt.desc.strip()
            ui.tap_node(opt)
            human.pause(4, 5)
            # Facebook 589 (07.12) после выбора шторку «Date ranges» не
            # закрывает: график под ней, касания по «графику» шли в шторку,
            # и свой день не находился. Список ещё на экране — закрыть.
            if any(n.clickable and re.match(FB_RANGES[want], (n.desc or "").strip(), re.I)
                   for n in ui.dump(retries=2, tolerant=True) or []):
                device.back()
                human.pause(1.5, 2)
        else:
            if last is not None:
                stale = f"список периодов Facebook устарел: кончается {last:%d.%m}"
            device.back()                                  # список закрыть, ничего не выбрав
            human.pause(1, 1.5)
    tip = _fb_pick_day(day, w, h) if day else None
    summed, sum_why = _fb_sum(*asked, w, h) if asked else (None, "")
    if day:
        shown, nodes = "", ui.dump(retries=2, tolerant=True)
    else:
        day, shown, nodes = _fb_last_day(w, h) if days == 1 else (None, "", ui.dump(retries=2, tolerant=True))
    path = None
    if (days == 1 or tip) and FB_TIP["shot"] and os.path.isfile(FB_TIP["shot"]):
        # Снимок, на котором видна подсказка с числом за день, — нагляднее.
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "facebook.png")
        shutil.copyfile(FB_TIP["shot"], path)
    path = path or _snap(folder, "facebook")
    total = next((n for n in nodes or [] if _sized(n) and _label(n) == "Views"
                  and n.selected), None)
    # Facebook 589 (07.12): выбранная «Views» — вся карточка, и число («1.1M»)
    # лежит ВНУТРИ неё, а не под подписью; без этого брался запасной расчёт.
    value = None
    if total is not None:
        x1, y1, x2, y2 = total.bounds
        value = next((n for n in nodes if n is not total and NUMBER.match((n.text or "").strip())
                      and not (n.text or "").strip().endswith("%")
                      and x1 <= n.bounds[0] and n.bounds[2] <= x2 and y1 <= n.bounds[1] and n.bounds[3] <= y2),
                     None) or _value_below(nodes, total, dy=60)
    span = FB_SPAN.search(picked)
    views, when = "", ""
    if days == 1:
        why = _day_over(shown, value)
        if why:
            _note(folder, "facebook_miss", why)
            was = _notes_in(folder).get("facebook_source") or ""
            _note(folder, "facebook_source", f"{was}; за день {why}" if was else why)
            shown = ""
        # Facebook может показывать данные с задержкой. Сохраняем настоящий
        # день точки, не заменяя его незаметно прибавкой по плиткам профиля.
        if day is not None and day <= yesterday and shown:
            views, when = shown, f"{day:%d.%m}"
            _note(folder, "facebook_end", day.isoformat())
            _note(folder, "facebook_source", "данные за вчера ещё не показаны"
                  if day < yesterday else "")
    elif asked and summed is not None:
        # Ровно прошлая неделя / прошлый месяц, полным числом (2026-12-07).
        views, when = _fmt_views(summed), _span(*asked)
        _note(folder, "facebook_how", "сумма дневных чисел графика")
    elif asked:
        stale = (stale + "; " if stale else "") + f"за {_span(*asked)} выбрать не вышло — {sum_why}"
    elif days == ALL_TIME and value is not None and span:
        first, last = _day_of(span.group(1)), _day_of(span.group(2))
        # Число самого Facebook за его период, с его датами (2026-12-01: вместо
        # прикидки по рилсам — «81 за неделю»). Неделя — его «7 дней» по вчера,
        # она и есть наша неделя. Календарного месяца у Facebook нет совсем:
        # за месяц — его «28 дней», даты в клетке это и говорят.
        views, when = _num(value.text), _span(first, last) if first and last else picked
        if days == ALL_TIME and first and last:
            when = f"{(last - first).days + 1} дней"          # его 90 дней — «90 дн.» в клетке
            _note(folder, "facebook_how", "года Facebook не показывает")
        if days == "month" and first and last and (first, last) != report_span(days):
            _note(folder, "facebook_how", "календарного месяца у Facebook нет — его последние 28 дней")
    elif custom_day(days):
        if tip:
            views, when = tip[1], f"{day:%d.%m}"
            _note(folder, "facebook_end", day.isoformat())
        else:
            stale = (stale + "; " if stale else "") + \
                f"за {day:%d.%m.%Y} выбрать не вышло — " + (WALK["why"] or "подсказка на графике не встала на этот день")
    elif not days and value is not None:
        views, when = _num(value.text), "последние 28 дней"
    if views:
        _views_note(folder, "facebook", views, when)
        if days != 1:
            _note(folder, "facebook_source", "")
    _note(folder, "facebook", "Creator Dashboard · Analytics"
          + (f", {picked.split(',')[0]}" if picked else "")
          + (f" — за {when}: {views}" if views else "")
          + (f"; {stale}" if stale else "")
          + "; Facebook считает с включения профессионального режима")
    for _ in range(backs):
        device.back()
        human.pause(0.8, 1.2)
    return path


# --------------------------------------------------- Meta Business Suite
#
# 2026-12-08: «весь сбор статы с фейсбука — через Meta Business Suite, там
# есть кастомные диапазоны». Снято живьём (второй телефон, Страница «Tras el
# velo»): More → Insights; вверху справа — безымянная кнопка дат, левее
# переключателя аккаунта. В списке — «Yesterday, Dec 7, 2026», «Last month,
# Nov 1 - Nov 30, 2026», … и «Custom, <даты>» — календарь с «Previous/Next»,
# заголовком «Nov 2026», днями-кнопками, «Start date / End date» и «Confirm».
# Число — карточка «Views, 76.7K, 3.8M%»: только округлённое, его
# раскрываем нулями (76.7K -> 76.700) — так и решили.

MBS_PACKAGE = "com.facebook.pages.app"
MBS_MORE = ["More", "Ещё", "Más"]
MBS_INSIGHTS = ["Insights", "Статистика", "Estadísticas"]
MBS_CUSTOM = re.compile(r"^(custom|свой|personalizado)\b", re.I)
MBS_PRESET = re.compile(r"^(.+?),\s*(.+?)\s*$")
MBS_CONFIRM = ["Confirm", "Подтвердить", "Confirmar"]
MBS_MONTH = re.compile(r"^([A-Za-zА-Яа-яéñ.]{3,})$")
MBS = {"why": "", "neterr": False}
MBS_NET_ERROR = re.compile(r"^(network error|ошибка сети|error de red)$", re.I)
MBS_NET_WHY = ("«Insights» Meta Business Suite пишет «Network error» — Meta не отдаёт статистику "
               "(интернет или VPN на телефоне); главная при этом открывается")


def _mbs_range_of(text):
    """«Nov 1 - Nov 30, 2026» / «Dec 7, 2026» -> (первый, последний) или None."""
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", text or "")]
    text = re.sub(r",?\s*20\d\d\b", "", text or "").strip()
    parts = re.split(r"\s*[-–]\s*", text, maxsplit=1)
    first, last = _day_of(parts[0]), _day_of(parts[-1])
    if not (first and last):
        return None
    # Год за 365 дней: «Dec 10, 2025 - Dec 9, 2026» — у каждого края свой год.
    if years:
        try:
            last = last.replace(year=years[-1])
            first = first.replace(year=years[0] if len(years) > 1 else years[-1])
        except ValueError:
            pass
    if first > last:
        first = first.replace(year=first.year - 1)
    return first, last


def _mbs_wait(test, wait=15):
    end = time.monotonic() + wait
    nodes = []
    while time.monotonic() < end:
        nodes = ui.dump(retries=2, tolerant=True) or []
        hit = next((n for n in nodes if _sized(n) and test(n)), None)
        if hit is not None:
            return hit, nodes
        human.pause(1, 1.5)
    return None, nodes


def _mbs_open():
    """Meta Business Suite с нуля. True — открылся."""
    device.stop_app(MBS_PACKAGE)
    human.pause(1, 1.5)
    device.open_app(MBS_PACKAGE)
    return device.wait_for_app(MBS_PACKAGE, timeout=25)


def _mbs_card(wait=100):
    """Карточка «Views» на «Insights» или None. «Network error» вместо неё —
    MBS["neterr"] (ждать дальше незачем)."""
    # 10.12 на 25080RABDG «Insights» крутил загрузку минутами, а потом писал
    # «Network error» (главная при этом грузилась) — по 15 с карточку не
    # дожидались и уходили в приложение Facebook, причина в отчёте была неверной.
    # Живьём «Network error» встаёт через ~93 с спиннера. Зато если, пока он
    # крутится, погасить и включить экран, «Insights» грузится за 3 с (3 из 3
    # живьём 10.12): приложение заново шлёт запрос. Повтор входа и «домой и
    # обратно» не помогали. Поэтому: 12 с ждём, потом экран выкл/вкл.
    MBS["neterr"] = False
    test = lambda n: (n.clickable and _label(n).split(",")[0].strip() in IG_VIEWS
                      or bool(MBS_NET_ERROR.match(_label(n))))
    hit, _ = _mbs_wait(test, min(wait, 12))
    if (hit is None or MBS_NET_ERROR.match(_label(hit))) and wait > 12:
        _mbs_kick()
        hit, _ = _mbs_wait(test, wait - 12)
    if hit is not None and MBS_NET_ERROR.match(_label(hit)):
        MBS["neterr"] = True
        return None
    return hit


class _StallWatch:
    """Сторож зависшей загрузки на время сбора статистики.

    10.12 на 25080RABDG (за VPN NekoBox) запросы приложений висели минутами —
    «Insights» Meta Business Suite (потом «Network error»), канал YouTube —
    а стоило погасить и включить экран, и всё приходило за 3 с (повтор входа,
    «домой и обратно» и выкл/вкл ЗАРАНЕЕ — не помогали). Похоже, VPN молча
    рвёт простаивающие соединения, а приложение ждёт ответа по мёртвому; при
    возврате на экран шлёт запрос заново. Поэтому: экран почти пустой (≤ 8
    подписей) и 15 с не меняется — крутится загрузка: выкл/вкл экрана, не
    чаще раза в 40 с."""

    QUIET, SPARSE, GAP = 15.0, 8, 40.0

    def __init__(self, dump, log=None):
        self.dump, self.log = dump, log
        self.sig, self.since, self.last, self.kicks = None, 0.0, -1e9, 0

    def __call__(self, *a, **k):
        nodes = self.dump(*a, **k)
        sig = tuple(sorted({_label(n) for n in nodes or [] if _label(n)}))
        now = time.monotonic()
        if sig != self.sig:
            self.sig, self.since = sig, now
        elif len(sig) <= self.SPARSE and now - self.since > self.QUIET and now - self.last > self.GAP:
            self.last, self.kicks, self.sig = now, self.kicks + 1, None
            if self.log is not None:
                self.log.append("  экран 15 с грузится — гашу и включаю экран")
            _mbs_kick()
            nodes = self.dump(*a, **k)
        return nodes


def _net_failed(net, data, folder):
    """Почему сеть не снялась ("" — снялась): нет числа за период."""
    if data.get("why") and data["why"] != "остановлено":
        return data["why"]
    said = _notes_in(folder)
    name = SHOT_FILES[net]
    # Число есть, но за другой период (10.12: календарь TikTok разово не
    # прочёлся, и вместо ноября встала неделя; второй заход выбрал ноябрь).
    if ", а не " in said.get(name + "_when", "") or "выбрать не вышло" in said.get(name, ""):
        return said.get(name) or said.get(name + "_when")
    if said.get(name + "_views"):
        return ""
    return said.get(name + "_why") or said.get(name + "_miss") or said.get(name) or "числа нет"


def _mbs_kick():
    """Погасить и включить экран: зависшие запросы приложения уходят заново
    (10.12, 25080RABDG за VPN: «Insights» MBS и канал YouTube висели минутами,
    после выкл/вкл экрана грузились за 3 с)."""
    try:
        device.lock()
        human.pause(3, 4)
        device.unlock()
        human.pause(1, 1.5)
    except adb.AdbError:
        pass


def _mbs_seen(nodes, limit=6):
    """Что было на экране, когда не вышло, — для отчёта: «Home, Not now, …»."""
    labels = []
    for n in nodes or []:
        label = _label(n).replace("\n", " ")[:30]
        if label and label not in labels:
            labels.append(label)
    return ", ".join(labels[:limit])


def _mbs_route(w, h):
    """Жёсткий путь: «More» внизу → «Insights» → карточка «Views». "" — дошли,
    иначе почему."""
    test = lambda n: n.clickable and _label(n) in MBS_MORE and n.bounds[1] > h * 0.85
    more, nodes = _mbs_wait(test, 20)
    if more is None:
        # 08.12 на Русораме первый запуск после установки не показал вкладок
        # (разовое окно поверх) — закрыть «назад» и подождать ещё.
        device.back()
        human.pause(1.5, 2)
        if adb.current_app()[0] != MBS_PACKAGE:
            return "в Meta Business Suite нет вкладки «More»; на экране: " + _mbs_seen(nodes)
        more, nodes = _mbs_wait(test, 8)
    if more is None:
        return "в Meta Business Suite нет вкладки «More»; на экране: " + _mbs_seen(nodes)
    ui.tap_node(more)
    item, nodes = _mbs_wait(lambda n: _label(n) in MBS_INSIGHTS, 10)
    if item is None:
        return "в меню Meta Business Suite нет «Insights»; на экране: " + _mbs_seen(nodes)
    for attempt in range(2):
        ui.tap_node(_clickable_at(nodes, item))
        if _mbs_card() is not None:
            return ""
        if not MBS["neterr"] or attempt == 1:
            break
        # «Network error» — назад в «More», переждать и войти ещё раз.
        device.back()
        human.pause(20, 30)
        item, nodes = _mbs_wait(lambda n: _label(n) in MBS_INSIGHTS, 10)
        if item is None:
            break
    if MBS["neterr"]:
        return MBS_NET_WHY
    return "«Insights» Meta Business Suite не загрузился за 100 с — нет карточки «Views»"


def _mbs_insights(w, h, folder=None, log=None, name="facebook"):
    """Открыть Meta Business Suite на «Insights». True — открыто.

    Жёсткий путь — два раза с перезапуском (первый запуск бывает с разовым
    окном). Не вышло — дорогу ищет модель (`statnav`, цель «mbs») и запоминает
    её: приложение поменяли — программа находит новый путь сама."""
    why = ""
    for _ in range(2):
        if abort.requested():
            MBS["why"] = "остановлено"
            return False
        if not _mbs_open():
            why = "Meta Business Suite не открылся"
            continue
        why = _mbs_route(w, h)
        if not why:
            return True
        if MBS["neterr"]:
            break                     # дорога верная, Meta не отдаёт данные — модель не поможет
    MBS["why"] = why
    if MBS["neterr"]:
        return False
    if folder is None:
        return False
    import statnav
    got = statnav.find_stats(
        "mbs", MBS_PACKAGE, snap=lambda: _snap(folder, name + "_mbsnav", package=MBS_PACKAGE),
        start=_mbs_open, ver=_app_version(MBS_PACKAGE), log=log)
    if got:
        try:
            os.remove(got["path"])
        except OSError:
            pass
        if _mbs_card(20) is not None:
            _note(folder, name + "_mbsnav", f"{why} — путь к «Insights» нашла модель ({got['how']})")
            return True
    MBS["why"] = f"{why}; модель: {statnav.LAST.get('why') or 'не нашла'}"
    return False


def _mbs_date_button(nodes, w, h):
    """Безымянная кнопка дат вверху справа (левее переключателя аккаунта)."""
    top = sorted((n for n in nodes if n.clickable and not _label(n) and _sized(n)
                  and n.bounds[3] < h * 0.13 and n.bounds[0] > w * 0.5), key=lambda n: n.bounds[0])
    return top[0] if top else None


def _mbs_open_presets(w, h):
    # После «Confirm» и смены аккаунта «Insights» грузится заново — кнопки дат
    # в дереве ещё нет (10.12, MBS 581); ждём её, а не первый снимок.
    _mbs_card()
    end = time.monotonic() + 30
    button = None
    while True:
        nodes = ui.dump(retries=2, tolerant=True) or []
        button = _mbs_date_button(nodes, w, h)
        if button is not None or time.monotonic() > end:
            break
        human.pause(1, 1.5)
    if button is None:
        return []
    ui.tap_node(button)
    _, nodes = _mbs_wait(lambda n: n.clickable and MBS_CUSTOM.match(_label(n)), 8)
    return nodes


def _mbs_presets(nodes):
    """[(узел, имя, первый, последний)] открытого списка дат."""
    out = []
    for n in nodes:
        m = MBS_PRESET.match(_label(n)) if n.clickable else None
        if m:
            span = _mbs_range_of(m.group(2))
            if span:
                out.append((n, m.group(1).strip(), span[0], span[1]))
    return out


def _mbs_custom(first, last, w, h, nodes):
    """Календарь «Custom»: выбрать first..last и «Confirm». True — выбрано."""
    custom = next((n for n in nodes if n.clickable and MBS_CUSTOM.match(_label(n))), None)
    if custom is None:
        return False
    ui.tap_node(custom)
    human.pause(1.5, 2)

    def show(month):
        # Листаем календарь к месяцу: заголовок «Nov» + «2026».
        for _ in range(14):
            nodes = ui.dump(retries=2, tolerant=True) or []
            head = [n for n in nodes if MBS_MONTH.match((n.text or "").strip()) and _day_of(f"{n.text} 1")
                    and n.bounds[1] < h * 0.5 and not n.clickable]
            year = next((int(n.text) for n in nodes if re.fullmatch(r"20\d\d", (n.text or "").strip())
                         and head and abs(n.bounds[1] - head[-1].bounds[1]) < 20), None)
            if not head or year is None:
                return None
            shown = _day_of(f"{head[-1].text.strip()} 1").replace(year=year)
            if (shown.year, shown.month) == (month.year, month.month):
                return nodes
            arrow = ["Previous", "Назад", "Anterior"] if (shown.year, shown.month) > (month.year, month.month) \
                else ["Next", "Далее", "Siguiente"]
            go = next((n for n in nodes if n.clickable and _label(n) in arrow), None)
            if go is None:
                return None
            ui.tap_node(go)
            human.pause(0.8, 1.2)
        return None

    for day in ((first, last) if first != last else (first, first)):
        nodes = show(day)
        cell = next((n for n in nodes or [] if n.clickable and _label(n) == str(day.day)
                     and n.bounds[1] > h * 0.4), None)
        if cell is None:
            return False
        ui.tap_node(cell)
        human.pause(0.8, 1.2)
    nodes = ui.dump(retries=2, tolerant=True) or []
    confirm = next((n for n in nodes if n.clickable and _label(n) in MBS_CONFIRM), None)
    if confirm is None:
        return False
    ui.tap_node(confirm)
    human.pause(2.5, 3.5)
    return True


def _mbs_views(h, wait=30):
    """Число карточки «Views» на «Insights»: «76.7K» или "". Ждёт до wait с:
    после смены периода или аккаунта число приходит не сразу."""
    _mbs_card()                       # после смены периода «Insights» грузится заново
    end = time.monotonic() + wait
    while True:
        for n in ui.dump(retries=2, tolerant=True) or []:
            parts = [p.strip() for p in re.split(r",\s+", _label(n))]
            if n.clickable and len(parts) >= 2 and parts[0] in IG_VIEWS and NUMBER.match(parts[1]):
                return parts[1]
        if time.monotonic() > end:
            return ""
        human.pause(1.5, 2)


def _mbs_period(first, last, w, h):
    """Выбрать на «Insights» период first..last: готовый пункт с теми же
    датами, иначе «Custom». Потом список открывается ещё раз — проверить,
    что выбрано именно это. (True, "") или (False, почему)."""
    nodes = _mbs_open_presets(w, h)
    presets = _mbs_presets(nodes)
    if not presets:
        return False, "список дат Meta Business Suite не открылся"
    same = next((p for p in presets if (p[2], p[3]) == (first, last) and not MBS_CUSTOM.match(p[1])), None)
    if same is not None:
        ui.tap_node(same[0])
        human.pause(2.5, 3.5)
        return True, ""
    if not _mbs_custom(first, last, w, h, nodes):
        device.back()
        return False, f"в календаре «Custom» не выбрал {_span(first, last)}"
    # Проверка: «Custom, <даты>» в списке — то, что теперь выбрано.
    check = _mbs_presets(_mbs_open_presets(w, h))
    got = next(((p[2], p[3]) for p in check if MBS_CUSTOM.match(p[1])), None)
    device.back()
    human.pause(1, 1.5)
    if got != (first, last):
        return False, (f"в «Custom» встало {_span(*got)}, а не {_span(first, last)}" if got
                       else "не прочёл, какие даты встали в «Custom»")
    return True, ""


# Instagram и Facebook — только через Meta Business Suite (10.12: «инсту и
# фейсбук он собирал через бизнес сьют»). Приложения сетей не открываем.
# Снято живьём 10.12 на 25080RABDG (MBS 581, по-английски):
# - «Home»: две карточки аккаунтов — «Tras el velo / 10,316 Followers» слева
#   (Facebook), «tras_el_velo_ / 3,388 Followers» справа (Instagram);
# - «More» → «Insights»: вверху справа две безымянные кнопки — даты и
#   переключатель аккаунта (значок сети ▾ → шторка «Facebook» / «Instagram»);
#   заголовок «Your Instagram views increased…» называет выбранную сеть.
MBS_NETS = {"reels": "Instagram", "facebook": "Facebook"}
MBS_HOME = ["Home", "Главная", "Inicio"]
MBS_FOLLOWERS = re.compile(r"^\s*(\d[\d\s.,]*\s*[KMКМkм]?)\s+(followers?|подписчик\w*|seguidores?)\s*$", re.I)


def _mbs_top_buttons(nodes, w, h):
    return sorted((n for n in nodes if n.clickable and not _label(n) and _sized(n)
                   and n.bounds[3] < h * 0.13 and n.bounds[0] > w * 0.5), key=lambda n: n.bounds[0])


def _mbs_headline(nodes, h):
    """Какую сеть показывает «Insights» по заголовку: "Instagram", "Facebook" или ""."""
    for n in nodes:
        label = _label(n)
        if n.bounds[1] < h * 0.25 and not n.clickable:
            for kind in MBS_NETS.values():
                if re.search(rf"\b{kind}\b", label):
                    return kind
    return ""


def _mbs_switch(kind, w, h):
    """На «Insights» выбрать аккаунт kind («Instagram» / «Facebook»). "" — выбран,
    иначе почему."""
    nodes = ui.dump(retries=2, tolerant=True) or []
    if _mbs_headline(nodes, h) == kind:
        return ""
    top = _mbs_top_buttons(nodes, w, h)
    if len(top) < 2:
        return "на «Insights» нет переключателя Facebook/Instagram"
    ui.tap_node(top[-1])
    item, nodes = _mbs_wait(lambda n: n.clickable and _label(n) == kind, 10)
    if item is None:
        device.back()
        return f"в переключателе аккаунтов Meta Business Suite нет «{kind}»" + (
            f"; на экране: {_mbs_seen(nodes)}" if nodes else "")
    ui.tap_node(item)
    human.pause(2, 3)
    got, nodes = _mbs_wait(lambda n: _mbs_headline([n], h) != "", 30)
    if got is not None and _mbs_headline(nodes, h) != kind:
        return f"переключил на «{kind}», а «Insights» показывает {_mbs_headline(nodes, h)}"
    if _mbs_card() is None:
        return MBS_NET_WHY if MBS["neterr"] else f"после переключения на «{kind}» не загрузилась карточка «Views»"
    return ""


def _mbs_home(w, h):
    """Главная Meta Business Suite: {"Facebook": (имя, подписчики), "Instagram": …}."""
    tab = next((n for n in ui.dump(retries=2, tolerant=True) or []
                if n.clickable and _label(n) in MBS_HOME and n.bounds[1] > h * 0.85), None)
    if tab is not None:
        ui.tap_node(tab)
    _, nodes = _mbs_wait(lambda n: bool(MBS_FOLLOWERS.match(_label(n))), 30)
    counts = sorted((n for n in nodes if MBS_FOLLOWERS.match(_label(n)) and _sized(n)),
                    key=lambda n: n.bounds[0])
    pics = [k for k in MBS_NETS.values()
            if any(k.lower() in _label(n).lower() and re.search(r"picture|фото|foto", _label(n), re.I)
                   for n in nodes)]
    # Слева Facebook, справа Instagram (так Meta их ставит). Одна карточка —
    # чья она, говорит единственная аватарка.
    kinds = ["Facebook", "Instagram"] if len(counts) >= 2 else pics[:1] if len(pics) == 1 else []
    out = {}
    for kind, count in zip(kinds, counts):
        name = next((_label(n) for n in sorted(nodes, key=lambda n: -n.bounds[1])
                     if _label(n) and not n.clickable and n.bounds[3] <= count.bounds[1] + 4
                     and count.bounds[1] - n.bounds[3] < 120 and abs(n.bounds[0] - count.bounds[0]) < 140
                     and not MBS_FOLLOWERS.match(_label(n))), "")
        out[kind] = (name, parse_count(MBS_FOLLOWERS.match(_label(count)).group(1)))
    return out


def _mbs_span(days):
    """Какой период выбирать в Meta Business Suite."""
    if days == 1 or days is None or days in ("week", "month") or custom_day(days):
        return report_span(days if days not in (1, None) else "day")
    last = (SPAN_TODAY or dt.date.today()) - dt.timedelta(days=1)
    back = 364 if days == ALL_TIME else max(int(days) - 1, 0)
    return last - dt.timedelta(days=back), last


def _shot_mbs(net, folder, w, h, first, last, log=None):
    """Instagram или Facebook за first..last через Meta Business Suite («Insights»
    нужной сети). Снимок или None (причина — в MBS["why"])."""
    name, kind = SHOT_FILES[net], MBS_NETS[net]
    MBS["why"] = ""
    if not _mbs_insights(w, h, folder, log, name):
        return None
    why = _mbs_switch(kind, w, h)
    if why:
        MBS["why"] = why
        return None
    ok, why = _mbs_period(first, last, w, h)
    if not ok:
        # Выбор дат поменяли — диапазон выбирает модель (не запоминаем: даты
        # каждый раз другие).
        import statnav
        picked = statnav.pick_day(
            "mbs", MBS_PACKAGE, snap=lambda: _snap(folder, name + "_mbsday", package=MBS_PACKAGE),
            accept=lambda period: _any_range(period) == (first, last), day=_span(first, last),
            ver=_app_version(MBS_PACKAGE), log=log, remember=False,
            goal=statnav.RANGE_GOAL.format(first=f"{first:%d.%m.%Y}", last=f"{last:%d.%m.%Y}"))
        if not picked:
            MBS["why"] = why + "; модель выбрать тоже не смогла"
            return None
        try:
            os.remove(picked["path"])
        except OSError:
            pass
        _note(folder, name + "_mbsnav", f"{why} — период выбрала модель")
    views = _mbs_views(h)
    if _mbs_headline(ui.dump(retries=2, tolerant=True) or [], h) not in ("", kind):
        MBS["why"] = f"после выбора дат «Insights» показывает не {kind}"
        return None
    path = _snap(folder, name, package=MBS_PACKAGE)
    if not views:
        net = any(MBS_NET_ERROR.match(_label(n)) for n in ui.dump(retries=2, tolerant=True) or [])
        MBS["why"] = MBS_NET_WHY if net else "в карточке «Views» нет числа"
        return path
    full = _full_views(views)
    _views_note(folder, name, _fmt_views(full) if full is not None else views, _span(first, last))
    _note(folder, name + "_source", "")
    _note(folder, name + "_how", f"Meta Business Suite: «{views}» — Meta округляет")
    _note(folder, name, f"Meta Business Suite · Insights · {kind} — за {_span(first, last)}: {views}")
    return path


def _shot_facebook_mbs(folder, w, h, first, last, log=None):
    return _shot_mbs("facebook", folder, w, h, first, last, log)


def _collect_mbs(net, result, folder, days, log=None, shots=True):
    """Instagram / Facebook целиком через Meta Business Suite: имя и подписчики
    с «Home», просмотры за период с «Insights». Не вышло — ещё раз с нуля;
    причина — в заметке сети и в result["why"]."""
    name, kind = SHOT_FILES[net], MBS_NETS[net]
    for key in ("_fallback", "_how", "_navfail", "_mbsnav", "_mbs", "_views", "_when", "_miss", "_source"):
        if shots:
            _note(folder, name + key, "")
    if not _installed(MBS_PACKAGE):
        result["why"] = "Meta Business Suite не установлен — Instagram и Facebook снимаются только через него"
        return result
    if shots:
        _track_version(folder, net, log)
    w, h = adb.screen_size()
    why = ""
    for attempt in range(2):
        if abort.requested():
            result["why"] = "остановлено"
            return result
        if not _mbs_open():
            why = "Meta Business Suite не открылся"
            continue
        home = _mbs_home(w, h).get(kind)
        if home:
            if home[0]:
                result["account"] = home[0]
                if shots:
                    _note(folder, name + "_account", home[0])
            result["followers"] = home[1]
        if not shots:
            return result
        if home is None and attempt == 0:
            why = f"на главной Meta Business Suite нет аккаунта {kind}"
            continue
        first, last = _mbs_span(days)
        path = _shot_mbs(net, folder, w, h, first, last, log)
        if path:
            result["shot"] = path
        if path and _notes_in(folder).get(name + "_views"):
            return result
        why = MBS["why"] or "не вышло"
        if MBS["neterr"]:
            break                     # уже входили дважды — Meta не отдаёт данные
        if log is not None and attempt == 0:
            log.append(f"  {kind}: Meta Business Suite: {why} — пробую ещё раз")
    _note(folder, name, "Meta Business Suite: " + why)
    if not result.get("shot"):
        result["why"] = "Meta Business Suite: " + why
    return result


def _shot_facebook(folder, w, h, days=None, videos=None, log=None):
    """Снимок статистики Facebook и просмотры за период. Начало — свой профиль
    на вкладке Reels (_read_profile). Есть профессиональная панель — её
    «Analytics»; нет — «Post details» свежего рилса, а число за период —
    по своим снимкам."""
    _note(folder, "facebook_mbs", "")
    _note(folder, "facebook_mbsnav", "")
    if (days == 1 or days in ("week", "month") or custom_day(days)) and _installed(MBS_PACKAGE):
        first, last = report_span(days if days != 1 else "day")
        path = _shot_facebook_mbs(folder, w, h, first, last, log)
        if path and _notes_in(folder).get("facebook_views"):
            return path
        # Не в «_fallback»: тот значит «маршрут профиля сломался», и по нему
        # `_route_broke` отдавал Facebook модели, а она приносила «28 days»
        # вместо недели и стирала причину (08.12, Русорама).
        _note(folder, "facebook_mbs", "Meta Business Suite: " + (MBS["why"] or "не вышло")
              + " — снял через профиль Facebook")
        if log is not None:
            log.append("  Facebook: " + _notes_in(folder)["facebook_mbs"])
        device.stop_app(MBS_PACKAGE)
        device.open_app(FB_PACKAGE)                  # обратно к своему профилю — как было
        human.pause(4, 5)
    views, when = _fb_period(videos, days)
    _views_note(folder, "facebook", views, when)
    _note(folder, "facebook_source", ("оценка прироста по снимкам рилсов, не итог аналитики"
          if "всё время" not in when else "сумма видимых рилсов профиля") if views else "")
    try:
        path = _fb_dashboard(folder, w, h, days)
    except (adb.AdbError, RuntimeError):
        path = None
    if path:
        return path
    tiles = _fb_tiles(ui.dump(retries=2, tolerant=True), h)
    for _ in range(3):
        if tiles:
            break
        # После снимка плиток профиль вернулся наверх — плитки под нижней
        # панелью (живьём 04.11). Подтянуть вверх, медленно.
        adb.shell(f"input swipe {w // 2} {int(h * 0.75)} {w // 2} {int(h * 0.4)} 700", check=False)
        human.pause(1.5, 2)
        tiles = _fb_tiles(ui.dump(retries=2, tolerant=True), h)
    if not tiles:
        _note(folder, "facebook", "рилсов в профиле не видно — статистики рилса нет")
        return None
    ui.tap_node(tiles[0])
    nodes, button = _fb_wait(lambda n: n.clickable and _label(n) in FB_INSIGHTS)
    if button is None:
        _note(folder, "facebook", "у рилса нет «View insights» — статистику не открыл")
        device.back()
        return None
    ui.tap_node(button)
    nodes, total = _fb_wait(lambda n: bool(FB_DETAILS.match((n.desc or "").strip())))
    path = _snap(folder, "facebook") if total is not None else None
    if total is not None:
        one = FB_DETAILS.match(total.desc.strip()).group(2)
        _note(folder, "facebook", f"свежий рилс: {_num(one)} просмотров за всё время"
              + (f"; за период — {views} ({when})" if views and when and "всё время" not in when else "")
              + ("; за отдельный день без профессиональной панели Facebook чисел не даёт"
                 if custom_day(days) else ""))
    else:
        _note(folder, "facebook", "статистика рилса не открылась")
    for _ in range(2 if total is not None else 1):          # к рилсу и к профилю
        device.back()
        human.pause(0.8, 1.2)
    return path


# ------------------------------------------------------------- Threads
#
# Просьба 2026-11-13: «добавь возможность постить в тредс ещё и собирать
# стату с тредс, прогревать тредс не нужно». Поэтому в лентах (FEED_APPS) его
# нет — только в сетях статистики (config.STATS_APPS).
#
# Снято живьём 13.11 на обоих телефонах (Threads 455 по-английски). Устроен он
# иначе, чем остальные сети: плиток с просмотрами в профиле нет, зато вся
# статистика — текстом в дереве экрана. Профиль → «View insights» → «Views»,
# «Viewers», «Net followers» за 7, 14, 30 или 90 дней. Выбрать день или
# календарь нельзя: самый короткий период — 7 дней. Но число за день есть на
# графике под карточками — его читает `_th_day` (держит палец на точке).
# У вкладок и кнопок профиля постоянные resource-id — от языка не зависят.

TH_INSIGHTS = ["View insights", "Посмотреть статистику", "Статистика", "Ver estadísticas",
               "Ver insights", "Insights"]
TH_GOT_IT = ["Got it", "Понятно", "Entendido", "OK", "ОК"]
TH_VIEWS = ["Views", "Просмотры", "Visualizaciones"]
TH_PERIOD = re.compile(r"^\s*(7|14|30|90)\s*(days|дн\w*|d[ií]as)\s*$", re.I)
# Какой период Threads выбирать под просьбу. За день — 7 дней, и число дня с графика.
TH_DAYS = {1: 7, 2: 7, "week": 7, "month": 30, ALL_TIME: 90}
TH_FOLLOWERS = re.compile(r"\s*\d[\d\s.,]*\s*[KMКМkм]?\s*(followers?|подписчик|seguidor)", re.I)


def _rid(n):
    return (n.rid or "").split("/")[-1]


def _read_threads(net, cfg, result):
    """Свой профиль Threads: имя аккаунта и подписчики в `result`."""
    if abort.requested():
        raise RuntimeError("остановлено")
    device.open_app(cfg["package"])
    if not device.wait_for_app(cfg["package"], timeout=25):
        result["why"] = "приложение не открылось"
        return result
    human.pause(3, 4)
    _, h = adb.screen_size()
    nodes, tab = _fb_wait(lambda n: _rid(n) == "barcelona_tab_profile", 12)
    if tab is None and nodes and ui.dismiss_popup(nodes):
        nodes, tab = _fb_wait(lambda n: _rid(n) == "barcelona_tab_profile", 8)
    for _ in range(3):
        # Приложение открылось там, где его оставили (Insights, чужой пост), —
        # нижней панели там нет. «Назад» к ней, пока не вышли из Threads.
        if tab is not None or adb.current_app()[0] != cfg["package"]:
            break
        device.back()
        human.pause(1.0, 1.5)
        nodes, tab = _fb_wait(lambda n: _rid(n) == "barcelona_tab_profile", 4)
    if tab is None:
        # Нижней панели нет: окно входа или приложение открылось не на главной.
        seen = _seen_buttons(nodes, h)
        result["why"] = ("не нашёл вкладку профиля Threads — вошли ли в аккаунт?"
                         + (f" На экране: {', '.join(seen)}" if seen else ""))
        return result
    ui.tap_node(tab)
    nodes, own = _fb_wait(lambda n: _rid(n) == "profile_screen_edit_profile_button", 12)
    if own is None:
        result["why"] = "профиль Threads не открылся"
        return result
    box = next((n for n in nodes if _rid(n) == "Username"), None)
    name = next((n.text for n in nodes if box is not None and n.text
                 and abs(n.bounds[0] - box.bounds[0]) <= 6
                 and abs(n.bounds[1] - box.bounds[1]) <= 6), "")
    if name:
        result["account"] = name.strip()
    # «1 follower» — в единственном числе, общий FOLLOWERS его не знает.
    count = next((n.text for n in nodes if TH_FOLLOWERS.match(n.text or "")), None)
    result["followers"] = parse_count(count) if count else None
    return result


# День на графике «Views» (2026-11-18: «в Threads он почему-то только
# недельную стату собирает»). Выбрать день Threads не даёт, но под карточками
# — график по дням, и если ДЕРЖАТЬ на нём палец, всплывает подсказка «Nov 15 /
# 278» (живьём 18.11 на телефоне T; от касания не всплывает, отпустил — ушла).
# В дереве её нет: снимаем экран, пока палец держится, и читаем моделью.
TH_AXIS_DATE = re.compile(r"^\s*([A-Za-zА-Яа-яё]{3,6}\.?\s+\d{1,2}|\d{1,2}\s+[A-Za-zА-Яа-яё]{3,6}\.?)\s*$")
TH_TICK = re.compile(r"^\s*\d+([.,]\d+)?\s*[KMКМkм]?\s*$")
TH_ASK = ("Это снимок статистики Threads. Над графиком всплыла подсказка: дата и число просмотров "
          "за этот день. Ответь ТОЛЬКО JSON: {\"день\": число, \"месяц\": номер месяца 1-12, "
          "\"просмотры\": \"число как на экране\"}. Подсказки на снимке нет — {}.")
TH_HOLD_MS = 3200
TH_TIP_FILE = "threads_tip.png"


def _th_chart(nodes, w, h):
    """Где последний день графика: (x, y) для пальца или None — графика нет.

    Подписи дат под графиком («Nov 14 … Nov 16»): последняя прижата к правому
    краю, и точка последнего дня — у правого края подписей. По высоте — между
    верхней подписью шкалы («2K») и строкой дат: держать можно в любом месте
    столбца, подсказка встаёт на ближайший день."""
    dates = [n for n in nodes or [] if _sized(n) and TH_AXIS_DATE.match(n.text or "")
             and h * 0.3 < n.bounds[1] < h * 0.95]
    if len(dates) < 2:
        return None
    axis = min(n.bounds[1] for n in dates)
    ticks = [n for n in nodes or [] if _sized(n) and TH_TICK.match(n.text or "")
             and n.bounds[2] < w * 0.2 and axis - h * 0.25 < n.bounds[1] < axis]
    top = min((n.bounds[1] for n in ticks), default=axis - int(h * 0.12))
    x = max(n.bounds[2] for n in dates) - int(w * 0.012)
    return x, (top + axis) // 2


def _hold_tip(x, y, package, path, ask, who, today=None, hold_ms=None):
    """Держать палец на графике и прочитать всплывшую подсказку: (дата,
    просмотры, снимок) или None.

    У Threads и Facebook число за день видно, только пока палец ЛЕЖИТ на
    графике (живьём 18–19.11): от касания подсказка не всплывает или тут же
    прячется, отпустил — ушла. В дереве её нет — снимаем экран во время
    удержания и читаем дату и число моделью. Снимок с подсказкой — `path`."""
    hold_ms = hold_ms or TH_HOLD_MS
    hold = threading.Thread(target=lambda: adb.shell(
        f"input swipe {x} {y} {x + 1} {y} {hold_ms}", check=False), daemon=True)
    hold.start()
    time.sleep(1.4)                       # подсказка встаёт, пока палец держится
    # Снимаем сразу, без `_snap`: тот сперва ждёт, пока экран успокоится, и
    # палец успевал отпуститься — на снимке не было подсказки (живьём 18.11).
    try:
        if adb.current_app()[0] != package:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        adb.screenshot(path)
    except (adb.AdbError, OSError):
        return None
    finally:
        hold.join(timeout=hold_ms / 1000 + 5)
    if not os.path.isfile(path) or os.path.getsize(path) < 10_000:
        return None
    got = _tip_read(path, ask, who, today)
    return (*got, path) if got else None


def _tip_read(path, ask, who, today=None):
    """Дата и число из подсказки графика на снимке `path`: (дата, просмотры)
    или None. Отдельно от съёмки — чтобы перечитать сохранённый снимок,
    когда модель в первый раз не ответила (`_reread`)."""
    try:
        import vision
        with open(path, "rb") as f:
            answer = vision.ask(f.read(), ask, max_tokens=120, temperature=0.0)
    except Exception as e:
        _vision_miss(who, f"модель зрения не ответила: {str(e)[:80]}")
        return None
    m = re.search(r"\{.*\}", answer or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
        day, month = int(data.get("день")), int(data.get("месяц"))
    except (ValueError, TypeError, AttributeError):
        _vision_miss(who, "модель не нашла подсказку на графике" if m
                     else "модель ответила не по форме")
        return None
    views = str(data.get("просмотры") or "").strip()
    if not NUMBER.match(views) or views.startswith("-"):
        _vision_miss(who, "в подсказке графика нет числа")
        return None
    today = today or dt.date.today()
    try:
        when = dt.date(today.year - (1 if month > today.month else 0), month, day)
    except ValueError:
        return None
    if when > today:
        return None
    return when, _num(views)


def _th_day(folder, nodes, w, h, today=None):
    """Просмотры последнего дня на графике: (дата, просмотры, снимок) или None."""
    spot = _th_chart(nodes, w, h)
    if spot is None:
        return None
    # Снимок с подсказкой — отдельным файлом: не прочиталась — дальше снимется
    # «threads.png» за 7 дней, а этот останется, чтобы перечитать (`_reread`).
    got = _hold_tip(spot[0], spot[1], "com.instagram.barcelona", os.path.join(folder, TH_TIP_FILE),
                    TH_ASK, "Threads", today=today)
    if got is None:
        return None
    path = os.path.join(folder, "threads.png")
    os.replace(got[2], path)
    return got[0], got[1], path


def _th_chart_ctx(folder, nodes, shown, w, h):
    """График «Views» Threads за `shown` дней: (x вчера, шаг, левая граница,
    правая, read) или None. read держит палец и читает подсказку моделью."""
    spot = _th_chart(nodes, w, h)
    if spot is None or not shown:
        return None
    left = min(n.bounds[0] for n in nodes if _sized(n) and TH_AXIS_DATE.match(n.text or "")
               and h * 0.3 < n.bounds[1] < h * 0.95) + int(w * 0.012)
    pitch = max(1.0, (spot[0] - left) / max(shown - 1, 1))

    def read(x):
        return _hold_tip(x, spot[1], "com.instagram.barcelona", os.path.join(folder, TH_TIP_FILE),
                         TH_ASK, "Threads")

    # Левая граница — первая точка графика, а не край экрана: левее неё
    # подсказка не всплывает (07.12: палец у x=81 при графике от 178). Правая —
    # последняя точка (~1217 при подписи до 1215): правее подсказки тоже нет
    # (08.12, Русорама: у 1225 — пусто, и «05.12: подсказка не встала»).
    return spot[0], pitch, left, min(w - int(w * 0.03), spot[0] + int(w * 0.013)), read


def _th_sparse(shown):
    """Окно графика Threads за `shown` дней — для дней без точки (`_walk_chart`).
    Вчера нулём не считаем: Threads мог его ещё не досчитать."""
    today = dt.date.today()
    return {"first": today - dt.timedelta(days=shown or 7), "last": today - dt.timedelta(days=2)}


def _th_x_of(day, last, pitch):
    return last - int(round(((dt.date.today() - dt.timedelta(days=1)) - day).days * pitch))


def _th_pick_day(folder, nodes, day, shown, w, h):
    """Свой день (2026-12-07) на графике «Views» за `shown` дней: держим палец
    по расчёту и поправляем по дате подсказки (`_walk_chart`). (дата,
    просмотры, снимок) или None."""
    ctx = _th_chart_ctx(folder, nodes, shown, w, h)
    if ctx is None:
        return None
    last, pitch, lo, hi, read = ctx
    got = _walk_chart(day, _th_x_of(day, last, pitch), pitch, lo, hi, read, sparse=_th_sparse(shown))
    if got is None:
        return None
    if got[2] is None:                             # дня на графике нет — ноль просмотров
        try:
            os.remove(os.path.join(folder, TH_TIP_FILE))
        except OSError:
            pass
        return got[0], got[1], _snap(folder, "threads")
    path = os.path.join(folder, "threads.png")
    os.replace(got[2], path)
    return got[0], got[1], path


def _th_sum(folder, nodes, first, last_day, shown, w, h):
    """Просмотры Threads с `first` по `last_day` суммой дневных подсказок:
    (сумма, "") или (None, почему). Снимок удержания после — убран: на нём
    подсказка одного дня, а не итог."""
    ctx = _th_chart_ctx(folder, nodes, shown, w, h)
    if ctx is None:
        return None, "графика «Views» нет"
    last, pitch, lo, hi, read = ctx
    total, why = _chart_sum(first, last_day, _th_x_of(first, last, pitch), pitch, lo, hi, read,
                            sparse=_th_sparse(shown))
    try:
        os.remove(os.path.join(folder, TH_TIP_FILE))
    except OSError:
        pass
    return total, why


def _th_periods(nodes):
    """Подписи периодов на экране: [(дней, узел)] сверху вниз."""
    out = []
    for n in nodes or []:
        m = TH_PERIOD.match(n.text or "") if _sized(n) else None
        if m:
            out.append((int(m.group(1)), n))
    return sorted(out, key=lambda item: item[1].bounds[1])


def _th_shown(nodes):
    """Сколько дней выбрано у блока «Profile» (его подпись — верхняя) или None."""
    chips = _th_periods(nodes)
    return chips[0][0] if chips else None


def _th_pick(want):
    """Выбрать период блока «Profile». Сколько дней стоит после этого (или None)."""
    nodes = ui.dump(retries=2, tolerant=True)
    chips = _th_periods(nodes)
    if not chips or chips[0][0] == want:
        return chips[0][0] if chips else None
    was = {n.bounds for _, n in chips}
    ui.tap_node(chips[0][1])
    # Список открыт — когда на экране все четыре периода сразу. На самом экране
    # их два («Profile» и «Posts»): «90 days» блока «Posts» — не пункт списка.
    item, end = None, time.monotonic() + 6
    while item is None and time.monotonic() < end:
        time.sleep(0.7)
        found = _th_periods(ui.dump(retries=1, tolerant=True))
        if len({days for days, _ in found}) >= 4:
            item = next((n for days, n in found if days == want and n.bounds not in was), None)
    if item is None:
        device.back()                               # список не открылся — закрыть, что открылось
        human.pause(0.8, 1.2)
    else:
        ui.tap_node(item)
        human.pause(2.5, 3.5)                       # числа перечитываются с сервера
    nodes, _ = _fb_wait(lambda n: _label(n) in TH_VIEWS, 8)
    return _th_shown(nodes)


def _shot_threads(folder, w, h, days=None):
    """Снимок «Insights» Threads и просмотры за период. Начало — свой профиль
    (`_read_threads`). Период — ближайший из тех, что Threads умеет."""
    nodes = ui.dump(retries=2, tolerant=True)
    button = next((n for n in nodes if _sized(n) and _label(n) in TH_INSIGHTS), None)
    if button is None:
        _note(folder, "threads", "в профиле нет «View insights» — статистику не открыл")
        return None
    ui.tap_node(button)
    # Разовое окно «Insights just got an upgrade» → «Got it».
    # 45 с, а не 15: за VPN «Insights» грузится, пока сторож не толкнёт экран.
    nodes, hit = _fb_wait(lambda n: _label(n) in TH_GOT_IT or _label(n) in TH_VIEWS, 45)
    if hit is not None and _label(hit) in TH_GOT_IT:
        ui.tap_node(hit)
        nodes, hit = _fb_wait(lambda n: _label(n) in TH_VIEWS, 12)
    if hit is None:
        _note(folder, "threads", "статистика Threads не открылась")
        device.back()
        return None
    day = custom_day(days)
    # Неделя и месяц — период, в который входят все их дни; число — суммой
    # дневных подсказок ровно за эти дни (2026-12-07).
    asked = report_span(days) if days in ("week", "month") else None
    oldest = asked[0] if asked else day
    want = (next((n for n in (7, 14, 30, 90) if (dt.date.today() - oldest).days <= n), 90)
            if oldest else TH_DAYS.get(days))
    shown = _th_pick(want) if want else _th_shown(nodes)
    nodes, label = _fb_wait(lambda n: _label(n) in TH_VIEWS, 8)
    if asked:
        total, why = _th_sum(folder, nodes, *asked, shown, w, h)
        path = _snap(folder, "threads")
        if total is not None:
            _views_note(folder, "threads", _fmt_views(total), _span(*asked))
            zeros = WALK.get("zeros") or []
            _note(folder, "threads", f"за {_span(*asked)} — сумма дневных чисел графика"
                  + (f"; дней без просмотров (точки на графике нет): {', '.join(zeros)}" if zeros else ""))
        else:
            _views_note(folder, "threads", "", "")
            _note(folder, "threads_miss", f"за {_span(*asked)} выбрать не вышло — {why}")
            _note(folder, "threads", f"за {_span(*asked)} выбрать не вышло — {why}")
        device.back()                               # к профилю
        human.pause(0.8, 1.2)
        return path
    if day:
        got = _th_pick_day(folder, nodes, day, shown, w, h)
        if got is not None:
            _views_note(folder, "threads", got[1], f"{day:%d.%m}")
            _note(folder, "threads", f"за {day:%d.%m} — " + (
                "точки этого дня на графике нет: просмотров не было" if WALK.get("zero")
                else "число из подсказки на графике"))
        else:
            # Последний снимок удержания — подсказка за ЧУЖОЙ день. Оставить
            # его нельзя: `_reread` дочитывал с него число и выдавал его за
            # итог (07.12: просили 10.11 — в таблице «1 135 за 14.11»).
            try:
                os.remove(os.path.join(folder, TH_TIP_FILE))
            except OSError:
                pass
            path = _snap(folder, "threads")
            _note(folder, "threads", f"за {day:%d.%m.%Y} выбрать не вышло — "
                  + (WALK["why"] or "подсказка на графике не встала на этот день")
                  + f"; на снимке — последние {shown or '?'} дней")
        device.back()                               # к профилю
        human.pause(0.8, 1.2)
        return got[2] if got is not None else path
    if days == 1:
        got = _th_day(folder, nodes, w, h)
        why = _day_over(got[1], _value_below(nodes, label) if label is not None else None) \
            if got is not None else ""
        if why:
            _note(folder, "threads_daywhy", why)
            got = None                              # дальше — итог за 7 дней, как без подсказки
        if got is not None:
            when, views, path = got
            yesterday = dt.date.today() - dt.timedelta(days=1)
            _note(folder, "threads_daywhy", "")
            if (yesterday - when).days >= 2:
                # Последняя точка графика — два дня назад и раньше (08.12,
                # Русорама: 04.12). Досчитывает Threads не дольше дня, значит,
                # точек нет потому, что просмотров не было: точки на графике
                # только у дней с просмотрами (`_walk_chart(sparse=…)`).
                _views_note(folder, "threads", "0", f"{yesterday:%d.%m}")
                _note(folder, "threads", f"за {yesterday:%d.%m} — 0: точки этого дня на графике нет, "
                      f"последний день с просмотрами — {when:%d.%m} ({views})")
            else:
                _views_note(folder, "threads", views, f"{when:%d.%m}")
                _note(folder, "threads", f"за {when:%d.%m} — число из подсказки на графике"
                      if when >= yesterday else
                      f"за {when:%d.%m} — последний день, который Threads уже посчитал "
                      "(вчерашнего на графике ещё нет)")
            device.back()                           # к профилю
            human.pause(0.8, 1.2)
            return path
    value = _value_below(nodes, label) if label is not None else None
    views = _num(value.text) if value is not None else ""
    path = _snap(folder, "threads")
    _views_note(folder, "threads", views, f"{shown} дней" if shown else "")
    # Какими датами Threads ограничивает «7 days», он не пишет — дат не выдумываем.
    if not shown:
        note = "период на экране не прочёл"
    elif want and shown != want:
        note = f"за последние {shown} дней — выбрать {want} дней не вышло"
    elif days == 1:
        note = (f"за последние {shown} дней — число за день с графика прочитать не вышло")
    elif days == "week":
        note = f"за последние {shown} дней"
    elif days == "month":
        y = dt.date.today() - dt.timedelta(days=1)
        exact = (y - dt.timedelta(days=shown - 1), y) == report_span("month")   # 30 дней = месяц
        note = f"за последние {shown} дней" + ("" if exact else " — календарного месяца Threads не даёт")
    elif days == ALL_TIME:
        note = f"за последние {shown} дней — дольше Threads не показывает"
        _note(folder, "threads_how", "года Threads не показывает")
    else:
        note = f"за последние {shown} дней"
    _note(folder, "threads", note)
    device.back()                                   # к профилю
    human.pause(0.8, 1.2)
    return path


SHOTS = {"tiktok": _shot_tiktok, "shorts": _shot_youtube, "reels": _shot_instagram,
         "facebook": _shot_facebook, "threads": _shot_threads}
SHOT_FILES = {"tiktok": "tiktok", "shorts": "youtube", "reels": "instagram", "facebook": "facebook",
              "threads": "threads"}
SHOT_TITLES = {"tiktok": "TikTok Studio — аналитика", "shorts": "YouTube Studio — аналитика",
               "reels": "Instagram — статистика", "facebook": "Facebook — статистика",
               "threads": "Threads — статистика"}


def latest_shots():
    """Снимки последнего дня: ([(путь, подпись)], дата) или ([], None).
    В подписи — период («за 19.10–20.10») или что не вышло."""
    root = os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics")
    dates = sorted(d for d in os.listdir(root) if re.fullmatch(r"\d{4}-\d\d-\d\d", d)) \
        if os.path.isdir(root) else []
    for day in reversed(dates):
        items = shots_in(os.path.join(root, day))
        if items:
            return items, day
    return [], None


def shots_in(folder, nets=None):
    """Снимки папки с подписями, по порядку сетей: [(путь, подпись)].
    nets — только этих сетей."""
    said = _notes_in(folder)
    items = []
    for net in ("shorts", "reels", "facebook", "threads", "tiktok"):
        if nets is not None and net not in nets:
            continue
        who = said.get(SHOT_FILES[net] + "_account")

        def named(title):
            # «Instagram — статистика» -> «Instagram (ontwos.studio) — статистика»
            return title.replace(" — ", f" ({who}) — ", 1) if who else title

        path = os.path.join(folder, f"{SHOT_FILES[net]}.png")
        if os.path.isfile(path):
            note = said.get(SHOT_FILES[net])
            items.append((path, named(SHOT_TITLES[net]) + (f", {note}" if note else "")))
        if net in TILE_FILES:
            note = said.get(TILE_FILES[net])
            for k, suffix in enumerate(("", "2")):
                tile = os.path.join(folder, f"{TILE_FILES[net]}{suffix}.png")
                if os.path.isfile(tile):
                    items.append((tile, named(TILE_TITLES[net]) + (" (дальше)" if k else "")
                                  + (f": {note}" if note and not k else "")))
    return items


def _table(con):
    con.execute("CREATE TABLE IF NOT EXISTS account_stats (id INTEGER PRIMARY KEY "
                "AUTOINCREMENT, at REAL, device TEXT, net TEXT, followers INTEGER, "
                "videos TEXT)")


def save(net, data, at=None):
    with jobs.connect() as con:
        _table(con)
        con.execute("INSERT INTO account_stats (at, device, net, followers, videos) "
                    "VALUES (?,?,?,?,?)",
                    (at or time.time(), jobs.DEVICE, net, data.get("followers"),
                     json.dumps(data.get("videos") or [], ensure_ascii=False)))


def collect_all(nets=None, log=None, days=None):
    """Пройти все сети по очереди и записать. Возвращает {сеть: данные}.
    days — период снимков: 1 (вчера), 2 дня, «week», «month», None — как в
    приложениях.

    Если снимали по просьбе «/stats сейчас» — снимки и цифры уходят туда,
    откуда просили, и за тот период, что просили. Пора отчёта (за вчера,
    неделю, месяц) — снимаются все, которым пора, подряд (`report_run`)."""
    asked = take_request()
    pending = reports_due() if asked is None else []
    if pending:
        out = {}
        for kind, part in pending:
            # «Остановить» — значит все отчёты, а не только текущий: 2026-11-02
            # (понедельник, 2-е) подряд шли вчера, неделя и октябрь, и после
            # кнопки телефон был занят ещё 10 минут. Остальные снимутся позже.
            if abort.requested():
                break
            out.update(report_run(kind, part, log=log))
        return out
    if asked is None:
        jobs.log_event("account_stats", "попытка")      # плановая — две в день
    elif days is None:
        days = asked.get("days")
    day = custom_day(days)
    if day:
        days = 1 if day == dt.date.today() - dt.timedelta(days=1) else day
    try:
        return _collect_all(nets, log, days)
    finally:
        if asked is not None:
            _answer(asked.get("address", ""), days)


def _answer(address, days=None):
    try:
        import daystats
        import telegram_bot

        telegram_bot.reply_to(address, role="stats")
        try:
            if not telegram_bot.send_shots(fresh=True):
                telegram_bot.send(telegram_bot.shots_failed_text()
                                  + " Подробности — в журнале окна.")
            else:
                answered(days)
        finally:
            telegram_bot.set_reply(None)
    except Exception:
        pass


def _phone_trouble(why):
    """Что сказать человеку, когда телефон не дался."""
    if "unauthorized" in why:
        return ("телефон не разрешил этому компьютеру отладку по USB (adb: unauthorized) — "
                "на экране телефона запрос «Разрешить отладку по USB?»: отметь «Всегда "
                "разрешать с этого компьютера» и нажми «Разрешить»")
    if why:
        return f"телефон не отвечает ({why.splitlines()[0][:120]}) — кабель на месте?"
    return "не смог разблокировать телефон — аналитику не снял"


REREAD_PAUSES = (0, 45, 120)      # секунды перед каждой попыткой дочитать


def _vision_set_up():
    try:
        import vision
        return bool(vision.available()[0])
    except Exception:
        return False


def _reread_todo(folder, nets):
    """Сети, чьё число модель не прочла, а снимок для перечитывания есть."""
    said = _notes_in(folder)
    out = []
    for net in nets:
        if net in ("tiktok", "shorts"):
            name = SHOT_FILES[net]
            if not said.get(name + "_views") and os.path.isfile(os.path.join(folder, name + ".png")):
                out.append(net)
        elif net == "threads" and os.path.isfile(os.path.join(folder, TH_TIP_FILE)):
            out.append(net)
    return out


def _reread_one(folder, net):
    """Ещё раз спросить модель по сохранённому снимку. True — число есть."""
    VISION_MISS.pop(TITLES[net], None)
    if net == "tiktok":
        seen = _tt_read(os.path.join(folder, "tiktok.png"))
        if not seen.get("просмотры"):
            return False
        shown = _range_of(seen.get("период", ""))
        _views_note(folder, "tiktok", seen["просмотры"], _span(*shown) if shown else "")
        return True
    if net == "shorts":
        views, day = _yt_views(_yt_read(os.path.join(folder, "youtube.png")))
        if not views or (day is None and re.fullmatch(r"\d\d\.\d\d", _notes_in(folder).get("youtube_period", ""))):
            return False                  # свой день: итог за весь график — не его число
        _views_note(folder, "youtube", views, f"{day:%d.%m}" if day
                    else _notes_in(folder).get("youtube_period", ""))
        return True
    if net == "threads":
        tip = os.path.join(folder, TH_TIP_FILE)
        got = _tip_read(tip, TH_ASK, "Threads")
        if not got:
            return False
        when, views = got
        os.replace(tip, os.path.join(folder, "threads.png"))   # в альбом — снимок с подсказкой
        _views_note(folder, "threads", views, f"{when:%d.%m}")
        _note(folder, "threads", f"за {when:%d.%m} — число из подсказки на графике")
        _note(folder, "threads_daywhy", "")
        return True
    return False


def _reread(folder, nets, log=None, pauses=REREAD_PAUSES):
    """Числа, которые модель зрения не прочла при съёмке, — ещё раз с уже
    сохранённых снимков, с паузами: сбой облака (VPN, 429, таймаут) обычно
    проходит за минуты. Телефон для этого не нужен.

    Не вышло и так — в чат идёт настоящая причина, а не «числа нет»."""
    left = _reread_todo(folder, nets)
    if not left:
        return
    for pause in pauses:
        if not left or abort.requested() or (pause and not _vision_set_up()):
            break             # зрение вовсе не настроено — ждать нечего
        time.sleep(pause)
        for net in left:
            if _reread_one(folder, net) and log is not None:
                log.append(f"  {TITLES[net]}: число дочитал со снимка повторно")
        left = _reread_todo(folder, left)
    for net in left:
        why = VISION_MISS.get(TITLES[net])
        if not why:
            continue          # модель ответила — на снимке просто нет числа (прочерки)
        if net == "threads":
            _note(folder, "threads_daywhy", why)
            try:
                os.remove(os.path.join(folder, TH_TIP_FILE))
            except OSError:
                pass
        else:
            _note(folder, SHOT_FILES[net] + "_miss", why)
        if log is not None:
            log.append(f"  {TITLES[net]}: числа нет — {why}")


def _collect_all(nets=None, log=None, days=None, folder=None, fresh=True, full=True):
    """folder — куда снимать (папка дня); fresh — сначала убрать прошлые
    снимки этой папки; full — ещё плитки профилей и Meta Business Suite."""
    folder = folder or shots_dir()
    # Только свежее: в альбом не должны попасть снимки прошлой съёмки, если
    # эта где-то не удалась.
    import glob
    for old in (glob.glob(os.path.join(folder, "*.png"))
                + glob.glob(os.path.join(folder, "notes.json"))) if fresh else []:
        try:
            os.remove(old)
        except OSError:
            pass
    # Сразу после блокировки MIUI ещё «числится» разблокированным при чёрном
    # экране (живьём 29.10: второй сбор подряд снял пустой экран и счёл
    # TikTok «не моим профилем»). Поэтому — проверка снимком и ещё раз.
    try:
        awake = device.unlock() and device.ensure_awake() and device.unlock()
        why = ""
    except adb.AdbError as e:
        # Живьём 29.10: телефон отозвал доверие к компьютеру («device
        # unauthorized»), съёмка упала исключением, и бот промолчал.
        awake, why = False, str(e)
    if not awake:
        if log is not None:
            log.append(_phone_trouble(why))
        return {}
    out = {}
    # Какой период просили — таблица сверяет с ним каждую сеть и не пускает
    # в клетку число за другой период (2026-12-07).
    if days == 1 or days in ("week", "month") or custom_day(days):
        _note(folder, "want", "%s..%s" % tuple(d.isoformat() for d in report_span(
            days if days != 1 else "day")))
    device.keep_awake(True)          # экран гаснет за ~30 с, а сетка грузится дольше
    watch = _StallWatch(ui.dump, log)
    ui.dump = watch
    try:
        for net in nets or config.STATS_APPS:
            if net not in NETS:
                continue
            if abort.requested():                 # «Остановить» — следующую сеть не начинаем
                if log is not None:
                    log.append("  остановлено: остальные сети не снимаю")
                break
            if not _has_app(net):
                continue                          # Facebook есть не на каждом телефоне
            data = collect(net, log, shots=True, days=days, folder=folder, tiles=full)
            why = _net_failed(net, data, folder)
            if why and net not in MBS_NETS and not abort.requested():
                if log is not None:
                    log.append(f"  {TITLES[net]}: не снялось ({why[:90]}) — ещё попытка")
                _mbs_kick()
                again = collect(net, log, shots=True, days=days, folder=folder, tiles=full)
                if again["followers"] is None:
                    again["followers"] = data["followers"]
                data = again
            if data["followers"] is not None or data["videos"]:
                save(net, data)
            out[net] = data
    finally:
        if ui.dump is watch:
            ui.dump = watch.dump
        try:
            device.keep_awake(False)
            device.lock()
        except Exception:
            pass
    if not abort.requested():
        _reread(folder, list(out), log)
    return out


# --------------------------------------------------------------- отчёт

def _snapshot(con, net, before=None):
    q = "SELECT * FROM account_stats WHERE net=?" + jobs._mine()[0]
    args = [net] + list(jobs._mine()[1])
    if before is not None:
        q += " AND at<=?"
        args.append(before)
    row = con.execute(q + " ORDER BY at DESC LIMIT 1", args).fetchone()
    if not row:
        return None
    return {"at": row["at"], "followers": row["followers"],
            "videos": json.loads(row["videos"] or "[]")}


def _fmt(n):
    return f"{int(n):,}".replace(",", " ")


def _plural(n, one, few, many):
    n = abs(int(n)) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    return one if n == 1 else few if 2 <= n <= 4 else many


def _delta(now, then):
    if now is None or then is None:
        return ""
    d = int(now) - int(then)
    return f" ({'+' if d >= 0 else '−'}{_fmt(abs(d))})" if d else " (без изменений)"


def views_gain(now, before, hint=0):
    """Сколько просмотров прибавилось между снимками и сколько вышло новых видео.

    Видео в профиле не подписаны номерами, а новое встаёт ПЕРВЫМ и сдвигает
    остальные. Ищем наименьший сдвиг, при котором старые видео не «потеряли»
    просмотры (они только растут; «1,2 тыс.» округляет — допуск 5 %). Новые —
    целиком в прибавку. (прибавка, новых видео) или (None, 0) — не сопоставить.
    """
    now = [int(v) for v in now]
    before = [int(v) for v in before]
    if not now or not before:
        return None, 0
    # Сколько видео агент сам опубликовал между снимками — пробуем этот сдвиг
    # первым: вирусное новое видео иначе сошло бы за «старое без сдвига».
    order = [hint] + [k for k in range(0, len(now) + 1) if k != hint] if 0 < hint <= len(now) \
        else range(0, len(now) + 1)
    for shift in order:
        pairs = list(zip(now[shift:], before))
        if pairs and all(n >= p * 0.95 for n, p in pairs) or (not pairs and shift == len(now)):
            return sum(now[:shift]) + sum(max(0, n - p) for n, p in pairs), shift
    return None, 0


def _posted(con, net, since):
    """Сколько видео агент опубликовал в эту сеть после `since`."""
    row = con.execute("SELECT COUNT(*) c FROM jobs WHERE status='done' AND done_at>? "
                      "AND (',' || targets || ',') LIKE ?" + jobs._mine()[0],
                      (since, f"%,{net},%") + jobs._mine()[1]).fetchone()
    return row["c"] if row else 0


def report_text(now=None):
    """«Аналитика по аккаунтам» для темы статистики. Пусто — снимков ещё нет."""
    now = now or time.time()
    blocks, total_views, total_subs, known = [], 0, 0, False
    with jobs.connect() as con:
        _table(con)
        for net in config.STATS_APPS:
            last = _snapshot(con, net)
            if not last:
                continue
            day = _snapshot(con, net, before=last["at"] - 20 * 3600)
            month = _snapshot(con, net, before=last["at"] - 27 * 86400)
            title = TITLES.get(net, net)
            old = now - last["at"] > 36 * 3600
            part = [title + (f" (снято {dt.datetime.fromtimestamp(last['at']):%d.%m})" if old else "")]
            if last["followers"] is not None:
                part.append(f"Подписчики: {_fmt(last['followers'])}"
                            + _delta(last["followers"], day and day["followers"])
                            + (f", за 28 дней{_delta(last['followers'], month['followers'])}"
                               if month and month["followers"] is not None else ""))
                if day and day["followers"] is not None:
                    total_subs += last["followers"] - day["followers"]
            videos = last["videos"]
            if videos:
                views = [v["views"] for v in videos]
                gain, fresh = views_gain(views, [v["views"] for v in day["videos"]],
                                         _posted(con, net, day["at"])) \
                    if day and day["videos"] else (None, 0)
                line = (f"Просмотры видео в профиле: {_fmt(sum(views))} "
                        f"({len(videos)} {_plural(len(videos), 'видео', 'видео', 'видео')})")
                if gain is not None:
                    known = True
                    total_views += gain
                    line += f", за сутки +{_fmt(gain)}" + (
                        f" (новых видео: {fresh})" if fresh else "")
                part.append(line)
                if month and month["videos"]:
                    gain28, _ = views_gain(views, [v["views"] for v in month["videos"]])
                    if gain28 is not None:
                        part.append(f"За 28 дней: +{_fmt(gain28)} просмотров")
                top = sorted(videos, key=lambda v: -v["views"])[:3]
                part.append("Самое популярное: " + " · ".join(
                    (f"«{v['title'][:30]}» {_fmt(v['views'])}" if v["title"] else _fmt(v["views"]))
                    for v in top))
                newest = videos[0]
                part.append("Новое видео: " + (f"«{newest['title'][:30]}» — " if newest["title"] else "")
                            + f"{_fmt(newest['views'])} "
                            + _plural(newest["views"], "просмотр", "просмотра", "просмотров"))
            blocks.append("\n".join(part))
    if not blocks:
        return ""
    stamp = dt.datetime.fromtimestamp(now).strftime("%d.%m")
    head = f"📈 Аналитика по аккаунтам — {stamp}"
    if known:
        head += (f"\nЗа сутки во всех сетях: +{_fmt(total_views)} "
                 + _plural(total_views, "просмотр", "просмотра", "просмотров")
                 + f", подписчиков {'+' if total_subs >= 0 else '−'}{_fmt(abs(total_subs))}")
    return head + "\n\n" + "\n\n".join(blocks)


def _request_path():
    return os.path.join(os.path.dirname(config.QUEUE_DIR), "analytics", "requested.json")


def request_now(address="", days=None):
    """Попросили «/stats сейчас» — снять при первой свободной минуте телефона и
    прислать туда, откуда попросили (days — за сколько дней)."""
    os.makedirs(os.path.dirname(_request_path()), exist_ok=True)
    with open(_request_path(), "w", encoding="utf-8") as f:
        json.dump({"address": address, "at": time.time(), "days": days}, f)


def take_request():
    """Забрать просьбу ({"address", "days"}) или None."""
    try:
        with open(_request_path(), encoding="utf-8") as f:
            data = json.load(f)
        os.remove(_request_path())
        return data
    except (OSError, ValueError):
        return None


def due(now=None):
    """Пора ли снимать аналитику: время из ACCOUNT_STATS_TIMES прошло, а сегодня
    ещё не снимали, и бот настроен. Тема статистики не обязательна: снимки
    копятся, и когда её привяжут, «за сутки» и «за 28 дней» уже будет с чем
    сравнить."""
    import telegram_bot

    now = now or dt.datetime.now()
    if not telegram_bot.load_settings()["token"]:
        return False
    if os.path.isfile(_request_path()):
        return True                                   # «/stats сейчас»
    if daily_due(now):
        return True                                   # отчёт: вчера, неделя, месяц
    start = time.mktime(now.date().timetuple())
    with jobs.connect() as con:
        _table(con)
        done = con.execute("SELECT COUNT(*) c FROM account_stats WHERE at>=?"
                           + jobs._mine()[0], (start,) + jobs._mine()[1]).fetchone()["c"]
        # Две попытки в день, не больше: телефон не отвечал — не дёргать
        # его каждые полминуты до полуночи.
        tried = con.execute("SELECT COUNT(*) c FROM events WHERE kind='account_stats' "
                            "AND at>=?" + jobs._mine()[0], (start,) + jobs._mine()[1]
                            ).fetchone()["c"]
    if done or tried >= 2:
        return False
    for hhmm in config.ACCOUNT_STATS_TIMES:
        h, m = map(int, hhmm.split(":"))
        if now >= dt.datetime.combine(now.date(), dt.time(h, m)):
            return True
    return False


# ------------------------------------------ отчёты сами: день, неделя, месяц
#
# «Мне каждый день нужно, чтобы он отправлял стату за полный прошлый день»
# (2026-10-28), «каждый день стата за вчера, каждую неделю за прошедшую
# неделю и каждый месяц за прошедший месяц» (2026-10-29). В одно время —
# `telegram_bot.daily_stats_time()` (по умолчанию config.DAILY_STATS_AT,
# меняется «/stats каждый день 10:00»): каждый день — за вчера, по
# понедельникам — за прошлую неделю (пн–вс), 1-го — за прошлый месяц.
# Пропустили (программа была закрыта) — неделя и месяц догоняют до 3 дней.
#
# Отчёт — альбом, один раз. Если Instagram последний день ещё не открыл
# (время поставили слишком раннее), он переснимается каждые
# DAILY_STATS_RETRY_MIN; в последнюю попытку перед DAILY_STATS_UNTIL альбом
# уходит с тем, что есть, и подписью, за какие дни вышло.
#
# TikTok: календарь сдвинут на день (выбрал 19–25 — показал 18–24, живьём
# 29.10), а сегодняшнюю дату выбрать нельзя. Значит, последний день, который
# он покажет, — позавчера. За вчера он даёт его, с датой в подписи. А неделю
# и месяц целиком — только назавтра, поэтому в понедельник и 1-го TikTok не
# снимается: он приходит отдельным снимком на следующий день (часть
# «tiktok»), когда период у него полный.

REPORT_KINDS = ("day", "week", "month")
TT_LAG_DAYS = 2              # через сколько дней после конца периода TikTok его досчитал
CATCH_UP_DAYS = 3            # неделя и месяц — не позже стольких дней после конца

# Чей последний день ждать. YouTube — нет: дата у него в подсказке на
# холсте, её видно на снимке, а прочесть нечем.
WAIT_FOR = {"main": ("reels",), "tiktok": ("tiktok",)}


def report_title(kind, first, last, part="main"):
    what = "TikTok" if part == "tiktok" else "Статистика"
    if kind == "day":
        return f"📊 {what} за вчера, {first:%d.%m}"
    if kind == "week":
        return f"📊 {what} за прошлую неделю, {first:%d.%m}–{last:%d.%m}"
    return f"📊 {what} за {MONTH_NAMES[first.month - 1]} {first.year}"


def _report_events(kind, first):
    """[(время, «часть состояние»)] отчёта: «main try», «tiktok wait», «main sent»…"""
    tag = f"{kind}:{first.isoformat()}:"
    with jobs.connect() as con:
        rows = con.execute("SELECT at, payload FROM events WHERE kind='stats_report' AND payload LIKE ?"
                           + jobs._mine()[0], (tag + "%",) + jobs._mine()[1]).fetchall()
    return [(r["at"], r["payload"][len(tag):]) for r in rows]


def _report_log(kind, first, what):
    jobs.log_event("stats_report", f"{kind}:{first.isoformat()}:{what}")


ANSWERED_KIND = {1: "day", "week": "week", "month": "month"}


def answered(days, today=None):
    """/stats за вчера (неделю, месяц) только что дошёл до человека — это и
    есть отчёт за этот период: свой отчёт за него следом не шлём.
    2026-10-30: «он зачем-то ещё раз стату отправил, хотя я не просил» —
    ежедневный отчёт за вчера ушёл через 4 минуты после /stats с теми же
    цифрами (программу перезапускали обновлением, и отчёт ещё не уходил)."""
    kind = ANSWERED_KIND.get(days)
    if kind:
        first, _ = report_span(kind, today)
        _report_log(kind, first, "main sent")


def _plan_day(kind, today):
    """«Сегодня» планового отчёта: для недели — понедельник этой недели (тогда
    7 дней по вчера — ровно прошлая неделя пн–вс, и во вторник догоняется та
    же неделя, а не новая каждый день), для остальных — сегодня."""
    return today - dt.timedelta(days=today.weekday()) if kind == "week" else today


def reports_due(now=None):
    """Какие отчёты пора снимать: [(вид, часть)] по порядку — день, неделя, месяц."""
    import telegram_bot

    now = now or dt.datetime.now()
    at = telegram_bot.daily_stats_time()
    if not at or not telegram_bot.load_settings()["token"]:
        return []
    h, m = map(int, at.split(":"))
    if now < dt.datetime.combine(now.date(), dt.time(h, m)):
        return []
    stamp = time.mktime(now.timetuple())
    out = []
    wanted = telegram_bot.stats_kinds()           # какие отчёты включены (окно, 2026-11-18)
    for kind in REPORT_KINDS:
        if kind not in wanted:
            continue
        first, last = report_span(kind, _plan_day(kind, now.date()))
        late = (now.date() - last).days
        if kind != "day" and late > CATCH_UP_DAYS:
            continue
        events = _report_events(kind, first)
        said = {what for _, what in events}
        for part in ("main", "tiktok"):
            if part == "tiktok" and ("tiktok wait" not in said or late < TT_LAG_DAYS):
                continue
            if f"{part} sent" in said:
                continue
            tries = [t for t, what in events if what == part + " try"]
            if tries and stamp - max(tries) < config.DAILY_STATS_RETRY_MIN * 60:
                continue
            out.append((kind, part))
    return out


def daily_due(now=None):
    """Пора снимать какой-нибудь отчёт (день, неделю, месяц)."""
    return bool(reports_due(now))


def _behind(folder, nets, last, wait_for):
    """Сети, чьего снимка по последний день периода в папке нет."""
    said = _notes_in(folder)
    return [net for net in nets
            if not os.path.isfile(os.path.join(folder, SHOT_FILES[net] + ".png"))
            or (net in wait_for and said.get(SHOT_FILES[net] + "_end") != last.isoformat())]


def report_run(kind, part="main", log=None):
    """Одна попытка отчёта. Готово — альбом в тему статистики (нет темы —
    владельцу). Возвращает {сеть: данные} снятого."""
    import telegram_bot

    now = dt.datetime.now()
    first, last = report_span(kind, _plan_day(kind, now.date()))
    folder = report_dir(kind, first)
    events = _report_events(kind, first)
    fresh = not any(what == part + " try" for _, what in events)
    _report_log(kind, first, part + " try")
    nets = [n for n in config.STATS_APPS if n in SHOTS and _has_app(n)]
    # Неделя и месяц сразу после конца — TikTok ещё не досчитал: он назавтра.
    later_tt = (kind != "day" and part == "main" and "tiktok" in nets
                and (now.date() - last).days < TT_LAG_DAYS)
    if part == "tiktok":
        nets = [n for n in nets if n == "tiktok"]
    elif later_tt:
        nets = [n for n in nets if n != "tiktok"]
    wait_for = WAIT_FOR[part] if kind == "day" or part == "tiktok" else WAIT_FOR["main"]
    todo = nets if fresh else _behind(folder, nets, last, wait_for)
    for net in todo:                                  # прошлая отметка — не в счёт
        _note(folder, SHOT_FILES[net] + "_end", "")
    days = 1 if kind == "day" else kind
    global SPAN_TODAY
    SPAN_TODAY = _plan_day(kind, now.date())        # сети снимают тот же период
    try:
        out = _collect_all(todo, log, days=days, folder=folder, fresh=fresh and part == "main",
                           full=False) if todo else {}
    finally:
        SPAN_TODAY = None
    if abort.requested():
        # Остановили посреди съёмки — недоснятый отчёт не шлём: доснимется
        # следующей попыткой (снятое лежит в его папке).
        return out
    behind = _behind(folder, nets, last, wait_for)
    h, m = map(int, config.DAILY_STATS_UNTIL.split(":"))
    again = now + dt.timedelta(minutes=config.DAILY_STATS_RETRY_MIN)
    title = report_title(kind, first, last, part)
    if behind and again <= dt.datetime.combine(now.date(), dt.time(h, m)):
        if log is not None:
            log.append(f"{title[2:]}: ещё не посчитали " + ", ".join(TITLES[n] for n in behind)
                       + f" — пересниму в {again:%H:%M}")
        return out
    if later_tt:
        _report_log(kind, first, "tiktok wait")
        when = last + dt.timedelta(days=TT_LAG_DAYS)
        title += ("\nTikTok пришлю " + ("завтра" if when == now.date() + dt.timedelta(days=1)
                                         else f"{when:%d.%m}")
                  + ": он считает статистику с отставанием на два дня")
    sent = telegram_bot.send_report(shots_in(folder, nets), title, numbers_text(folder, nets),
                                    table=numbers_table(folder, title.splitlines()[0], nets))
    _report_log(kind, first, f"{part} {'sent' if sent else 'not sent'}")
    if log is not None:
        log.append(f"{title.splitlines()[0][2:]}: " + ("отправлено" if sent else
                                                       "отправить не вышло — попробую позже"))
    return out
