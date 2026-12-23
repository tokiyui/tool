# Google Colab用：MADIS ACARS取得・羽田100km抽出・時間鉛直断面図
!pip -q install netCDF4 scipy pandas matplotlib requests tqdm

import os, gzip, io, time, warnings, requests
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from netCDF4 import Dataset, num2date, chartostring
from scipy.interpolate import griddata
from scipy.spatial import cKDTree
from scipy.ndimage import gaussian_filter
from tqdm.auto import tqdm
from datetime import timedelta

# ==================== 設定 ====================
START_TIME = "2026-12-19 12:00"  # UTC
END_TIME   = "2026-12-21 00:00"  # UTC（この時刻は含まない）
HANEDA_LAT = 35.5494
HANEDA_LON = 139.7798
RADIUS_KM = 100
MIN_ALTITUDE = 0
MAX_ALTITUDE = 6000
ALT_INTERVAL_M = 10
TIME_INTERVAL_MIN = 10
SMOOTH_SIGMA_TIME = 3.0       # 10分格子で標準偏差30分
SMOOTH_SIGMA_ALT = 1.0        # 10m格子で標準偏差10m
SMOOTH_TRUNCATE = 2.0         # 時間方向は約±60分、高度方向は約±20m
TIME_SCALE_MIN = 60.0
ALT_SCALE_M = 500.0
CHUNK_HOURS = 24
OUTPUT_DIR = "/content/haneda_acars_output"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_CSV = os.path.join(OUTPUT_DIR, "haneda_acars_100km.csv")
OUTPUT_CSV_6000 = os.path.join(OUTPUT_DIR, "haneda_acars_0_6000m.csv")
OUTPUT_GRID = os.path.join(OUTPUT_DIR, "haneda_temperature_grid.npy")
OUTPUT_PLOT = os.path.join(OUTPUT_DIR, "haneda_time_vertical_temperature.png")
OUTPUT_NPZ = os.path.join(OUTPUT_DIR, "haneda_temperature_grid_metadata.npz")

# ==================== 日時設定 ====================
start = pd.Timestamp(START_TIME, tz="UTC")
end = pd.Timestamp(END_TIME, tz="UTC")
if end <= start:
    raise ValueError("END_TIMEはSTART_TIMEより後にしてください。")
time_grid = pd.date_range(start=start, end=end, freq=f"{TIME_INTERVAL_MIN}min", inclusive="left")
if len(time_grid) < 2:
    raise ValueError("指定期間が短すぎます。")
alt_grid = np.arange(MIN_ALTITUDE, MAX_ALTITUDE + ALT_INTERVAL_M, ALT_INTERVAL_M, dtype=np.float32)
time_min_grid = ((time_grid - start).total_seconds() / 60.0).to_numpy(dtype=np.float64)
print(f"期間 UTC: {start} ～ {end}")
print(f"時間格子: {len(time_grid)}点、{TIME_INTERVAL_MIN}分間隔")
print(f"高度格子: {len(alt_grid)}点、{ALT_INTERVAL_M}m間隔")

# ==================== MADISダウンロード ====================
BASE_URLS = [
    "https://madis-data.ncep.noaa.gov/madisPublic/data/archive",
    "https://madis-data.ncep.noaa.gov/madisPublic1/data/archive"
]
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0"})
def download_hourly_file(hour_dt):
    filename = f"{hour_dt:%Y%m%d_%H}00.gz"
    path = f"{hour_dt:%Y/%m/%d}/point/acars/netcdf/{filename}"
    for base in BASE_URLS:
        url = f"{base}/{path}"
        try:
            r = session.get(url, timeout=90)
            if r.status_code == 200 and len(r.content) > 100:
                return r.content
        except requests.RequestException:
            pass
    return None

# ==================== NetCDF読み込み補助 ====================
def find_var(ds, names):
    lower = {name.lower(): name for name in ds.variables.keys()}
    for name in names:
        if name.lower() in lower:
            return ds.variables[lower[name.lower()]]
    return None

def get_flat(var):
    a = np.ma.asarray(var[:])
    a = np.ma.filled(a, np.nan)
    return np.asarray(a).reshape(-1)

def decode_time_var(var):
    raw = np.ma.asarray(var[:])
    if raw.dtype.kind in ("S", "U"):
        try:
            if raw.ndim > 1:
                raw = chartostring(raw)
            return pd.to_datetime(np.asarray(raw).reshape(-1).astype(str), utc=True, errors="coerce")
        except Exception:
            pass
    values = np.asarray(np.ma.filled(raw, np.nan)).reshape(-1)
    units = getattr(var, "units", "")
    calendar = getattr(var, "calendar", "standard")
    if units and "since" in str(units).lower():
        try:
            dates = num2date(values, units=units, calendar=calendar, only_use_cftime_datetimes=False, only_use_python_datetimes=True)
            return pd.to_datetime(np.asarray(dates).reshape(-1), utc=True, errors="coerce")
        except Exception:
            pass
    finite = values[np.isfinite(values)]
    if len(finite) and np.nanmedian(np.abs(finite)) > 1e8:
        return pd.to_datetime(values, unit="s", utc=True, errors="coerce")
    raise ValueError(f"timeObsの時刻単位を判定できません。units={units!r}")

def convert_temperature(values, var):
    units = str(getattr(var, "units", "")).lower().replace(" ", "")
    values = np.asarray(values, dtype=float)
    if "kelvin" in units or units in ("k", "degk"):
        values = values - 273.15
    elif not units:
        med = np.nanmedian(values) if np.isfinite(values).any() else np.nan
        if np.isfinite(med) and med > 100:
            values = values - 273.15
    return values

def convert_altitude(values, var):
    units = str(getattr(var, "units", "")).lower().replace(" ", "")
    values = np.asarray(values, dtype=float)
    if any(x in units for x in ("feet", "foot", "ft")):
        values = values * 0.3048
    elif "km" in units and "m" in units:
        values = values * 1000.0
    elif not units:
        med = np.nanmedian(values) if np.isfinite(values).any() else np.nan
        if np.isfinite(med) and med < 20:
            values = values * 1000.0
    return values

def parse_netcdf_gzip(gz_bytes):
    raw = gzip.decompress(gz_bytes)
    with Dataset("inmemory.nc", mode="r", memory=raw) as ds:
        lat_var = find_var(ds, ["latitude", "lat"])
        lon_var = find_var(ds, ["longitude", "lon"])
        temp_var = find_var(ds, ["temperature", "temp", "airTemperature"])
        alt_var = find_var(ds, ["altitude", "baroAltitude", "GPSaltitude", "indAltitude"])
        time_var = find_var(ds, ["timeObs", "observationTime", "time"])
        missing = [name for name, var in [("latitude", lat_var), ("longitude", lon_var), ("temperature", temp_var), ("altitude", alt_var), ("timeObs", time_var)] if var is None]
        if missing:
            raise ValueError("必要な変数がありません: " + ", ".join(missing))
        lat = get_flat(lat_var)
        lon = get_flat(lon_var)
        temp = convert_temperature(get_flat(temp_var), temp_var)
        alt = convert_altitude(get_flat(alt_var), alt_var)
        obs_time = decode_time_var(time_var)
        n = min(len(lat), len(lon), len(temp), len(alt), len(obs_time))
        if n == 0:
            return pd.DataFrame()
        df = pd.DataFrame({
            "time": pd.to_datetime(obs_time[:n], utc=True),
            "latitude": lat[:n],
            "longitude": lon[:n],
            "temperature_C": temp[:n],
            "altitude_m": alt[:n]
        })
        df = df.replace([np.inf, -np.inf], np.nan).dropna()
        return df

# ==================== 観測データ取得 ====================
first_hour = start.floor("h")
last_hour = (end - pd.Timedelta(nanoseconds=1)).floor("h")
hours = pd.date_range(first_hour, last_hour, freq="h")
all_frames = []
downloaded = 0
missing_files = []
parse_errors = []
for hour_dt in tqdm(hours, desc="MADIS ACARS取得"):
    gz = download_hourly_file(hour_dt)
    if gz is None:
        missing_files.append(hour_dt.strftime("%Y%m%d_%H00"))
        continue
    downloaded += 1
    try:
        df = parse_netcdf_gzip(gz)
        if not df.empty:
            df = df[(df["time"] >= start) & (df["time"] < end)]
            if not df.empty:
                all_frames.append(df)
    except Exception as e:
        parse_errors.append((hour_dt.strftime("%Y%m%d_%H00"), str(e)))
    time.sleep(0.05)

print(f"取得成功ファイル数: {downloaded}/{len(hours)}")
print(f"取得できなかったファイル数: {len(missing_files)}")
print(f"読み込みエラー数: {len(parse_errors)}")
if parse_errors:
    print("読み込みエラー例:", parse_errors[:5])
if not all_frames:
    raise RuntimeError("指定期間のACARSデータを取得できませんでした。日時・アーカイブの公開状況を確認してください。")

obs = pd.concat(all_frames, ignore_index=True)
obs = obs.drop_duplicates(subset=["time", "latitude", "longitude", "altitude_m", "temperature_C"])
print(f"取得観測数: {len(obs):,}")

# ==================== 羽田からの距離計算 ====================
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1 = np.radians(lat1)
    p2 = np.radians(lat2)
    dp = np.radians(lat2 - lat1)
    dl = np.radians(lon2 - lon1)
    a = np.sin(dp / 2.0)**2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2.0)**2
    return 2.0 * R * np.arcsin(np.sqrt(a))

obs["distance_km"] = haversine_km(obs["latitude"].to_numpy(), obs["longitude"].to_numpy(), HANEDA_LAT, HANEDA_LON)
obs = obs[obs["distance_km"] <= RADIUS_KM].copy()
obs = obs[(obs["time"] >= start) & (obs["time"] < end)]
obs = obs.sort_values("time").reset_index(drop=True)
if obs.empty:
    raise RuntimeError("羽田から半径100km以内に観測データがありません。")
obs.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
obs_6000 = obs[(obs["altitude_m"] >= MIN_ALTITUDE) & (obs["altitude_m"] <= MAX_ALTITUDE)].copy()
obs_6000.to_csv(OUTPUT_CSV_6000, index=False, encoding="utf-8-sig")
print(f"羽田100km以内: {len(obs):,}件")
print(f"高度0～6000m: {len(obs_6000):,}件")
if len(obs_6000) < 3:
    raise RuntimeError("高度0～6000mの観測が3件未満のため補間できません。")

# ==================== 補間用データ ====================
obs_interp = obs_6000.dropna(subset=["time", "altitude_m", "temperature_C"]).copy()
obs_interp["time_min"] = (obs_interp["time"] - start).dt.total_seconds() / 60.0
obs_interp = obs_interp[np.isfinite(obs_interp["time_min"]) & np.isfinite(obs_interp["altitude_m"]) & np.isfinite(obs_interp["temperature_C"])]
if len(obs_interp) < 3:
    raise RuntimeError("補間に利用できる観測データが不足しています。")
all_time_min = obs_interp["time_min"].to_numpy(dtype=np.float64)
all_alt = obs_interp["altitude_m"].to_numpy(dtype=np.float64)
all_temp = obs_interp["temperature_C"].to_numpy(dtype=np.float64)
all_points = np.column_stack([all_time_min / TIME_SCALE_MIN, all_alt / ALT_SCALE_M])
tree = cKDTree(all_points)

# ==================== 時間・高度格子への補間 ====================
nt = len(time_grid)
nz = len(alt_grid)
raw_path = os.path.join(OUTPUT_DIR, "raw_temperature_grid.npy")
raw_grid = np.lib.format.open_memmap(raw_path, mode="w+", dtype=np.float32, shape=(nt, nz))
raw_grid[:] = np.nan
chunk_size = max(1, int(CHUNK_HOURS * 60 / TIME_INTERVAL_MIN))
for i0 in tqdm(range(0, nt, chunk_size), desc="時空間補間"):
    i1 = min(nt, i0 + chunk_size)
    t0 = time_min_grid[i0]
    t1 = time_min_grid[i1 - 1]
    # 各チャンク前後3時間の観測を利用
    use = (all_time_min >= t0 - 180) & (all_time_min <= t1 + 180)
    if np.count_nonzero(use) < 3:
        continue
    p = all_points[use]
    v = all_temp[use]
    tg = time_min_grid[i0:i1]
    T, A = np.meshgrid(tg / TIME_SCALE_MIN, alt_grid / ALT_SCALE_M, indexing="ij")
    query = np.column_stack([T.ravel(), A.ravel()])
    try:
        linear = griddata(p, v, (T, A), method="linear")
    except Exception:
        linear = np.full(T.shape, np.nan, dtype=np.float64)
    # 線形補間の範囲外・欠損部分を最近傍で補う
    missing = ~np.isfinite(linear)
    if missing.any():
        local_tree = cKDTree(p)
        _, idx = local_tree.query(query[missing.ravel()], k=1)
        linear[missing] = v[idx]
    raw_grid[i0:i1, :] = linear.astype(np.float32)
raw_grid.flush()

# ==================== 時間・鉛直平滑化 ====================
# 配列軸は（時刻, 高度）。sigma=(時間, 高度)=(2,1)。
# NaNを単純な0として平滑化しないよう、データ有効率で重み付けする。
smooth_path = OUTPUT_GRID
smooth_grid = np.lib.format.open_memmap(smooth_path, mode="w+", dtype=np.float32, shape=(nt, nz))
pad = int(np.ceil(SMOOTH_SIGMA_TIME * SMOOTH_TRUNCATE))
for i0 in tqdm(range(0, nt, chunk_size), desc="時間・鉛直平滑化"):
    i1 = min(nt, i0 + chunk_size)
    j0 = max(0, i0 - pad)
    j1 = min(nt, i1 + pad)
    block = np.asarray(raw_grid[j0:j1, :], dtype=np.float64)
    valid = np.isfinite(block)
    values = np.where(valid, block, 0.0)
    weights = valid.astype(np.float64)
    numerator = gaussian_filter(values, sigma=(SMOOTH_SIGMA_TIME, SMOOTH_SIGMA_ALT), mode="nearest", truncate=SMOOTH_TRUNCATE)
    denominator = gaussian_filter(weights, sigma=(SMOOTH_SIGMA_TIME, SMOOTH_SIGMA_ALT), mode="nearest", truncate=SMOOTH_TRUNCATE)
    result = np.divide(numerator, denominator, out=np.full_like(numerator, np.nan), where=denominator > 1e-6)
    smooth_grid[i0:i1, :] = result[i0-j0:i1-j0, :].astype(np.float32)
smooth_grid.flush()
np.savez_compressed(OUTPUT_NPZ, time_utc=time_grid.astype(str).to_numpy(), altitude_m=alt_grid, temperature_C_shape=np.array([nt, nz], dtype=np.int32))
del raw_grid

# ==================== 時間鉛直断面図 ====================
print("断面図を作成しています...")
fig, ax = plt.subplots(figsize=(18, 8)) 
X = mdates.date2num(time_grid.to_pydatetime())
Z = alt_grid
G = np.asarray(smooth_grid)
cf = ax.contourf(X, Z, G.T, levels=np.arange(-18, 10, 3), cmap="coolwarm", extend="both", antialiased=False)
cs = ax.contour(X, Z, G.T, levels=np.arange(-18, 10, 1), colors="black", linewidths=0.45, alpha=0.7)
ax.clabel(cs, inline=True, fontsize=7, fmt="%d")
sc = ax.scatter(obs_6000["time"], obs_6000["altitude_m"], color="black", s=8, edgecolors="none", alpha=0.7)
cbar = fig.colorbar(cf, ax=ax, pad=0.02)
cbar.set_label("Temperature (°C)")
ax.set_ylim(MIN_ALTITUDE, MAX_ALTITUDE)
ax.set_xlim(X[0], X[-1])
ax.set_xlabel("Time (UTC)")
ax.set_ylabel("Altitude (m)")
ax.set_title(f"ACARS Temperature Time-Height Cross Section\nHaneda radius {RADIUS_KM} km | {start:%Y-%m-%d %H:%M} – {end:%Y-%m-%d %H:%M} UTC")
ax.xaxis_date()
ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d\n%H:%M", tz=mdates.UTC))
ax.grid(True, alpha=0.2)
fig.tight_layout()
fig.savefig(OUTPUT_PLOT, dpi=200, bbox_inches="tight")
plt.show()

print("\n========== 出力ファイル ==========")
print("観測CSV:", OUTPUT_CSV)
print("0～6000m CSV:", OUTPUT_CSV_6000)
print("補間・平滑化格子 NPY:", OUTPUT_GRID)
print("格子メタデータ NPZ:", OUTPUT_NPZ)
print("時間鉛直断面図 PNG:", OUTPUT_PLOT)
print(f"\n格子サイズ: {nt:,}時刻 × {nz:,}高度")
print(f"平滑化: 時間sigma={SMOOTH_SIGMA_TIME}（約±{pad*TIME_INTERVAL_MIN}分）、高度sigma={SMOOTH_SIGMA_ALT}（約±{SMOOTH_SIGMA_ALT*SMOOTH_TRUNCATE*ALT_INTERVAL_M:.0f}m）")
