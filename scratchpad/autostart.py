"""Запуск вместе с Windows (просьба 2026-12-05: второй ПК выключается, и без
человека программа после включения не поднималась).

Всё — во временной папке вместо настоящих «Автозагрузки» и «Пуска», реестр
подменён: настоящий автозапуск на этом ПК проверка не трогает.

1. Включить — ярлык в «Автозагрузке» ведёт на exe; выключить — ярлыка нет.
2. exe переложили — при запуске ярлык переезжает за ним; выключенный не
   включается сам.
3. Из исходников — отказ без ярлыка.
4. Удаление программы убирает и этот ярлык.
5. Окно: команда пульта, состояние в /api/state, переключатель на странице.
"""
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import install  # noqa: E402

ok = True


def say(good, text):
    global ok
    ok &= bool(good)
    print(f"  {'OK ' if good else 'НЕТ'} {text}")


def lnk_has(path, word):
    """Путь внутри ярлыка: Windows пишет его и в ANSI, и в UTF-16."""
    if not os.path.exists(path):
        return False
    data = open(path, "rb").read().lower()
    return word.lower().encode() in data or word.lower().encode("utf-16-le") in data


tmp = tempfile.mkdtemp(prefix="pa_autostart_")
os.environ["APPDATA"] = os.path.join(tmp, "Roaming")
os.environ["LOCALAPPDATA"] = os.path.join(tmp, "Local")
programs = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows",
                        "Start Menu", "Programs")
os.makedirs(os.path.join(programs, "Startup"))
base = install.default_base()
os.makedirs(base)

# Реестр — подделка: в настоящий раздел удаления проверка не пишет.
class _Key:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


fake_reg = types.SimpleNamespace(
    HKEY_CURRENT_USER=0, REG_SZ=1, REG_DWORD=4,
    OpenKey=lambda *a: (_ for _ in ()).throw(OSError("нет")),
    CreateKey=lambda *a: _Key(), SetValueEx=lambda *a: None,
    QueryValueEx=lambda *a: (_ for _ in ()).throw(OSError("нет")),
    DeleteKey=lambda *a: None)
sys.modules["winreg"] = fake_reg


def put_exe(folder):
    path = os.path.join(tmp, folder, "PhoneAgent.exe")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(b"MZ")
    return path


real_exe, real_frozen = sys.executable, getattr(sys, "frozen", None)
startup = install.startup_path()
say(startup == os.path.join(programs, "Startup", "PhoneAgent.lnk"),
    f"ярлык — в «Автозагрузке»: {startup[len(tmp):]}")

print("--- из исходников ---")
if hasattr(sys, "frozen"):
    del sys.frozen
got = install.set_autostart(base, True)
say(got[0] is False and not os.path.exists(startup), f"отказ, ярлыка нет: {got[1]}")

print("\n--- включить и выключить ---")
sys.frozen = True
sys.executable = put_exe("pa_old_dir")
say(not install.autostart_on(), "сначала выключен")
got = install.set_autostart(base, True)
say(got[0] and install.autostart_on(), f"включён: {got[1]}")
say(lnk_has(startup, "pa_old_dir\\PhoneAgent.exe"), "ярлык ведёт на exe")
say(install._read_mark(base).get("autostart_target") == sys.executable,
    "куда ведёт — записано в install.json")
got = install.set_autostart(base, True)
say(got[0] and install.autostart_on(), "включить второй раз — не ошибка")

print("\n--- exe переложили ---")
install.register(base)
say(lnk_has(startup, "pa_old_dir"), "на том же месте ярлык не трогаем")
sys.executable = put_exe("pa_new_dir")
install.register(base)
say(lnk_has(startup, "pa_new_dir") and not lnk_has(startup, "pa_old_dir"),
    "запуск из новой папки — ярлык переехал за exe")
say(install._read_mark(base).get("autostart_target") == sys.executable,
    "и в install.json новый путь")
say(os.path.exists(install.shortcut_path()), "ярлык в «Пуске» на месте, как и был")

got = install.set_autostart(base, False)
say(got[0] and not install.autostart_on(), f"выключен: {got[1]}")
sys.executable = put_exe("pa_third_dir")
install.register(base)
say(not install.autostart_on(), "выключенный при запуске сам не включается")
got = install.set_autostart(base, False)
say(got[0], "выключить уже выключенный — не ошибка")

print("\n--- удаление программы ---")
install.set_autostart(base, True)
real_stop, real_sweep = install._stop_everything, None
install._stop_everything = lambda b, started: []
import bundled  # noqa: E402

real_sweep = bundled.sweep_stale
bundled.sweep_stale = lambda keep="": None
code = install.uninstall(base, ask=False)
say(code == 0 and not os.path.exists(startup) and not os.path.exists(install.shortcut_path()),
    f"удаление убрало оба ярлыка (код {code})")
install._stop_everything, bundled.sweep_stale = real_stop, real_sweep

print("\n--- окно ---")
os.makedirs(base, exist_ok=True)
import config  # noqa: E402

config.BASE = base
import webui  # noqa: E402

say("autostart" in webui.COMMANDS and "autostart" in webui.HUB_COMMANDS,
    "команда пульта — работает и без подключённого телефона")
got = webui.COMMANDS["autostart"]({"on": True})
say(got.get("ok") and install.autostart_on() and webui._autostart_state() == {"on": True, "can": True},
    f"кнопка включает: {got}")
got = webui.COMMANDS["autostart"]({"on": False})
say(got.get("ok") and not install.autostart_on() and webui._autostart_state()["on"] is False,
    f"и выключает: {got}")
del sys.frozen
say(webui._autostart_state()["can"] is False, "из исходников переключатель приглушён")
html = open(os.path.join(ROOT, "webui.html"), encoding="utf-8").read()
say('id="s-autostart"' in html and 'send("autostart", {on: !auto.on})' in html,
    "на странице переключатель шлёт команду")

sys.executable = real_exe
if real_frozen is not None:
    sys.frozen = real_frozen
shutil.rmtree(tmp, ignore_errors=True)
print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
