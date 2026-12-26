"""Потеря конкретных телефонов (22.12): программа лечит их сама.

Живьём: четыре телефона с одного хаба пропали из adb разом, Windows видела
все девять, а окно умело лечить только полную «слепоту» — и молчало, сессии
листали ленту вслепую.

Проверяем:
  1. Windows видит телефон, adb — нет: сервер перезапускается, телефон
     возвращается.
  2. Кулдаун общий: второй раз подряд сервер не дёргаем.
  3. Windows телефона не видит — сервер не трогаем (это кабель или порт).
  4. Команда, не дошедшая до телефона, повторяется; ушедшая — нет.
  5. ensure() проверяет СВОЙ серийник, а не «есть ли хоть какой-то телефон».
  6. Окно лечит потерянный телефон в фоне и не мешает лечению «слепоты».
  7. Зависшие в «offline» переподключаются без перезапуска сервера.
  8. Переподключение не помогло — тогда перезапускаем сервер.

Без телефона: adb, Windows и время подменены.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb  # noqa: E402
import gate  # noqa: E402
import webui  # noqa: E402

ok = True


def check(text, good):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


# --- окружение: без телефона и без записи в настоящий журнал ---
tmp = tempfile.mkdtemp(prefix="pa_adb_lost_")
adb._HEAL_FILE = os.path.join(tmp, "adb_heal.json")
adb._HEAL_GATE = gate.Gate("adb-heal-test", 1, os.path.join(tmp, "gates"))
adb.usbdiag.ENABLED = False
adb.abort.sleep = lambda seconds, step=0.2: False
adb.HEAL_ENABLED = True            # в общем прогоне лечение выключено — включаем

state = {"adb": [("aaa", "device"), ("bbb", "device")],
         "win": [{"serial": "AAA", "problem": 0}, {"serial": "BBB", "problem": 0}]}
restarts = []


def fake_restart():
    restarts.append(1)
    state["adb"] = [("aaa", "device"), ("bbb", "device")]    # сервер поднялся — все на месте


adb.devices = lambda strict=False: list(state["adb"])
adb.usbdiag.usb_devices = lambda enumerator="USB": list(state["win"])
adb._restart_server = fake_restart

print("1. телефон потерян adb, Windows его видит")
state["adb"] = [("aaa", "device")]
res = adb.heal_lost(["bbb"])
check(f"сервер перезапущен, телефон вернулся: {res}",
      res["restarted"] and res["back"] == ["bbb"] and not res["lost"] and len(restarts) == 1)

print("2. кулдаун: второй раз подряд не лечим")
state["adb"] = [("aaa", "device")]
res = adb.heal_lost(["bbb"])
check(f"не трогаем: {res['why']}", not res["restarted"] and len(restarts) == 1)

print("3. Windows телефона не видит — это не adb")
adb.HEAL_ENABLED = False
res = adb.heal_lost(["bbb"])
check(f"лечение выключено — сервер не трогаем: {res['why']}",
      not res["restarted"] and len(restarts) == 1)
adb.HEAL_ENABLED = True
os.remove(adb._HEAL_FILE)
state["win"] = [{"serial": "AAA", "problem": 0}]
res = adb.heal_lost(["bbb"])
check(f"сервер не трогаем: {res['why']}",
      not res["restarted"] and len(restarts) == 1 and "Windows" in res["why"])

print("4. повтор команды, которая не дошла до телефона")


class Reply:
    def __init__(self, code, out="", err=""):
        self.returncode = code
        self.stdout = out.encode()
        self.stderr = err.encode()


calls = []


def once_lost(cmd, **k):
    calls.append(cmd[1:])
    if len(calls) == 1:
        return Reply(1, err="adb: device 'bbb' not found")
    return Reply(0, out="ok")


adb.subprocess.run = once_lost
adb._bring_back = lambda serial: True
out = adb.raw("-s", "bbb", "shell", "echo", "ok")
check(f"команда повторена после возврата телефона: {calls}", out == "ok" and len(calls) == 2)

calls.clear()
adb.subprocess.run = lambda cmd, **k: (
    calls.append(cmd[1:]),
    Reply(1, err="error: protocol fault (couldn't read status): connection reset"))[1]
try:
    adb.raw("-s", "bbb", "shell", "input", "tap", "1", "2")
    raised = False
except adb.AdbError:
    raised = True
check(f"ушедшая на телефон команда не повторяется: {calls}", raised and len(calls) == 1)

calls.clear()
try:
    adb.raw("devices")
    raised = False
except adb.AdbError:
    raised = True
check(f"серверные команды не лечим и не повторяем: {calls}", raised and len(calls) == 1)

print("5. ensure проверяет свой серийник")
real_heal = adb.heal_lost
state["adb"] = [("aaa", "device")]           # чужой телефон жив, своего нет
state["win"] = [{"serial": "AAA", "problem": 0}, {"serial": "BBB", "problem": 0}]
adb.config.SERIAL = "bbb"
adb.pin = lambda: True
adb.heal_lost = lambda serials, **k: {"restarted": False, "back": [],
                                      "lost": list(serials), "why": "тест"}
check("чужой телефон не считается своим", adb.ensure(retries=1, delay=0) is False)
adb.heal_lost = real_heal

print("6. окно лечит потерянный телефон само")
heals = []
blinds = []
known = ["aaa", "bbb"]
result = {"restarted": True, "back": ["bbb"], "lost": [], "why": ""}
webui.adb.heal_lost = lambda serials, **k: (heals.append(list(serials)), result)[1]
webui.adb.heal_if_blind = lambda: blinds.append(1) or True
webui.devices.known = lambda live=None: [{"serial": s, "name": s, "live": True,
                                          "link": "кабель"} for s in known]
clock = {"t": 1000.0}
webui.time.time = lambda: clock["t"]


def reset_hub():
    webui.HUB["lost_since"] = {}
    webui.HUB["healing"] = False
    webui.HUB["heal_at"] = 0.0
    webui.HUB["heal_wait"] = webui.HUB_HEAL_EVERY


def poll(seen, seconds=31):
    """Опрос окна: потеря сначала замечается, потом (через seconds) лечится.

    Возвращает (первый опрос, поток лечения, сколько лечений было после первого).
    """
    first = webui._hub_heal_lost(seen)
    quiet = len(heals)
    clock["t"] += seconds
    worker = webui._hub_heal_lost(seen)
    if worker is not None:
        worker.join(5)
    return first, worker, quiet


webui.HUB["devices"] = [{"serial": "aaa", "state": "device"},
                        {"serial": "bbb", "state": "device"}]
reset_hub()
first, worker, quiet = poll([("aaa", "device")])
check("пока не прошло 20 с — не лечим", first is None and not quiet)
check(f"через 20 с лечим потерянный телефон: {heals}", heals == [["bbb"]])
check("после лечения флаг снят, потерянный забыт",
      not webui.HUB["healing"] and not webui.HUB.get("lost_since"))

# Телефон, которого adb не показывает вовсе, а Windows видит: так бывает со
# старта, когда сервер потерял его до запуска программы.
known.append("ccc")
state["win"] = [{"serial": "AAA", "problem": 0}, {"serial": "BBB", "problem": 0},
                {"serial": "CCC", "problem": 0}]
webui.HUB["devices"] = [{"serial": "aaa", "state": "device"}]
reset_hub()
result.update(back=["bbb", "ccc"], lost=[])
poll([("aaa", "device")])
check(f"adb не показывает, а Windows видит — тоже лечим: {heals[-1:]}",
      heals[-1:] == [["bbb", "ccc"]])

# «Не авторизован» — телефон на связи, ждёт нажатия на экране: не лечим.
known.remove("ccc")
webui.HUB["devices"] = [{"serial": "aaa", "state": "device"},
                        {"serial": "bbb", "state": "device"}]
reset_hub()
first, worker, quiet = poll([("aaa", "device"), ("bbb", "unauthorized")])
check("«не авторизован» не лечим",
      first is None and worker is None and len(heals) == 2)

# Не вернулся — пауза до следующей попытки растёт.
reset_hub()
result.update(back=[], lost=["bbb"])
poll([("aaa", "device")])
check(f"не вернулся — пауза удвоена: {webui.HUB['heal_wait']}",
      len(heals) == 3 and webui.HUB["heal_wait"] == webui.HUB_HEAL_EVERY * 2)

reset_hub()
worker = webui._hub_heal_lost([("aaa", "device"), ("bbb", "device")])
check("все на месте — не лечим", worker is None and len(heals) == 3)

# Пока идёт лечение, «слепоту» не лечим: два перезапуска подряд хуже одного.
reply = {"v": []}


def fake_hub_devices(strict=False):
    if isinstance(reply["v"], Exception):
        raise reply["v"]
    return reply["v"]


webui.adb.devices = fake_hub_devices
webui.HUB["devices"] = [{"serial": "aaa", "state": "device"}]
webui.HUB["blind_since"] = clock["t"] - 30
webui.HUB["healing"] = True
check("пока идёт лечение — «слепоту» не лечим",
      webui._hub_seen() is None and not blinds)
webui.HUB["healing"] = False
webui._hub_seen()
check("без лечения «слепота» лечится как раньше", len(blinds) == 1)

print("7. телефон завис в «offline» — лечим без перезапуска сервера")
adb.devices = lambda strict=False: list(state["adb"])
adb.heal_lost = real_heal
state["win"] = [{"serial": "AAA", "problem": 0}, {"serial": "BBB", "problem": 0}]
order = []


def soft():
    order.append("reconnect")
    state["adb"] = [("aaa", "device"), ("bbb", "device")]
    return True


adb._reconnect_offline = soft
adb._restart_server = lambda: (order.append("restart"), fake_restart())[1]
state["adb"] = [("aaa", "device"), ("bbb", "offline")]
if os.path.exists(adb._HEAL_FILE):
    os.remove(adb._HEAL_FILE)
res = adb.heal_lost(["bbb"])
check(f"переподключили, сервер не трогали: {res}",
      not res["restarted"] and res["back"] == ["bbb"] and not res["lost"]
      and order == ["reconnect"])

print("8. «offline» переподключением не лечится — тогда перезапускаем сервер")
adb.HEAL_RECONNECT_WAIT = 0.0          # не ждём впустую: переподключение не помогло
adb._reconnect_offline = lambda: (order.append("reconnect"), False)[1]
order.clear()
state["adb"] = [("aaa", "device"), ("bbb", "offline")]
if os.path.exists(adb._HEAL_FILE):
    os.remove(adb._HEAL_FILE)
res = adb.heal_lost(["bbb"])
check(f"сначала переподключение, потом перезапуск: {res}",
      res["restarted"] and res["back"] == ["bbb"] and not res["lost"]
      and order == ["reconnect", "restart"])

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
