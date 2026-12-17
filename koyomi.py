#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
koyomi_all.py (Google Colab 用)
===============================
使い方: 下の「設定」ブロック (MODE / DATES / YEAR / CSV_PATH) を書き換えて、プログラムを実行するだけです。
コマンドライン引数や入力 (input) は使いません。
  MODE = "dates" : DATES に書いた日付のリストを計算
  MODE = "year"  : YEAR に書いた年の 1/1〜12/31 を計算
結果は CSV に保存され (Google Colab ならダウンロードも始まる)、pandas の DataFrame も df に入ります。
列の一覧は COLUMNS を参照 (太陽・月の位置、月齢、出入り、惑星、月星座、潮汐危険度、旧暦、六曜、九星、
干支、十二直、二十八宿、朔望・節気・雑節・月の近遠、祝日・行事・暦注)。

【計算・判定に使っているライブラリ】
  天体の位置・距離・出没・朔望・節気 : skyfield + JPL DE421 (1900〜2050 年)。見かけの地心位置、日付の分点。
      日出入・月出入は、観測地 (東経139.7° / 北緯35.7°) で天体の上端が地平線に接し大気差 34′ になる時刻
      (月は視差込み) を、その日の JST 0:00〜24:00 の中で求めます。
      潮汐の危険度は、地心の高度 (見かけのグリニッジ恒星時から算出) と太陽・月の距離から求めます。
  国民の祝日・振替休日・国民の休日 : jpholiday
  イースター                         : python-dateutil
  曜日                               : datetime
  対応年は 1989〜2032 年。

【列の意味】
  太陽・月の位置・輝面比・月齢(9時) は、その日の 0h UT (日本時間 9:00) の値。月齢(21時) は同じ日の 21:00 JST。
  (C 版の 3 本は、月齢の時刻がプログラムごとに 9時と21時で違っていたため、両方を残しています)
  日出・日没・月出・月没は日本時間 'HH:MM' (分は四捨五入)。その日に無いときは '--:--'。
  赤経は 'HHhMM.Mm'、赤緯は '±DD°MM’'。旧暦は 旧暦月・旧暦日・閏月(0/1)。
  天文イベントは 'HH:MM名前' を空白区切り (新月・上弦・満月・下弦、二十四節気、入梅、半夏生、土用の入り、
  月が最近・最遠)。暦注等は祝日・行事・雑節・選日などを空白区切り。
"""

from __future__ import annotations

import math
import os
import sys
import warnings
from datetime import date, datetime, timedelta
from functools import lru_cache

import jpholiday
import numpy as np
import pandas as pd
from dateutil.easter import easter as _easter_date
from scipy.optimize import brentq
from skyfield.api import load, wgs84

# ====================================================================
# 設定  ★ここだけ書き換えて実行してください (引数・入力は使いません)
# ====================================================================
MODE = "year"          # "dates" = 日付のリストを計算 / "year" = 1 年分を計算

DATES = [               # MODE = "dates" のときに計算する日付 ('YYYY-MM-DD')。1 日あたり約 0.4 秒
    "2026-02-17",       # 旧正月
    "2026-03-20",       # 春分の日
    "2026-09-25",       # 中秋の名月
    "2026-11-26",
]

YEAR = 2026             # MODE = "year" のときに計算する年 (1989〜2032)。約 3 分

CSV_PATH = None         # 保存先。None なら自動 ("koyomi_dates.csv" / "koyomi_<YEAR>.csv")

# ====================================================================
# 1. 定数 (C 版の #define と同じ観測地)
# ====================================================================
LONG = 139.7            # 経度 [度E]
LATI = 35.7             # 緯度 [度N]
DELTA_T = 60.0          # 時刻変数 x に含める ΔT [秒]。C 版の x は「UT + 60秒」。UT への戻しに使うだけで、
                        # 天体計算の ΔT は skyfield の ΔT 表を使う
K = math.pi / 180       # 度 -> ラジアン
YEAR_SEC = 31557600.0   # ユリウス年 [秒]
EPOCH = datetime(2000, 1, 1, 12, 0, 0)   # C 版の s (2000-01-01 12:00)。時差分は C 版と同様に式の側で補正
EPOCH_JD = 2451545.0    # 上記の UT のユリウス日

NAN = float("nan")
INF = float("inf")


def c_round(v):
    """C の round(): 0.5 は 0 から遠ざかる向きに丸める (Python の round は偶数丸めなので別物)。"""
    return math.copysign(math.floor(abs(v) + 0.5), v)


def c_int(v):
    """C の (int) キャスト: 0 方向への切り捨て。NaN/inf は x86 の C と同じ INT_MIN。"""
    if v != v or v in (INF, -INF):
        return -2147483648
    return int(v)


# 暦計算の C 版の式で使う名前 (数学関数)
fmod = math.fmod


# ====================================================================
# 2. 天文計算: skyfield (JPL DE421)
# ====================================================================
def _load_ephemeris():
    try:
        # skyfield-data の「finals2000A.all の期限切れ」警告は、このプログラムが使わないファイルのものなので抑止
        warnings.filterwarnings("ignore", category=RuntimeWarning, module="skyfield_data")
        import skyfield_data
        path = os.path.join(skyfield_data.get_skyfield_data_path(), "de421.bsp")
        if os.path.exists(path):
            return load(path)
    except ImportError:
        pass
    return load("de421.bsp")        # skyfield-data が無ければ初回のみダウンロード


_TS = load.timescale()
_EPH = _load_ephemeris()
_EARTH = _EPH["earth"]
_SUN = _EPH["sun"]
_MOON = _EPH["moon"]
_PLANETS = {"me": _EPH["mercury"], "ve": _EPH["venus"], "ma": _EPH["mars"],
            "ju": _EPH["jupiter barycenter"], "sa": _EPH["saturn barycenter"]}
_OBSERVER = _EARTH + wgs84.latlon(LATI, LONG)
R_SUN_KM = 696000.0
R_MOON_KM = 1737.4


def _times(x):
    """C 版の時刻変数 x (2000.0 からの年数。UT + ΔT 60秒) -> skyfield の Time (UT から TT へは本物の ΔT)。"""
    if np.ndim(x) == 0:
        return _TS.ut1_jd(EPOCH_JD + float(x) * 365.25 - DELTA_T / 86400.0)
    return _TS.ut1_jd(EPOCH_JD + np.asarray(x, dtype=float) * 365.25 - DELTA_T / 86400.0)


def _apparent(body, x):
    """見かけの地心位置 (光行時間・光行差・重力偏向を含む)。"""
    return _EARTH.at(_times(x)).observe(body).apparent()


def _ecl(body, x, unit):
    """(黄経[度], 黄緯[度], 距離) 日付の分点・見かけの位置。unit='au' または 'km'。"""
    lat, lon, dist = _apparent(body, x).ecliptic_latlon(epoch="date")
    return lon.degrees, lat.degrees, (dist.au if unit == "au" else dist.km)


def _radec(body, x):
    """(赤経[度], 赤緯[度]) 日付の分点・見かけの位置。"""
    ra, dec, _ = _apparent(body, x).radec(epoch="date")
    return ra.hours * 15.0, dec.degrees


def _ecl_radec(body, x, unit):
    """(黄経, 黄緯, 距離, 赤経, 赤緯): 1 回の位置計算から黄道座標と赤道座標の両方を得る。"""
    app = _apparent(body, x)
    lat, lon, dist = app.ecliptic_latlon(epoch="date")
    ra, dec, _ = app.radec(epoch="date")
    return (lon.degrees, lat.degrees, (dist.au if unit == "au" else dist.km),
            ra.hours * 15.0, dec.degrees)


@lru_cache(maxsize=None)
def _sun_ecl_scalar(x):
    return tuple(float(v) for v in _ecl(_SUN, x, "au"))


@lru_cache(maxsize=None)
def _moon_ecl_scalar(x):
    return tuple(float(v) for v in _ecl(_MOON, x, "km"))


def sun_ecl(x):
    """太陽の (黄経, 黄緯, 距離[au])。x はスカラーでも numpy 配列でも可。"""
    return _sun_ecl_scalar(float(x)) if np.ndim(x) == 0 else _ecl(_SUN, x, "au")


def moon_ecl(x):
    """月の (黄経, 黄緯, 距離[km])。"""
    return _moon_ecl_scalar(float(x)) if np.ndim(x) == 0 else _ecl(_MOON, x, "km")


def ramda_sun(x):
    """太陽の黄経 [度]。"""
    return sun_ecl(x)[0]


def ramda_moon(x):
    """月の黄経 [度]。"""
    return moon_ecl(x)[0]


def sun_radec(x):
    return tuple(float(v) for v in _radec(_SUN, x)) if np.ndim(x) == 0 else _radec(_SUN, x)


def moon_radec(x):
    return tuple(float(v) for v in _radec(_MOON, x)) if np.ndim(x) == 0 else _radec(_MOON, x)


def planet_state(code, x):
    """惑星 (me,ve,ma,ju,sa) の (地心黄経, 赤経, 赤緯) [度]。"""
    body = _PLANETS[code]
    lon = float(_ecl(body, x, "au")[0])
    ra, dec = _radec(body, x)
    return lon, float(ra), float(dec)


def geocentric_altitude(ra, dec, x):
    """地心の高度 [度] (視差・大気差なし)。潮汐の計算用。ra, dec は見かけの赤経赤緯 [度]、
    恒星時は skyfield の見かけのグリニッジ恒星時。"""
    lst = np.radians(_times(x).gast * 15.0 + LONG)
    d = np.radians(dec)
    h = lst - np.radians(ra)
    phi = math.radians(LATI)
    return np.degrees(np.arcsin(np.sin(phi) * np.sin(d) + np.cos(phi) * np.cos(d) * np.cos(h)))


def geturei(x, eps=0.001):
    """月齢 (直前の朔からの日数)。月-太陽の黄経差が eps 度未満になるまで反復して朔を求める。"""
    cnt = 0
    g = 0.0
    delta_ramda = 0.0
    while abs(delta_ramda) >= eps or cnt == 0:
        delta_ramda = math.fmod(ramda_moon(x) - ramda_sun(x), 360)
        if cnt == 0 and delta_ramda < 0:
            delta_ramda = delta_ramda + 360
        if cnt != 0 and delta_ramda < -180:
            delta_ramda = delta_ramda + 360
        if cnt != 0 and delta_ramda > +180:
            delta_ramda = delta_ramda - 360
        delta_g = delta_ramda / 12.1908
        g = g + delta_g
        x = x - delta_g / 365.25
        cnt = cnt + 1
    return g


# --------------------------------------------------------------------
# 日出入・月出入 (観測地の見かけの高度が「上端が地平線に接し、大気差 34′」になる時刻)
# --------------------------------------------------------------------
def _above_limit(body, radius_km, jd_ut):
    """> 0 なら出ている。高度(中心) + 34′ + 視半径。"""
    app = _OBSERVER.at(_TS.ut1_jd(jd_ut)).observe(body).apparent()
    alt = app.altaz()[0].degrees
    sd = np.degrees(np.arcsin(radius_km / app.distance().km))
    return alt + 34.0 / 60.0 + sd


def _rise_set_fraction(body, radius_km, jd0, rs):
    """JST の 1 日 [jd0, jd0+1) の中の出 (rs=0) / 入 (rs=1) を、日に対する小数で返す。無ければ 2.0。"""
    jd = jd0 + np.arange(0, 145) / 144.0
    v = _above_limit(body, radius_km, jd)
    for i in range(len(jd) - 1):
        if (rs == 0 and v[i] < 0 <= v[i + 1]) or (rs == 1 and v[i] >= 0 > v[i + 1]):
            f = lambda t: float(_above_limit(body, radius_km, np.array([t]))[0])
            return brentq(f, jd[i], jd[i + 1], xtol=1e-9) - jd0
    return 2.0


def _jd_of_day_start(xfunc):
    """xfunc(0) は JST 0:00 に当たる時刻変数。その UT のユリウス日。"""
    return EPOCH_JD + xfunc(0.0) * 365.25 - DELTA_T / 86400.0


def sunrizeset(time, xfunc, rs):
    """日の出 (rs=0) / 日の入 (rs=1)。戻り値は JST の 1 日に対する小数 (0.25 = 6 時)。"""
    return _rise_set_fraction(_SUN, R_SUN_KM, _jd_of_day_start(xfunc), rs)


def moonrizeset(time, xfunc, rs):
    """月の出 (rs=0) / 月の入 (rs=1)。その日に無ければ範囲外の値 (2.0)。"""
    return _rise_set_fraction(_MOON, R_MOON_KM, _jd_of_day_start(xfunc), rs)


def _x_from_diff(D):
    """astro.c / koyomi.c 型: x = (difftime(t,s) + ΔT + (time-0.375)日) / 1年。D = difftime(t,s) [秒]"""
    return lambda time: (D + DELTA_T + ((time - 0.375) * 24.0 * 60.0 * 60.0)) / YEAR_SEC


def _x_from_years(diffyears):
    """tsukigoyomi.c 型: x = diffyears + (ΔT + (time-0.375)日) / 1年"""
    return lambda time: diffyears + (DELTA_T + ((time - 0.375) * 24.0 * 60.0 * 60.0)) / YEAR_SEC


def _hm(v):
    """時刻(日の小数) -> (時, 分)。分は四捨五入 (C の round) で、60 分は繰り上げ。"""
    h = c_int(v * 24)
    m = c_int(c_round((v * 24.0 - h) * 60.0))
    if m == 60:
        h = h + 1
        m = m - 60
    return h, m


def rizeset_text(xfunc, hour_fmt):
    """日出・日没・月出・月没を「,」区切りの文字列にする (tsukigoyomi.c / koyomi.c の rizeset)。
    hour_fmt: tsukigoyomi は '%d'、koyomi は '%2d'。"""
    d_sunrize = sunrizeset(0.25, xfunc, 0)
    r1, r2 = _hm(d_sunrize)
    d_sunset = sunrizeset(0.75, xfunc, 1)
    s1, s2 = _hm(d_sunset)
    d_moonrize = moonrizeset(0.5, xfunc, 0)
    r3, r4 = _hm(d_moonrize)
    d_moonset = moonrizeset(0.5, xfunc, 1)
    s3, s4 = _hm(d_moonset)
    f = hour_fmt + ":%02d"
    if 0 < d_moonrize < 1 and 0 < d_moonset < 1:
        parts = [f % (r1, r2), f % (s1, s2), f % (r3, r4), f % (s3, s4)]
    elif (d_moonrize > 1 or d_moonrize < 0) and 0 < d_moonset < 1:
        parts = [f % (r1, r2), f % (s1, s2), "--:--", f % (s3, s4)]
    elif 0 < d_moonrize < 1 and (d_moonset > 1 or d_moonset < 0):
        parts = [f % (r1, r2), f % (s1, s2), f % (r3, r4), "--:--"]
    else:
        return ""
    return ",".join(parts)


def _radec_text(alpha, delta):
    """赤経 (時分) と赤緯 (度分) の表示。C 版と同じ書式・同じ切り捨て。"""
    p1 = c_int(alpha / 15)
    p2 = (alpha - 15 * p1) * 4.0
    p3 = c_int(delta / 1)
    p4 = c_int(abs(delta - p3) * 60)
    dec_deg = " -0" if (delta < 0 and p3 == 0) else "%+3d" % p3      # -1°〜0° は整数部が 0 でも「-」を付ける
    return "%2dh%4.1fm,%s°%2d’" % (p1, p2, dec_deg, p4)


# ====================================================================
# 2b. 暦の表と判定 (C 版の論理)
# ====================================================================


YOUBI = (
    '日', '月', '火', '水', '木', '金', '土',
)
SAKUBOU = (
    '新月', '上弦', '満月', '下弦',
)
SEKKI = (
    '春分', '清明', '穀雨', '立夏', '小満', '芒種', '夏至', '小暑', '大暑', '立秋', '処暑', '白露',
    '秋分', '寒露', '霜降', '立冬', '小雪', '大雪', '冬至', '小寒', '大寒', '立春', '雨水', '啓蟄',
)
SEIZA = (
    '牡羊座', '牡牛座', '双子座', '蟹座', '獅子座', '乙女座', '天秤座', '蠍座', '射手座', '山羊座', '水瓶座', '魚座',
)
ROKUYOU = (
    '大安', '赤口', '先勝', '友引', '先負', '仏滅',
)
ETO = (
    '甲子', '乙丑', '丙寅', '丁卯', '戊辰', '己巳', '庚午', '辛未',
    '壬申', '癸酉', '甲戌', '乙亥', '丙子', '丁丑', '戊寅', '己卯',
    '庚辰', '辛巳', '壬午', '癸未', '甲申', '乙酉', '丙戌', '丁亥',
    '戊子', '己丑', '庚寅', '辛卯', '壬辰', '癸巳', '甲午', '乙未',
    '丙申', '丁酉', '戊戌', '己亥', '庚子', '辛丑', '壬寅', '癸卯',
    '甲辰', '乙巳', '丙午', '丁未', '戊申', '己酉', '庚戌', '辛亥',
    '壬子', '癸丑', '甲寅', '乙卯', '丙辰', '丁巳', '戊午', '己未',
    '庚申', '辛酉', '壬戌', '癸亥',
)
CHOKU = (
    ' たつ ', 'のぞく', ' みつ ', 'たいら', 'さだん', ' とる ', 'やぶる', 'あやぶ',
    ' なる ', 'おさん', 'ひらく', ' とづ ',
)
SHUKU = (
    '角宿', '亢宿', '氐宿', '房宿', '心宿', '尾宿', '箕宿', '斗宿',
    '牛宿', '女宿', '虚宿', '危宿', '室宿', '壁宿', '奎宿', '婁宿',
    '胃宿', '昴宿', '畢宿', '觜宿', '参宿', '井宿', '鬼宿', '柳宿',
    '星宿', '張宿', '翼宿', '軫宿',
)
KYUUSEI = (
    '一白', '二黒', '三碧', '四緑', '五黄', '六白', '七赤', '八白',
    '九紫',
)


@lru_cache(maxsize=None)
def daysfromrisshun(x):
    """立春から何日経ったか (太陽黄経 315° を 0 としてさかのぼる)。"""
    lon = ramda_sun(x - np.arange(0, 367) / 365.25)          # i = 0..366 日前の太陽黄経
    a_ = np.fmod(lon[1:] + 45, 360)                          # i+1 日前
    b_ = np.fmod(lon[:-1] + 45, 360)                         # i 日前
    hit = np.nonzero(a_ > b_)[0]
    return int(hit[0]) if len(hit) else 366


def _last_change(vals, width, offset=0.0, min_state=None):
    """1 分刻みの値 vals が width ごとの区間を跨いだ最後の位置 (直前の分の番号, 跨いだ後の区間番号)。無ければ (-1, None)。"""
    fl = np.floor((vals - offset) / width)
    idx = np.nonzero(fl[1:] != fl[:-1])[0]
    if min_state is not None:
        idx = idx[fl[idx + 1] >= min_state]       # 区間番号が負に落ちる (黄経 360°→0° の折り返し) は除く
    if len(idx) == 0:
        return -1, None
    return int(idx[-1]), int(fl[idx[-1] + 1])


def _day_grid(diffyears):
    """JST の 1 日 (0:00〜24:00) を 1 分刻みにした時刻変数 (前後 1 分を含む -1..1441) と、その月・太陽の状態。"""
    i = np.arange(-1, 60 * 24 + 2)
    xg = diffyears + (i * 60 - 32400 + DELTA_T) / YEAR_SEC
    m_lon, _, m_dist, m_ra, m_dec = _ecl_radec(_MOON, xg, "km")
    m_ra, m_dec = m_ra[1:-1], m_dec[1:-1]
    s_lon, _, s_dist, s_ra, s_dec = _ecl_radec(_SUN, xg[1:-1], "au")
    return {"x": xg, "m_lon": m_lon, "m_dist": m_dist, "m_ra": m_ra, "m_dec": m_dec,
            "s_lon": s_lon, "s_dist": s_dist, "s_ra": s_ra, "s_dec": s_dec}


def birthday(month, day, out):
    if month==1 and day==5:
        out.append('小泉遥香誕生日 ')
    if month==1 and day==15:
        out.append('杏ジュリア誕生日 ')
    if month==6 and day==2:
        out.append('辻野かなみ誕生日 ')
    if month==7 and day==25:
        out.append('坂井仁香誕生日 ')
    if month==8 and day==12:
        out.append('吉川ひより誕生日 ')
    if month==12 and day==20:
        out.append('菅田愛貴誕生日 ')


def nenchuugyouji(month, day, youbinum, etonum, out):
    if month==1 and day==4 and youbinum!=0 and youbinum!=6:
        out.append('御用始め ')
    if month==1 and day==5 and youbinum==1:
        out.append('御用始め ')
    if month==1 and day==6 and youbinum==1:
        out.append('御用始め ')
    if month==1 and day==7:
        out.append('七草 ')
    if month==1 and day==7:
        out.append('鏡開き ')
    if month==1 and day==15:
        out.append('小正月 ')
    if month==2 and day<13 and fmod(etonum,12)==6:
        out.append('初午 ')
    if month==2 and day==14:
        out.append('バレンタインデー ')
    if month==3 and day==3:
        out.append('ひな祭り ')
    if month==3 and day==14:
        out.append('ホワイトデー ')
    if month==4 and day==1:
        out.append('新年度 エイプリルフール ')
    if month==4 and day==8:
        out.append('花祭り ')
    if month==5 and day==1:
        out.append('メーデー ')
    if month==5 and day==5:
        out.append('端午の節句 ')
    if month==5 and day>7 and day<15 and youbinum==0:
        out.append('母の日 ')
    if month==6 and day>14 and day<22 and youbinum==0:
        out.append('父の日 ')
    if month==6 and day==30:
        out.append('夏越の祓 ')
    if month==7 and day==7:
        out.append('七夕 ')
    if month==8 and day==1:
        out.append('八朔 ')
    if month==8 and day==13:
        out.append('迎え火 ')
    if month==8 and day==15:
        out.append('お盆 ')
    if month==8 and day==16:
        out.append('送り火 ')
    if month==9 and day==9:
        out.append('重陽の節句 ')
    if month==10 and day==31:
        out.append('ハロウィン ')
    if month==11 and day<13 and fmod(etonum,12)==9:
        out.append('一の酉 ')
    if month==11 and day>12 and day<25 and fmod(etonum,12)==9:
        out.append('二の酉 ')
    if month==11 and day>24 and fmod(etonum,12)==9:
        out.append('三の酉 ')
    if month==11 and day==15:
        out.append('七五三 ')
    if month==12 and day==24:
        out.append('クリスマスイブ ')
    if month==12 and day==25:
        out.append('クリスマス ')
    if month==12 and day==26 and youbinum==5:
        out.append('御用納め ')
    if month==12 and day==27 and youbinum==5:
        out.append('御用納め ')
    if month==12 and day==28 and youbinum!=0 and youbinum!=6:
        out.append('御用納め ')
    if month==12 and day==31:
        out.append('大晦日')
    birthday(month, day, out)


def kyuurekigyouji(month, day, leap, out):
    if leap:                      # 閏月の日 (例: 閏8月15日) には付けない
        return
    if month==1 and day==1:
        out.append('旧正月 ')
    if month==8 and day==15:
        out.append('十五夜 ')
    if month==9 and day==13:
        out.append('十三夜 ')


def higan(x, etonum, out):
    if fmod(ramda_sun(x+2/365.25),180)>fmod(ramda_sun(x+3/365.25),180):
        out.append('彼岸入り ')
    if fmod(ramda_sun(x-4/365.25),180)>fmod(ramda_sun(x-3/365.25),180):
        out.append('彼岸明け ')
    if fmod(ramda_sun(x-5/365.25),180)>fmod(ramda_sun(x+5/365.25),180) and fmod(etonum,10)==4:
        out.append('社日 ')
    if ramda_sun(x-1/365.25)>117 and ramda_sun(x-1/365.25)<135 and fmod(etonum,12)==1:
        out.append('土用の丑 ')
    if ramda_sun(x-20/365.25)>90 and ramda_sun(x-30/365.25)<90 and fmod(etonum,10)==6:
        out.append('初伏 ')
    if ramda_sun(x-30/365.25)>90 and ramda_sun(x-40/365.25)<90 and fmod(etonum,10)==6:
        out.append('中伏 ')
    if ramda_sun(x)>135 and ramda_sun(x-10/365.25)<135 and fmod(etonum,10)==6:
        out.append('末伏 ')
    if ramda_sun(x-10/365.25)>285 and ramda_sun(x-20/365.25)<285 and fmod(etonum,12)==4:
        out.append('臘日 ')


def senbi(etonum, setsukiri, kyuurekim, kyuurekid, out):
    if fmod((etonum-setsukiri+13),12)==1:
        out.append('一粒万倍日 ')
    if fmod((etonum-3*setsukiri+37),12)==4:
        out.append('一粒万倍日 ')
    if fmod(setsukiri,3)==1 and fmod(etonum,12)==11:
        out.append('三隣亡 ')
    if fmod(setsukiri,3)==2 and fmod(etonum,12)==2:
        out.append('三隣亡 ')
    if fmod(setsukiri,3)==0 and fmod(etonum,12)==6:
        out.append('三隣亡 ')
    if (fmod(kyuurekim,6)==2 or fmod(kyuurekim,6)==4 or fmod(kyuurekim,6)==5) and (fmod(kyuurekim,6)==fmod(kyuurekid,8)):
        out.append('不成就日 ')
    if (fmod(kyuurekim,6)==1 or fmod(kyuurekim,6)==3) and (fmod(kyuurekim,6)+fmod(kyuurekid,8)==4):
        out.append('不成就日 ')
    if fmod(kyuurekim,6)==0 and fmod(kyuurekid,8)==6:
        out.append('不成就日 ')
    if ((setsukiri==1 or setsukiri==2 or setsukiri==3) and etonum==14) or ((setsukiri==4 or setsukiri==5 or setsukiri==6) and etonum==30):
        out.append('天赦日 ')
    if ((setsukiri==7 or setsukiri==8 or setsukiri==9) and etonum==44) or ((setsukiri==10 or setsukiri==11 or setsukiri==12) and etonum==0):
        out.append('天赦日 ')


def zassetu(x, out):
    if daysfromrisshun(x)>daysfromrisshun(x+1/365.25):
        out.append('節分 ')
    if daysfromrisshun(x)==87:
        out.append('八十八夜 ')
    if daysfromrisshun(x)==209:
        out.append('二百十日 ')
    if daysfromrisshun(x)==219:
        out.append('二百二十日 ')


def easter(year, month, day, out):
    """イースター (西方教会・グレゴリオ暦)。python-dateutil で計算。"""
    e = _easter_date(year)
    if month == e.month and day == e.day:
        out.append("イースター ")


def shukujitsu(year, month, i, out):
    """国民の祝日・振替休日・国民の休日。jpholiday (内閣府の祝日法に基づく) を使う。
    振替休日は jpholiday が「元日 振替休日」のように返すので、C 版と同じく「振替休日」だけを表示する。"""
    name = jpholiday.is_holiday_name(datetime(year, month, i).date())
    if name:
        out.append(("振替休日" if name.endswith("振替休日") else name) + " ")


def kyuuseicalc(D):
    """九星 (一白〜九紫) の添字。"""
    x = (D - 32400 + DELTA_T) / YEAR_SEC
    etonum = c_int(math.fmod((D + 43200) / 86400 - 6, 60))
    if etonum < 0:
        etonum = etonum + 60
    before = c_int(math.fmod(etonum + 30, 60))
    xs = []
    x = x - before / 365.25
    xs.append(x)
    for _ in range(4):
        x = x - 60 / 365.25
        xs.append(x)
    x = (D - 32400 + DELTA_T) / YEAR_SEC
    after = c_int(60 - math.fmod(etonum + 30, 60))
    x = x + after / 365.25
    xs.append(x)
    for _ in range(4):
        x = x + 60 / 365.25
        xs.append(x)
    lam = np.fmod(ramda_sun(np.array(xs)) + 90, 180)         # 10 点を 1 回で計算
    ramda_b1, ramda_b2, ramda_b3, ramda_b4, ramda_b5 = (float(v) for v in lam[:5])
    ramda_a1, ramda_a2, ramda_a3, ramda_a4, ramda_a5 = (float(v) for v in lam[5:])

    check_a = 0
    check_b = 0
    switchday_a = switchday_b = kyuuseinum = None      # C 版では未初期化。通常の暦では必ず代入される
    if ramda_b1 > ramda_a1:
        if etonum < 30:
            switchday_b = before - 30
            check_b = 1
        if etonum >= 30:
            switchday_a = 30 - before
            check_a = 1
    if ramda_b2 > ramda_b1 and check_b == 0:
        switchday_b = before + 30
        check_b = 1
    if ramda_b3 > ramda_b2 and check_b == 0:
        switchday_b = before + 90
        check_b = 1
    if ramda_b4 > ramda_b3 and check_b == 0:
        switchday_b = before + 150
        check_b = 1
    if ramda_b5 > ramda_b4 and check_b == 0:
        switchday_b = before + 210
        check_b = 1
    if ramda_a1 > ramda_a2 and check_a == 0:
        switchday_a = 90 - before
        check_a = 1
    if ramda_a2 > ramda_a3 and check_a == 0:
        switchday_a = 150 - before
        check_a = 1
    if ramda_a3 > ramda_a4 and check_a == 0:
        switchday_a = 210 - before
        check_a = 1
    if ramda_a4 > ramda_a5 and check_a == 0:
        switchday_a = 270 - before
        check_a = 1
    x = (D - 32400 + DELTA_T) / YEAR_SEC
    x = x + (c_int((switchday_a - switchday_b) / 2)) / 365.25     # 整数どうしの割り算 (0 方向に切り捨て)
    ramda_s = ramda_sun(x)
    seasonswitch = None
    if 90 < ramda_s < 270:
        seasonswitch = 0
    if ramda_s < 90 or ramda_s > 270:
        seasonswitch = 1
    switchday = switchday_a + switchday_b
    if switchday == 180 or (switchday == 240 and switchday_b < 210):
        if seasonswitch == 1:
            kyuuseinum = c_int(math.fmod(switchday_b, 9))
        if seasonswitch == 0:
            kyuuseinum = c_int(8 - math.fmod(switchday_b, 9))
    elif switchday == 240 and switchday_b >= 210:
        if seasonswitch == 1:
            kyuuseinum = c_int(8 - math.fmod(switchday_b + 3, 9))
        if seasonswitch == 0:
            kyuuseinum = c_int(math.fmod(switchday_b + 3, 9))
    return kyuuseinum


# ====================================================================
# 3. 1 日ぶんの全要素 (天文 + 暦) を 1 行にまとめる
# ====================================================================
COLUMNS = [
    "日付", "年", "月", "日", "曜",
    # --- 太陽・月の位置 (その日の 0h UT = 日本時間 9:00) ---
    "太陽黄経", "太陽距離(au)", "月黄経", "月黄緯", "月距離(km)", "位相角", "輝面比(%)",
    "太陽赤経", "太陽赤緯", "月赤経", "月赤緯",
    "月齢(9時)", "月齢(21時)",
    # --- 出入り (日本時間) ---
    "日出", "日没", "月出", "月没",
    # --- 惑星 (地心の黄経と赤経・赤緯) ---
    "水星黄経", "金星黄経", "火星黄経", "木星黄経", "土星黄経",
    "水星赤経", "水星赤緯", "金星赤経", "金星赤緯", "火星赤経", "火星赤緯",
    "木星赤経", "木星赤緯", "土星赤経", "土星赤緯",
    # --- 月暦 ---
    "月星座", "潮汐危険度",
    # --- 暦 ---
    "旧暦月", "旧暦日", "閏月", "六曜", "九星", "干支", "十二直", "二十八宿",
    "天文イベント", "暦注等",
]


def _hhmm(v):
    """時刻(日に対する小数) -> 'HH:MM' (分は四捨五入)。その日の中に無ければ '--:--'。"""
    if not (0 < v < 1):
        return "--:--"
    h, mi = _hm(v)
    return "%02d:%02d" % (h, mi)


def _radec_cols(alpha, delta):
    """赤経 'HHhMM.Mm' (分は小数 1 桁) と赤緯 '±DD°MM’' (分は切り捨て)。"""
    p1 = c_int(alpha / 15)
    p2 = (alpha - 15 * p1) * 4.0
    p3 = c_int(delta / 1)
    p4 = c_int(abs(delta - p3) * 60)
    sign = "-" if delta < 0 else "+"
    return "%02dh%04.1fm" % (p1, p2), "%s%02d°%02d’" % (sign, abs(p3), p4)


def _tide_risk(grid):
    """潮汐 (起潮力) の 1 日の最大値から決める「危険度」0〜10。"""
    G = 6.67428e-11
    M_s = 1.988e+30
    M_m = 7.346e+22
    R = 6378137
    g = 9.80665
    AU = 1.495978707e+11
    nmin = 24 * 60
    x = grid["x"][1:-1][:nmin]
    sun = geocentric_altitude(grid["s_ra"][:nmin], grid["s_dec"][:nmin], x)
    moon = geocentric_altitude(grid["m_ra"][:nmin], grid["m_dec"][:nmin], x)
    F = ((G * R * R) / (2 * g)
         * (M_s / np.power((grid["s_dist"][:nmin] * AU), 3) * (3 * np.sin(K * sun) * np.sin(K * sun) - 1)
            + M_m / np.power((grid["m_dist"][1:1 + nmin] * 1000), 3) * (3 * np.sin(K * moon) * np.sin(K * moon) - 1))
         * 100)
    return int(min(10, max(0.0, float(np.max(F))) / 5))


def _scan_events(grid):
    """1 日 (JST 0:00〜24:00) を 1 分刻みで走査して、朔望・節気・入梅・半夏生・土用の入り・
    月の最近/最遠の時刻を 'HH:MM名前' のリストで返す。"""
    n = 60 * 24 + 1
    ramda_s = grid["s_lon"]
    isou = grid["m_lon"][1:n + 1] - ramda_s
    isou = np.where(isou < 0, isou + 360, isou)
    found = []
    t, st = _last_change(isou, 90)
    if t != -1:
        found.append((t, SAKUBOU[st]))
    t, st = _last_change(ramda_s, 15)
    if t != -1:
        found.append((t, SEKKI[st]))
    t, st = _last_change(ramda_s, 20)
    if t != -1 and st in (4, 5):
        found.append((t, "入梅" if st == 4 else "半夏生"))
    t, _ = _last_change(ramda_s, 90, 27, min_state=0)
    if t != -1:
        found.append((t, "土用の入り"))
    r1, r2, r3 = grid["m_dist"][0:n], grid["m_dist"][1:n + 1], grid["m_dist"][2:n + 2]
    a_ = (r2 < r1) & (r1 < r3)
    b_ = (r2 < r3) & (r3 < r1)
    c_ = (r2 > r1) & (r1 > r3)
    d_ = (r2 > r3) & (r3 > r1)
    hit = (a_ | b_ | c_ | d_)[:60 * 24]          # その日の 0:00〜23:59 だけ (24:00 は翌日の 0:00 として扱う)
    if hit.any():
        j = int(np.nonzero(hit)[0][-1])
        dtime = j - 1 if (a_[j] or c_[j]) else j
        found.append((dtime, "月が最近" if (a_[j] or b_[j]) else "月が最遠"))
    return ["%02d:%02d%s" % (tm // 60, tm % 60, name) for tm, name in found]


def day_record(y, m, d):
    """指定した 1 日の全要素を {列名: 値} で返す。"""
    t = datetime(y, m, d, 0, 0, 0)
    D = (t - EPOCH).total_seconds()                  # difftime(t, s)
    x0 = (D + DELTA_T) / YEAR_SEC                    # その日の 0h UT (日本時間 9:00)
    grid = _day_grid(D / YEAR_SEC)                   # 1 分刻みの太陽・月 (朔望・節気・潮汐に使う)
    youbinum = (t.weekday() + 1) % 7                 # 日曜 = 0

    # --- 太陽・月 ---
    lon_s, _, r_s, ra_s, dec_s = (float(v) for v in _ecl_radec(_SUN, x0, "au"))
    lon_m, lat_m, r_m, ra_m, dec_m = (float(v) for v in _ecl_radec(_MOON, x0, "km"))
    isou = lon_m - lon_s
    if isou < 0:
        isou = isou + 360
    kimenhi = (1 - math.cos(K * isou)) * 100 / 2
    g9 = geturei(x0)
    g21 = geturei((D + DELTA_T + 43200) / YEAR_SEC)

    # --- 出入り ---
    xf = _x_from_diff(D)
    sr, ss = sunrizeset(0.25, xf, 0), sunrizeset(0.75, xf, 1)
    mr, ms = moonrizeset(0.5, xf, 0), moonrizeset(0.5, xf, 1)

    # --- 惑星 ---
    pl = {}
    for code in ("me", "ve", "ma", "ju", "sa"):
        lon, _, _, ra, dec = _ecl_radec(_PLANETS[code], x0, "au")
        pl[code] = (float(lon), _radec_cols(float(ra), float(dec)))

    # --- 旧暦 ---
    x = (D + DELTA_T + 54000) / YEAR_SEC
    g = geturei(x)
    yy = x - g / 365.25
    h = math.ceil(g) - g
    x = yy - (h / 365.25)
    last = c_int(math.floor(ramda_sun(x) / 30))
    kyuurekid = c_int(math.floor(g + 1))
    x = yy + 30 / 365.25
    g = geturei(x)
    if h < g:
        x = x - (1 + h) / 365.25
    else:
        x = x - (h) / 365.25
    nxt = c_int(math.floor(ramda_sun(x) / 30))
    kyuurekim = c_int(12 - math.fmod((22 - nxt), 12))
    leap = (last == nxt)                              # その日が閏月か

    setsukiri = c_int(math.fmod((math.floor((ramda_sun((D + DELTA_T + 54000) / YEAR_SEC) + 15) / 30) + 1), 12) + 1)
    rokuyounum = c_int(math.fmod((kyuurekim + kyuurekid), 6))
    kyuuseinum = kyuuseicalc(D)
    etonum = c_int(math.fmod(((D + 43200) / 86400 - 6), 60))
    if etonum < 0:
        etonum = etonum + 60
    shukunum = c_int(math.fmod(((D + 43200) / 86400 - 12), 28))
    if shukunum < 0:
        shukunum = shukunum + 28
    chokunum = c_int(math.fmod((etonum - setsukiri + 23), 12))

    # --- 暦注 (祝日・行事・雑節・選日) ---
    out = []
    shukujitsu(y, m, d, out)
    x = (D + DELTA_T + 54000) / YEAR_SEC
    zassetu(x, out)
    easter(y, m, d, out)
    nenchuugyouji(m, d, youbinum, etonum, out)
    kyuurekigyouji(kyuurekim, kyuurekid, leap, out)
    higan(x, etonum, out)
    senbi(etonum, setsukiri, kyuurekim, kyuurekid, out)

    rec = {
        "日付": "%04d-%02d-%02d" % (y, m, d), "年": y, "月": m, "日": d, "曜": YOUBI[youbinum],
        "太陽黄経": round(lon_s, 3), "太陽距離(au)": round(r_s, 6), "月黄経": round(lon_m, 3),
        "月黄緯": round(lat_m, 4), "月距離(km)": int("%.0f" % r_m), "位相角": round(isou, 3),
        "輝面比(%)": round(kimenhi, 2),
        "太陽赤経": _radec_cols(ra_s, dec_s)[0], "太陽赤緯": _radec_cols(ra_s, dec_s)[1],
        "月赤経": _radec_cols(ra_m, dec_m)[0], "月赤緯": _radec_cols(ra_m, dec_m)[1],
        "月齢(9時)": round(g9, 1), "月齢(21時)": round(g21, 1),
        "日出": _hhmm(sr), "日没": _hhmm(ss), "月出": _hhmm(mr), "月没": _hhmm(ms),
        "月星座": SEIZA[int(ramda_moon(D / YEAR_SEC + 0.125 / 365.25) / 30)],
        "潮汐危険度": _tide_risk(grid),
        "旧暦月": kyuurekim, "旧暦日": kyuurekid, "閏月": 1 if leap else 0,
        "六曜": ROKUYOU[rokuyounum], "九星": KYUUSEI[kyuuseinum], "干支": ETO[etonum],
        "十二直": CHOKU[chokunum].strip(), "二十八宿": SHUKU[shukunum],
        "天文イベント": " ".join(_scan_events(grid)),
        "暦注等": " ".join(s.strip() for s in out),
    }
    for code, jp in (("me", "水星"), ("ve", "金星"), ("ma", "火星"), ("ju", "木星"), ("sa", "土星")):
        rec[jp + "黄経"] = round(pl[code][0], 3)
        rec[jp + "赤経"], rec[jp + "赤緯"] = pl[code][1]
    return rec


# ====================================================================
# 4. 2 つのモード
# ====================================================================
def _check_year(year):
    if not (1988 < year < 2033):
        raise ValueError("対応範囲は 1989〜2032 年です (C 版と同じ制限): %s" % year)


def _to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v).strip(), "%Y-%m-%d").date()


def calc_dates(dates):
    """モード 1: 日付のリスト (['2026-11-26', ...] または date) を計算して DataFrame を返す。1 日あたり約 0.4 秒。"""
    rows = []
    for v in dates:
        dd = _to_date(v)
        _check_year(dd.year)
        rows.append(day_record(dd.year, dd.month, dd.day))
    return pd.DataFrame(rows, columns=COLUMNS)


def calc_year(year, progress=True):
    """モード 2: 1 年分 (1/1〜12/31) を計算して DataFrame を返す。2〜3 分。"""
    _check_year(year)
    rows = []
    d = date(year, 1, 1)
    while d.year == year:
        rows.append(day_record(d.year, d.month, d.day))
        d = d + timedelta(days=1)
        if progress and d.day == 1:
            print("  %d 年 %d 月まで計算済み" % (year, (d - timedelta(days=1)).month), flush=True)
    return pd.DataFrame(rows, columns=COLUMNS)


def save_csv(df, path):
    """CSV に保存 (UTF-8 BOM 付き: Excel でも文字化けしない。pandas でもそのまま読める)。"""
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print("保存しました:", path, "(%d 行 x %d 列)" % df.shape)
    return path


# ====================================================================
# 5. 実行 (設定ブロックの MODE に従う)
# ====================================================================
def run():
    if MODE == "dates":
        df = calc_dates(DATES)
        path = CSV_PATH or "koyomi_dates.csv"
    elif MODE == "year":
        df = calc_year(YEAR)
        path = CSV_PATH or "koyomi_%d.csv" % YEAR
    else:
        raise ValueError('MODE は "dates" か "year" にしてください: %r' % (MODE,))
    save_csv(df, path)
    return df


if __name__ == "__main__":
    df = run()
