"""Прогнать все проверки, которым не нужен телефон, — сколько угодно раз.

    python scratchpad\all_tests.py          один круг
    python scratchpad\all_tests.py 8        восемь кругов подряд

Круги нужны не для красоты: половина этого проекта — случайные величины
(разброс расписания, свайпы, моменты лайка, розыгрыш сессий). Проверка,
прошедшая один раз, могла просто попасть в удачный розыгрыш. Здесь считается
и то, сколько раз каждая проверка сошлась из скольких.

Тесты, которым нужен живой телефон (link_live, link_debug, adb_multi,
fleet_*), сюда не берутся: их место — на столе с воткнутым кабелем.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)

# Каждый прогон — отдельный процесс: тесты подменяют друг другу модули
# (session.ui.dump, jobs.add_link), и в одном процессе они бы перемешались.
TESTS = [
    ("selftest.py", "логика без телефона: очередь, расписание, разбор"),
    ("scratchpad/links_digest.py", "подборка ссылок в Telegram"),
    ("scratchpad/link_save.py", "ссылки в TikTok: все ветки отказа"),
    ("scratchpad/link_points.py", "ссылки в Shorts и Reels по точкам"),
    ("scratchpad/links_all_nets.py", "ссылки во всех трёх сетях: селекторы"),
    ("scratchpad/fb_feed.py", "лента Facebook Reels: рецепт против живого дерева"),
    ("scratchpad/fb_post.py", "публикация в Facebook Reels: сеть, пропуск без приложения, «Next» по месту"),
    ("scratchpad/adb_heal.py", "слепой сервер adb: перезапуск с занятым портом, не чаще раза в минуту"),
    ("scratchpad/usb_diag_test.py", "журнал отключений: adb против Windows, место, простой, коды ошибок, разбор"),
    ("scratchpad/hub_blind.py", "много телефонов: adb перезапускается только после 20 с тишины, журнал «пропал/вернулся», автоповорот заблокирован"),
    ("scratchpad/adb_lost.py", "потеря конкретных телефонов: лечение, повтор команды, окно"),
    ("scratchpad/tiktok_gallery.py", "галерея TikTok: наш ролик по подписи длины, даже когда id сменились"),
    ("scratchpad/threads_net.py", "Threads: пост и статистика без прогрева, свежий ролик, чужой черновик"),
    ("scratchpad/post_helper.py", "модель в публикации: расчистить экран (список тем Threads), но не публиковать"),
    ("scratchpad/bot_setup.py", "настройки бота в окне: дела по темам, расписание статистики, запреты"),
    ("scratchpad/quote_paths.py", "путь к видео уходит на телефон в кавычках"),
    ("scratchpad/never_publish.py", "НИЧЕГО не отправляет и не публикует само"),
    ("scratchpad/keys_ui.py", "ключи и адреса вписываются мышкой в окне"),
    ("scratchpad/key_only.py", "вставил один ключ — и всё работает"),
    ("scratchpad/liked_counter.py", "счётчик лайков у УЖЕ лайкнутого ролика"),
    ("scratchpad/bot_keyboard.py", "кнопки бота: ссылки и постинг"),
    ("scratchpad/bot_open.py", "бот открыт всем: ответ уходит написавшему"),
    ("scratchpad/link_probe_html.py", "разметка калибровки точек"),
    ("scratchpad/deep_watch.py", "залипание: досмотреть ролик целиком"),
    ("scratchpad/decide_frame.py", "решение по живому кадру, а не из потока"),
    ("scratchpad/habits_2.py", "чистка кадров, второй вид залипания, язык"),
    ("scratchpad/human_realism.py", "человеческие распределения жестов"),
    ("scratchpad/comments_daypart.py", "заход в комментарии и время суток"),
    ("scratchpad/links_incoming.py", "приём ссылок в чате: сеть, чистка, повторы"),
    ("scratchpad/vision_models.py", "список моделей: только те, что видят картинки"),
    ("scratchpad/post_safety.py", "публикация не оставляет открытый экран"),
    ("scratchpad/post_home.py", "публикация с главной: наш ролик в галерее по длине/имени, сбой — заново с главной"),
    ("scratchpad/frames_cleanup.py", "снимки не копятся: кадр уходит после разбора"),
    ("scratchpad/stale_unpack.py", "чистка распаковок не трогает живую программу"),
    ("scratchpad/winsys_test.py", "без PowerShell и cmd: процессы и ярлык через WinAPI, сторож от кода «как у вирусов»"),
    ("scratchpad/autostart.py", "запуск вместе с Windows: ярлык в автозагрузке, переезд exe, удаление"),
    ("scratchpad/frame_no_ffmpeg.py", "кадр без ffmpeg: ужатие и JPEG средствами Windows"),
    ("scratchpad/quiet_children.py", "дочерние программы без окон и без наших DLL"),
    ("scratchpad/escape_loop.py", "выход из тупика: выбор кнопки и запреты"),
    ("scratchpad/escape_hands.py", "руки: нажатие точки, меткость, предохранители"),
    ("scratchpad/ig_feed.py", "Instagram: «Главная» против Reels, новые ключи рецепта"),
    ("scratchpad/alerts.py", "тревога в Telegram, когда помеха держится долго"),
    ("scratchpad/plan_mix.py", "расписание: разные ленты в одном окне вперемешку"),
    ("scratchpad/stop_and_stuck.py", "«Остановить», круг в тупике, скорость решения"),
    ("scratchpad/bot_poll.py", "бот: говорит, почему молчит, и не умирает"),
    ("scratchpad/frame_questions.py", "«по теме» и «лента» в разборе кадра, без второго запроса"),
    ("scratchpad/portrait_check.py", "портрет канала: похожее на свои посты, ссылки от 8/10, 👍/👎 в подборке"),
    ("scratchpad/categories.py", "категории: своя полка у понятого ролика, сбои отдельно"),
    ("scratchpad/taste_tuning.py", "вкусы: несколько языков, сначала язык — потом тема, свайпы очередью"),
    ("scratchpad/post_template.py", "постинг: шаблон подписи, точное время, лимит, очередь"),
    ("scratchpad/keeper_post.py", "расписание: пост ко времени, опоздания, полночь"),
    ("scratchpad/post_preempts.py", "публикация прерывает сессию; пост ко времени не прячется за обычной задачей"),
    ("scratchpad/post_buttons.py", "пост кнопками: подпись = описание, сети и время кнопками"),
    ("scratchpad/unpack_tools.py", "раскладка инструментов из exe: повтор, доложить недостающее"),
    ("scratchpad/tg_local.py", "свой сервер Telegram: видео до 2 ГБ, без ключей — облако"),
    ("scratchpad/bot_groups.py", "бот в групповом чате: всё как в личке, чужие чаты — молча"),
    ("scratchpad/bot_fake_telegram.py", "бот целиком против поддельного Telegram: HTTP, кнопки, беды связи"),
    ("scratchpad/keeper_links.py", "окно: подборка ссылок и итог дня по расписанию, и посреди сессии"),
    ("scratchpad/tg_discover.py", "уже запущенный сервер Bot API находится сам, без ключей"),
    ("scratchpad/bot_phones.py", "несколько телефонов — у каждого свой бот, видео — своему телефону"),
    ("scratchpad/upload_wait.py", "публикация ждёт, пока видео догрузится, файл удаляется потом"),
    ("scratchpad/accstats_test.py", "аналитика аккаунтов из профилей трёх сетей, как в YouTube Studio"),
    ("scratchpad/stats_period.py", "статистика за 1 или 2 дня: календари TikTok и Instagram, /stats 1"),
    ("scratchpad/stats_alltime.py", "статистика за всё время и плитки профилей"),
    ("scratchpad/stats_numbers.py", "цифры со снимков текстом: TikTok и Instagram из дерева, YouTube — DeepSeek по снимку"),
    ("scratchpad/stats_daily.py","статистика за вчера каждый день: пересъёмка, альбом один раз, график YouTube"),
    ("scratchpad/stats_hidden.py", "невидимые копии кнопок TikTok, обрезанная «Custom», календарь Instagram ниже края"),
    ("scratchpad/stats_blind.py", "«Аналитика» TikTok без подписей — по снимку; Instagram без дерева; окно доступа TikTok"),
    ("scratchpad/stats_customday.py", "статистика за свой день: даты за месяц, кнопка в боте, день с графиков Facebook и Threads"),
    ("scratchpad/stats_mbs.py", "Instagram и Facebook только через Meta Business Suite: подписчики, периоды, долгая загрузка"),
    ("scratchpad/stats_facebook.py", "статистика Facebook: плитки «plays», «Post details», прибавка по снимкам"),
    ("scratchpad/adb_focus.py", "текущее приложение — не из снимка последнего зависания (LAST ANR)"),
    ("scratchpad/route_check.py", "утренняя пробная публикация: без финальной кнопки, в бот только поломки"),
    ("scratchpad/post_selfheal.py", "публикация: превью свежего ролика, повторное нажатие, терпеливые повторы, модель ведёт к кнопке и запоминает путь"),
    ("scratchpad/album_retry.py", "альбом статистики: повтор при обрыве связи, правда про Telegram, ⚠ по своему аккаунту"),
    ("scratchpad/stats_selfnav.py", "статистика: путь ищет модель и запоминает, личный аккаунт закрыт, версии, скачки чисел"),
    ("scratchpad/golden_routes.py", "эталоны путей к статистике узнаются"),
    ("scratchpad/ig_login_ui.py", "вход в Instagram для монтажа — кнопкой в окне: статус, вход, файл, выход"),
    ("scratchpad/bundle_montage_tools.py", "ffmpeg и yt-dlp вшиты: раскладываются сами, монтаж без сети и без ffprobe"),
    ("scratchpad/montage_check.py", "монтаж: шаблон, починка скачивания, тема «Монтаж», запасы"),
    ("scratchpad/cover_check.py", "обложка из альбома: сверка картинок, откат, Студия, бот"),
    ("scratchpad/stop_now.py", "«Остановить» обрывает ленту и статистику сразу, без лишних касаний"),
    ("scratchpad/feed_guard.py", "прогрев: ушёл с ленты (сетка, профиль, реклама) — модель замечает, возврат запоминается"),
    ("scratchpad/stats_vision_retry.py", "статистика: модель зрения не ответила — дочитать со снимков, иначе назвать причину"),
    ("scratchpad/stats_first_run.py", "статистика на свежем телефоне: TikTok без периодов, окно аккаунтов YouTube Studio, потерянное касание Instagram"),
    ("scratchpad/key_reroute.py", "ключ от другого сервиса находится запросом, а не по виду"),
    ("scratchpad/caption_hashtag.py", "подпись кончается хэштегом — TikTok не прячет «Опубликовать»"),
    ("scratchpad/overlays_upload.py", "перед публикацией не убивать идущую загрузку"),
    ("scratchpad/yt_tags_test.py", "YouTube: описание и теги от DeepSeek вбиваются при загрузке"),
    ("scratchpad/post_dupes.py", "одно видео — одна публикация; бот без журнала сессий"),
    ("scratchpad/post_youtube.py", "YouTube: доступ к файлам, аудитория, серая кнопка — не «готово»"),
    ("scratchpad/publish_keyboard.py", "финальная кнопка под клавиатурой: убрать, нажать, проверить, что экран ушёл"),
    ("scratchpad/post_new_phone.py", "новый телефон: обрезка YouTube, окно микрофона Instagram"),
    ("scratchpad/post_exclude.py", "подпись: название YouTube + описание, во все сети, «без ютуба»"),
    ("scratchpad/post_targets_bot.py", "пост из окна — в отмеченные сети; бот берёт новый токен"),
    ("scratchpad/stock_archive.py", "запасы и архив: опубликованное — в архив, из запасов прочь"),
    ("scratchpad/gate_test.py", "замки между процессами"),
    ("scratchpad/fleet_isolation.py", "разделение телефонов по пространствам"),
    ("scratchpad/device_names.py", "переименование телефонов, сохранение и сброс имён"),
    ("scratchpad/fleet_hub.py", "окно-пульт: два телефона разом, переключение посреди сессии"),
    ("scratchpad/worker_output.py", "служба не падает, когда окна уже нет (печать в закрытую трубу)"),
]

BAD_WORDS = ("НЕТ ", "ПЛОХО", "ЕСТЬ ОШИБКИ", "Traceback", "не сходится")


def run_one(path):
    """Вернуть (сошлось, вывод). Судим по коду возврата И по словам в выводе:
    часть тестов печатает «НЕТ», но выходит нулём."""
    started = time.time()
    try:
        # Подставные телефоны тестов не должны попадать в настоящий журнал отключений.
        env = dict(os.environ, PHONEAGENT_USBDIAG="0", PHONEAGENT_ADB_HEAL="0")
        res = subprocess.run([sys.executable, path], cwd=BASE, timeout=300,
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace", env=env)
    except subprocess.TimeoutExpired:
        return False, "не уложился в 5 минут", 300.0
    out = (res.stdout or "") + (res.stderr or "")
    good = res.returncode == 0 and not any(w in out for w in BAD_WORDS)
    return good, out, time.time() - started


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    score = {name: 0 for name, _ in TESTS}
    failures = []

    for circle in range(1, rounds + 1):
        print(f"\n=== круг {circle} из {rounds} " + "=" * 40)
        for name, about in TESTS:
            path = os.path.join(BASE, name.replace("/", os.sep))
            if not os.path.exists(path):
                print(f"  [нет файла] {name}")
                continue
            good, out, spent = run_one(path)
            score[name] += bool(good)
            print(f"  [{'ок ' if good else 'СБОЙ'}] {name:34} {spent:5.1f}с  {about}")
            if not good:
                tail = "\n".join(out.strip().splitlines()[-12:])
                failures.append((circle, name, tail))

    print("\n" + "=" * 60)
    print(f"ИТОГ за {rounds} " + ("круг" if rounds == 1 else "круга/кругов"))
    for name, _ in TESTS:
        got = score[name]
        mark = "ок " if got == rounds else "СБОЙ"
        print(f"  [{mark}] {name:34} {got}/{rounds}")

    if failures:
        print(f"\nСБОИ ({len(failures)}):")
        for circle, name, tail in failures[:5]:
            print(f"\n--- круг {circle}, {name}\n{tail}")
        return 1

    print("\nВСЕ ПРОВЕРКИ СОШЛИСЬ ВО ВСЕХ КРУГАХ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
