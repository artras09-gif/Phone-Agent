"""Тонкая обёртка над adb. Всё общение с телефоном идёт через этот модуль."""
import os
import shutil
import subprocess
import time

import abort
import config
import usbdiag


class AdbError(RuntimeError):
    pass


# Какое устройство предпочитать, когда их несколько. Заполняется в `pin()`:
# телефон может быть виден и по USB, и по сети сразу, а adb в такой ситуации
# отказывается работать вовсе («more than one device»). Приоритет у кабеля.
_PREFERRED = None


def prefer(serial):
    global _PREFERRED
    _PREFERRED = serial


def _base():
    cmd = [config.ADB]
    serial = config.SERIAL or _PREFERRED
    if serial:
        cmd += ["-s", serial]
    return cmd


# Так adb отвечает, когда устройств несколько, а какое брать — не сказано.
MULTIPLE = "more than one device"


# Без окна консоли: из программы без консоли (exe, pythonw) Windows иначе
# открывает на каждый вызов adb новое окно поверх всех — а вызовов десятки
# в минуту. Для exe то же делает `bundled.quiet_children` на всех, здесь —
# явно, потому что adb главный источник.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def raw(*args, timeout=60, check=True, binary=False, _healed=False):
    """Выполнить adb-команду. binary=True — вернуть байты (для screencap)."""
    # Внутри `abort.guarded()` после «Остановить» телефон больше не трогаем:
    # бросаем `abort.Stopped` вместо касания (лента, 2026-11-25).
    abort.check()
    cmd = _base() + list(args)
    started = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        usbdiag.adb_failure(cmd, "timeout", time.monotonic() - started)
        raise AdbError(f"таймаут adb {' '.join(args)}") from e
    except FileNotFoundError as e:
        raise AdbError(
            f"adb.exe не найден (искал: {config.ADB}). "
            "Скачай platform-tools и укажи путь в переменной ADB_PATH."
        ) from e
    except OSError as e:
        # WinError 193 — по пути лежит папка или не-exe (частый случай:
        # в ADB_PATH указали каталог platform-tools вместо самого adb.exe).
        raise AdbError(
            f"не удалось запустить adb ({config.ADB}): {e}. "
            "В ADB_PATH должен быть путь к файлу adb.exe, а не к папке."
        ) from e

    usbdiag.adb_slow(cmd, time.monotonic() - started)
    if p.returncode != 0:
        # Журнал отключений: «device offline / not found» — след пропавшего
        # телефона, даже если вызывающий ошибку не проверяет.
        usbdiag.adb_failure(cmd, p.stderr.decode("utf-8", "replace").strip())

    if check and p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()

        # «Устройств несколько, а какое — не сказано». Чинится на месте:
        # закрепляем телефон и повторяем команду один раз. Без этого одна
        # такая осечка отравляла ВСЮ сессию — телефон подключился уже после
        # старта процесса, закрепления не случилось, и каждая следующая
        # команда падала так же до самого конца сессии.
        if not _healed and MULTIPLE in err and pin():
            print(f"[adb] устройств несколько — закрепляю "
                  f"{config.SERIAL or _PREFERRED}", flush=True)
            return raw(*args, timeout=timeout, check=check, binary=binary,
                       _healed=True)

        raise AdbError(f"adb {' '.join(args)} -> {p.returncode}: {err}")

    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


def quote(value):
    """Значение как один аргумент для shell на телефоне.

    Нужно всюду, где в команду подставляется имя файла: `rm -f /sdcard/мой
    ролик.mp4` телефон читает как три аргумента, файл остаётся лежать, а
    имя вида «x; rm -rf …» и вовсе выполнится как отдельная команда.
    Одинарные кавычки закрывают всё, кроме самой кавычки, — её склеиваем.
    """
    return "'" + str(value).replace("'", "'" + chr(92) + "''") + "'"


def shell(cmd, timeout=60, check=True):
    """adb shell '<cmd>'. Команда передаётся одной строкой."""
    return raw("shell", cmd, timeout=timeout, check=check)


def exec_out(cmd, timeout=60):
    """Как shell, но без порчи бинарных данных переводами строк."""
    return raw("exec-out", cmd, timeout=timeout, binary=True)


def devices(strict=False):
    """[(serial, state), ...]

    `strict` — отличать «телефонов нет» от «adb не ответил»: во втором случае
    AdbError, а не пустой список. Без этого сбой самого adb выглядел как
    «отключили все телефоны», и окно перезапускало сервер, роняя их все."""
    out = raw("devices", check=False, timeout=30)
    if strict and "List of devices" not in out:
        raise AdbError(f"adb devices не ответил: {out.strip()[:80]!r}")
    res = []
    for line in out.splitlines()[1:]:
        if "\t" in line:
            serial, state = line.split("\t", 1)
            res.append((serial.strip(), state.strip()))
    return res


_HEALED = {"at": 0.0}


def heal_if_blind(cooldown=60.0):
    """Сервер adb не видит ни одного устройства — перезапустить его. True — перезапустили.

    Живьём 13.11: сервер, поднятый сразу после того, как прежний погасили,
    оставался «слепым» — телефоны воткнуты, Windows их видит, а список пуст, и
    сам он не оживал. Ни одна служба телефона не поднималась, пока сервер не
    перезапустили руками. Не чаще раза в `cooldown` секунд: если телефонов и
    правда нет, незачем дёргать сервер каждый опрос окна."""
    if time.time() - _HEALED["at"] < cooldown:
        return False
    _HEALED["at"] = time.time()
    # Слепым сервер становится, если его подняли раньше, чем прежний отпустил
    # USB. А поднимает его любой вызов adb — соседние потоки окна, службы, —
    # через долю секунды после kill-server. Поэтому на время, пока USB
    # отпускается, порт сервера занимаем сами: клиенты получают ошибку и
    # сервер не запускают (проверено 13.11 — без этого лечение проигрывало
    # соседнему опросу раз за разом).
    # Живьём 21.12: сервер завис, `kill-server` четыре раза подряд ждал по 30 с
    # и бросал AdbError — лечение обрывалось, окно сыпало «сбой опроса», а
    # живой зависший сервер держал USB. Теперь не ответил за 10 с — снимаем
    # СВОЙ adb.exe (чужие копии не трогаем) и ждём, пока он уйдёт.
    for _ in range(4):
        try:
            raw("kill-server", check=False, timeout=10)
        except AdbError:
            _force_stop_own_adb()
        if _hold_port(SERVER_PORT, settle=5.0):
            break
        _force_stop_own_adb()
    try:
        raw("start-server", check=False, timeout=30)
    except AdbError as e:
        print(f"[adb] сервер не поднялся: {e}", flush=True)
    time.sleep(3)
    return True


def _force_stop_own_adb():
    """Снять зависший сервер adb — только с нашим путём к adb.exe. True — снимали."""
    try:
        import bundled
        import winsys
        own = os.path.normcase(os.path.abspath(shutil.which(config.ADB) or config.ADB))
        victims = [pid for pid in (bundled.pids("adb.exe") or [])
                   if winsys.image_path(pid)
                   and os.path.normcase(os.path.abspath(winsys.image_path(pid))) == own]
        for pid in victims:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                           timeout=15, creationflags=NO_WINDOW)
        if victims:
            usbdiag.write("adb_force_stop", pids=victims)
            time.sleep(1.0)
        return bool(victims)
    except Exception:
        return False


SERVER_PORT = 5037


def _hold_port(port, settle, grab=5.0):
    """Занять порт сервера adb, как только прежний сервер его отпустит, и
    держать `settle` секунд, сбрасывая всех, кто постучится. True — удалось."""
    import socket
    import threading

    sock = None
    end = time.monotonic() + grab
    while time.monotonic() < end:
        candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            candidate.bind(("127.0.0.1", port))
            candidate.listen(16)
            sock = candidate
            break
        except OSError:
            candidate.close()
            time.sleep(0.05)
    if sock is None:
        return False                 # порт снова занят: сервер уже подняли
    sock.settimeout(0.2)
    stop = time.monotonic() + settle

    def bounce():
        while time.monotonic() < stop:
            try:
                conn, _ = sock.accept()
                conn.close()
            except OSError:
                pass

    worker = threading.Thread(target=bounce, daemon=True)
    worker.start()
    worker.join(settle + 1)
    sock.close()
    return True


def connected():
    return any(state == "device" for _, state in devices())


def usb_devices():
    """Живые устройства на кабеле. Сетевые отличаются двоеточием в серийнике."""
    return [s for s, state in devices() if state == "device" and ":" not in s]


def pin():
    """Закрепить за процессом ОДИН конкретный телефон. True — есть за что.

    Закрепляем ВСЕГДА, даже когда телефон сейчас единственный. Раньше стояло
    «меньше двух — не трогаем», и это выходило боком: процесс, начавший
    работу с одним телефоном, оставался незакреплённым, а когда второй
    появлялся посреди сессии, каждый следующий вызов уходил без `-s` и adb
    отвечал «more than one device/emulator». Сессия при этом не падала — она
    доживала до конца, сыпля в журнал «сбой adb, продолжаю», то есть листала
    вслепую и ничего не делала.

    Приоритет у кабеля: он быстрее сети в разы и не зависит от туннеля.
    """
    alive = [s for s, state in devices() if state == "device"]
    if not alive:
        return False
    if config.SERIAL:
        return True                 # выбран явно — он главнее любых догадок
    if _PREFERRED in alive:
        return True                 # закреплённый на месте, не переигрываем
    # Закреплённый пропал (выдернули кабель, уснул) — выбираем заново.
    usb = [s for s in alive if ":" not in s]
    prefer(usb[0] if usb else alive[0])
    return True


def ensure(retries=3, delay=3):
    """Дождаться живого устройства, при необходимости передёрнуть сервер.

    Работаем по кабелю. Сеть — только запасной путь и только если он включён
    в config.REMOTE_ENABLED: тогда агент подтянет запомненный адрес, если
    телефона нет на USB.
    """
    for attempt in range(retries):
        if connected():
            pin()
            return True

        if config.REMOTE_ENABLED and not usb_devices():
            import remote

            address = remote.saved()
            if address:
                remote.connect(address, timeout=10)
                if connected():
                    pin()
                    return True

        if attempt:
            raw("kill-server", check=False, timeout=30)
            raw("start-server", check=False, timeout=30)
        time.sleep(delay)
    return connected()


def screen_size():
    """(ширина, высота) в пикселях, с учётом Override size."""
    out = shell("wm size")
    w = h = None
    for line in out.splitlines():
        if ":" in line:
            try:
                a, b = line.split(":")[1].strip().split("x")
                if "Override" in line or w is None:
                    w, h = int(a), int(b)
            except ValueError:
                continue
    if not w:
        raise AdbError(f"не разобрал wm size: {out!r}")
    return w, h


def window_dump(section="displays"):
    """Раздел `dumpsys window` — без снимка «LAST ANR».

    Живьём 22.11: TikTok на секунду завис в сухом прогоне, и Android записал
    снимок окон на момент зависания — ПОЛНУЮ копию дампа со всеми разделами,
    первой в `dumpsys window`, до перезагрузки. В ней mCurrentFocus — TikTok,
    и `current_app` читал её вместо настоящего: Instagram и YouTube
    открывались, а программа три попытки подряд считала «не открылся».
    Запрос одного раздела (`displays`, `policy`) этого снимка не содержит."""
    return shell(f"dumpsys window {section}")


def current_app():
    """(package, activity) активного окна."""
    out = window_dump()
    for line in out.splitlines():
        if "mCurrentFocus" in line or "mFocusedApp" in line:
            for token in line.replace("}", " ").split():
                if "/" in token and "." in token:
                    pkg, _, act = token.partition("/")
                    return pkg, act
    return None, None


def keyevent(name):
    shell(f"input keyevent {name}")


def tap(x, y):
    shell(f"input tap {int(x)} {int(y)}")


def swipe(x1, y1, x2, y2, ms=300):
    shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")


def screenshot(path):
    data = exec_out("screencap -p")
    with open(path, "wb") as f:
        f.write(data)
    return path
