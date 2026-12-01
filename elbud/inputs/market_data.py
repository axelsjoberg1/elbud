"""Riktig svensk elmarknadsdata (utan API-nyckel):
1. Faktiska Day-Ahead-spotpriser i SE1–SE4 via elprisetjustnu.se (Nord Pool-utfall).
2. Faktiska realtids-obalanspriser i SE1–SE4 via eSett Open Data API (Svenska kraftnät/Norden).
"""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo
import requests

from elbud.inputs.weather import HourlyZoneWeather, fetch_swedish_weather_for_date

STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")

# EIC-koder för Sveriges fyra elområden i eSett Open Data / ENTSO-E
ESETT_MBA_CODES: Dict[str, str] = {
    "SE1": "10Y1001A1001A44P",
    "SE2": "10Y1001A1001A45N",
    "SE3": "10Y1001A1001A46L",
    "SE4": "10Y1001A1001A47J",
}


@dataclass
class HourlyImbalanceSeries:
    """Faktiska timvisa obalanspriser (EUR/MWh) från eSett Open Data."""

    zone: str
    imbalance_price_eur: List[Optional[float]]  # Single price (imblSalesPrice)
    up_reg_price_eur: List[Optional[float]]
    down_reg_price_eur: List[Optional[float]]
    main_direction: List[float]                 # >0 uppreglering, <0 nedreglering, 0 balans


@dataclass
class RealDayDataset:
    """Samlat verkligt dataset för ett svenskt dygn (24 timmar i svensk lokaltid)."""

    target_date: str
    source_note: str
    weather: Dict[str, HourlyZoneWeather]
    actual_spot_eur: Dict[str, List[Optional[float]]]       # SE1..SE4 -> 24 timpriser EUR/MWh
    actual_imbalance: Dict[str, HourlyImbalanceSeries]      # SE1..SE4 -> 24 timmar eSett


def _fetch_spot_zone(target_date: date, zone: str, timeout: int) -> List[Optional[float]]:
    url = (
        f"https://www.elprisetjustnu.se/api/v1/prices/"
        f"{target_date.year}/{target_date.month:02d}-{target_date.day:02d}_{zone}.json"
    )
    hourly_buckets: Dict[int, List[float]] = defaultdict(list)
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.ok:
            for row in resp.json():
                ts_str = row.get("time_start", "")
                eur_kwh = row.get("EUR_per_kWh")
                if ts_str and eur_kwh is not None:
                    dt = datetime.fromisoformat(ts_str).astimezone(STOCKHOLM_TZ)
                    hourly_buckets[dt.hour].append(float(eur_kwh) * 1000.0)
    except requests.RequestException:
        pass

    return [
        round(sum(hourly_buckets[h]) / len(hourly_buckets[h]), 2) if hourly_buckets.get(h) else None
        for h in range(24)
    ]


def fetch_actual_spot_prices(target_date: date, timeout: int = 8) -> Dict[str, List[Optional[float]]]:
    """Hämtar faktiska Nord Pool Day-Ahead-priser (EUR/MWh) för SE1–SE4 parallellt via elprisetjustnu.se."""
    zones = ("SE1", "SE2", "SE3", "SE4")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {z: pool.submit(_fetch_spot_zone, target_date, z, timeout) for z in zones}
        return {z: futs[z].result() for z in zones}


def _fetch_imbalance_zone(
    target_date: date, zone: str, mba_code: str, start_utc: str, end_utc: str, timeout: int
) -> HourlyImbalanceSeries:
    url = "https://api.opendata.esett.com/EXP14/Prices"
    imb_b: Dict[int, List[float]] = defaultdict(list)
    up_b: Dict[int, List[float]] = defaultdict(list)
    down_b: Dict[int, List[float]] = defaultdict(list)
    dir_b: Dict[int, List[float]] = defaultdict(list)

    try:
        resp = requests.get(url, params={"mba": mba_code, "start": start_utc, "end": end_utc}, timeout=timeout)
        if resp.ok:
            for row in resp.json():
                ts_utc_str = row.get("timestampUTC")
                if not ts_utc_str:
                    continue
                dt_utc = datetime.fromisoformat(ts_utc_str.replace("Z", "+00:00"))
                dt_local = dt_utc.astimezone(STOCKHOLM_TZ)
                if dt_local.date() != target_date:
                    continue
                h = dt_local.hour
                if row.get("imblSalesPrice") is not None:
                    imb_b[h].append(float(row["imblSalesPrice"]))
                if row.get("upRegPrice") is not None:
                    up_b[h].append(float(row["upRegPrice"]))
                if row.get("downRegPrice") is not None:
                    down_b[h].append(float(row["downRegPrice"]))
                if row.get("mainDirRegPowerPerMBA") is not None:
                    dir_b[h].append(float(row["mainDirRegPowerPerMBA"]))
    except requests.RequestException:
        pass

    def avg_or_none(buckets: Dict[int, List[float]], h: int) -> Optional[float]:
        vals = buckets.get(h)
        return round(sum(vals) / len(vals), 2) if vals else None

    return HourlyImbalanceSeries(
        zone=zone,
        imbalance_price_eur=[avg_or_none(imb_b, h) for h in range(24)],
        up_reg_price_eur=[avg_or_none(up_b, h) for h in range(24)],
        down_reg_price_eur=[avg_or_none(down_b, h) for h in range(24)],
        main_direction=[round(sum(dir_b[h]) / len(dir_b[h]), 2) if dir_b.get(h) else 0.0 for h in range(24)],
    )


def fetch_actual_imbalance_prices(target_date: date, timeout: int = 10) -> Dict[str, HourlyImbalanceSeries]:
    """Hämtar faktiska realtids-obalanspriser (EUR/MWh) parallellt från eSett Open Data API för SE1–SE4."""
    local_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, tzinfo=STOCKHOLM_TZ)
    local_end = local_start + timedelta(days=1)
    start_utc = local_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end_utc = (local_end - timedelta(seconds=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            z: pool.submit(_fetch_imbalance_zone, target_date, z, mba, start_utc, end_utc, timeout)
            for z, mba in ESETT_MBA_CODES.items()
        }
        return {z: futs[z].result() for z in ESETT_MBA_CODES}


def fetch_real_swedish_day(target_date: date) -> RealDayDataset:
    """Hämtar ett komplett svenskt dygn parallellt: Open-Meteo väder + riktiga Spotpriser + riktiga eSett obalanspriser."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_weather = pool.submit(fetch_swedish_weather_for_date, target_date)
        f_spot = pool.submit(fetch_actual_spot_prices, target_date)
        f_imb = pool.submit(fetch_actual_imbalance_prices, target_date)
        weather = f_weather.result()
        spot = f_spot.result()
        imbalance = f_imb.result()

    has_spot = any(v is not None for v in spot["SE3"])
    has_imb = any(v is not None for v in imbalance["SE3"].imbalance_price_eur)
    sources = ["Open-Meteo (Väder)"]
    if has_spot:
        sources.append("elprisetjustnu.se (Nord Pool Spot)")
    if has_imb:
        sources.append("eSett Open Data (Obalanspriser)")

    return RealDayDataset(
        target_date=target_date.isoformat(),
        source_note=" + ".join(sources),
        weather=weather,
        actual_spot_eur=spot,
        actual_imbalance=imbalance,
    )
