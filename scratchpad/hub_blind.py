"""Много телефонов на одном adb (17.12, 8-20 телефонов через хаб).

1. Один пустой или ошибочный ответ `adb devices` больше не перезапускает
   adb: перезапуск роняет ВСЕ телефоны разом. Перезапуск — только если
   телефонов не видно 20 с подряд.
2. В журнал окна пишется, какой телефон пропал и через сколько вернулся.
3. После открытия приложения автоповорот снова заблокирован: monkey,
   которым приложение открывается, в конце сам включает автоповорот.

Без телефона: adb и время подменены.
"""
import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb  # noqa: E402
import device  # noqa: E402
import devices  # noqa: E402
import webui  # noqa: E402

ok = True


def check(text, good):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


# --- 1. adb devices: «нет телефонов» и «adb не ответил» — разные вещи ---
print("adb devices")
answers = {"out": ""}
adb.raw = lambda *a, **k: answers["out"]
answers["out"] = "List of devices attached\nA\tdevice\nB\toffline\n\n"
check("список читается", adb.devices(strict=True) == [("A", "device"), ("B", "offline")])
answers["out"] = "List of devices attached\n\n"
check("телефонов нет — пустой список", adb.devices(strict=True) == [])
answers["out"] = "error: protocol fault (couldn't read status): connection reset\n"
try:
    adb.devices(strict=True)
    check("сбой adb — ошибка, а не «телефонов нет»", False)
except adb.AdbError:
    check("сбой adb — ошибка, а не «телефонов нет»", True)
check("без strict — как раньше, пустой список", adb.devices() == [])

# --- 2. окно: перезапуск только после 20 с тишины ---
print("перезапуск adb")
clock = {"t": 1000.0}
webui.time.time = lambda: clock["t"]
heals = []
webui.adb.heal_if_blind = lambda: heals.append(clock["t"]) or True
reply = {"v": []}


def fake_devices(strict=False):
    if isinstance(reply["v"], Exception):
        raise reply["v"]
    return reply["v"]


webui.adb.devices = fake_devices
eight = [(f"P{i}", "device") for i in range(8)]
webui.HUB["devices"] = [{"serial": s, "state": st} for s, st in eight]
webui.HUB["blind_since"] = 0.0

reply["v"] = eight
check("телефоны на месте — список как есть", webui._hub_seen() == eight and not heals)
reply["v"] = []
out = io.StringIO()
with contextlib.redirect_stdout(out):
    check("один пустой ответ — прежний список, adb не трогаем",
          webui._hub_seen() is None and not heals)
    clock["t"] += 2
    reply["v"] = adb.AdbError("protocol fault")
    check("ответ с ошибкой — тоже не трогаем", webui._hub_seen() is None and not heals)
    clock["t"] += 2
    reply["v"] = eight
    check("телефоны вернулись — отсчёт сброшен", webui._hub_seen() == eight
          and webui.HUB["blind_since"] == 0.0)
    reply["v"] = []
    for _ in range(9):                      # 18 с тишины
        webui._hub_seen()
        clock["t"] += 2
    check("18 с тишины — ещё ждём", not heals)
    clock["t"] += 2
    got = webui._hub_seen()
check(f"20 с тишины — перезапуск: {out.getvalue().strip()[-60:]!r}",
      len(heals) == 1 and got == [] and "перезапустил" in out.getvalue())

webui.HUB["devices"] = []
heals.clear()
webui.HUB["blind_since"] = 0.0
with contextlib.redirect_stdout(io.StringIO()):
    webui._hub_seen()
check("телефонов и не было — лечим сразу, как раньше (раз в минуту решает adb)",
      len(heals) == 1)

# --- 3. журнал «пропал / вернулся» ---
print("журнал телефонов")
devices.name_of = lambda s: {"P1": "Redmi"}.get(s, s)
webui.HUB.pop("live_set", None)
webui.HUB.pop("gone_at", None)
log = io.StringIO()
with contextlib.redirect_stdout(log):
    webui.HUB["devices"] = [{"serial": "P1", "state": "device"}, {"serial": "P2", "state": "device"}]
    webui._hub_note_changes(["P1", "P2"])
    first = log.getvalue()
    webui.HUB["devices"] = [{"serial": "P1", "state": "offline"}, {"serial": "P2", "state": "device"}]
    clock["t"] = 5000.0
    webui._hub_note_changes(["P2"])
    clock["t"] = 5014.0
    webui.HUB["devices"] = [{"serial": "P1", "state": "device"}, {"serial": "P2", "state": "device"},
                            {"serial": "P3", "state": "device"}]
    webui._hub_note_changes(["P1", "P2", "P3"])
lines = log.getvalue().strip().splitlines()
check("первый опрос в журнал не пишет", first == "")
check(f"пропал: {lines[:1]}", lines[:1] == ["[телефоны] Redmi пропал (offline)"])
check(f"вернулся и новый: {lines[1:]}",
      lines[1:] == ["[телефоны] Redmi вернулся через 14 с", "[телефоны] P3 подключён"])

# --- 4. автоповорот после открытия приложения ---
print("автоповорот")
sent = []
device.adb.shell = lambda cmd, **k: sent.append(cmd) or ""
device.human.pause = lambda *a, **k: None
device.open_app("com.zhiliaoapp.musically")
check("сначала запуск приложения", sent and sent[0].startswith("monkey -p com.zhiliaoapp.musically"))
check(f"потом блокировка поворота: {sent[1:]}",
      len(sent) == 2 and "accelerometer_rotation 0" in sent[1] and "user_rotation 0" in sent[1])

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
