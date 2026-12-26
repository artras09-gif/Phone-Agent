"""Страховка по Wi-Fi (22.12): кабель отвалился, а телефон жив.

Проверяем на подставных ответах adb, ничего настоящего не трогая:
- адреса запоминаются в файл и читаются обратно;
- сетевое подключение показывается под серийником телефона, а команды уходят
  на сетевой адрес;
- кабель главнее сети: телефон, видимый по обоим каналам, показан один раз;
- лечение сначала пробует сеть и не перезапускает сервер, если получилось;
- кулдаун на попытки подключения и включение приёма по сети.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb  # noqa: E402

tmp = tempfile.mkdtemp(prefix="pa_adb_wifi_")
adb._WIFI_FILE = os.path.join(tmp, "wifi.json")
adb._HEAL_FILE = os.path.join(tmp, "adb_heal.json")
adb.usbdiag.ENABLED = False
adb.time.sleep = lambda s: None

ok = True


def check(text, good):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


# --- адреса
adb.wifi_remember("abc123", "10.26.43.17")
adb.wifi_remember("10.26.1.1:5555", "10.26.1.1")      # сетевой серийник не запоминаем
check("адрес запомнен", adb.wifi_map() == {"abc123": "10.26.43.17"})
check("адрес с портом", adb.wifi_address("abc123") == "10.26.43.17:5555")
check("неизвестному телефону адреса нет", adb.wifi_address("нет") is None)

# --- список устройств
adb._WIFI_ACTIVE.clear()
res = adb._wifi_sync([("abc123", "device"), ("10.26.43.17:5555", "device")])
check("кабель главнее сети: телефон показан один раз", res == [("abc123", "device")])
check("кабель есть — по сети не ходим", adb._wifi_twin("abc123") is None)

res = adb._wifi_sync([("10.26.43.17:5555", "device")])
check("только сеть — телефон показан под своим серийником", res == [("abc123", "device")])
check("и команды уходят на сетевой адрес", adb._wifi_twin("abc123") == "10.26.43.17:5555")

res = adb._wifi_sync([("192.168.1.5:5555", "device")])
check("чужой сетевой телефон остаётся как есть", res == [("192.168.1.5:5555", "device")])

# --- какая команда уходит
adb._PREFERRED = None
adb.config.SERIAL = "abc123"
check("команда идёт на сетевой адрес",
      adb._base() == [adb.config.ADB, "-s", "10.26.43.17:5555"])
adb._WIFI_ACTIVE.clear()
check("без сети — на кабельный серийник", adb._base() == [adb.config.ADB, "-s", "abc123"])
adb.config.SERIAL = None

# --- подключение
calls = []
adb._adb_server = lambda *a, **k: (calls.append(a), "connected to 10.26.43.17:5555")[1]
adb._WIFI_TRIED.clear()
check("подключился", adb.wifi_connect("abc123") is True
      and calls == [("connect", "10.26.43.17:5555")])
check("сразу повторять не дёргаем (кулдаун)",
      adb.wifi_connect("abc123") is False and len(calls) == 1)
adb._WIFI_TRIED.clear()
adb._WIFI_ACTIVE.clear()
adb._adb_server = lambda *a, **k: (calls.append(a),
                                   "cannot connect to 10.26.43.17:5555")[1]
check("не подключился — по сети его не считаем", adb.wifi_connect("abc123") is False
      and adb._wifi_twin("abc123") is None)
adb._WIFI_ACTIVE.clear()

# --- лечение: сначала сеть, сервер не трогаем
adb.HEAL_ENABLED = True
adb._WIFI_TRIED.clear()
alive = {"set": set()}
adb._is_device = lambda s: s in alive["set"]
adb.wifi_connect = lambda s, **k: (alive["set"].add(s), True)[1]
restarted = []
adb._restart_server = lambda: restarted.append(1)
adb.usbdiag.usb_devices = lambda: []          # Windows телефона не видит: кабель отвалился
r = adb.heal_lost(["abc123"])
check(f"лечение: подключился по сети, сервер не трогали: {r}",
      r["back"] == ["abc123"] and r["lost"] == [] and not restarted
      and r["why"] == "подключился по сети")

# --- частично: один по сети вернулся, второй нет
alive["set"] = set()
adb.wifi_connect = lambda s, **k: ((alive["set"].add(s) if s == "abc123" else None),
                                    s == "abc123")[1]
seen_targets = {}


def fake_locked(result, targets, wait):
    seen_targets["targets"] = list(targets)
    result.update(back=[], lost=list(targets), why="тест")
    return result


adb._heal_locked = fake_locked
adb.usbdiag.usb_devices = lambda: [{"serial": "DEF456"}]
r = adb.heal_lost(["abc123", "def456"])
check(f"частично: по сети вернулся один, лечим оставшегося: {r}",
      r["back"] == ["abc123"] and r["lost"] == ["def456"]
      and seen_targets.get("targets") == ["def456"])

# --- обновление адресов и приём по сети
answers = {"ip -f inet addr show wlan0":
            "    inet 10.26.43.99/20 brd 10.26.47.255 scope global dynamic wlan0",
            "getprop service.adb.tcp.port": "5555"}
sent = []


def fake_raw(*args, **k):
    sent.append(args)
    for key, val in answers.items():
        if key in args:
            return val
    return ""


adb.raw = fake_raw
done = adb.wifi_refresh(["abc123"])
check(f"адрес обновлён, порт уже включён — tcpip не трогаем: {done}",
      done == [{"serial": "abc123", "ip": "10.26.43.99", "armed": False}]
      and adb.wifi_map()["abc123"] == "10.26.43.99"
      and not any("tcpip" in a for a in sent))
answers["getprop service.adb.tcp.port"] = ""
sent.clear()
done = adb.wifi_refresh(["abc123"])
check(f"порт не включён — включаем: {done}",
      bool(done) and done[0]["armed"] is True and any("tcpip" in a for a in sent))

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)