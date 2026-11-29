"""Разведка экранов обложки (2026-11-30) — БЕЗ публикации.

Маршрут публикации проходится до экрана описания (до ввода текста), там
ищется кнопка обложки, открывается редактор обложки, снимается дерево и
снимок экрана. Потом приложение закрывается целиком (как после сухого
прогона): ничего не публикуется и не сохраняется черновиком.

`config.DRY_RUN` включается принудительно; шаги `type`/`publish` не
выполняются вовсе — проход останавливается раньше.

    python scratchpad/cover_probe.py tiktok [reels] [shorts]
"""
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb       # noqa: E402
import config    # noqa: E402
import device    # noqa: E402
import poster    # noqa: E402
import prefs     # noqa: E402
import ui        # noqa: E402

prefs.apply()
config.DRY_RUN = True
assert config.DRY_RUN is True

FF = os.path.expandvars(r"%LOCALAPPDATA%\PhoneAgent\tools\ffmpeg\ffmpeg.exe")
OUT = os.path.join(HERE, "cover_probe")
os.makedirs(OUT, exist_ok=True)
WORDS = re.compile(r"обложк|cover|thumbnail|миниатюр|значок|кадр|frame|фото|photo|галере|gallery|"
                   r"загруз|upload|camera roll|фотоплен", re.I)


def make_files(tmp):
    video = os.path.join(tmp, "проба обложки.mp4")
    cover = os.path.join(tmp, "проба обложки.jpg")
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=6",
                    "-f", "lavfi", "-i", "sine=f=440:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", video], check=True)
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0xC0392B:s=720x1280",
                    "-vf", "drawbox=x=120:y=400:w=480:h=480:color=yellow:t=fill", "-frames:v", "1",
                    cover], check=True)
    return video, cover


def show(tag, nodes):
    print(f"--- {tag}: узлов {len(nodes)}")
    for n in nodes:
        words = " | ".join(x for x in (n.text, n.desc, n.rid) if x)
        if words and WORDS.search(words):
            print(f"   [{'C' if n.clickable else ' '}] {words[:90]}  {n.bounds}")


def shot(name):
    path = os.path.join(OUT, name + ".png")
    try:
        adb.screenshot(path)
    except Exception as e:
        print("  снимок не снялся:", e)
    return path


def probe(target, recipes, video, cover, keep=False):
    recipe = recipes[target]
    package = recipe["package"]
    steps = recipe["steps"]
    stop = next(i for i, s in enumerate(steps) if s.get("op") == "type") - 1   # до тапа по описанию
    log_path = poster._log_dir("cover_probe_" + target)
    remotes = []
    try:
        device.close_overlays(poster.known_packages(recipes), keep=package)
        remotes.append(device.push_video(cover))          # обложка — раньше видео,
        time.sleep(1.5)
        remotes.append(device.push_video(video))          # видео — самое свежее
        ctx = {"caption": "", "video": video, "package": package, "title": recipe.get("title"),
               "target": target, "remote": remotes[-1], "video_name": os.path.basename(remotes[-1]),
               "video_seconds": poster.mp4_seconds(video), "nav_until": stop + 1,
               "final": [sel for s in steps if s.get("op") in ("publish", "publish_more")
                         for sel in s.get("any", [])], "patience": 1.0}
        for i, step in enumerate(steps[:stop], start=1):
            assert step.get("op") not in ("type", "publish", "publish_more")
            print(f"  {i:2d}. {poster.run_step(step, ctx, log_path, i)}")
        time.sleep(2)
        nodes = ui.dump(retries=2, tolerant=True, timeout=10) or []
        show("экран описания", nodes)
        shot(f"{target}_1_post")
        entry = sorted((n for n in nodes if re.search(
            r"обложк|cover|thumbnail|миниатюр|значок", " ".join((n.text, n.desc)), re.I)),
            key=lambda n: not n.clickable)              # подпись бывает не кликабельной
        if not entry:
            print("  кнопки обложки в дереве нет")
            return
        print("  жму:", entry[0].text or entry[0].desc or entry[0].rid)
        ui.tap_node(entry[0])
        time.sleep(3)
        nodes = ui.dump(retries=2, tolerant=True, timeout=10) or []
        show("редактор обложки", nodes)
        print("   все подписи:", sorted({(n.text or n.desc)[:40] for n in nodes if (n.text or n.desc)})[:60])
        shot(f"{target}_2_cover")
    finally:
        if keep:
            print("  ОСТАВЛЕНО открытым; файлы:", remotes, "— убрать: cover_step.py --close", package)
            return
        try:
            device.stop_app(package)                        # ничего не нажимая — процесс целиком
        except Exception as e:
            print("  stop_app:", e)
        for r in remotes:
            device.remove_remote(r)


def main(targets):
    tmp = tempfile.mkdtemp(prefix="cover_probe_")
    video, cover = make_files(tmp)
    recipes = poster.load_recipes()
    device.ensure_awake()
    device.keep_awake(True)
    try:
        for t in targets:
            print("=" * 60, "\n==", t)
            try:
                probe(t, recipes, video, cover, keep=KEEP)
            except Exception as e:
                print(f"  СБОЙ: {type(e).__name__}: {e}")
    finally:
        device.keep_awake(False)


KEEP = "--keep" in sys.argv

if __name__ == "__main__":
    main([a for a in sys.argv[1:] if a != "--keep"] or ["tiktok"])
