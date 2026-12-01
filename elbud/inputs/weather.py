"""Väderdata från Open-Meteo (helt öppet, ingen API-nyckel krävs) samt fysikalisk omvandling till MW-faktorer.

Hämtar timvis temperatur (2 m), vindhastighet vid navhöjd (100 m, m/s) och global solinstrålning (W/m²)
för representativa koordinater i SE1, SE2, SE3 och SE4.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Tuple
import requests

# Representativa koordinater för Sveriges fyra elområden (vind/sol/befolkningscentrum)
ZONE_COORDINATES: Dict[str, Tuple[float, float, str]] = {
    "SE1": (65.58, 22.15, "Luleå (SE1)"),
    "SE2": (62.39, 17.31, "Sundsvall (SE2)"),
    "SE3": (58.41, 15.62, "Linköping (SE3)"),
    "SE4": (55.60, 13.00, "Malmö (SE4)"),
}


@dataclass
class HourlyZoneWeather:
    """Timvisa väderdata för ett elområde över ett dygn (24 timmar)."""

    zone: str
    location_name: str
    hours: List[str]                 # "00:00" .. "23:00"
    temp_c: List[float]              # °C (2 m)
    wind_speed_100m_ms: List[float]  # m/s vid 100 m navhöjd
    solar_rad_wm2: List[float]       # W/m² global kortvågsstrålning
    wind_factors: List[float]        # 0.0 - 1.0 (effektkurva)
    solar_factors: List[float]       # 0.0 - 1.0 (PV-modell)


def wind_speed_to_capacity_factor(
    wind_ms: float,
    cut_in: float = 3.0,
    rated: float = 12.0,
    cut_out: float = 25.0,
) -> float:
    """Standardiserad kubisk effektkurva för moderna landbaserade vindkraftverk (vid 100 m navhöjd)."""
    if wind_ms < cut_in or wind_ms > cut_out:
        return 0.0
    if wind_ms >= rated:
        return 1.0
    # Kubisk upprampning mellan cut_in och rated (fysikalisk lag: P ~ v^3)
    num = (wind_ms ** 3) - (cut_in ** 3)
    den = (rated ** 3) - (cut_in ** 3)
    return round(max(0.0, min(1.0, num / den)), 4)


def radiation_to_solar_factor(
    rad_wm2: float,
    temp_c: float,
    stc_rad: float = 1000.0,
    temp_coeff: float = -0.004,
) -> float:
    """Omvandlar solinstrålning (W/m²) och lufttemperatur (°C) till solkraftens kapacitetsfaktor (0-1)."""
    if rad_wm2 <= 1.0:
        return 0.0
    # Ungefärlig celltemperatur (NOCT-modell)
    cell_temp = temp_c + 0.025 * rad_wm2
    temp_factor = max(0.75, min(1.12, 1.0 + temp_coeff * (cell_temp - 25.0)))
    # Inkluderar systemförluster/lutning (~0.86 effektivitet mot horisontell strålning)
    cf = (rad_wm2 / stc_rad) * temp_factor * 0.86
    return round(max(0.0, min(1.0, cf)), 4)


def fetch_swedish_weather_for_date(target_date: date, timeout: int = 12) -> Dict[str, HourlyZoneWeather]:
    """Hämtar timvis väderdata för SE1–SE4 för ett specifikt datum från Open-Meteo.

    Använder automatiskt Open-Meteo Archive API för datum äldre än 4 dagar,
    och Forecast API för färska datum / imorgon.
    """
    today = date.today()
    date_str = target_date.isoformat()

    if target_date <= today - timedelta(days=5):
        base_url = "https://archive-api.open-meteo.com/v1/archive"
    else:
        base_url = "https://api.open-meteo.com/v1/forecast"

    result: Dict[str, HourlyZoneWeather] = {}

    # Open-Meteo stöder flera koordinater i samma anrop (snabbt: 1 HTTP-anrop för alla 4 zoner!)
    zones = list(ZONE_COORDINATES.keys())
    lats = ",".join(str(ZONE_COORDINATES[z][0]) for z in zones)
    lons = ",".join(str(ZONE_COORDINATES[z][1]) for z in zones)

    params = {
        "latitude": lats,
        "longitude": lons,
        "start_date": date_str,
        "end_date": date_str,
        "hourly": "temperature_2m,wind_speed_100m,shortwave_radiation",
        "wind_speed_unit": "ms",
        "timezone": "Europe/Stockholm",
    }

    resp = requests.get(base_url, params=params, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()

    # Vid flera koordinater returnerar Open-Meteo en lista med ett objekt per zon
    items = payload if isinstance(payload, list) else [payload]

    for z, item in zip(zones, items):
        hourly = item.get("hourly", {})
        times = hourly.get("time", [])[:24]
        temps = [float(x) if x is not None else 0.0 for x in hourly.get("temperature_2m", [0.0] * 24)[:24]]
        winds = [float(x) if x is not None else 0.0 for x in hourly.get("wind_speed_100m", [0.0] * 24)[:24]]
        rads = [float(x) if x is not None else 0.0 for x in hourly.get("shortwave_radiation", [0.0] * 24)[:24]]

        hours = [t[-5:] if len(t) >= 5 else f"{i:02d}:00" for i, t in enumerate(times)]
        if len(hours) < 24:
            hours = [f"{i:02d}:00" for i in range(24)]

        wind_cf = [wind_speed_to_capacity_factor(w) for w in winds]
        solar_cf = [radiation_to_solar_factor(r, t) for r, t in zip(rads, temps)]

        result[z] = HourlyZoneWeather(
            zone=z,
            location_name=ZONE_COORDINATES[z][2],
            hours=hours,
            temp_c=[round(t, 1) for t in temps],
            wind_speed_100m_ms=[round(w, 1) for w in winds],
            solar_rad_wm2=[round(r, 1) for r in rads],
            wind_factors=wind_cf,
            solar_factors=solar_cf,
        )

    return result
