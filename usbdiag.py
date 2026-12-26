"""Журнал отключений телефонов: logs/usb_diag.jsonl, по строке JSON на событие.

Главный вопрос, на который он отвечает: телефон пропал из adb — а Windows его
в этот момент видела? Видела — дело в adb, программе или самом телефоне. Не
видела — кабель, разъём, порт хаба, питание, экономия энергии USB.

Пишут: окно-пульт (раз в 2 с сверяет adb и Windows — `tick`), `adb.raw` в
любом процессе (таймауты, «device offline/not found», очень медленные
команды), лечение «слепого» adb. Разбор — `python main.py usb-log`.
"""
import json
import os
import platform
import re
import sys
import threading
import time

import config

PATH = os.path.join(config.LOG_DIR, "usb_diag.jsonl")
MAX_BYTES = 20 * 1024 * 1024        # потом файл уезжает в .1, хранится два
HEARTBEAT_SEC = 600                 # сводка «кто на связи» раз в 10 минут
SLOW_ADB_SEC = 10.0                 # команда adb дольше — в журнал
# Тесты (scratchpad/all_tests.py) выключают журнал: их подставные телефоны —
# не события настоящего ПК.
ENABLED = os.environ.get("PHONEAGENT_USBDIAG", "1") != "0"

_LOCK = threading.Lock()
_RATE = {}
_REPORTS = threading.Semaphore(3)   # не больше трёх опросов телефонов разом


def write(kind, **data):
    """Одна запись. Сбой записи программе не мешает никогда."""
    if not ENABLED:
        return
    rec = {"t": round(time.time(), 3),
           "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time())),
           "pid": os.getpid(), "kind": kind}
    rec.update(data)
    line = json.dumps(rec, ensure_ascii=False, default=str)
    with _LOCK:
        try:
            if os.path.exists(PATH) and os.path.getsize(PATH) > MAX_BYTES:
                os.replace(PATH, PATH + ".1")
            with open(PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def _allow(key, every):
    """Не чаще раза в `every` секунд на ключ: сбойный телефон не забьёт журнал."""
    now = time.time()
    if now - _RATE.get(key, -1e9) < every:
        return False
    _RATE[key] = now
    return True


# ------------------------------------------------------- из adb.raw (любой процесс)

# Только то, что говорит adb о самом телефоне: «not found» от команды на
# телефоне («sh: x: not found») — не потеря связи.
LOSS_WORDS = ("device offline", "no devices", "device unauthorized", "error: closed",
              "protocol fault", "connection reset", "cannot connect",
              "failed to get feature set")
LOSS_RE = re.compile(r"device '[^']*' not found")


def _serial_of(cmd):
    """Серийник из команды adb; `-s` бывает дважды — действует последний."""
    serial = ""
    for i, part in enumerate(cmd[:-1]):
        if part == "-s":
            serial = cmd[i + 1]
    return serial


def adb_failure(cmd, error, seconds=None):
    """Команда adb упала так, будто телефона нет, или зависла по таймауту."""
    if not ENABLED:
        return
    try:
        text = str(error)
        low = text.lower()
        timeout = "таймаут" in low or "timeout" in low
        if not timeout and not any(w in low for w in LOSS_WORDS) and not LOSS_RE.search(low):
            return
        serial = _serial_of(cmd)
        what = "adb_timeout" if timeout else "adb_error"
        if not _allow((what, serial), 10):
            return
        args = [a for a in cmd[1:] if a not in ("-s", serial)]
        write(what, serial=serial, cmd=" ".join(args)[:120], error=text[:200],
              sec=None if seconds is None else round(seconds, 1))
    except Exception:
        pass


def adb_slow(cmd, seconds):
    try:
        if not ENABLED or seconds < SLOW_ADB_SEC:
            return
        serial = _serial_of(cmd)
        if not _allow(("adb_slow", serial), 30):
            return
        args = [a for a in cmd[1:] if a not in ("-s", serial)]
        write("adb_slow", serial=serial, cmd=" ".join(args)[:120], sec=round(seconds, 1))
    except Exception:
        pass


# ------------------------------------------------------------- Windows: USB

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _DevInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", ctypes.c_byte * 16),
                    ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]

DIGCF_PRESENT = 0x2
DIGCF_ALLCLASSES = 0x4
SPDRP_DEVICEDESC = 0x0
SPDRP_FRIENDLYNAME = 0xC
SPDRP_LOCATION_INFORMATION = 0xD
DN_HAS_PROBLEM = 0x400
_API = {}
_PROPS = {}                          # описание и место не меняются — помним


def _api():
    if "s" not in _API:
        s = ctypes.WinDLL("setupapi", use_last_error=True)
        s.SetupDiGetClassDevsW.restype = ctypes.c_void_p
        s.SetupDiGetClassDevsW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR,
                                           wintypes.HWND, wintypes.DWORD)
        s.SetupDiEnumDeviceInfo.argtypes = (ctypes.c_void_p, wintypes.DWORD,
                                            ctypes.POINTER(_DevInfo))
        s.SetupDiGetDeviceInstanceIdW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_DevInfo),
                                                  wintypes.LPWSTR, wintypes.DWORD,
                                                  ctypes.POINTER(wintypes.DWORD))
        s.SetupDiGetDeviceRegistryPropertyW.argtypes = (
            ctypes.c_void_p, ctypes.POINTER(_DevInfo), wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD))
        s.SetupDiDestroyDeviceInfoList.argtypes = (ctypes.c_void_p,)
        c = ctypes.WinDLL("cfgmgr32")
        c.CM_Get_DevNode_Status.argtypes = (ctypes.POINTER(wintypes.ULONG),
                                            ctypes.POINTER(wintypes.ULONG),
                                            wintypes.DWORD, wintypes.ULONG)
        c.CM_Get_Parent.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                    wintypes.ULONG)
        c.CM_Get_Device_IDW.argtypes = (wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG,
                                        wintypes.ULONG)
        _API["s"], _API["c"] = s, c
    return _API["s"], _API["c"]


def _prop(s, h, info, code):
    buf = ctypes.create_unicode_buffer(512)
    if s.SetupDiGetDeviceRegistryPropertyW(h, ctypes.byref(info), code, None, buf,
                                           ctypes.sizeof(buf), None):
        return buf.value
    return ""


def usb_devices(enumerator="USB"):
    """Устройства USB, которые Windows видит прямо сейчас:
    [{"id", "serial", "name", "loc", "parent", "problem"}]. Не Windows или
    функции недоступны — None (не знаем), а не пустой список (никого нет)."""
    if os.name != "nt":
        return None
    try:
        s, c = _api()
        h = s.SetupDiGetClassDevsW(None, enumerator, None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
        if not h or h == ctypes.c_void_p(-1).value:
            return None
    except (OSError, AttributeError):
        return None
    out = []
    try:
        i = 0
        while True:
            info = _DevInfo()
            info.cbSize = ctypes.sizeof(_DevInfo)
            if not s.SetupDiEnumDeviceInfo(h, i, ctypes.byref(info)):
                break
            i += 1
            buf = ctypes.create_unicode_buffer(512)
            if not s.SetupDiGetDeviceInstanceIdW(h, ctypes.byref(info), buf, 512, None):
                continue
            dev_id = buf.value
            if "&MI_" in dev_id.upper():
                continue                         # интерфейсы составного — не нужны
            if dev_id not in _PROPS:
                name = (_prop(s, h, info, SPDRP_FRIENDLYNAME)
                        or _prop(s, h, info, SPDRP_DEVICEDESC))
                parent = ""
                ph = wintypes.DWORD()
                if c.CM_Get_Parent(ctypes.byref(ph), info.DevInst, 0) == 0:
                    pbuf = ctypes.create_unicode_buffer(512)
                    if c.CM_Get_Device_IDW(ph.value, pbuf, 512, 0) == 0:
                        parent = pbuf.value
                _PROPS[dev_id] = (name, _prop(s, h, info, SPDRP_LOCATION_INFORMATION), parent)
            name, loc, parent = _PROPS[dev_id]
            status, problem = wintypes.ULONG(), wintypes.ULONG()
            code = 0
            if c.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem),
                                       info.DevInst, 0) == 0 and status.value & DN_HAS_PROBLEM:
                code = problem.value
            last = dev_id.rsplit("\\", 1)[-1]
            out.append({"id": dev_id, "serial": "" if "&" in last else last.upper(),
                        "name": name, "loc": loc, "parent": parent, "problem": code})
    except (OSError, AttributeError, ValueError):
        return None
    finally:
        s.SetupDiDestroyDeviceInfoList(h)
    return out


def _guid(text):
    import uuid
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


USB_GROUP = "2a737441-1930-4402-8d77-b2bebba308a3"
POWER_SETTINGS = {"selective_suspend": "48e6b7a6-50f5-4782-a5d4-53bb8f07e226",
                  "usb3_link_power": "d4e98f31-5ffe-4ce1-be31-1b38b384c009",
                  "hub_suspend_timeout_ms": "0853a681-27c8-4100-a2fd-82013e970683"}


def power_settings():
    """Экономия энергии USB в активной схеме: {"selective_suspend": [сеть, батарея], …}.
    0 — выключено (как нужно для многих телефонов)."""
    if os.name != "nt":
        return None
    try:
        p = ctypes.WinDLL("powrprof")
        k = ctypes.WinDLL("kernel32")
        scheme = ctypes.c_void_p()
        if p.PowerGetActiveScheme(None, ctypes.byref(scheme)) != 0:
            return None
        out = {}
        try:
            for name, guid in POWER_SETTINGS.items():
                ac, dc = wintypes.DWORD(), wintypes.DWORD()
                r1 = p.PowerReadACValueIndex(None, scheme, _guid(USB_GROUP), _guid(guid),
                                             ctypes.byref(ac))
                r2 = p.PowerReadDCValueIndex(None, scheme, _guid(USB_GROUP), _guid(guid),
                                             ctypes.byref(dc))
                out[name] = [ac.value if r1 == 0 else None, dc.value if r2 == 0 else None]
        finally:
            k.LocalFree(scheme)
        return out
    except (OSError, AttributeError, ValueError):
        return None


def adb_servers():
    """Все запущенные adb.exe с путями. Разные пути — копии adb дерутся за сервер
    и роняют телефоны."""
    try:
        import bundled
        import winsys
        found = bundled.pids("adb.exe") or []
        # Клиенты adb живут доли секунды и тоже попадают сюда — считаем по путям.
        paths = {}
        for pid in found:
            path = winsys.image_path(pid) or "?"
            paths[path] = paths.get(path, 0) + 1
        return [{"path": p, "count": n} for p, n in sorted(paths.items())]
    except Exception:
        return None


def _build():
    for folder in (getattr(sys, "_MEIPASS", ""), os.path.dirname(os.path.abspath(__file__))):
        try:
            with open(os.path.join(folder, "build.txt"), encoding="utf-8") as f:
                return f.read().strip()[:80]
        except OSError:
            continue
    return "из исходников"


# ------------------------------------------------------------ телефон: что он видел

PHONE_SCRIPT = ("cat /proc/uptime; echo @@; date '+%Y-%m-%d %H:%M:%S %z'; echo @@; "
                "getprop sys.usb.config; getprop sys.usb.state; echo @@; "
                "dumpsys battery; echo @@; dumpsys usb | grep USB_STATE= | tail -n 40; "
                "echo @@; dumpsys thermalservice | grep -m 2 -i 'thermal status'")
BATTERY_KEYS = ("AC powered", "USB powered", "status", "level", "voltage", "temperature",
                "Max charging current")


def parse_phone(text):
    parts = (text or "").split("@@")
    parts += [""] * (6 - len(parts))
    rep = {}
    try:
        rep["uptime_sec"] = round(float(parts[0].split()[0]))
    except (ValueError, IndexError):
        rep["uptime_sec"] = None
    rep["phone_clock"] = parts[1].strip()
    usb = [x.strip() for x in parts[2].strip().splitlines()]
    rep["usb_config"] = usb[0] if usb else ""
    rep["usb_state"] = usb[1] if len(usb) > 1 else ""
    bat = {}
    for line in parts[3].splitlines():
        if ":" in line:
            key, value = line.strip().split(":", 1)
            if key in BATTERY_KEYS:
                bat[key] = value.strip()
    rep["battery"] = bat
    events = []
    for line in parts[4].splitlines():
        m = re.search(r"(\d\d-\d\d \d\d:\d\d:\d\d)\S*.*USB_STATE=(\w+)", line)
        if m:
            events.append(f"{m.group(1)} {m.group(2)}")
    rep["usb_events"] = events
    rep["thermal"] = " ".join(parts[5].split())[:80]
    return rep


def phone_report(serial, reason, **extra):
    """В фоне: снять с телефона, что ОН видел — историю USB, заряд, нагрев,
    перезагрузку (время работы меньше времени отсутствия)."""
    def work():
        with _REPORTS:
            try:
                import adb
                out = adb.raw("-s", serial, "shell", PHONE_SCRIPT, check=False, timeout=25)
            except Exception as e:                       # телефон опять пропал
                write("phone_report", serial=serial, reason=reason, error=str(e)[:150], **extra)
                return
            write("phone_report", serial=serial, reason=reason, **parse_phone(out), **extra)
    threading.Thread(target=work, daemon=True, name=f"usbdiag-{serial}").start()


# ------------------------------------------------------------- окно: сверка раз в 2 с

STATE = {"adb": None, "win": None, "problems": None, "gone": {}, "win_gone": {},
         "beat": 0.0, "started": False}


def _phones_in_windows(devs):
    return {d["serial"]: d for d in devs or [] if d["serial"]}


def tick(adb_list, busy=None):
    """Окно зовёт после каждого опроса `adb devices`. `adb_list` — [(serial, state)],
    `busy` — {serial: «чем занят»}."""
    if not ENABLED:
        return
    try:
        _tick(adb_list, busy or {})
    except Exception as e:                       # журнал не должен ронять окно
        if _allow("tick_error", 300):
            write("diag_error", error=f"{type(e).__name__}: {e}"[:200])


def _tick(adb_list, busy):
    now = time.time()
    live = {s for s, st in adb_list if st == "device"}
    states = dict(adb_list)
    devs = usb_devices()
    win = _phones_in_windows(devs) if devs is not None else None
    win_ids = set(win) if win is not None else None

    scan_adb_log()
    if not STATE["started"]:
        STATE["started"] = True
        write("start", build=_build(), windows=platform.platform(), adb_log=ADB_LOG,
              power=power_settings(), adb_servers=adb_servers(),
              phones=sorted(live), windows_sees=sorted(win_ids or []),
              hubs=sorted({d["parent"] for d in (win or {}).values()}),
              controllers=[d["name"] for d in (usb_devices("PCI") or [])
                           if "usb" in (d["name"] or "").lower()])
        for serial in sorted(live):
            phone_report(serial, "start")

    prev = STATE["adb"]
    if prev is not None:
        lost = sorted(prev - live)
        for serial in lost:
            w = (win or {}).get(serial.upper())
            STATE["gone"][serial] = now
            write("adb_lost", serial=serial, state=states.get(serial, "нет в списке"),
                  windows_sees=None if win is None else bool(w),
                  windows_problem=(w or {}).get("problem"),
                  loc=(w or {}).get("loc") or _last_loc(serial),
                  hub=(w or {}).get("parent") or _last_hub(serial),
                  doing=busy.get(serial, ""), together=len(lost),
                  phones_left=len(live))
        for serial in sorted(live - prev):
            since = STATE["gone"].pop(serial, None)
            w = (win or {}).get(serial.upper())
            win_since = STATE["win_gone"].get(serial.upper(), {})
            write("adb_back", serial=serial,
                  down_sec=None if since is None else round(now - since, 1),
                  windows_lost_meanwhile=bool(win_since) or None,
                  loc=(w or {}).get("loc"), hub=(w or {}).get("parent"))
            phone_report(serial, "back",
                         down_sec=None if since is None else round(now - since, 1))
    STATE["adb"] = live

    if win_ids is not None:
        pw = STATE["win"]
        if pw is not None:
            for sid in sorted(pw - win_ids):
                old = _LOCS.get(sid, {})
                STATE["win_gone"][sid] = {"at": now}
                write("windows_lost", serial=sid, adb_state=_adb_state(states, sid),
                      loc=old.get("loc"), hub=old.get("parent"))
            for sid in sorted(win_ids - pw):
                gone = STATE["win_gone"].pop(sid, None)
                d = win[sid]
                write("windows_back", serial=sid,
                      down_sec=None if not gone else round(now - gone["at"], 1),
                      loc=d["loc"], hub=d["parent"], problem=d["problem"])
        for sid, d in win.items():
            _LOCS[sid] = d
        STATE["win"] = win_ids
        problems = {d["id"]: d for d in devs if d["problem"]}
        pp = STATE["problems"] or {}
        for dev_id in sorted(set(problems) - set(pp)):
            d = problems[dev_id]
            write("usb_problem", id=dev_id, name=d["name"], code=d["problem"],
                  loc=d["loc"], hub=d["parent"])
        for dev_id in sorted(set(pp) - set(problems)):
            write("usb_problem_gone", id=dev_id, name=pp[dev_id]["name"])
        STATE["problems"] = problems

    if now - STATE["beat"] >= HEARTBEAT_SEC:
        STATE["beat"] = now
        write("heartbeat", phones=sorted(live),
              not_ready={s: st for s, st in states.items() if st != "device"},
              windows_sees=None if win_ids is None else sorted(win_ids),
              windows_only=None if win_ids is None else
              sorted(win_ids - {s.upper() for s in states}),
              adb_servers=adb_servers(), power=power_settings())


_LOCS = {}


def _last_loc(serial):
    return _LOCS.get(serial.upper(), {}).get("loc")


def _last_hub(serial):
    return _LOCS.get(serial.upper(), {}).get("parent")


def _adb_state(states, sid):
    for s, st in states.items():
        if s.upper() == sid:
            return st
    return "нет в списке"


# ------------------------------------------------- журнал самого сервера adb

# Сервер adb пишет его в %TEMP%\adb.log. Живьём 21.12: после каждого перезапуска
# сервера телефоны, бывшие на связи со старым, тут же получали «connection
# terminated: read failed» — и новый сервер их больше не видел, хотя Windows
# видела. Отсюда «случайные» пропажи. Эти строки — прямая улика.
ADB_LOG = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or ".", "adb.log")
ADB_LOG_RULES = (
    (re.compile(r"--- adb starting \(pid (\d+)\) ---"), "adb_server_start", ("pid",)),
    (re.compile(r"transport\.cpp:\d+ (\S+): connection terminated: (.+)"), "adb_conn_dropped",
     ("serial", "why")),
    (re.compile(r"adb server killed by remote request"), "adb_server_killed", ()),
    (re.compile(r"(doesn't match this client|out of date)"), "adb_version_conflict", ("text",)),
    (re.compile(r"could not install \*smartsocket\* listener"), "adb_port_busy", ()),
)
_ADB_LOG = {"pos": None}


def scan_adb_log(path=None):
    """Новые строки adb.log с прошлого раза -> записи журнала. Первый вызов
    только запоминает конец файла (старое уже не про этот запуск)."""
    path = path or ADB_LOG
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    pos = _ADB_LOG["pos"]
    if pos is None or size < pos:                 # первый раз / файл начат заново
        _ADB_LOG["pos"] = size if pos is None else 0
        if pos is None:
            return
        pos = 0
    if size == pos:
        return
    try:
        with open(path, "rb") as f:
            f.seek(pos)
            chunk = f.read(min(size - pos, 2_000_000))
    except OSError:
        return
    _ADB_LOG["pos"] = pos + len(chunk)
    for raw_line in chunk.decode("utf-8", "replace").splitlines():
        for rule, kind, names in ADB_LOG_RULES:
            m = rule.search(raw_line)
            if m:
                data = dict(zip(names, m.groups())) if names else {}
                data["line"] = raw_line.strip()[:200]
                write(kind, **data)
                break


def adb_silent(error=""):
    """adb не ответил на `adb devices` — сбой сервера, а не телефонов."""
    if ENABLED and _allow("adb_silent", 30):
        write("adb_silent", error=str(error)[:150])


def adb_restarted(quiet_sec):
    write("adb_restart", quiet_sec=round(quiet_sec, 1), adb_servers=adb_servers())


# ------------------------------------------------------------------- разбор

def load(days=7, path=None):
    path = path or PATH
    since = time.time() - days * 86400
    rows = []
    for p in (path + ".1", path):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("t", 0) >= since:
                        rows.append(rec)
        except OSError:
            continue
    rows.sort(key=lambda r: r.get("t", 0))
    return rows


# Коды ошибок устройства в «Диспетчере устройств».
PROBLEM_CODES = {10: "не может запуститься (сбой обмена: кабель, порт, питание, режим USB)",
                 43: "Windows остановила: не ответило на запрос (кабель, порт, питание)",
                 28: "нет драйвера", 45: "отключено", 22: "отключено в диспетчере",
                 31: "драйвер не загрузился", 24: "нет или неполное",
                 12: "не хватило ресурсов"}

POWER_NAMES = {"selective_suspend": "временное отключение USB-порта",
               "usb3_link_power": "экономия энергии канала USB 3",
               "hub_suspend_timeout_ms": "таймаут усыпления хаба, мс"}


def report(rows):
    """Человеческий разбор журнала: список строк."""
    if not rows:
        return ["Журнал пуст: окно программы ещё не работало с этой версией."]
    out = []
    first, last = rows[0]["at"], rows[-1]["at"]
    starts = [r for r in rows if r["kind"] == "start"]
    out.append(f"Журнал: {first} — {last}, записей {len(rows)}, запусков окна {len(starts)}.")
    if starts:
        s = starts[-1]
        out.append(f"Сборка: {s.get('build')}; {s.get('windows')}")
        if s.get("controllers"):
            out.append("Контроллеры USB: " + "; ".join(s["controllers"]))

    power = next((r.get("power") for r in reversed(rows) if r.get("power")), None)
    if power:
        bad = [f"{POWER_NAMES.get(k, k)} = {v}" for k, v in power.items()
               if k != "hub_suspend_timeout_ms" and any(x for x in v if x)]
        out.append("Экономия энергии USB: " + ("ВКЛЮЧЕНА — " + "; ".join(bad) if bad
                                               else "выключена, как надо"))

    servers = set()
    for r in rows:
        for a in r.get("adb_servers") or []:
            servers.add(a.get("path", "?").lower())
    if len(servers) > 1:
        out.append("⚠ Работали РАЗНЫЕ adb: " + "; ".join(sorted(servers))
                   + " — они перезапускают сервер друг друга, это роняет телефоны.")

    lost = [r for r in rows if r["kind"] == "adb_lost"]
    back = [r for r in rows if r["kind"] == "adb_back"]
    out.append(f"\nОтключений телефонов: {len(lost)}.")
    if lost:
        hw = sum(1 for r in lost if r.get("windows_sees") is False)
        sw = sum(1 for r in lost if r.get("windows_sees") is True)
        out.append(f"  Windows тоже потеряла телефон: {hw}  -> кабель, разъём, порт хаба, "
                   "питание, усыпление USB")
        out.append(f"  Windows телефон видела:        {sw}  -> adb, программа или сам "
                   "телефон (не отвечал)")
        mass = {r["t"] for r in lost if (r.get("together") or 1) >= 3}
        if mass:
            out.append(f"  Пропадали по 3 и больше разом: {len(mass)} раз — общее звено "
                       "(хаб, его чип, контроллер, adb)")

    starts_adb = [r["t"] for r in rows if r["kind"] == "adb_server_start"]
    killed = sum(1 for r in rows if r["kind"] == "adb_server_killed")
    dropped = [r for r in rows if r["kind"] == "adb_conn_dropped"]
    if starts_adb or dropped:
        after = [r for r in dropped if any(0 <= r["t"] - s <= 15 for s in starts_adb)]
        out.append(f"\nСервер adb запускался {len(starts_adb)} раз"
                   + (f", из них остановлен командой kill-server {killed} раз" if killed else "")
                   + f"; обрывов связи с телефонами в adb.log: {len(dropped)}"
                   + (f", из них сразу после запуска сервера: {len(after)}" if dropped else "") + ".")
        if after:
            who = sorted({r.get("serial") for r in after})
            out.append("  ⚠ Телефоны, потерянные при ПЕРЕЗАПУСКЕ adb («read failed»): "
                       + ", ".join(who) + ". Windows их видит, adb — нет, пока не "
                       "переподключить. Причина — сам перезапуск сервера: ищите, кто его "
                       "перезапускает (строки adb_server_killed / adb_version_conflict).")
        lost_after = [r for r in lost if any(0 <= r["t"] - s <= 20 for s in starts_adb)]
        if lost_after:
            out.append(f"  Отключений сразу после перезапуска adb: {len(lost_after)} из {len(lost)}")
    for kind, text in (("adb_version_conflict", "⚠ adb разных версий перезапускали друг друга"),
                       ("adb_port_busy", "два сервера adb пытались подняться одновременно")):
        n = sum(1 for r in rows if r["kind"] == kind)
        if n:
            out.append(f"  {text}: {n} раз")

    per = {}
    for r in lost:
        per.setdefault(r["serial"], []).append(r)
    downs = {}
    for r in back:
        if r.get("down_sec") is not None:
            downs.setdefault(r["serial"], []).append(r["down_sec"])
    reports = [r for r in rows if r["kind"] == "phone_report"]
    if per:
        out.append("\nПо телефонам:")
    for serial, items in sorted(per.items(), key=lambda kv: -len(kv[1])):
        d = sorted(downs.get(serial, []))
        hw = sum(1 for r in items if r.get("windows_sees") is False)
        locs = sorted({r.get("loc") or "?" for r in items})
        line = (f"  {serial}: {len(items)} раз, Windows теряла {hw} из {len(items)}; "
                f"место: {', '.join(locs)}")
        if d:
            line += f"; простой медиана {d[len(d) // 2]:.0f} с, макс {d[-1]:.0f} с"
        doing = sorted({r.get("doing") for r in items if r.get("doing")})
        if doing:
            line += f"; был занят: {', '.join(doing)[:80]}"
        out.append(line)
        reboots = [r for r in reports if r["serial"] == serial and r.get("reason") == "back"
                   and r.get("uptime_sec") is not None and r.get("down_sec") is not None
                   and r["uptime_sec"] < r["down_sec"] + 120]
        if reboots:
            out.append(f"      ⚠ телефон ПЕРЕЗАГРУЖАЛСЯ {len(reboots)} раз (сам — сбой "
                       "или перегрев)")
        temps = []
        for r in reports:
            if r["serial"] == serial:
                try:
                    temps.append(int(r.get("battery", {}).get("temperature", "")) / 10)
                except ValueError:
                    pass
        if temps and max(temps) >= 42:
            out.append(f"      ⚠ нагрев батареи до {max(temps):.0f} °C")
        power_off = [r for r in reports if r["serial"] == serial
                     and r.get("battery", {}).get("AC powered") == "false"
                     and r.get("battery", {}).get("USB powered") == "false"]
        if power_off:
            out.append("      ⚠ телефон был без питания от хаба")

    by_hub = {}
    for r in lost:
        by_hub.setdefault(r.get("hub") or "?", 0)
        by_hub[r.get("hub") or "?"] += 1
    if len(by_hub) > 1:
        out.append("\nПо хабам (чипам), сколько отключений:")
        for hub, n in sorted(by_hub.items(), key=lambda kv: -kv[1]):
            out.append(f"  {n:4}  {hub}")

    kinds = {}
    for r in rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    extra = []
    for kind, text in (("adb_timeout", "таймаутов adb (канал перегружен или телефон завис)"),
                       ("adb_slow", "очень медленных команд adb (>10 с)"),
                       ("adb_error", "ошибок adb «нет устройства/offline»"),
                       ("adb_silent", "раз сервер adb не отвечал"),
                       ("adb_restart", "перезапусков сервера adb"),
                       ("adb_heal_lost", "лечений потерянных телефонов (перезапуск сервера)"),
                       ("adb_heal_skip", "пропущенных лечений (Windows не видела телефон)"),
                       ("usb_problem", "устройств USB с ошибкой в Windows")):
        if kinds.get(kind):
            extra.append(f"  {kinds[kind]:4}  {text}")
    if extra:
        out.append("\nПрочее:")
        out.extend(extra)
    healed = [r for r in rows if r["kind"] == "adb_heal_result"]
    if healed:
        still = sorted({s for r in healed for s in (r.get("lost") or [])})
        out.append(f"\nЛечение потерянных телефонов: попыток {len(healed)}"
                   + (f", не вернулись: {', '.join(still)} — нужен кабель или перезагрузка"
                      if still else ", все вернулись"))
    problems = [r for r in rows if r["kind"] == "usb_problem"]
    for r in problems[-8:]:
        code = r.get("code")
        serial = (r.get("id") or "").rsplit("\\", 1)[-1]
        out.append(f"      {r['at']}  {serial}  код {code} — {PROBLEM_CODES.get(code, '?')}"
                   f"  {r.get('loc') or ''}")
    beat = next((r for r in reversed(rows) if r["kind"] == "heartbeat"), None)
    if beat and beat.get("windows_only"):
        out.append("\nWindows видит, а adb нет (последняя сводка): "
                   + ", ".join(beat["windows_only"])
                   + " — телефон подключён, но отладка не поднялась: ошибка запуска "
                   "(см. коды выше), «Отладка по USB» выключена или режим USB сменился.")
    out.append(f"\nФайл журнала: {PATH}")
    return out
