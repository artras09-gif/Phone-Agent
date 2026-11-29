"""Расписание дня.

Ключевая идея: заданное время — это не точка, а центр окна. Публикация
ровно в 12:00:00 каждый день видна в логах платформы за неделю, поэтому
каждый запуск смещается на случайную величину, и число сессий тоже плавает.
"""
import datetime as dt
import os
import random
import time

import config
import jobs
import plan
import postspec
import poster
import runlog
import session
# Наверху, а не внутри функции: `telegram_bot` тянет scheduler только лениво,
# из тела обработчика, так что кольца здесь не возникает.
import telegram_bot


# План, по которому служба работает прямо сейчас. Время внутри окна
# разыгрывается заново при каждом вызове `_plan_for_today`, поэтому показывать
# в интерфейсе свежий розыгрыш нельзя — там прыгали бы цифры, не совпадающие
# с тем, что служба реально собирается делать. Она публикует свой план сюда.
CURRENT = {"day": None, "items": [], "done": set()}


def _publish(day, items, done):
    CURRENT["day"], CURRENT["items"], CURRENT["done"] = day, items, done


def _plan_for_today(day=None):
    """Список (время, вид, параметр) на сегодня со случайным разбросом.

    Параметр сессии — пара (приложение, секунд); у публикации его нет.
    """
    today = day or dt.date.today()
    items = []

    for hhmm in config.POST_TIMES:
        h, m = map(int, hhmm.split(":"))
        base = dt.datetime.combine(today, dt.time(h, m))
        shift = random.uniform(-config.JITTER_MIN, config.JITTER_MIN)
        items.append((base + dt.timedelta(minutes=shift), "post", None))

    # Свои правила из plan.json заменяют часы из config: если человек
    # расписал день сам, подмешивать к нему случайные сессии незачем.
    rules = plan.load()
    if rules:
        for when, app, seconds in plan.for_date(today, rules):
            items.append((when, "session", (app, seconds)))
    else:
        # Число сессий в день тоже не должно быть одинаковым.
        times = list(config.SESSION_TIMES)
        random.shuffle(times)
        keep = times[:random.randint(max(1, len(times) - 2), len(times))]
        for hhmm in keep:
            h, m = map(int, hhmm.split(":"))
            base = dt.datetime.combine(today, dt.time(h, m))
            shift = random.uniform(-config.JITTER_MIN, config.JITTER_MIN)
            items.append((base + dt.timedelta(minutes=shift), "session",
                          (random.choice(config.DEFAULT_SESSION_APPS), None)))

    # Подборка ссылок в Telegram. Без разброса и БЕЗ пропуска задним числом
    # (см. `_already_past`): телефона это не касается, а письмо, отложенное
    # до завтра из-за того, что службу подняли в 21:05, — просто потерянное
    # письмо.
    for hhmm in config.LINKS_DIGEST_TIMES:
        h, m = map(int, hhmm.split(":"))
        items.append((dt.datetime.combine(today, dt.time(h, m)), "links", None))

    items.sort(key=lambda x: x[0])
    return items


def _already_past(items, now):
    """Пункты, время которых прошло ДО запуска службы, — считаем пропущенными.

    Иначе старт в середине дня выстреливал бы пачкой: цикл выполняет всё,
    у чего время наступило, и служба, поднятая в три часа ночи, тут же
    уходила в получасовую сессию, назначенную на полночь. Слот, который
    служба проспала, надо пропустить, а не догонять.
    """
    # Подборка ссылок — исключение: она ничего не делает с телефоном, и
    # повторить её не страшно (уже отправленное второй раз не приходит,
    # отметка `sent` в базе). Пропускать её задним числом значило бы молча
    # съедать письмо у того, кто поднял службу вечером.
    return {i for i, (when, kind, _) in enumerate(items)
            if when < now and kind != "links"}


def _plan_text(items):
    """План дня в человеческом виде — в уведомление и в команду serve."""
    lines = []
    for when, kind, arg in items:
        if kind == "links":
            lines.append(f"{when:%H:%M} — подборка ссылок в Telegram")
            continue
        if kind != "session":
            lines.append(f"{when:%H:%M} — публикация")
            continue
        app, seconds = arg
        length = f", {seconds / 60:.0f} мин" if seconds else ""
        lines.append(f"{when:%H:%M} — сессия {app}{length}")
    return "\n".join(lines) or "на сегодня ничего не запланировано"


VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm")

# Меньше этого видео не бывает даже у самого короткого ролика: секунда 720p
# весит сотни килобайт. Порог стоит затем, что в очередь попадало ЧТО УГОДНО —
# оборванная закачка, пустышка, случайный файл, — и агент честно нёс это на
# телефон и открывал редактор публикации. Ловим на входе, а не на экране.
MIN_VIDEO_BYTES = 64 * 1024

# Начало файла у mkv/webm. Записано числами, чтобы не зависеть от того,
# как редактор обойдётся с непечатаемыми байтами в литерале.
EBML = bytes((0x1A, 0x45, 0xDF, 0xA3))


def looks_like_video(path):
    """Похоже ли на видео. Возвращает причину отказа или None, если похоже."""
    if not path.lower().endswith(VIDEO_EXT):
        return "нужен видеофайл: mp4, mov, mkv или webm"
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return f"файл не читается: {e}"
    if size < MIN_VIDEO_BYTES:
        return f"файл слишком мал для видео ({size} байт) — похоже, битый"
    # Контейнер узнаём по началу файла: у mp4/mov это «ftyp» с четвёртого
    # байта, у mkv/webm — сигнатура EBML. Дешевле и надёжнее, чем верить
    # расширению: переименовать картинку в .mp4 может кто угодно.
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError as e:
        return f"файл не читается: {e}"
    if head[4:8] == b"ftyp" or head[:4] == EBML:
        return None
    return "это не видео: файл не похож ни на mp4, ни на mkv"


def scan_watch_dir(targets="tiktok"):
    """Видео, брошенные в watch/, попадают в очередь.

    Описание берётся из одноимённого .txt рядом с файлом. `targets` — куда
    постить, если в .txt это не сказано: окно передаёт сюда соцсети, отмеченные
    на вкладке «Очередь». Раньше здесь намертво стоял «tiktok», и видео,
    перетащенное в окно, уходило только в TikTok, что бы ни было выбрано
    (жалоба 2026-10-14).
    """
    targets = normalize_targets(targets) or "tiktok"
    added = []
    for name in sorted(os.listdir(config.WATCH_DIR)):
        src = os.path.join(config.WATCH_DIR, name)
        if not os.path.isfile(src) or not name.lower().endswith(VIDEO_EXT):
            continue

        why = looks_like_video(src)
        if why:
            # Не удаляем и не публикуем: перекладываем в сторону и говорим.
            # Тихо проглотить чужой файл хуже, чем оставить его на виду.
            bad = os.path.join(config.WATCH_DIR, "не-видео")
            os.makedirs(bad, exist_ok=True)
            try:
                os.replace(src, os.path.join(bad, name))
            except OSError:
                pass
            jobs.log_event("skip", f"{name}: {why}")
            runlog.Log(f"не беру «{name}»: {why}")
            continue

        caption = ""
        txt = os.path.splitext(src)[0] + ".txt"
        if os.path.exists(txt):
            with open(txt, encoding="utf-8") as f:
                caption = f.read().strip()
        # .txt пишется тем же шаблоном, что и подпись в боте (`postspec`):
        # «куда», «когда», «описание». Свободный текст без строк-ключей —
        # описание для TikTok, как было.
        spec = None
        if postspec.is_template(caption):
            try:
                spec = postspec.parse(caption)
            except postspec.SpecError as e:
                jobs.log_event("skip", f"{name}: {e}")
                runlog.Log(f"не беру «{name}»: {e}")
                continue

        # То же видео второй раз — не ставим (живьём 2026-10-16: видео
        # попало в очередь дважды и вышло в Instagram два раза).
        fp = jobs.video_fingerprint(src)
        want = targets if spec is None else ",".join(spec["targets"])
        twin = jobs.duplicate_of(fp, want)
        if twin is not None:
            try:
                os.remove(src)
                if os.path.exists(txt):
                    os.remove(txt)
            except OSError:
                pass
            DUPLICATES.append((name, twin["id"], twin["status"]))
            runlog.Log(f"«{name}» уже есть: задача #{twin['id']} ({twin['status']}) "
                       "— второй раз не ставлю")
            continue

        # Одинаковое имя не затирает файл задачи, которая ещё ждёт.
        dst = os.path.join(config.QUEUE_DIR, name)
        stem, ext = os.path.splitext(dst)
        n = 2
        while os.path.exists(dst):
            dst, n = f"{stem} ({n}){ext}", n + 1
        os.replace(src, dst)
        if os.path.exists(txt):
            os.remove(txt)

        if spec is None:
            job_id = jobs.add(dst, caption, targets=targets, fingerprint=fp)
        else:
            job_id = jobs.add(dst, spec["caption"], targets=",".join(spec["targets"]),
                              run_at=spec["when"].timestamp() if spec["when"] else None,
                              captions=spec["captions"], exact=spec["exact"],
                              fingerprint=fp)
        added.append((job_id, name))
    return added


# Видео, не поставленные как повтор: (имя, номер прежней задачи, её статус).
# Окно забирает отсюда, чтобы сказать человеку, почему файл не встал.
DUPLICATES = []


def _tell_failure(target, report):
    """Публикация сорвалась — снимок экрана и что на нём, владельцу бота.

    Раньше человек фотографировал монитор и телефон, а разбирать причину
    приходилось по фото (2026-10-14). Теперь бот присылает сам: снимок с
    телефона и список кнопок экрана — по ним видно, какой подписи не нашлось.
    """
    try:
        import telegram_bot

        if not telegram_bot.load_settings()["token"]:
            return
        shot, screen = poster.failure_files(poster.LAST_FAIL.get("dir", ""))
        title = postspec.TITLES.get(target, target)
        # Причина словами: строка «ОШИБКА», иначе — последняя содержательная
        # («не смог разблокировать телефон», «сбой публикации: …»). Раньше в
        # бот приходило голое «не опубликовал» — понять по нему нечего.
        lines = [ln.strip() for ln in str(report).splitlines() if ln.strip()]
        error = next((ln for ln in lines if "ОШИБКА" in ln), None) \
            or next((ln for ln in reversed(lines) if not ln.startswith("===")
                     and "приложение закрыто" not in ln), "не опубликовал")
        telegram_bot.alert(f"❌ {title}: {error[:900]}", image=shot)
        if screen:
            owner = telegram_bot.load_settings()["owner"]
            telegram_bot.send(f"Что было на экране ({title}):\n{screen[:3500]}",
                              preview=False, chat_id=owner)
    except Exception:
        pass                         # отчёт о сбое не должен ронять публикацию


def normalize_targets(value):
    """Список соцсетей из окна («tiktok,reels» или список) -> «tiktok,reels».

    Неизвестное отбрасывается: опечатка не должна создавать задачу в сеть,
    которой нет. Порядок — как в рецептах, повторы убираются.
    """
    if isinstance(value, str):
        value = value.split(",")
    known = list(postspec.TITLES)
    wanted = {str(v).strip().lower() for v in (value or []) if str(v).strip()}
    return ",".join(t for t in known if t in wanted)


def run_post_job(notify=None, job_id=None):
    """Опубликовать задачу: указанную или первую подошедшую по времени.

    `job_id` нужен боту: он присылает конкретное видео и ждёт отчёт именно по
    нему, а не по тому, что случайно оказалось первым в очереди.
    """
    job = jobs.by_id(job_id) if job_id is not None else jobs.due()
    if job is None:
        return f"задачи #{job_id} нет" if job_id is not None else "очередь пуста"

    # Отчёты — туда, откуда заказали (группа и её тема). Пост, вышедший по
    # времени, публикует сторож окна: без этого отчёт ушёл бы владельцу.
    restore = _reply_from(job)
    try:
        return _post_job(job, notify)
    finally:
        restore()


def _youtube_extra(job, captions):
    """YouTube: полное описание и теги. Теги подобраны при черновике (бот
    показал их человеку) — берём те же; нет — подбирает модель сейчас."""
    full = str(captions.get("shorts_description") or job["caption"] or "").strip()
    tags = captions.get("shorts_tags")
    if tags is None and config.YT_TAGS:
        import yttags
        tags = yttags.suggest(full)
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    return {"description": full, "tags": list(tags or [])}


def _reply_from(job):
    """Направить ответы бота в чат задачи; вернуть, как было."""
    try:
        chat = job["chat"]
    except (IndexError, KeyError):
        chat = ""
    if not chat:
        return lambda: None
    import telegram_bot

    if chat.startswith("-") and chat.partition(":")[0] not in telegram_bot.allowed_groups():
        return lambda: None          # бота из чата убрали — отчёт владельцу
    was = (telegram_bot.current_chat(), telegram_bot.current_thread(),
           telegram_bot.in_group())
    telegram_bot.reply_to(chat)
    return lambda: telegram_bot.set_reply(was[0], thread=was[1], group=was[2])


def _post_job(job, notify):
    # Дневного лимита постов нет (снят по просьбе 2026-10-28: «этот лимит не
    # нужен»). Раньше задача без названного времени, упёршись в 3 поста за
    # день, переносилась на завтра. Сколько выпускать — решает человек.

    # «Публикуется»: в очереди её уже нет, удалить посреди публикации нельзя,
    # сторож не возьмёт второй раз (раньше задача весь пост висела «ждёт»).
    jobs.set_status(job["id"], "running")

    late = time.time() - (job["run_at"] or time.time())
    if job["exact"] and late > 15 * 60 and notify:
        notify(f"задача #{job['id']}: опаздываю на {late / 60:.0f} мин "
               "(программа или телефон были недоступны) — публикую сейчас")

    captions = jobs.captions_of(job)
    results, ok_all = [], True
    # Что стало с каждой сетью — в базу по ходу дела (`jobs.went`): по этому
    # «Повторить» берёт только несостоявшиеся сети, а запасы и архив узнают,
    # что видео наконец вышло везде. went — вышло; unsure — кнопку нажали, а
    # загрузка не подтверждена (повторять вслепую нельзя: вышло бы дважды).
    went, unsure, skipped = [], [], []
    for target in [t.strip() for t in job["targets"].split(",") if t.strip()]:
        text = captions.get(target) or job["caption"]
        if target == "shorts" and target not in captions:
            text = postspec.shorts_title(text)
        text = postspec.fit(text, target)
        extra = _youtube_extra(job, captions) if target == "shorts" else None
        cover = jobs.cover_of(job)
        if cover:
            extra = {**(extra or {}), "cover": cover}       # обложка из альбома (30.11)
        missing = _missing_app(target)
        if missing:
            # Facebook стоит не на каждом телефоне, а «все сети» по умолчанию
            # включают и его. Пропуск — не сбой: пост во все остальные вышел.
            results.append(missing)
            if notify:
                notify(missing)
            skipped.append(target)
            jobs.set_went(job["id"], went, unsure, skipped=skipped)
            continue
        try:
            ok, report = (poster.post(job["video_path"], text, target, extra=extra) if extra
                          else poster.post(job["video_path"], text, target))
        except Exception as e:
            # Падение посреди маршрута не должно оставлять задачу «ждущей»:
            # сторож очереди повторял бы её каждые 10 с, а расписание ждало бы
            # её вечно (сессии уступают телефон подошедшей публикации).
            ok, report = False, f"{target}: сбой публикации: {type(e).__name__}: {e}"
        ok_all &= ok
        results.append(report)
        if notify:
            notify(report)
        if ok:
            went.append(target)
        stuck = not ok and bool(poster.LAST_FAIL.get("upload_unconfirmed"))
        if stuck:
            unsure.append(target)
        jobs.set_went(job["id"], went, unsure, skipped=skipped)
        if not ok:
            _tell_failure(target, report)
            if stuck:
                break                       # приложение остаётся на экране

    jobs.mark(job["id"], "done" if ok_all else "failed", "\n\n".join(results))
    shelf = _shelve(job, ok_all)
    if shelf:
        results.append(shelf)
        if notify:
            notify(shelf)
    if not ok_all:
        _offer_retry(job["id"])
    return "\n\n".join(results)


def _missing_app(target):
    """Строка «приложения нет — пропускаю» или "" (есть или проверять не надо).

    Только для маршрутов с `optional_app` (Facebook): у остальных сетей
    отсутствие приложения — настоящая поломка, и о ней пусть кричит `poster`.
    """
    try:
        recipe = poster.load_recipes().get(target) or {}
    except (OSError, ValueError):
        return ""
    if not recipe.get("optional_app") or not recipe.get("package"):
        return ""
    import adb

    try:
        there = bool((adb.shell(f"pm path {recipe['package']}", check=False) or "").strip())
    except adb.AdbError:
        return ""                # телефон не ответил — пусть разбирается poster
    if there:
        return ""
    title = recipe.get("title", target)
    return f"{title}: приложения нет на этом телефоне — пропускаю"


def _offer_retry(job_id):
    """Пост вышел не везде — кнопка «Повторить» в чат задачи (`telegram_bot`).
    Сбой здесь ничего не портит: повторить можно и прислав видео заново."""
    try:
        import telegram_bot

        telegram_bot.offer_retry(jobs.by_id(job_id))
    except Exception:                            # noqa: BLE001
        pass


def _shelve(job, ok_all):
    """Видео из бота: в архив и из запасов (`telegram_bot.shelve`). Строка
    для отчёта или "". Сбой здесь публикацию не портит — она уже вышла."""
    try:
        import telegram_bot

        return telegram_bot.shelve(job, ok_all)
    except Exception as e:                       # noqa: BLE001
        return f"📦 Архив и запасы: сбой {type(e).__name__}: {e}"


# Короче этого кусок не запускаем: две минуты — это разблокировка, открытие
# приложения и пара роликов, сессией это уже не назовёшь.
MIN_PIECE_SEC = 120


def trimmed(seconds, late):
    """Сколько смотреть, если сессия стартует с опозданием на `late` секунд.

    Сессия по расписанию должна кончиться там же, где по плану: каждый кусок
    смешанного блока тратит сверх своих минут ещё 15-40 с на разблокировку и
    открытие приложения, и без поправки блок уползал за окно (замер
    2026-10-08: в окне 21-22 при трёх сетях — до 1.6 мин в 180 случаях из
    300). Опоздание больше минуты вычитается; осталось меньше
    MIN_PIECE_SEC — кусок пропускается (None).
    """
    if not seconds:
        return seconds
    if late <= 60:
        return seconds
    left = seconds - late
    return left if left >= MIN_PIECE_SEC else None


def carry_over(items, done, running, day_start):
    """Что из вчерашнего плана перенести в сегодняшний при смене суток.

    Смешанный блок через полночь («23:30-00:30») строится в день начала, и
    его куски после 00:00 стоят на завтрашнюю дату. Раньше в полночь план
    просто перестраивался, и эти куски пропадали (симуляция 2026-10-08).
    Переносим всё, что ещё не сделано и стоит на новые сутки, плюс идущий
    сейчас кусок — по нему считается «продолжение блока».
    """
    out = []
    for i, item in enumerate(items):
        if i == running or (i not in done and item[0] >= day_start):
            out.append((item, i in done or i == running, i == running))
    return out


def chained(items, i, now=None):
    """Сразу за пунктом i идёт сессия (кусок того же блока `plan._mix`)?

    Тогда телефон после сессии не блокируем. «Сразу» — начало следующей не
    позже чем через 3 минуты после планового конца этой.
    """
    when, kind, arg = items[i]
    if kind != "session" or not arg or not arg[1]:
        return False
    end = max(when, now or when) + dt.timedelta(seconds=arg[1] + 180)
    return any(k == "session" and w <= end
               for w, k, _ in items[i + 1:i + 2])


def run_session(app, seconds=None, notify=None, manual=False, keep_open=False):
    """Одна сессия. `seconds` задан — значит её поставил человек в plan.json.

    Дневной лимит на такие не распространяется: он стоит против разгона
    случайного расписания, а расписанное руками — это уже решение. По той же
    причине его не считает `manual` — нажатие кнопки в окне. Раньше кнопка на
    исчерпанном лимите молча ничего не делала.
    """
    if not manual and seconds is None \
            and jobs.sessions_today() >= config.MAX_SESSIONS_PER_DAY:
        return "дневной лимит сессий исчерпан"
    started = time.time()
    report = session.browse(app, seconds, keep_open=keep_open)
    took = (time.time() - started) / 60
    # Длительность — для статистики дня: в самом отчёте только план.
    jobs.log_event("session", f"{report}\nдлилась: {took:.0f} мин")
    _tell_stats(report, took)
    if notify:
        notify(report)
    return report


def _tell_stats(report, minutes):
    """Коротко о сессии — в тему статистики группы, если она привязана."""
    try:
        if not config.STATS_PER_SESSION:
            return
        import daystats
        import telegram_bot

        telegram_bot.post_stats(daystats.session_text(report, minutes))
    except Exception:
        pass                      # статистика не должна ронять сессию


def maybe_day_stats(now=None):
    """Пора итога дня — отправить (сам `day_stats` не шлёт дважды).

    Не через расписание дня: тему статистики могут привязать посреди дня, а
    план дня уже разыгран. И не задним числом за вчера: открыли программу
    утром — вчерашний итог уже не новость.
    """
    now = now or dt.datetime.now()
    said = []
    for hhmm in config.STATS_TIMES:
        h, m = map(int, hhmm.split(":"))
        if now >= dt.datetime.combine(now.date(), dt.time(h, m)):
            try:
                import telegram_bot

                done = telegram_bot.day_stats(hhmm)
                if done:
                    said.append(done)
            except Exception as e:
                jobs.log_event("error", f"итог дня: {e}")
    return said


def _maybe_watch(watch, record, tag):
    """Окно трансляции на время одного действия, если попросили."""
    import contextlib

    if not watch:
        return contextlib.nullcontext()

    import mirror
    path = None
    if record:
        path = os.path.join(config.LOG_DIR,
                            f"{dt.datetime.now():%Y-%m-%d_%H-%M-%S}_{tag}.mp4")
    return mirror.watch(title=f"PhoneAgent — {tag}", record=path)


def serve(notify=None, watch=False, record=False, should_stop=None):
    """Главный цикл службы. Спит, просыпается по плану, работает.

    `should_stop` — необязательная проверка «пора выходить». Нужна там, где
    службу нельзя прибить Ctrl+C: в веб-интерфейсе она живёт фоновым потоком
    и выключается кнопкой. Проверяется часто, а не раз в полминуты, иначе
    выключатель отзывался бы с задержкой.
    """
    # Не `plan`: так называется модуль правил, и затенять его тут нельзя.
    schedule = _plan_for_today()
    schedule_day = dt.date.today()
    done = _already_past(schedule, dt.datetime.now())
    _publish(schedule_day, schedule, done)

    # План дня — в консоль, не в Telegram: в бот он сыпался каждое утро вместе
    # с журналами сессий («зачем-то эту хуйню отправляет», 2026-10-16).
    missed = f"\n(пропущено, время уже прошло: {len(done)})" if done else ""
    print("План на сегодня:\n" + _plan_text(schedule) + missed, flush=True)

    while True:
        if should_stop is not None and should_stop():
            return "служба остановлена"

        now = dt.datetime.now()

        if now.date() != schedule_day:
            schedule = _plan_for_today()
            schedule_day = now.date()
            done = _already_past(schedule, now)
            _publish(schedule_day, schedule, done)
            print("План на сегодня:\n" + _plan_text(schedule), flush=True)

        if config.stop_requested():
            # Спим кусками, а не одним махом: под стоп-краном служба проводит
            # почти всё время, и просьбу выйти надо замечать здесь так же
            # быстро, как в рабочем цикле ниже. Иначе остановка телефона
            # занимала полминуты вместо секунды.
            for _ in range(30):
                if should_stop is not None and should_stop():
                    return "служба остановлена"
                time.sleep(1)
            continue

        for i, (when, kind, arg) in enumerate(schedule):
            if i in done or now < when:
                continue
            done.add(i)

            # Подборка идёт мимо телефона: ни окна с экраном, ни записи,
            # ни ожидания, пока освободится устройство.
            if kind == "links":
                try:
                    said = telegram_bot.digest()
                    if said and notify:
                        notify(said)
                except Exception as e:
                    jobs.log_event("error", f"подборка ссылок: {e}")
                continue

            app, seconds = arg if kind == "session" else (None, None)
            try:
                with _maybe_watch(watch, record,
                                  "post" if kind == "post" else f"сессия {app}"):
                    if kind == "post":
                        scan_watch_dir()
                        run_post_job(notify)
                    else:
                        # Журнал сессии в бот не шлём — только цифры в тему
                        # статистики (`_tell_stats`), если она привязана.
                        run_session(app, seconds, None,
                                    keep_open=chained(schedule, i, now))
            except Exception as e:                     # служба не должна падать
                msg = f"сбой {kind}: {type(e).__name__}: {e}"
                jobs.log_event("error", msg)
                if notify:
                    notify(msg)

        try:
            import accstats

            if accstats.due(now):
                accstats.collect_all(log=runlog.Log("аналитика аккаунтов"))
        except Exception as e:
            jobs.log_event("error", f"аналитика аккаунтов: {e}")

        try:
            import routecheck

            if routecheck.due(now):
                routecheck.run(runlog.Log("пробная публикация"))
        except Exception as e:
            jobs.log_event("error", f"пробная публикация: {e}")

        for said in maybe_day_stats(now):
            if notify:
                notify(said)

        # Очередь смотрим саму по себе, не только в часы POST_TIMES.
        # Иначе задача с назначенным временем («в 18:30» в подписи боту) не
        # публиковалась бы никогда: часов публикации может не быть вовсе,
        # и по умолчанию их нет.
        try:
            if jobs.due() is not None:
                run_post_job(notify)
        except Exception as e:
            msg = f"сбой публикации: {type(e).__name__}: {e}"
            jobs.log_event("error", msg)
            if notify:
                notify(msg)

        # Новые видео в watch/ подхватываем и вне расписания.
        try:
            for job_id, name in scan_watch_dir():
                if notify:
                    notify(f"принято в очередь #{job_id}: {name}")
        except OSError:
            pass

        # Спим кусками: выключатель в интерфейсе должен срабатывать сразу,
        # а не досиживать полминуты до конца паузы.
        for _ in range(30):
            if should_stop is not None and should_stop():
                return "служба остановлена"
            time.sleep(1)
