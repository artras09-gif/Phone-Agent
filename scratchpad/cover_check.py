"""Обложка поста (2026-11-30) — без телефона и без сети.

Проверяется:
  * сверка картинок: наша клетка в галерее среди чужих, предпросмотр
    обрезанный и с полями, чужая картинка не проходит;
  * шаг маршрута `cover` на подставном экране: встала; не нашлась в
    галерее; в предпросмотре не та — отмена и пост без обложки; обложки нет —
    как раньше; финальную кнопку не жмёт никогда; не вернулись к описанию — сбой;
  * значок Shorts в Студии: сухой прогон не сохраняет, ролик не нашёлся —
    ничего не трогаем, Студии нет — говорим;
  * бот: альбом «видео + картинка» в любом порядке, картинка файлом,
    подпись у картинки; обложка — в задаче, в черновике, в «Повторить», при
    отмене удаляется; одиночное фото — прежняя подсказка;
  * публикация получает обложку (`extra`), без неё — как раньше.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import adb      # noqa: E402
import config   # noqa: E402
import cover    # noqa: E402
import device   # noqa: E402
import human    # noqa: E402
import ui       # noqa: E402

ok = True


def say(cond, what):
    global ok
    ok = ok and bool(cond)
    print(("  OK  " if cond else "  НЕТ ") + what)


human.pause = lambda *a, **k: None
FF = cover.ffmpeg()
if not FF:
    print("ffmpeg нет — проверять сверку нечем")
    sys.exit(1)
tmp = tempfile.mkdtemp(prefix="cover_check_")


def ff(*args):
    subprocess.run([FF, "-v", "error", "-y", *args], check=True)


# --------------------------------------------------------------- картинки
print("1. Сверка картинок")
COVER = os.path.join(tmp, "cover.jpg")
ff("-f", "lavfi", "-i", "mandelbrot=s=720x1280", "-frames:v", "1", COVER)
OTHER = [os.path.join(tmp, f"o{i}.png") for i in range(5)]
ff("-f", "lavfi", "-i", "testsrc2=s=540x540", "-frames:v", "1", OTHER[0])
ff("-f", "lavfi", "-i", "color=c=0x3a7bd5:s=540x540", "-frames:v", "1", OTHER[1])
ff("-f", "lavfi", "-i", "mandelbrot=s=540x540:start_scale=0.5:end_scale=0.5", "-frames:v", "1",
   OTHER[2])                                    # тоже фрактал, но другой — похожая чужая
ff("-f", "lavfi", "-i", "cellauto=s=540x540", "-frames:v", "1", OTHER[3])
ff("-f", "lavfi", "-i", "life=s=540x540:mold=10", "-frames:v", "1", OTHER[4])
# «Галерея»: 4 клетки в ряд по 270, наша (обрезана по центру в квадрат) — шестая.
SCREEN = os.path.join(tmp, "screen.png")
CELL = 268
order = [OTHER[0], OTHER[1], OTHER[2], OTHER[3], OTHER[4], COVER, OTHER[1], OTHER[0]]
inputs, graph = [], []
for i, path in enumerate(order):
    inputs += ["-i", path]
    graph.append(f"[{i}:v]scale={CELL}:{CELL}:force_original_aspect_ratio=increase,"
                 f"crop={CELL}:{CELL}[c{i}]")
graph.append(f"color=c=black:s=1080x2400[bg]")
last = "bg"
for i in range(len(order)):
    x, y = 4 + (i % 4) * 270, 300 + (i // 4) * 270
    graph.append(f"[{last}][c{i}]overlay={x}:{y}[s{i}]")
    last = f"s{i}"
ff(*inputs, "-filter_complex", ";".join(graph), "-map", f"[{last}]", "-frames:v", "1", SCREEN)
screen = cover.gray(SCREEN, 1080 // cover.SCALE)
img = cover.gray(COVER, 160)
boxes = [(4 + (i % 4) * 270, 300 + (i // 4) * 270, 4 + (i % 4) * 270 + CELL, 300 + (i // 4) * 270 + CELL)
         for i in range(len(order))]
scores = [cover.likeness(screen, b, img) for b in boxes]
best = min(range(len(scores)), key=scores.__getitem__)
second = sorted(scores)[1]
say(best == 5 and scores[5] <= cover.SAME and second - scores[5] >= cover.MARGIN,
    f"наша клетка найдена среди чужих (и похожего фрактала): {[round(s) for s in scores]}")


class FakeNode:
    def __init__(self, bounds, text="", desc="", rid="", clickable=True):
        self.text, self.desc, self.rid, self.cls = text, desc, rid, ""
        self.clickable, self.enabled, self.selected = clickable, True, False
        self.bounds = bounds

    @property
    def center(self):
        return ((self.bounds[0] + self.bounds[2]) // 2, (self.bounds[1] + self.bounds[3]) // 2)

    @property
    def area(self):
        return (self.bounds[2] - self.bounds[0]) * (self.bounds[3] - self.bounds[1])

    def __repr__(self):
        return f"<{self.text or self.desc or self.rid} {self.bounds}>"


say([n.bounds for n in cover.cells([FakeNode(b) for b in boxes] + [FakeNode((0, 0, 1080, 2400))], 2400)]
    == boxes, "клетки галереи — частые одинаковые квадраты, весь экран — не клетка")

# Предпросмотр: картинка целиком с полями (окно 9:16 шире или уже) и обрезанная.
PREVIEW = os.path.join(tmp, "preview.png")
ff("-i", COVER, "-filter_complex",
   "color=c=0x111111:s=1080x2400[bg];[0:v]scale=600:-2[p];[bg][p]overlay=240:500", "-frames:v", "1",
   PREVIEW)
pv = cover.gray(PREVIEW, 1080 // cover.SCALE)
fit = cover.likeness(pv, (240, 500, 840, 1567), img)
wide = cover.likeness(pv, (140, 500, 940, 1567), img)          # окно шире картинки — поля по бокам
say(fit <= cover.SAME and wide <= cover.SAME,
    f"предпросмотр: картинка вровень и с полями по бокам — наша ({fit:.0f}, {wide:.0f})")
WRONGP = os.path.join(tmp, "wrongp.png")
ff("-i", OTHER[0], "-filter_complex",
   "color=c=0x111111:s=1080x2400[bg];[0:v]scale=600:1067[p];[bg][p]overlay=240:500", "-frames:v", "1",
   WRONGP)
say(cover.likeness(cover.gray(WRONGP, 1080 // cover.SCALE), (240, 500, 840, 1567), img) > cover.SAME,
    "в предпросмотре чужая картинка — не наша")

# ------------------------------------------------------- шаг маршрута
print("2. Шаг «обложка» на подставном экране")
SPEC = {"entry": [{"contains": "Изменить обложку"}], "upload": [{"text": "Загрузить"}],
        "save": [{"text": "Сохранить"}], "cancel": [{"text": "Отмена"}],
        "back_to": [{"contains": "Добавьте описание"}]}
FINAL = [{"text": "Опубликовать"}]
state = {"screen": "caption", "taps": [], "backs": 0, "gallery": SCREEN, "preview": PREVIEW,
         "stuck": False}


def nodes():
    s = state["screen"]
    if s == "caption":
        return [FakeNode((40, 230, 680, 640), "Добавьте описание..."),
                FakeNode((745, 512, 1019, 630), "Изменить обложку", clickable=False),
                FakeNode((560, 2100, 1040, 2180), "Опубликовать")]
    if s == "editor":
        return [FakeNode((30, 120, 200, 200), "Отмена"), FakeNode((800, 120, 1050, 200), "Сохранить"),
                FakeNode((890, 1860, 1030, 1910), "Загрузить")]
    if s == "gallery":
        return [FakeNode(b) for b in boxes] + [FakeNode((20, 120, 120, 200), desc="Закрыть")]
    if s == "picked":
        return [FakeNode((30, 120, 200, 200), "Отмена"), FakeNode((800, 120, 1050, 200), "Сохранить"),
                FakeNode((240, 500, 840, 1567), rid="preview", clickable=False)]
    return []


def tap(node):
    state["taps"].append(node.text or node.desc or node.bounds)
    s, t = state["screen"], node.text
    if s == "caption" and t == "Изменить обложку":
        state["screen"] = "editor"
    elif s == "editor" and t == "Загрузить":
        state["screen"] = "gallery"
    elif s == "gallery" and node.bounds in boxes:
        state["screen"] = "picked"
        state["preview"] = PREVIEW if boxes.index(node.bounds) == 5 else WRONGP
    elif s in ("editor", "picked") and t in ("Отмена", "Сохранить") and not state["stuck"]:
        state["screen"] = "caption"


def back():
    state["backs"] += 1
    if not state["stuck"]:
        state["screen"] = {"gallery": "editor", "picked": "caption", "editor": "caption"}.get(
            state["screen"], state["screen"])


def shot(work):
    path = {"gallery": state["gallery"], "picked": state["preview"]}.get(state["screen"], WRONGP)
    return cover.gray(path, 1080 // cover.SCALE)


pushed = []
cover._nodes = nodes
cover.screen_gray = shot
ui.tap_node = tap
device.back = back
adb.screen_size = lambda: (1080, 2400)
device.push_video = lambda path: (pushed.append(path), "/sdcard/Movies/" + os.path.basename(path))[1]
device.remember_pushed = lambda remote: None


def run(ctx):
    state.update(screen="caption", taps=[], backs=0)
    ctx.setdefault("final", FINAL)
    try:
        return cover.step(SPEC, ctx, tmp, 14)
    except Exception as e:                                  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


line = run({})
say(line == "обложки нет — как раньше" and not state["taps"] and not pushed,
    "обложки нет — шаг ничего не трогает и в галерею не льёт")
ctx = {"cover": COVER}
line = run(ctx)
say("поставлена" in line and ctx.get("cover_done") and state["screen"] == "caption"
    and state["taps"][-1] == "Сохранить" and pushed == [COVER] and ctx.get("cover_remote"),
    f"обложка встала: {line} (нажато: {state['taps']})")
say(any(s.startswith("галерея: клеток 8, наша — №6") for s in ctx.get("helper", [])),
    f"в отчёте — какую клетку выбрал и почему: {ctx.get('helper')}")

state["gallery"] = WRONGP                                   # нашей картинки в галерее нет
ctx = {"cover": COVER}
line = run(ctx)
say("не встала" in line and "без неё" in line and ctx.get("cover_failed")
    and state["screen"] == "caption" and "Сохранить" not in state["taps"],
    f"в галерее её нет — отмена, пост без обложки: {line}")
state["gallery"] = SCREEN

real_pick = cover.pick_from_gallery


def pick_wrong(ctx_, img_, work, say_):
    tap(FakeNode(boxes[0]))                                 # «попали» в чужую клетку


cover.pick_from_gallery = pick_wrong
ctx = {"cover": COVER}
line = run(ctx)
say("не наша картинка" in line and "Сохранить" not in state["taps"] and state["screen"] == "caption",
    f"в предпросмотре не та картинка — не сохраняю, отмена: {line}")
cover.pick_from_gallery = real_pick

line = run({"cover": COVER, "cover_failed": True})
say("без неё" in line and not state["taps"], "в прошлой попытке не встала — второй раз не пробую")

ctx = {"cover": COVER, "final": [{"text": "Сохранить"}]}     # на месте кнопки — «публикация»
line = run(ctx)
say("кнопка публикации" in line and "Сохранить" not in state["taps"],
    f"финальную кнопку не жму ни под каким видом: {line}")

state["stuck"] = True                                      # отмена не возвращает к описанию
state["gallery"] = WRONGP
line = run({"cover": COVER})
say(line.startswith("StepFailed") and "не вернулся" in line,
    f"к описанию не вернулись — сбой шага (маршрут начнётся заново без обложки): {line}")
state.update(stuck=False, gallery=SCREEN)

# ----------------------------------------------------------- Студия
print("3. Значок Shorts в Студии (подставной экран)")
STUDIO_SPEC = {"package": cover.STUDIO, "content": [{"desc": "Контент"}],
               "edit": [{"desc": "Изменить видео"}], "thumb": [{"contains": "Изменить значок"}],
               "upload": [{"text": "Загрузить"}], "choose": [{"text": "Выбрать"}],
               "save": [{"text": "Сохранить"}], "preview": [{"contains": "Предпросмотр значка"}],
               "wait": 0}
st = {"screen": "content", "taps": [], "title": "Gesto que manda"}


def st_nodes():
    s = st["screen"]
    if s == "content":
        return [FakeNode((0, 2100, 200, 2200), desc="Контент"),
                FakeNode((300, 460, 1000, 520), st["title"]),
                FakeNode((300, 522, 1000, 572), "12 просмотров,1 минуту назад")]
    if s == "video":
        return [FakeNode((540, 90, 670, 225), desc="Изменить видео")]
    if s == "edit":
        return [FakeNode((66, 280, 154, 368), desc='Кнопка "Изменить значок"'),
                FakeNode((850, 120, 1050, 200), "Сохранить")]
    if s == "sheet":
        return [FakeNode((30, 1520, 260, 1920), "Загрузить"), FakeNode((40, 2010, 1040, 2100), "Выбрать")]
    if s == "gallery":
        return [FakeNode(b) for b in boxes]
    if s == "picked":
        return [FakeNode((240, 500, 840, 1567), desc="Предпросмотр значка Shorts"),
                FakeNode((40, 2010, 1040, 2100), "Выбрать")]
    return []


def st_tap(node):
    st["taps"].append(node.text or node.desc or "клетка")
    s, label = st["screen"], node.text or node.desc
    if s == "content" and ("просмотр" in label or label == st["title"]):
        label = st["title"]                       # строка ролика: название или «N просмотров»
    st["screen"] = {("content", st["title"]): "video", ("video", "Изменить видео"): "edit",
                    ("edit", 'Кнопка "Изменить значок"'): "sheet", ("sheet", "Загрузить"): "gallery",
                    ("picked", "Выбрать"): "edit", ("edit", "Сохранить"): "saved"}.get((s, label), s)
    if s == "gallery":
        st["screen"] = "picked"


def st_shot(work):
    return cover.gray({"gallery": SCREEN, "picked": PREVIEW}.get(st["screen"], WRONGP),
                      1080 // cover.SCALE)


import runlog  # noqa: E402

cover._nodes, ui.tap_node, cover.screen_gray = st_nodes, st_tap, st_shot
adb.shell = lambda cmd, check=True, timeout=30: ("package:/data/app/x.apk" if "pm path" in cmd else "")
device.stop_app = lambda pkg: None
device.open_app = lambda pkg: None
device.remove_remote = lambda remote: None
device.keep_awake = lambda on: None
device.ensure_awake = lambda *a: True
cover.time.sleep = lambda s: None

rep = runlog.Log("студия")
st.update(screen="content", taps=[])
line = cover.studio(STUDIO_SPEC, {"cover": COVER, "caption": "Gesto que manda"}, rep, dry=True)
say("СУХОЙ ПРОГОН" in line and "Сохранить" not in st["taps"] and st["taps"][-1] == "Выбрать",
    f"сухой прогон: выбрал и сверил, но не сохранил: {line}")
st.update(screen="content", taps=[])
line = cover.studio(STUDIO_SPEC, {"cover": COVER, "caption": "Gesto que manda"}, rep)
say("поставлен" in line and st["taps"][-1] == "Сохранить" and st["screen"] == "saved",
    f"настоящая публикация: значок сохранён: {line}")
st.update(screen="content", taps=[])
line = cover.studio(STUDIO_SPEC, {"cover": COVER, "caption": "Совсем другой ролик"}, rep)
say("не нашёл" in line and st["taps"] == ["Контент"],
    f"ролик не нашёлся — дальше «Контента» ничего не трогаю: {line}")
adb.shell = lambda cmd, check=True, timeout=30: ""
line = cover.studio(STUDIO_SPEC, {"cover": COVER, "caption": "Gesto que manda"}, rep)
say("студии YouTube нет" in line, f"Студии нет на телефоне — так и говорим: {line}")
say(cover.studio(STUDIO_SPEC, {"caption": "x"}, rep) == "", "обложки нет — Студию не открываем")

# ------------------------------------------------------------- бот
print("4. Бот: альбом «видео + картинка»")
import importlib  # noqa: E402

live_db = config.DB_PATH
config.BASE = tmp
config.DB_PATH = os.path.join(tmp, "jobs.db")
config.QUEUE_DIR = os.path.join(tmp, "queue")
os.makedirs(config.QUEUE_DIR, exist_ok=True)
assert config.DB_PATH != live_db
import jobs              # noqa: E402
import telegram_bot as tb  # noqa: E402
import scheduler         # noqa: E402

SENT = []


def fake_call(method, params=None, timeout=70):
    if method in ("sendMessage", "editMessageText"):
        SENT.append((params or {}).get("text", ""))
        return {"ok": True, "result": {"message_id": len(SENT)}}
    return {"ok": True, "result": {"username": "t_bot", "message_id": 1}}


def fake_download(file_id, dest_dir, size_mb=0):
    src = COVER if file_id.startswith("img") else VIDEO
    dest = os.path.join(dest_dir, f"{int(time.time() * 1000)}_{file_id}{os.path.splitext(src)[1]}")
    shutil.copyfile(src, dest)
    return dest


VIDEO = os.path.join(tmp, "v.mp4")
ff("-f", "lavfi", "-i", "testsrc2=s=360x640:r=25:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", VIDEO)
tb._call = fake_call
tb._download = fake_download
scheduler.looks_like_video = lambda path: ""
tb.save_settings("111111:" + "A" * 35, "500")
config.BOT_OPEN = True
tb.ALBUM_WAIT = 2.0


def m(mid, gid=None, **kw):
    out = {"chat": {"id": 500, "type": "private"}, "from": {"id": 500}, "message_id": mid}
    if gid:
        out["media_group_id"] = gid
    out.update(kw)
    return out


VID = {"file_id": "vid1", "file_unique_id": "u1", "file_size": 1000, "mime_type": "video/mp4"}
PHOTO = [{"file_id": "img_small", "width": 90, "height": 160}, {"file_id": "img_big", "width": 720,
                                                                 "height": 1280, "file_size": 50000}]


def last_job():
    with jobs.connect() as con:
        return con.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()


tb.set_reply(None)
tb._handle(m(1, "g1", photo=PHOTO, caption="Подпись у картинки"))
tb._handle(m(2, "g1", video=dict(VID)))
job = last_job()
cov = jobs.cover_of(job)
say(job is not None and cov.endswith(".cover.jpg") and os.path.dirname(cov) == os.path.dirname(job["video_path"])
    and job["caption"] == "Подпись у картинки" and job["status"] == "draft",
    f"картинка первой, подпись у неё — обложка рядом с видео, подпись в посте: {os.path.basename(cov)}")
say(any("🖼 Обложка" in s for s in SENT), "в черновике сказано, что обложка есть")
say(not any("Пришли видео" in s for s in SENT), "картинка альбома — без подсказки «пришли видео»")

SENT.clear()
tb.set_reply(None)
later = threading.Timer(0.6, lambda: tb._album_note("500", m(4, "g2"), "",
                                                   {"file_id": "img_doc", "size": 1, "ext": ".png"}))
later.start()
tb._handle(m(3, "g2", video=dict(VID, file_id="vid2", file_unique_id="u2"), caption="Сначала видео"))
later.join()
job = last_job()
say(jobs.cover_of(job).endswith(".cover.png") and job["caption"] == "Сначала видео",
    "видео первым, картинка пришла чуть позже — всё равно обложка")
say(tb._album_image({"document": {"file_id": "d", "mime_type": "image/png", "file_name": "c.PNG"}})
    == {"file_id": "d", "size": 0, "ext": ".png"}
    and tb._album_image({"document": {"file_id": "d", "mime_type": "video/mp4"}}) is None,
    "картинка файлом — тоже обложка, видео файлом — нет")

SENT.clear()
tb.set_reply(None)
tb._handle(m(5, None, video=dict(VID, file_id="vid3", file_unique_id="u3"), caption="Без альбома"))
job = last_job()
say(job["cover"] == "" and not any("Обложка" in s for s in SENT),
    "видео без картинки — как раньше, без вопросов и без обложки")
SENT.clear()
tb.set_reply(None)
tb._handle(m(6, None, photo=PHOTO))
say(any("Пришли видео" in s for s in SENT), "одиночное фото в личку — прежняя подсказка")

print("5. Обложка доходит до публикации")
import poster  # noqa: E402

calls = []
poster.post = lambda video, text, target, recipes=None, extra=None: (calls.append((target, extra)),
                                                                     (True, f"{target}: ок"))[1]
scheduler._missing_app = lambda target: ""
tb.shelve = lambda job_, ok_all: ""
with_cover = jobs.add(VIDEO, caption="Пост", targets="tiktok,reels,shorts", cover=COVER)
scheduler._post_job(jobs.by_id(with_cover), None)
say([t for t, _ in calls] == ["tiktok", "reels", "shorts"]
    and all((e or {}).get("cover") == COVER for _, e in calls),
    f"во все сети — с обложкой: {[(t, bool((e or {}).get('cover'))) for t, e in calls]}")
calls.clear()
plain = jobs.add(VIDEO, caption="Пост", targets="tiktok,reels", fingerprint="other")
scheduler._post_job(jobs.by_id(plain), None)
say(calls == [("tiktok", None), ("reels", None)], "без обложки — `extra` как раньше")

job = jobs.by_id(with_cover)
copy_cov = os.path.join(tmp, "copy.cover.jpg")
shutil.copyfile(COVER, copy_cov)
jobs.remove_files(os.path.join(tmp, "нет-такого.mp4"), copy_cov)
say(not os.path.exists(copy_cov), "отмена задачи убирает и обложку с диска")

shutil.rmtree(tmp, ignore_errors=True)
print("ВСЁ ХОРОШО" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
