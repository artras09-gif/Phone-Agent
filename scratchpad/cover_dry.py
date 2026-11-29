"""Обложка в маршрутах публикации (2026-11-30) — СУХОЙ ПРОГОН, без публикации.

`config.DRY_RUN` включается принудительно: финальная кнопка не нажимается.
Ролик и картинка-обложка генерятся ffmpeg'ом. После шага обложки снимается
экран — видно, встала ли наша картинка. Приложение потом закрывается целиком
(как после любого сухого прогона), ничего не сохраняется.

    python scratchpad/cover_dry.py tiktok reels shorts
    python scratchpad/cover_dry.py --wrong tiktok     — обложки нет в галерее: пост без неё
    python scratchpad/cover_dry.py --studio            — значок Shorts в Студии у последнего
                                                        ролика, без «Сохранить»
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb       # noqa: E402
import config    # noqa: E402
import cover     # noqa: E402
import device    # noqa: E402
import poster    # noqa: E402
import prefs     # noqa: E402
import runlog    # noqa: E402

prefs.apply()
config.DRY_RUN = True
assert config.DRY_RUN is True

FF = cover.ffmpeg()
OUT = os.path.join(HERE, "cover_probe")
os.makedirs(OUT, exist_ok=True)


def make(tmp):
    video = os.path.join(tmp, "проба обложки.mp4")
    pic = os.path.join(tmp, "обложка.jpg")
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=6",
                    "-f", "lavfi", "-i", "sine=f=440:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", video], check=True)
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "mandelbrot=s=720x1280",
                    "-frames:v", "1", pic], check=True)
    return video, pic


def main(args):
    wrong = "--wrong" in args
    targets = [a for a in args if not a.startswith("--")]
    tmp = tempfile.mkdtemp(prefix="cover_dry_")
    video, pic = make(tmp)
    device.ensure_awake()
    real_step = cover.step

    def step_and_shot(spec, ctx, log_path, index):
        line = real_step(spec, ctx, log_path, index)
        adb.screenshot(os.path.join(OUT, f"dry_{ctx['target']}_after_cover.png"))
        return line

    cover.step = step_and_shot
    if wrong:
        cover.SAME = -1                    # «ничего не похоже»: проверка отката
    if "--studio" in args:
        rep = runlog.Log("=== Студия, сухой прогон")
        ctx = {"cover": pic, "final": [], "caption": ""}
        spec = poster.load_recipes()["shorts"]["studio_cover"]
        try:
            print(cover.studio(spec, ctx, rep, dry=True, log_path=OUT))
        finally:
            device.keep_awake(False)
        print(rep.text())
        return
    for target in targets:
        print("=" * 60, "\n==", target, "(обложка НЕ должна встать)" if wrong else "")
        ok, text = poster.post(video, "проверка обложки, публикации нет", target,
                               extra={"cover": pic})
        print("итог:", ok)
        print(text[-2500:])


if __name__ == "__main__":
    main(sys.argv[1:] or ["tiktok"])
