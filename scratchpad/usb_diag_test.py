"""Журнал отключений телефонов (usbdiag, 21.12.2026: «телефоны отключаются
рандомно, вшей логи, по которым потом понять, в чём дело»).

Без телефона: Windows (список USB) и adb подменены, время — своё.
1. Пропал из adb, а Windows видит — «программа/adb/телефон»; Windows тоже
   потеряла — «кабель/порт/питание». Место (порт, хаб) и чем был занят.
2. Вернулся — простой в секундах и опрос телефона: история USB, заряд,
   перезагрузка.
3. Устройство USB с ошибкой (код 10/43) и «Windows видит, а adb нет».
4. adb.raw: таймаут и «device not found» — в журнал, «sh: x: not found» — нет.
5. Разбор: по телефонам, разом-отключения, разные adb, экономия энергии.
"""
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["PHONEAGENT_USBDIAG"] = "1"

import adb  # noqa: E402
import usbdiag  # noqa: E402

ok = True


def check(text, good):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


usbdiag.ENABLED = True
usbdiag.PATH = os.path.join(tempfile.mkdtemp(prefix="pa_usbdiag_"), "usb_diag.jsonl")
# Свой adb.log: настоящий %TEMP%\adb.log этого ПК в проверку не попадает.
usbdiag.ADB_LOG = os.path.join(os.path.dirname(usbdiag.PATH), "adb.log")
clock = {"t": 1_000_000.0}
usbdiag.time.time = lambda: clock["t"]

HUB_A, HUB_B = r"USB\VID_1A40&PID_0101\6&AAA&0&2", r"USB\VID_1A40&PID_0101\6&BBB&0&3"
win = {}


def phone(serial, port, hub, problem=0):
    return {"id": f"USB\\VID_2717&PID_FF48\\{serial}", "serial": serial,
            "name": "USB Composite Device", "loc": f"Port_#000{port}.Hub_#0005",
            "parent": hub, "problem": problem}


def windows(*devs):
    win["list"] = list(devs)


usbdiag.usb_devices = lambda enumerator="USB": (win["list"] if enumerator == "USB"
                                                else [{"name": "Intel USB 3.1 xHCI", "id": "PCI\\X",
                                                       "serial": "", "loc": "", "parent": "",
                                                       "problem": 0}])
power = {"v": {"selective_suspend": [1, 1], "usb3_link_power": [0, 0],
               "hub_suspend_timeout_ms": [50, 50]}}
usbdiag.power_settings = lambda: power["v"]
servers = {"v": [{"path": r"C:\PA\tools\platform-tools\adb.exe", "count": 1}]}
usbdiag.adb_servers = lambda: servers["v"]

PHONE_OUT = {
    "aaa1":"1234.5 99.0\n@@\n2026-12-21 10:00:00 +0300\n@@\nmtp,adb\nCONFIGURED\n@@\n"
            "Current Battery Service state:\n  AC powered: true\n  USB powered: false\n"
            "  status: 5\n  level: 100\n  temperature: 455\n@@\n"
            "      12-21 10:12:40:046 USB UEVENT: {SUBSYSTEM=android_usb, USB_STATE=DISCONNECTED, X}\n"
            "      12-21 10:12:41:151 USB UEVENT: {SUBSYSTEM=android_usb, USB_STATE=CONFIGURED, X}\n"
            "@@\nThermal Status: 0\n",
}
calls = []


def fake_raw(*args, **kw):
    calls.append(args)
    serial = args[1] if args and args[0] == "-s" else ""
    return PHONE_OUT.get(serial, "30.0 1.0\n@@\n@@\nadb\n\n@@\n@@\n@@\n")


adb.raw = fake_raw


def settle():
    for t in list(threading.enumerate()):
        if t.name.startswith("usbdiag-"):
            t.join(5)


def rows(kind=None):
    out = []
    with open(usbdiag.PATH, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if kind is None or r["kind"] == kind:
                out.append(r)
    return out


A = ["AAA1", "AAA2", "AAA3"]
B = ["BBB1", "BBB2"]
ALL = A + B
ADB_ALL = [(s.lower(), "device") for s in ALL]

print("старт")
windows(*[phone(s, i + 1, HUB_A) for i, s in enumerate(A)],
        *[phone(s, i + 1, HUB_B) for i, s in enumerate(B)])
usbdiag.tick(ADB_ALL, {})
settle()
start = rows("start")
check("запись о запуске: телефоны, хабы, контроллер, питание",
      len(start) == 1 and len(start[0]["phones"]) == 5 and set(start[0]["hubs"]) == {HUB_A, HUB_B}
      and start[0]["controllers"] == ["Intel USB 3.1 xHCI"] and start[0]["power"])
check("с каждого телефона снята исходная картина", len(rows("phone_report")) == 5)

print("1. пропал из adb, Windows видит — не железо")
clock["t"] += 2
usbdiag.tick([x for x in ADB_ALL if x[0] != "aaa1"], {"aaa1": "сессия tiktok"})
lost = rows("adb_lost")
check(f"adb_lost: windows_sees=True, место и занятость: {lost[-1:]}",
      len(lost) == 1 and lost[0]["serial"] == "aaa1" and lost[0]["windows_sees"] is True
      and lost[0]["loc"] == "Port_#0001.Hub_#0005" and lost[0]["hub"] == HUB_A
      and lost[0]["doing"] == "сессия tiktok" and lost[0]["together"] == 1)

print("2. вернулся через 14 с — простой и опрос телефона")
clock["t"] += 14
calls.clear()
usbdiag.tick(ADB_ALL, {})
settle()
back = rows("adb_back")
check(f"adb_back: простой 14 с: {back}", len(back) == 1 and back[0]["down_sec"] == 14.0)
rep = [r for r in rows("phone_report") if r.get("reason") == "back"]
check("телефон опрошен: история USB, заряд, нагрев, режим USB",
      len(rep) == 1 and rep[0]["uptime_sec"] == 1234 and rep[0]["usb_config"] == "mtp,adb"
      and rep[0]["usb_events"] == ["12-21 10:12:40 DISCONNECTED", "12-21 10:12:41 CONFIGURED"]
      and rep[0]["battery"]["temperature"] == "455" and rep[0]["down_sec"] == 14.0)
check("опрос — одной командой shell на этот телефон",
      len(calls) == 1 and calls[0][:3] == ("-s", "aaa1", "shell"))

print("3. железо: Windows тоже потеряла, трое разом на хабе B... и один на A")
clock["t"] += 30
windows(*[phone(s, i + 1, HUB_A) for i, s in enumerate(A)][1:])     # AAA1 и весь хаб B ушли
usbdiag.tick([("aaa2", "device"), ("aaa3", "device")], {})
lost = rows("adb_lost")[1:]
check(f"трое пропали разом, Windows их не видит: {[r['serial'] for r in lost]}",
      len(lost) == 3 and all(r["windows_sees"] is False and r["together"] == 3 for r in lost))
check("место — последнее известное, хаб записан",
      {r["hub"] for r in lost} == {HUB_A, HUB_B} and all(r["loc"] for r in lost))
wl = rows("windows_lost")
check(f"windows_lost по каждому: {[r['serial'] for r in wl]}", len(wl) == 3)

print("4. ошибка запуска (код 10) и «Windows видит, а adb нет»")
clock["t"] += 5
windows(*[phone(s, i + 1, HUB_A) for i, s in enumerate(A)][1:],
        phone("BBB1", 1, HUB_B, problem=10))
usbdiag.STATE["beat"] = 0.0
usbdiag.tick([("aaa2", "device"), ("aaa3", "device")], {})
prob = rows("usb_problem")
check(f"usb_problem код 10: {prob}", len(prob) == 1 and prob[0]["code"] == 10)
beat = rows("heartbeat")[-1]
check(f"сводка: Windows видит BBB1, adb нет: {beat['windows_only']}", beat["windows_only"] == ["BBB1"])

print("5. adb.raw: что пишется, а что нет")
usbdiag._RATE.clear()
usbdiag.adb_failure(["adb", "-s", "x1", "shell", "foo"], "/system/bin/sh: foo: not found")
usbdiag.adb_failure(["adb", "-s", "x1", "shell", "ls"], "adb: device 'x1' not found")
usbdiag.adb_failure(["adb", "-s", "x1", "shell", "ls"], "adb: device 'x1' not found")
usbdiag.adb_failure(["adb", "-s", "x2", "exec-out", "screencap"], "timeout", 20.0)
usbdiag.adb_failure(["adb", "-s", "x3", "-s", "x4", "shell", "ls"], "error: device offline")
usbdiag.adb_slow(["adb", "-s", "x2", "exec-out", "screencap"], 3.0)
usbdiag.adb_slow(["adb", "-s", "x2", "exec-out", "screencap"], 14.0)
errs = rows("adb_error")
check(f"«device not found» — да, «sh: not found» — нет, повтор в 10 с — нет: {[e['serial'] for e in errs]}",
      [e["serial"] for e in errs] == ["x1", "x4"])
tm = rows("adb_timeout")
check("таймаут — с секундами и командой",
      len(tm) == 1 and tm[0]["sec"] == 20.0 and tm[0]["cmd"] == "exec-out screencap")
check("медленная команда — только дольше 10 с", len(rows("adb_slow")) == 1)

print("6. настоящий adb.raw пишет таймаут")
import subprocess  # noqa: E402
real = adb.subprocess.run


def hang(*a, **k):
    raise subprocess.TimeoutExpired(a[0], 20)


import importlib  # noqa: E402
importlib.reload(adb)                     # настоящий adb.raw вместо подставного
usbdiag._RATE.clear()
adb.subprocess.run = hang
adb.config.SERIAL = "zz9"
try:
    adb.raw("exec-out", "screencap", timeout=20)
except adb.AdbError:
    pass
adb.subprocess.run = real
adb.config.SERIAL = None
check("таймаут из adb.raw попал в журнал",
      any(r["serial"] == "zz9" for r in rows("adb_timeout")))

print("6б. журнал сервера adb (adb.log): перезапуск и «read failed»")
log_path = usbdiag.ADB_LOG
with open(log_path, "w", encoding="utf-8") as f:
    f.write("12-21 20:44:12.724 11152  5916 I adb     : adb.cpp:1288 adb server killed by remote request\n")
usbdiag._ADB_LOG["pos"] = None
usbdiag.scan_adb_log(log_path)
check("первый раз — только запомнить конец, старое не пишем", not rows("adb_server_killed"))
with open(log_path, "a", encoding="utf-8") as f:
    f.write("12-21 20:45:08.161 14112  4672 I adb     : adb.cpp:1288 adb server killed by remote request\n"
            "--- adb starting (pid 13724) ---\n"
            "12-21 20:45:15.407 13724  3732 I adb     : main.cpp:65 Android Debug Bridge version 1.0.41\n"
            "12-21 20:45:15.846 13724  1160 I adb     : transport.cpp:1222 aaa2: connection terminated: read failed\n"
            "12-21 20:45:15.847 13724 10364 I adb     : transport.cpp:1222 aaa3: connection terminated: read failed\n"
            "* server version (40) doesn't match this client (41); killing...\n")
usbdiag.scan_adb_log(log_path)
check("остановка, запуск (pid), два обрыва, конфликт версий",
      len(rows("adb_server_killed")) == 1 and rows("adb_server_start")[0]["pid"] == "13724"
      and [r["serial"] for r in rows("adb_conn_dropped")] == ["aaa2", "aaa3"]
      and rows("adb_conn_dropped")[0]["why"] == "read failed"
      and len(rows("adb_version_conflict")) == 1)
usbdiag.scan_adb_log(log_path)
check("повторный проход — без дублей", len(rows("adb_conn_dropped")) == 2)
open(log_path, "w").close()
usbdiag.scan_adb_log(log_path)
with open(log_path, "a", encoding="utf-8") as f:
    f.write("--- adb starting (pid 1) ---\n")
usbdiag.scan_adb_log(log_path)
check("файл начат заново — читаем с начала", len(rows("adb_server_start")) == 2)

print("7. разбор")
servers["v"] = [{"path": r"C:\PA\tools\platform-tools\adb.exe", "count": 2},
                {"path": r"C:\scrcpy\adb.exe", "count": 1}]
clock["t"] += 600
usbdiag.tick([("aaa2", "device"), ("aaa3", "device")], {})
text = "\n".join(usbdiag.report(usbdiag.load(days=1)))
print("    " + text.replace("\n", "\n    "))
check("сколько отключений и кто виноват",
      "Отключений телефонов: 4" in text and "Windows тоже потеряла телефон: 3" in text
      and "Windows телефон видела:        1" in text)
check("разом-отключения: один случай, а не три", "Пропадали по 3 и больше разом: 1 раз" in text)
check("перезагрузки не было — и не сказано", "ПЕРЕЗАГРУЖАЛСЯ" not in text)
check("экономия энергии USB включена — сказано", "ВКЛЮЧЕНА" in text)
check("разные adb — предупреждение", "РАЗНЫЕ adb" in text)
check("код 10 расшифрован", "код 10 — не может запуститься" in text)
check("нагрев 45 °C замечен", "нагрев батареи до 46 °C" in text or "нагрев батареи до 45 °C" in text)
check("«Windows видит, а adb нет» — в разборе", "Windows видит, а adb нет" in text)
check("потеря телефонов при перезапуске adb названа",
      "потерянные при ПЕРЕЗАПУСКЕ adb" in text and "aaa2, aaa3" in text)
check("конфликт версий adb назван", "adb разных версий" in text)

print("8. файл не растёт бесконечно")
usbdiag.MAX_BYTES = 200
usbdiag.write("x", pad="y" * 300)
usbdiag.write("x")
check("старое уехало в .1", os.path.exists(usbdiag.PATH + ".1")
      and os.path.getsize(usbdiag.PATH) < 200)
check("разбор читает оба файла", len(usbdiag.load(days=1)) >= 2)

print("9. выключен — не пишет ничего")
usbdiag.ENABLED = False
size = os.path.getsize(usbdiag.PATH)
usbdiag.write("x")
usbdiag.adb_failure(["adb", "-s", "q", "shell"], "error: device offline")
usbdiag.tick([], {})
check("ни строки", os.path.getsize(usbdiag.PATH) == size)

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
