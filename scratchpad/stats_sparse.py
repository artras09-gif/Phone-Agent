# -*- coding: utf-8 -*-
"""График Threads с точками только у дней с просмотрами (живьём 08.12 на
Русораме): день без точки — ноль, а не «подсказка не встала»."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import accstats as a

D = dt.date
TODAY = D(2026, 12, 8)
# Как на снимке: 14 дней, семь точек, ровно по индексу от 127 до 1200 px.
POINTS = [(D(2026, 11, 24), "3"), (D(2026, 11, 26), "2"), (D(2026, 11, 27), "1"),
          (D(2026, 11, 28), "4"), (D(2026, 11, 30), "5"), (D(2026, 12, 2), "4"),
          (D(2026, 12, 4), "3")]
XS = [127 + i * (1200 - 127) // (len(POINTS) - 1) for i in range(len(POINTS))]
reads = []


def read(x):
    reads.append(x)
    if x > XS[-1] + 6 or x < XS[0] - 6:
        return None                                 # мимо графика подсказки нет (живьём у 1225)
    i = min(range(len(XS)), key=lambda k: abs(XS[k] - x))      # подсказка — ближайшая точка
    return POINTS[i][0], POINTS[i][1], "tip.png"


class FakeDate(dt.date):
    @classmethod
    def today(cls):
        return TODAY


a.dt.date = FakeDate
fail = 0


def check(name, got, want):
    global fail
    ok = got == want
    fail += not ok
    print(("ok  " if ok else "FAIL") + f" {name}: {got!r}" + ("" if ok else f" (ждали {want!r})"))


sparse = a._th_sparse(14)
check("окно", (sparse["first"], sparse["last"]), (D(2026, 11, 24), D(2026, 12, 6)))
lo, hi, pitch = 142, 1240, (1200 - 142) / 13      # край шире графика — подстраивается
# Неделя 30.11–06.12: 5 + 0 + 4 + 0 + 3 + 0 + 0 = 12.
total, why = a._chart_sum(D(2026, 11, 30), D(2026, 12, 6), a._th_x_of(D(2026, 11, 30), 1200, pitch),
                          pitch, lo, hi, read, sparse=sparse)
check("неделя", (total, why), (12, ""))
check("нули", a.WALK.get("zeros"), ["01.12", "03.12", "05.12", "06.12"])
check("касаний немного", len(reads) <= 40, True)
# 24–30.11: 3 + 0 + 2 + 1 + 4 + 0 + 5 = 15.
reads.clear()
total, why = a._chart_sum(D(2026, 11, 24), D(2026, 11, 30), a._th_x_of(D(2026, 11, 24), 1200, pitch),
                          pitch, lo, hi, read, sparse=sparse)
check("с левого края", (total, why), (15, ""))
# Один день без точки — ноль.
got = a._walk_chart(D(2026, 12, 1), a._th_x_of(D(2026, 12, 1), 1200, pitch), pitch, lo, hi, read, sparse=sparse)
check("01.12", (got[:2], a.WALK["zero"]), ((D(2026, 12, 1), "0"), True))
got = a._walk_chart(D(2026, 11, 28), a._th_x_of(D(2026, 11, 28), 1200, pitch), pitch, lo, hi, read, sparse=sparse)
check("28.11", got[:2], (D(2026, 11, 28), "4"))
# Вчера без точки, а последняя точка — 04.12 (три дня назад): ноль.
got = a._walk_chart(D(2026, 12, 7), 1200, pitch, lo, hi, read, sparse=sparse)
check("вчера нулём после долгой тишины", got[:2] if got else got, (D(2026, 12, 7), "0"))
# Последняя точка позавчера — вчера Threads мог ещё не досчитать: не ноль.
POINTS[-1] = (D(2026, 12, 6), "3")
seen = {}
got = a._walk_chart(D(2026, 12, 7), 1200, pitch, lo, hi, read, sparse=sparse, seen=seen)
check("вчера не нулём", got, None)
POINTS[-1] = (D(2026, 12, 4), "3")
# Раньше окна — не ноль.
got = a._walk_chart(D(2026, 11, 20), 142, pitch, lo, hi, read, sparse=sparse)
check("до окна не нулём", got, None)
# Модель через раз не читает подсказку (живьём 08.12: «03.12: подсказка не встала»).
flaky = {"n": 0}


def read_flaky(x):
    flaky["n"] += 1
    return None if flaky["n"] % 3 == 0 else read(x)


total, why = a._chart_sum(D(2026, 11, 30), D(2026, 12, 6), a._th_x_of(D(2026, 11, 30), 1200, pitch),
                          pitch, lo, hi, read_flaky, sparse=sparse)
check("неделя, когда модель через раз молчит", (total, why), (12, ""))
# Плотный график (без sparse) — как раньше: дня нет — None.
got = a._walk_chart(D(2026, 12, 1), a._th_x_of(D(2026, 12, 1), 1200, pitch), pitch, lo, hi, read)
check("без sparse как раньше", got, None)
print("FAIL" if fail else "ВСЁ OK")
sys.exit(1 if fail else 0)
