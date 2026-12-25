#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
koyomi.py (Google Colab 用)
===============================
使い方: 下の「設定」ブロック (MODE / DATES / YEAR / CSV_PATH) を書き換えて、プログラムを実行するだけです。
コマンドライン引数や入力 (input) は使いません。
  MODE = "dates" : DATES に書いた日付のリストを計算
  MODE = "year"  : YEAR に書いた年の 1/1〜12/31 を計算
結果は暦CSVと追加天文現象CSVに保存され、暦DataFrameも df に入ります。
列の一覧は COLUMNS を参照 (太陽・月の位置、月齢、出入り、惑星、月星座、潮汐危険度、旧暦、六曜、九星、
干支、十二直、二十八宿、朔望・節気・雑節・月の近遠、祝日・行事・暦注)。

【事前準備】Google Colab では必要に応じて次を実行してください:
  !pip install numpy pandas scipy skyfield skyfield-data jpholiday python-dateutil

【計算・判定に使っているライブラリ】
  天体の位置・距離・出没・朔望・節気 : skyfield + JPL DE421 (1900〜2050 年)。見かけの地心位置、日付の分点。
      日出入・月出入は、観測地 (東経139.7° / 北緯35.7°) で天体の上端が地平線に接し大気差 34′ になる時刻
      (月は視差込み) を、その日の JST 0:00〜24:00 の中で求めます。
      潮汐の危険度は、地心の高度 (見かけのグリニッジ恒星時から算出) と太陽・月の距離から求めます。
  国民の祝日・振替休日・国民の休日 : jpholiday
  イースター                         : python-dateutil
  曜日                               : datetime
  暦計算の対応年は 1989〜2032 年。追加天文現象の計算は 1995〜2032 年。

【列の意味】
  太陽・月の位置・輝面比・月齢(9時) は、その日の 0h UT (日本時間 9:00) の値。月齢(21時) は同じ日の 21:00 JST。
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
import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

import jpholiday
import numpy as np
import pandas as pd
from dateutil.easter import easter as _easter_date
from scipy.optimize import brentq
from skyfield.api import load, wgs84, Star
from skyfield import almanac, eclipselib
from skyfield.framelib import ecliptic_J2000_frame
from skyfield.magnitudelib import planetary_magnitude
from skyfield.searchlib import find_discrete, find_maxima, find_minima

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

CSV_PATH = None         # 暦CSV保存先。None なら自動設定
EVENTS_ENABLED = True   # 追加天文現象も計算する
EVENTS_CSV_PATH = None  # 現象一覧CSV保存先。None なら自動設定
USE_ONLINE = True       # 彗星の近日点・4大小惑星の合/衝を JPL から取得
USE_HIPPARCOS = False   # True: 暗い恒星の星食も計算 (星表をダウンロード。時間がかかる)
HIP_LIMIT = 5.0         # USE_HIPPARCOS の限界等級
SUPERMOON_KM = 361000  # この距離未満の満月をスーパームーンとする
MOONX_COLONG = 358.0    # 月面Xが見える月面余経度 [度]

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
# 追加天文現象計算 (koyomi_events.py の計算処理)
# ====================================================================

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

def calc_events(y0, y1):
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

# ====================================================================
# 5. 実行 (設定ブロックの MODE に従う)
# ====================================================================
def _empty_events():
    return pd.DataFrame(columns=["日付", "時刻", "分類", "現象"])


def _event_year_range(years):
    """追加天文現象プログラムの対応範囲 (1995〜2032) と重なる年だけを返す。"""
    valid = [int(y) for y in years if 1995 <= int(y) <= 2032]
    return (min(valid), max(valid)) if valid else None


def _empty_events():
    return pd.DataFrame(columns=["日付", "時刻", "分類", "現象"])


def _event_year_range(years):
    """追加天文現象プログラムの対応範囲 (1995〜2032) と重なる年だけを返す。"""
    valid = [int(y) for y in years if 1995 <= int(y) <= 2032]
    return (min(valid), max(valid)) if valid else None


def run():
    """設定に従って暦CSVと追加天文現象CSVを作成し、暦DataFrameを返す。"""
    if MODE == "dates":
        df = calc_dates(DATES)
        dates = {_to_date(v).isoformat() for v in DATES}
        years = sorted({_to_date(v).year for v in DATES})
        default_path = "koyomi_dates.csv"
        event_suffix = ("_%d_%d" % (min(years), max(years))) if years else "_dates"
    elif MODE == "year":
        df = calc_year(YEAR)
        dates = set(df["日付"].tolist())
        years = [YEAR]
        default_path = "koyomi_%d.csv" % YEAR
        event_suffix = "_%d_%d" % (YEAR, YEAR)
    else:
        raise ValueError('MODE は "dates" か "year" にしてください: %r' % (MODE,))

    events = _empty_events()
    yrange = _event_year_range(years)
    if EVENTS_ENABLED and yrange is not None:
        y0, y1 = yrange
        events = calc_events(y0, y1)
        events = events[events["日付"].isin(dates)].copy()
        events = events.sort_values(["日付", "時刻"]).reset_index(drop=True)
    elif EVENTS_ENABLED and years:
        print("追加天文現象は 1995〜2032 年が対応範囲のため、この対象日では計算しません。")

    merged = add_to_koyomi(df, events)
    path = CSV_PATH or default_path
    save_csv(merged, path)

    if EVENTS_ENABLED:
        event_path = EVENTS_CSV_PATH or ("astro_events%s.csv" % event_suffix)
        events.to_csv(event_path, index=False, encoding="utf-8-sig")
        print("追加天文現象を保存しました:", event_path, "(%d 件)" % len(events))
    return merged


if __name__ == "__main__":
    df = run()
