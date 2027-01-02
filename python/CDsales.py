!pip install japanize-matplotlib
import datetime as dt
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from scipy.interpolate import CubicSpline

try:
    import japanize_matplotlib
except ImportError:
    names = {f.name for f in font_manager.fontManager.ttflist}
    for n in ["Yu Gothic", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP", "IPAexGothic"]:
        if n in names:
            plt.rcParams["font.family"] = n
            break

YUI = [
    ("2012-07-18", 11794), ("2013-05-08", 14872), ("2014-01-29", 12705),
    ("2014-08-13", 9926), ("2015-03-25", 14614), ("2015-08-12", 10376),
    ("2016-05-18", 12330), ("2016-11-02", 11288), ("2017-07-26", 14818),
    ("2018-03-14", 10964), ("2018-07-25", 9285), ("2019-02-20", 11598),
    ("2019-10-30", 10321), ("2020-02-12", 11564), ("2020-06-10", 8844),
    ("2021-03-31", 6635), ("2021-08-11", 5982), ("2022-02-16", 7101),
    ("2022-12-21", 8846), ("2023-04-19", 9868), ("2023-11-22", 7638),
    ("2024-04-24", 8096), ("2024-09-18", 6696), ("2025-04-23", 7471),
    ("2025-11-25", 5051), ("2026-02-11", 4574), ("2026-07-22", 6642),
]
INORI = [
    ("2015-12-02", 8800), ("2016-04-13", 9309), ("2016-11-09", 16055),
    ("2017-04-05", 17979), ("2017-08-09", 10803), ("2017-11-29", 13412),
    ("2018-05-23", 18654), ("2018-10-17", 12286), ("2019-01-23", 11581),
    ("2019-04-10", 18730), ("2020-02-05", 11590), ("2020-12-02", 10901),
    ("2021-07-21", 11155), ("2022-07-20", 13681), ("2023-04-19", 9379),
    ("2023-09-13", 9793), ("2024-08-21", 11907), ("2025-09-03", 7958),
    ("2026-07-22", 5726),
]
ORIGIN = dt.date(2010, 3, 31)
THRESHOLD = 1

def to_arrays(records):
    dates = [dt.date.fromisoformat(d) for d, _ in records]
    x = np.array([(d - ORIGIN).days / 7 for d in dates])
    y = np.array([s for _, s in records], dtype=float)
    return dates, x, y

def iterative_smooth(x, y, threshold=1.0, max_iter=2000):
    s = y.copy()
    xa, xb = x[0::2], x[1::2]
    for i in range(1, max_iter + 1):
        a, b = s[0::2].copy(), s[1::2].copy()
        ia = CubicSpline(xb, b)(xa)
        ib = CubicSpline(xa, a)(xb)
        ia[0] = a[0]
        if len(s) % 2 == 0:
            ib[-1] = b[-1]
        else:
            ia[-1] = a[-1]
        rmse = np.sqrt(np.mean(np.concatenate((a - ia, b - ib)) ** 2))
        s[0::2] = (a + ia) / 2
        s[1::2] = (b + ib) / 2
        if rmse <= threshold:
            break
    else:
        print(f"警告: {max_iter}回で収束しませんでした (RMSE={rmse:.1f})")
    return s, i, rmse

fig, ax = plt.subplots(figsize=(13, 7))

for name, records, color in [
    ("小倉唯", YUI, "deeppink"),
    ("水瀬いのり", INORI, "royalblue")
]:
    dates, x, y = to_arrays(records)
    smooth, n, rmse = iterative_smooth(x, y, THRESHOLD)
    print(f"{name}: {n}回で終了 RMSE={rmse:.3f}")
    for d, raw, sm in zip(dates, y, smooth):
        print(f"{d}, {raw:.0f}, {sm:.0f}")
    xx = np.linspace(x[0], x[-1], 800)
    dd = [ORIGIN + dt.timedelta(weeks=float(v)) for v in xx]
    ax.plot(dates, y, "o", color=color, alpha=0.6, markersize=5, label=f"{name} 初週売上")
    ax.plot(dd, CubicSpline(x, smooth)(xx), color=color, lw=2.5, label=f"{name} 反復平滑化")

ax.set_xlabel("発売日")
ax.set_ylabel("初週売上枚数")
ax.set_title("小倉唯・水瀬いのり 初週売上推移")
ax.grid(alpha=0.3)
ax.legend()
ax.set_ylim(bottom=0)
plt.tight_layout()
plt.savefig("cdsales_yui_inori.png", dpi=150)
plt.show()
