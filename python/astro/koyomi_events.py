#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
koyomi_events.py (Google Colab 用)  koyomi_all.py に無い天文現象を一覧にする追加プログラム。
準備: !pip install skyfield skyfield-data
「設定」を書き換えて実行すると astro_events_<開始年>_<終了年>.csv (日付・時刻(JST)・分類・現象) ができます。
KOYOMI_CSV に koyomi_all.py の出力を指定すると、列を追加した koyomi_with_events.csv も作ります。
対応年は 1995〜2032。
"""
import json, math, os, urllib.parse, urllib.request
from datetime import timedelta, timezone

import numpy as np
import pandas as pd
from skyfield import almanac, eclipselib
from skyfield.api import Star, load, wgs84
from skyfield.framelib import ecliptic_J2000_frame
from skyfield.magnitudelib import planetary_magnitude
from skyfield.searchlib import find_discrete, find_maxima, find_minima

# ===== 設定 =====
YEAR_FROM, YEAR_TO = 2025, 2025
KOYOMI_CSV = None          # 例: "koyomi_2025.csv"
USE_ONLINE = True          # 彗星の近日点・4大小惑星の合/衝を JPL から取得
USE_HIPPARCOS = False      # True: 暗い恒星の星食も計算 (星表をダウンロード。時間がかかる)
HIP_LIMIT = 5.0            # USE_HIPPARCOS の限界等級
SUPERMOON_KM = 361000      # この距離未満の満月をスーパームーンとする (定義は一つに決まっていません)
MOONX_COLONG = 358.0       # 月面Xが見える月面余経度 [度]

VARIABLES = {
    'アルゴル(ペルセウス座β)': ('極小', 2459203.9906, 2.86734),
    'おうし座λ': ('極小', 2459957.1741, 3.952947),
    'てんびん座δ': ('極小', 2459736.1964, 2.327339),
    'カシオペヤ座RZ': ('極小', 2460316.3296, 1.195252),
    'いっかくじゅう座SY': ('極大', 2460430.9, 421.116667),
    'いっかくじゅう座TT': ('極大', 2460701.4268, 319.544586),
    'いっかくじゅう座V': ('極大', 2458949.8162, 330.564988),
    'いて座R': ('極大', 2459192.004, 268.162437),
    'いて座RR': ('極大', 2458501.4699, 336.032294),
    'いて座RT': ('極大', 2459013.3672, 309.676946),
    'いて座T': ('極大', 2460189.8177, 397.526969),
    'いるか座R': ('極大', 2459766.4359, 285.452713),
    'うお座R': ('極大', 2459032.2758, 344.486732),
    'うさぎ座R': ('極大', 2459255.471, 424.864639),
    'うさぎ座T': ('極大', 2460026.1905, 372.588745),
    'うしかい座R': ('極大', 2459065.0248, 223.781223),
    'うしかい座S': ('極大', 2459837.3742, 266.817779),
    'うみへび座R': ('極大', 2459068.0752, 386.916097),
    'うみへび座S': ('極大', 2459666.0196, 256.188396),
    'うみへび座T': ('極大', 2458952.6571, 288.194206),
    'うみへび座W': ('極大', 2460023.4865, 399.612083),
    'おおぐま座R': ('極大', 2458830.2409, 301.549985),
    'おおぐま座S': ('極大', 2459131.3425, 227.111777),
    'おおぐま座T': ('極大', 2458935.3301, 255.414915),
    'おとめ座R': ('極大', 2458982.3343, 145.916992),
    'おとめ座RS': ('極大', 2459176.6808, 351.890998),
    'おとめ座S': ('極大', 2458982.8758, 375.097518),
    'おとめ座U': ('極大', 2460231.4325, 206.414647),
    'おひつじ座R': ('極大', 2459251.5604, 187.052505),
    'おひつじ座U': ('極大', 2459235.8562, 371.338097),
    'かに座R': ('極大', 2456875.0018, 359.844352),
    'かに座V': ('極大', 2459814.4732, 271.508696),
    'かに座W': ('極大', 2459941.689, 388.096225),
    'かみのけ座R': ('極大', 2453265.8191, 356.207447),
    'からす座R': ('極大', 2459002.7085, 318.971558),
    'かんむり座S': ('極大', 2458697.6841, 361.190335),
    'かんむり座V': ('極大', 2459129.1845, 356.905951),
    'きりん座R': ('極大', 2459339.4125, 268.994033),
    'きりん座T': ('極大', 2459568.0669, 381.705325),
    'きりん座X': ('極大', 2460319.3432, 142.926889),
    'ぎょしゃ座R': ('極大', 2459124.3222, 459.2079),
    'ぎょしゃ座U': ('極大', 2460249.7063, 406.916084),
    'くじら座R': ('極大', 2459071.3626, 166.706637),
    'くじら座U': ('極大', 2458803.8068, 235.001887),
    'くじら座W': ('極大', 2455359.4257, 356.118397),
    'くじら座ミラ': ('極大', 2459123.6402, 332.131601),
    'こいぬ座R': ('極大', 2452759.0733, 340.186667),
    'こいぬ座S': ('極大', 2458882.1584, 333.735928),
    'こぎつね座R': ('極大', 2458985.1348, 136.371463),
    'こぐま座U': ('極大', 2453208.3562, 320.08125),
    'こじし座R': ('極大', 2458619.7813, 378.097082),
    'こと座W': ('極大', 2457104.709, 196.146036),
    'さそり座RR': ('極大', 2459127.6935, 280.920392),
    'さそり座RT': ('極大', 2452254.95, 449.1),
    'さんかく座R': ('極大', 2459048.9264, 265.109141),
    'しし座R': ('極大', 2459140.1767, 311.673869),
    'ちょうこくしつ座S': ('極大', 2457013.1564, 366.260568),
    'つる座S': ('極大', 2456991.8571, 399.142857),
    'つる座T': ('極大', 2456567.7568, 136.945946),
    'てんびん座RS': ('極大', 2459174.339, 218.820387),
    'てんびん座RU': ('極大', 2460202.7278, 316.643787),
    'とかげ座S': ('極大', 2459932.3112, 241.063172),
    'とも座W': ('極大', 2459965.4012, 120.170947),
    'とも座Z': ('極大', 2460081.9651, 521.794574),
    'はくちょう座R': ('極大', 2458699.1565, 426.808821),
    'はくちょう座RT': ('極大', 2458845.7883, 190.079014),
    'はくちょう座U': ('極大', 2458988.4859, 466.644521),
    'はくちょう座Z': ('極大', 2453316.6065, 261.991647),
    'はくちょう座χ': ('極大', 2458874.2188, 408.071623),
    'はと座T': ('極大', 2458960.8684, 226.163158),
    'ふたご座R': ('極大', 2458549.8451, 370.754345),
    'へびつかい座R': ('極大', 2459194.0714, 304.448791),
    'へびつかい座X': ('極大', 2458530.5619, 329.580952),
    'へび座R': ('極大', 2458643.1873, 353.425112),
    'へび座S': ('極大', 2453215.9009, 371.463964),
    'みずがめ座R': ('極大', 2458683.1439, 387.757364),
    'みずがめ座S': ('極大', 2459923.7041, 280.136476),
    'みずがめ座T': ('極大', 2459320.576, 203.237714),
    'やまねこ座R': ('極大', 2459118.7695, 375.234039),
    'りゅう座R': ('極大', 2458846.0817, 247.73263),
    'りゅう座T': ('極大', 2452840.5444, 423.216667),
    'りゅう座Y': ('極大', 2459847.1909, 328.565666),
    'りょうけん座R': ('極大', 2459038.8676, 329.52721),
    'わし座R': ('極大', 2459148.4254, 270.582192),
    'わし座RT': ('極大', 2459990.8202, 327.053284),
    'わし座W': ('極大', 2460528.7249, 494.842407),
    'アンドロメダ座R': ('極大', 2458736.1784, 409.852459),
    'アンドロメダ座W': ('極大', 2459003.6226, 398.66304),
    'エリダヌス座T': ('極大', 2460006.9494, 252.128904),
    'オリオン座S': ('極大', 2460466.4825, 432.154639),
    'オリオン座U': ('極大', 2458607.944, 373.524775),
    'カシオペヤ座R': ('極大', 2459156.214, 432.62761),
    'カシオペヤ座T': ('極大', 2456552.8239, 449.423659),
    'カシオペヤ座V': ('極大', 2459034.3039, 230.082241),
    'ケフェウス座S': ('極大', 2459742.1022, 479.74786),
    'ケフェウス座T': ('極大', 2459059.8821, 385.638904),
    'ケンタウルス座T': ('極大', 2459889.2286, 91.708563),
    'ケンタウルス座TW': ('極大', 2460317.1054, 266.392007),
    'ヘルクレス座RS': ('極大', 2458968.7663, 218.596932),
    'ヘルクレス座RU': ('極大', 2456153.8889, 490.307893),
    'ヘルクレス座S': ('極大', 2458829.1338, 304.982955),
    'ヘルクレス座T': ('極大', 2458802.6847, 164.44142),
    'ヘルクレス座U': ('極大', 2458751.2674, 402.560849),
    'ヘルクレス座W': ('極大', 2460168.793, 281.449659),
    'ペガスス座R': ('極大', 2458995.6211, 376.998984),
    'ペガスス座S': ('極大', 2458968.8915, 316.008385),
    'ペガスス座V': ('極大', 2459102.6412, 304.190122),
    'ペガスス座Z': ('極大', 2460049.933, 319.157216),
}

# ===== 共通 =====
_ts = load.timescale()
def _eph():
    try:
        import skyfield_data
        return load(os.path.join(skyfield_data.get_skyfield_data_path(), "de421.bsp"))
    except ImportError:
        return load("de421.bsp")
_E = _eph()
EARTH, SUN, MOON = _E["earth"], _E["sun"], _E["moon"]
BODY = {"水星": _E["mercury"], "金星": _E["venus"], "火星": _E["mars"], "木星": _E["jupiter barycenter"],
        "土星": _E["saturn barycenter"], "天王星": _E["uranus barycenter"], "海王星": _E["neptune barycenter"],
        "冥王星": _E["pluto barycenter"]}
TOKYO = wgs84.latlon(35.7, 139.7)
CITIES = {"札幌": (43.06, 141.35), "東京": (35.66, 139.74), "大阪": (34.69, 135.50), "福岡": (33.59, 130.40)}
AU_KM = 149597870.7
JST = timezone(timedelta(hours=9))
EV = []

def add(t, cat, text):
    d = (t.utc_datetime() + timedelta(seconds=30)).astimezone(JST)
    EV.append((d.strftime("%Y-%m-%d"), d.strftime("%H:%M"), cat, text))

def app(body, t):
    return EARTH.at(t).observe(body).apparent()

def ecl(body, t):
    la, lo, di = app(body, t).ecliptic_latlon(epoch="date")
    return lo.degrees, la.degrees, di.au

def wrap(a):
    return (a + 180) % 360 - 180

def crossings(f, t0, t1, step):
    """f(t) (度, -180..180) が 0 を通る時刻。±180 の折り返しは除く。"""
    def g(t):
        return (f(t) >= 0).astype(int)
    g.step_days = step
    ts, vs = find_discrete(t0, t1, g)
    return [(t, int(v)) for t, v in zip(ts, vs) if abs(float(f(t))) < 90]

def extrema(f, t0, t1, step, kind):
    def g(t):
        return f(t)
    g.step_days = step
    ts, vs = (find_maxima if kind == "max" else find_minima)(t0, t1, g)
    return list(zip(ts, vs))

# ===== 惑星の合・衝・矩・留・最大離角・距離・光度・日心黄緯・太陽面通過 =====
def planets(t0, t1):
    for name, b in BODY.items():
        inner = name in ("水星", "金星")
        def dl(t, off=0, b=b):
            ra = lambda x: app(x, t).radec(epoch="date")[0].hours * 15
            return wrap(ra(b) - ra(SUN) - off)
        def elong(t, b=b):
            return app(b, t).separation_from(app(SUN, t)).degrees
        for t, _ in crossings(dl, t0, t1, 10):
            if inner:
                near = app(b, t).distance().au < app(SUN, t).distance().au
                add(t, "惑星", f"{name}が{'内合' if near else '外合'}")
                if near:
                    transit(name, b, t)
            else:
                add(t, "惑星", f"{name}が合")
        if not inner:
            for off, label in ((180, "衝"), (90, "東矩"), (-90, "西矩")):
                for t, _ in crossings(lambda x: dl(x, off), t0, t1, 10):
                    add(t, "惑星", f"{name}が{label}")
        def rate(t, b=b):
            h = 0.05
            ra1 = app(b, _ts.tt_jd(t.tt - h)).radec(epoch="date")[0].hours
            ra2 = app(b, _ts.tt_jd(t.tt + h)).radec(epoch="date")[0].hours
            return (ra2 - ra1 + 12) % 24 - 12
        for t, _ in crossings(rate, t0, t1, 5):
            add(t, "惑星", f"{name}が留")
        if inner:
            for t, v in extrema(elong, t0, t1, 10, "max"):
                side = "東方" if wrap(ecl(b, t)[0] - ecl(SUN, t)[0]) > 0 else "西方"
                add(t, "惑星", f"{name}が{side}最大離角({v:.1f}°)")
        if name != "冥王星":
            for t, v in extrema(lambda x, b=b: app(b, x).distance().au, t0, t1, 20, "min"):
                if not inner:
                    add(t, "惑星", f"{name}が地球に最近({v:.4f}天文単位)")
        if name in ("水星", "金星", "火星", "木星", "土星"):
            def helio(t, b=b):
                return (b.at(t) - SUN.at(t)).frame_latlon(ecliptic_J2000_frame)
            for kind, label in (("max", "N"), ("min", "S")):
                for t, _ in extrema(lambda x: helio(x)[0].degrees, t0, t1, 20, kind):
                    add(t, "惑星", f"{name}の日心黄緯{label}極大")
            for kind, label in (("min", "近日点"), ("max", "遠日点")):
                for t, v in extrema(lambda x: helio(x)[2].au, t0, t1, 20, kind):
                    add(t, "惑星", f"{name}が{label}通過")
    for t, v in extrema(lambda x: planetary_magnitude(EARTH.at(x).observe(BODY["金星"])), t0, t1, 10, "min"):
        add(t, "惑星", f"金星が最大光度({v:.1f}等)")
    for kind, label in (("min", "近日点"), ("max", "遠日点")):
        def rs(t):
            return EARTH.at(t).observe(SUN).distance().au
        rs.rough_period = 1
        # 月による揺らぎがあるので 2 日刻みで探し、1 半年で最も端の値を採る
        found = extrema(rs, t0, t1, 2, kind)
        groups = []
        for t, v in found:
            if groups and t.tt - groups[-1][-1][0].tt < 60:
                groups[-1].append((t, v))
            else:
                groups.append([(t, v)])
        for g in groups:
            t, v = (min if kind == "min" else max)(g, key=lambda p: p[1])
            add(t, "地球", f"地球が{label}通過({v:.7f}天文単位)")

def transit(name, b, t):
    tt = _ts.tt_jd(t.tt + np.linspace(-1, 1, 2881))
    s, p = app(SUN, tt), app(b, tt)
    sep = s.separation_from(p).degrees
    rsun = np.degrees(np.arcsin(696000 / s.distance().km))
    i = int(np.argmin(sep))
    if sep[i] < rsun[i]:
        add(tt[i], "太陽面通過", f"{name}の太陽面通過(地心、食の最大)")

# ===== 接近(月・惑星・明るい恒星) =====
def stars():
    def s(ra_h, dec_d):
        return Star(ra_hours=ra_h, dec_degrees=dec_d)
    return {"アルデバラン": s(4.598677, 16.509302), "プレアデス星団": s(3.791, 24.105),
            "プレセペ星団": s(8.670, 19.67), "ポルックス": s(7.755263, 28.026199),
            "カストル": s(7.576634, 31.888276), "レグルス": s(10.139531, 11.967209),
            "スピカ": s(13.419883, -11.161322), "アンタレス": s(16.490128, -26.432002)}

def conjunctions(t0, t1):
    fixed = stars()
    def radec(b, t):
        ra, dec, _ = app(b, t).radec(epoch="date")
        return ra.hours * 15, dec.degrees
    targets = dict(BODY)
    targets.pop("冥王星")
    pairs = [("月", MOON, n, b, 1.0) for n, b in list(BODY.items()) + list(fixed.items())]
    names = list(targets)
    pairs += [(a, targets[a], c, targets[c], 5.0) for i, a in enumerate(names) for c in names[i + 1:]]
    pairs += [(a, targets[a], n, b, 5.0) for a in names[:5] for n, b in fixed.items()]
    for an, a, bn, b, step in pairs:
        def f(t, a=a, b=b):
            return wrap(radec(a, t)[0] - radec(b, t)[0])
        for t, _ in crossings(f, t0, t1, step):
            d = float(radec(a, t)[1] - radec(b, t)[1])
            sep = float(app(a, t).separation_from(app(b, t)).degrees)
            if an != "月" and sep > 5:
                continue
            add(t, "接近", f"{an}が{bn}の{'北' if d > 0 else '南'}{abs(d):.2f}°を通る")
    # 東京で見た最接近(月)
    obs = EARTH + TOKYO
    for n, b in list(BODY.items())[:7] + list(fixed.items()):
        def sep(t, b=b):
            o = obs.at(t)
            return o.observe(MOON).apparent().separation_from(o.observe(b).apparent()).degrees
        for t, v in extrema(sep, t0, t1, 1.0, "min"):
            if v < 10:
                add(t, "接近", f"月が{n}に最接近(東京{v:.2f}°)")

# ===== 月の赤道通過・最北最南・交点 =====
def moon_events(t0, t1):
    def dec(t):
        return app(MOON, t).radec(epoch="date")[1].degrees
    for t, v in crossings(dec, t0, t1, 3):
        add(t, "月", f"月が赤道通過、{'北' if v else '南'}半球へ")
    for kind, label in (("max", "最北"), ("min", "最南")):
        for t, v in extrema(dec, t0, t1, 3, kind):
            add(t, "月", f"月が{label}(赤緯{v:+.2f}°)")
    for t, v in crossings(lambda x: ecl(MOON, x)[1], t0, t1, 3):
        add(t, "月", f"月が{'昇交点' if v else '降交点'}通過")

def moon_x(t0, t1, target):
    """月面X: 太陽の月面余経度が target 度になる時刻 (Meeus の式。物理秤動は無視)。
    月が東京で地平線上にあるかは判定しない。"""
    I = np.radians(1.54242)
    def col(t):
        T = (t.tt - 2451545.0) / 36525
        F = np.radians(93.2720950 + 483202.0175233 * T)
        Om = np.radians(125.0445479 - 1934.1362891 * T)
        me, mm = EARTH.at(t).observe(MOON).apparent(), None
        lam, beta, dist = me.ecliptic_latlon(epoch="date")
        s_lon, _, s_r = ecl(SUN, t)
        k = dist.au / s_r
        lh = s_lon + 180 + np.degrees(k) * np.cos(beta.radians) * np.sin(np.radians(s_lon - lam.degrees))
        bh = k * beta.radians
        W = np.radians(lh) - Om
        A = np.arctan2(np.sin(W) * np.cos(bh) * np.cos(I) - np.sin(bh) * np.sin(I), np.cos(W) * np.cos(bh))
        l0 = np.degrees(A - F)
        return wrap(90 - l0 - target)
    for t, v in crossings(col, t0, t1, 5):
        add(t, "月", "月面Xが見える")

# ===== 日食・月食 =====
def lunar_eclipses(t0, t1):
    ts, kinds, det = eclipselib.lunar_eclipses(t0, t1, _E)
    for i, (t, k) in enumerate(zip(ts, kinds)):
        name = ["半影月食", "部分月食", "皆既月食"][k]
        g = float(det["closest_approach_radians"][i])
        rm = float(det["moon_radius_radians"][i])
        ru = float(det["umbra_radius_radians"][i])
        rp = float(det["penumbra_radius_radians"][i])
        tt = _ts.tt_jd(t.tt + np.array([-0.04, 0.04]))
        a = EARTH.at(tt)
        anti = -a.observe(SUN).apparent().position.au
        m = a.observe(MOON).apparent().position.au
        cosv = (anti * m).sum(0) / np.linalg.norm(anti, axis=0) / np.linalg.norm(m, axis=0)
        x = np.arccos(cosv)
        v = np.sqrt(max((x ** 2 - g ** 2).mean(), 0)) / 0.04      # ラジアン/日
        parts = []
        for label, lim in (("半影食", rp + rm), ("部分食", ru + rm), ("皆既食", ru - rm)):
            if lim > g:
                h = math.sqrt(lim ** 2 - g ** 2) / v
                s, e = (_ts.tt_jd(t.tt + q).utc_datetime().astimezone(JST).strftime("%H:%M") for q in (-h, h))
                parts.append(f"{label}{s}〜{e}")
        add(t, "食", f"{name}(食の最大、{'、'.join(parts)})")

def solar_eclipses(t0, t1):
    new_moons = crossings(lambda t: wrap(ecl(MOON, t)[0] - ecl(SUN, t)[0]), t0, t1, 5)
    for t, _ in new_moons:
        tt = _ts.tt_jd(t.tt + np.linspace(-0.25, 0.25, 721))
        e = EARTH.at(tt)
        s = e.observe(SUN).apparent().position.km
        m = e.observe(MOON).apparent().position.km
        # 月の影の軸と地心の距離 (地球の扁平は近似的に無視)
        u = (m - s) / np.linalg.norm(m - s, axis=0)
        along = -(m * u).sum(0)
        dist = np.linalg.norm(m + u * along, axis=0)
        i = int(np.argmin(dist))
        ds = np.linalg.norm((m - s)[:, i])
        pen = 1737.4 + (696000 + 1737.4) * along[i] / ds
        umb = 1737.4 - (696000 - 1737.4) * along[i] / ds
        if dist[i] < 6378.1 + pen:
            if dist[i] < 6378.1:
                surf = along[i] - math.sqrt(6378.1 ** 2 - dist[i] ** 2)
                kind = "皆既日食" if 1737.4 - (696000 - 1737.4) * surf / ds > 0 else "金環日食"
                if kind == "皆既日食" and umb < 0:
                    kind = "金環皆既日食"
            else:
                kind = "部分日食"
            add(tt[i], "食", f"{kind}(地球全体で見た最大)")
        # 東京での見え方
        o = (EARTH + TOKYO).at(tt)
        sa, ma = o.observe(SUN).apparent(), o.observe(MOON).apparent()
        sep = sa.separation_from(ma).degrees
        rs = np.degrees(np.arcsin(696000 / sa.distance().km))
        rm = np.degrees(np.arcsin(1737.4 / ma.distance().km))
        alt = sa.altaz()[0].degrees
        idx = np.nonzero((sep < rs + rm) & (alt > -0.8))[0]
        if len(idx):
            j = idx[np.argmin(sep[idx])]
            mag = (rs[j] + rm[j] - sep[j]) / (2 * rs[j])
            a, b = (tt[k].utc_datetime().astimezone(JST).strftime("%H:%M") for k in (idx[0], idx[-1]))
            add(tt[j], "食", f"東京で日食(食分{mag:.2f}、{a}〜{b})")

# ===== 星食・惑星食 (東京) =====
def occultations(t0, t1):
    targets = dict(list(BODY.items())[:7])
    targets.update({k: v for k, v in stars().items() if "星団" not in k})
    if USE_HIPPARCOS:
        from skyfield.data import hipparcos
        with load.open(hipparcos.URL) as f:
            df = hipparcos.load_dataframe(f)
        eps = math.radians(23.44)
        ra, de = np.radians(df.ra_degrees), np.radians(df.dec_degrees)
        lat = np.degrees(np.arcsin(np.sin(de) * np.cos(eps) - np.cos(de) * np.sin(eps) * np.sin(ra)))
        for hip, row in df[(df.magnitude <= HIP_LIMIT) & (abs(lat) < 6.7)].iterrows():
            targets[f"HIP{hip}({row.magnitude:.1f}等)"] = Star.from_dataframe(row)
    obs = EARTH + TOKYO
    for n, b in targets.items():
        def margin(t, b=b):
            o = obs.at(t)
            m = o.observe(MOON).apparent()
            return (m.separation_from(o.observe(b).apparent()).degrees
                    - np.degrees(np.arcsin(1737.4 / m.distance().km)))
        for t, v in extrema(margin, t0, t1, 1.0, "min"):
            if v >= 0:
                continue
            for off, label in ((-0.06, "潜入"), (0.06, "出現")):
                a, c = sorted((t.tt, t.tt + off))
                for tx, _ in crossings(margin, _ts.tt_jd(a), _ts.tt_jd(c), 0.01):
                    alt = obs.at(tx).observe(MOON).apparent().altaz()[0].degrees
                    if alt > 0:
                        add(tx, "星食", f"{n}の食(東京:{label}、高度{alt:.0f}°)")

# ===== 土星の環の消失(地球が環の平面を通過) =====
def saturn_ring(t0, t1):
    ra, dec = math.radians(40.589), math.radians(83.537)
    pole = np.array([math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec)])
    def f(t):
        p = app(BODY["土星"], t).position.au
        b = np.tensordot(pole, -p, axes=1) / np.linalg.norm(p, axis=0)
        return np.degrees(np.arcsin(b))
    for t, _ in crossings(f, t0, t1, 10):
        add(t, "惑星", "土星の環の消失(地球が環の平面を通過)")

# ===== 流星群 (極大は太陽黄経 J2000 の代表値からの目安) =====
SHOWERS = [("しぶんぎ座", 283.15), ("4月こと座", 32.32), ("みずがめ座η", 45.5), ("こと座η", 50.0),
           ("6月うしかい座", 95.7), ("やぎ座α", 127.0), ("みずがめ座δ南", 127.5), ("ペルセウス座", 140.0),
           ("10月りゅう座", 195.4), ("オリオン座", 208.0), ("おうし座南", 223.0), ("おうし座北", 230.0),
           ("しし座", 235.27), ("ふたご座", 262.2), ("こぐま座", 270.7)]

def meteors(t0, t1):
    def lon(t):
        return EARTH.at(t).observe(SUN).apparent().frame_latlon(ecliptic_J2000_frame)[1].degrees
    for n, L in SHOWERS:
        for t, _ in crossings(lambda x: wrap(lon(x) - L), t0, t1, 5):
            add(t, "流星群", f"{n}流星群が極大のころ")

# ===== 変光星 (元期と周期はアストロアーツCSVから当てはめた値) =====
def variables(t0, t1):
    for name, (kind, jd0, P) in VARIABLES.items():
        for n in range(math.ceil((t0.ut1 - jd0) / P), math.floor((t1.ut1 - jd0) / P) + 1):
            add(_ts.ut1_jd(jd0 + n * P), "変光星", f"{name}が{kind}" + ("のころ" if kind == "極大" else ""))

# ===== 暦まわり =====
def calendar(t0, t1, y0, y1):
    def sun(t):
        return ecl(SUN, t)[0]
    new_moons = [t for t, _ in crossings(lambda t: wrap(ecl(MOON, t)[0] - sun(t)), _ts.utc(y0 - 1, 6), t1, 5)]
    day = lambda t: (t.utc_datetime().astimezone(JST)).date()
    for y in range(y0, y1 + 1):
        # 伝統的七夕: 処暑の日以前で最も近い朔の日を 1 日目として 7 日目
        shosho = crossings(lambda t: wrap(sun(t) - 150), _ts.utc(y, 8, 1), _ts.utc(y, 9, 10), 5)[0][0]
        nm = max(day(t) for t in new_moons if day(t) <= day(shosho))
        d = nm + timedelta(days=6)
        EV.append((d.isoformat(), "", "行事", "伝統的七夕"))
        EV.append((f"{y}-06-10", "", "行事", "時の記念日"))
        touji = crossings(lambda t: wrap(sun(t) - 270), _ts.utc(y, 12, 1), _ts.utc(y, 12, 31), 5)[0][0]
        if any(day(t) == day(touji) for t in new_moons):
            add(touji, "行事", "朔旦冬至")
        for city, (la, lo) in CITIES.items():
            obs = EARTH + wgs84.latlon(la, lo)
            a = _ts.utc(y - 1, 12, 31, 15)
            ts, ok = almanac.find_risings(obs, SUN, a, _ts.tt_jd(a.tt + 1))
            add(ts[0], "行事", f"初日の出({city})")
    for t, _ in crossings(lambda t: wrap(ecl(MOON, t)[0] - sun(t) - 180), t0, t1, 5):
        km = ecl(MOON, t)[2] * AU_KM
        if km < SUPERMOON_KM:
            add(t, "月", f"満月(スーパームーン、{km:,.0f}km)")

# ===== 彗星・小惑星 (JPL のサーバーに接続) =====
def small_bodies(t0, t1):
    q = urllib.parse.urlencode({"fields": "full_name,tp,per_y", "sb-kind": "c"})
    with urllib.request.urlopen("https://ssd-api.jpl.nasa.gov/sbdb_query.api?" + q, timeout=60) as r:
        rows = json.load(r)["data"]
    for name, tp, per in rows:
        if tp and t0.tt <= float(tp) <= t1.tt:
            add(_ts.tt_jd(float(tp)), "彗星", f"{name.strip()}が近日点を通過")
    for num, jp in ((1, "ケレス"), (2, "パラス"), (3, "ジュノー"), (4, "ベスタ")):
        start, stop = (t.utc_strftime("%Y-%m-%d") for t in (t0, t1))
        p = {"format": "text", "COMMAND": f"'{num};'", "EPHEM_TYPE": "OBSERVER", "CENTER": "'500@399'",
             "START_TIME": start, "STOP_TIME": stop, "STEP_SIZE": "'1 d'", "QUANTITIES": "'31'",
             "CSV_FORMAT": "YES", "CAL_FORMAT": "JD"}
        with urllib.request.urlopen("https://ssd.jpl.nasa.gov/api/horizons.api?" + urllib.parse.urlencode(p), timeout=60) as r:
            text = r.read().decode()
        data = [l.split(",") for l in text.split("$$SOE")[1].split("$$EOE")[0].strip().splitlines()]
        jd = np.array([float(x[0]) for x in data])
        lon = np.array([float(x[3]) for x in data])
        dl = wrap(lon - ecl(SUN, _ts.ut1_jd(jd))[0])
        for off, label in ((0, "合"), (180, "衝")):
            v = wrap(dl - off)
            for i in np.nonzero((v[:-1] * v[1:] < 0) & (abs(v[:-1]) < 90))[0]:
                add(_ts.ut1_jd(jd[i] + v[i] / (v[i] - v[i + 1])), "小惑星", f"{jp}が{label}")

# ===== 実行 =====
def calc(y0, y1):
    EV.clear()
    t0, t1 = _ts.utc(y0, 1, 1, -9), _ts.utc(y1, 12, 31, 15)
    for f in (planets, conjunctions, moon_events, lunar_eclipses, solar_eclipses, occultations,
              saturn_ring, meteors, variables):
        print("計算中:", f.__name__, flush=True)
        f(t0, t1)
    moon_x(t0, t1, MOONX_COLONG)
    calendar(t0, t1, y0, y1)
    if USE_ONLINE:
        try:
            small_bodies(t0, t1)
        except Exception as e:
            print("彗星・小惑星の取得に失敗しました (他の結果は有効です):", e)
    df = pd.DataFrame(EV, columns=["日付", "時刻", "分類", "現象"])
    df = df[df["日付"].str[:4].astype(int).between(y0, y1)]
    return df.sort_values(["日付", "時刻"]).reset_index(drop=True)

def add_to_koyomi(koyomi_df, events):
    """koyomi_all.py の DataFrame に「追加の天文現象」列を足す。"""
    s = (events["時刻"] + events["現象"]).groupby(events["日付"]).agg(" / ".join)
    out = koyomi_df.copy()
    out["追加の天文現象"] = out["日付"].map(s).fillna("")
    return out

if __name__ == "__main__":
    events = calc(YEAR_FROM, YEAR_TO)
    events.to_csv("astro_events_%d_%d.csv" % (YEAR_FROM, YEAR_TO), index=False, encoding="utf-8-sig")
    print("保存しました:", len(events), "件")
    if KOYOMI_CSV:
        add_to_koyomi(pd.read_csv(KOYOMI_CSV), events).to_csv(
            "koyomi_with_events.csv", index=False, encoding="utf-8-sig")
