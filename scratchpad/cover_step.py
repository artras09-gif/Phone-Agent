"""Шаг разведки с текущего экрана (2026-11-30): тап по подписи / по клетке, снимок и дерево.
Никаких финальных кнопок: слова публикации отказываются жать.

    python scratchpad/cover_step.py "Загрузить" имя_снимка
    python scratchpad/cover_step.py @cell:0 имя_снимка        — первая клетка галереи (картинка)
    python scratchpad/cover_step.py @none имя_снимка          — только снять
    python scratchpad/cover_step.py --close пакет             — закрыть приложение, убрать пробные файлы
"""
import os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import adb, config, device, prefs, ui  # noqa: E401,E402
prefs.apply()
config.DRY_RUN = True
OUT = os.path.join(HERE, "cover_probe")
NEVER = re.compile(r"опубликов|post\b|поделиться|share|загрузить видео|upload short|отправ|истори", re.I)

if sys.argv[1] == "--close":
    device.stop_app(sys.argv[2])
    out = adb.shell("ls " + adb.quote(config.REMOTE_DIR), check=False) or ""
    for name in str(out).split():
        if "проба" in name or "obloz" in name:
            device.remove_remote(config.REMOTE_DIR.rstrip("/") + "/" + name)
    print("закрыто, пробные файлы убраны")
    sys.exit(0)

what, name = sys.argv[1], sys.argv[2]
nodes = ui.dump(retries=2, tolerant=True, timeout=10) or []
if what.startswith("@cell:"):
    k = int(what.split(":")[1])
    cells = [n for n in nodes if n.clickable and (n.bounds[2] - n.bounds[0]) > 150
             and abs((n.bounds[2] - n.bounds[0]) - (n.bounds[3] - n.bounds[1])) < 60 and n.bounds[1] > 250]
    cells.sort(key=lambda n: (n.bounds[1], n.bounds[0]))
    print("клеток:", len(cells), [c.bounds for c in cells[:4]])
    ui.tap_node(cells[k])
elif what != "@none":
    hit = [n for n in nodes if what.lower() in " ".join((n.text, n.desc)).lower()]
    hit.sort(key=lambda n: not n.clickable)
    if not hit:
        print("нет на экране:", what); sys.exit(1)
    label = hit[0].text or hit[0].desc
    if NEVER.search(label) and label.strip().lower() != what.lower():
        print("НЕ жму:", label); sys.exit(1)
    print("жму:", label, hit[0].bounds)
    ui.tap_node(hit[0])
time.sleep(2.5)
nodes = ui.dump(retries=2, tolerant=True, timeout=10) or []
print(f"узлов {len(nodes)}; подписи:",
      sorted({(n.text or n.desc)[:40] for n in nodes if (n.text or n.desc)})[:70])
adb.screenshot(os.path.join(OUT, name + ".png"))
