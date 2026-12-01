"""Riktiga väder-ensembles (30–50 scenarier) från Open-Meteo Ensemble API (ECMWF / ICON).

Används för att generera den sanna sannolikhetsfördelningen för morgondagens vind- och
solproduktion (inför kl. 12:00 på Day-Ahead) istället för en antagen normalfördelning.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List
import numpy as np
import requests

from elbud.inputs.weather import (
    ZONE_COORDINATES,
    radiation_to_solar_factor,
    wind_speed_to_capacity_factor,
)


@dataclass
class EnsembleForecastDay:
    """50 riktiga vädermedlemmar för ett elområde över morgondagens 24 timmar."""

    target_date: str
    zone: str
    location_name: str
    model: str
    n_members: int
    hours: List[str]                     # 24 timmar ("00:00" .. "23:00")
    wind_ms_members: List[List[float]]   # [member][hour] m/s vid 100 m
    wind_cf_members: List[List[float]]   # [member][hour] kapacitetsfaktor 0..1
    solar_cf_members: List[List[float]]  # [member][hour] kapacitetsfaktor 0..1

    def production_matrix_mw(self, asset_type: str, capacity_mw: float) -> np.ndarray:
        """Returnerar matris med form (n_members, 24) i MW."""
        src = self.wind_cf_members if asset_type == "wind" else self.solar_cf_members
        return np.asarray(src, dtype=float) * float(capacity_mw)

    def hourly_summary(self, asset_type: str, capacity_mw: float) -> Dict[str, List[float]]:
        """Beräknar P10, P25, P50, P75, P90, medelvärde och standardavvikelse (MW) per timme."""
        mat = self.production_matrix_mw(asset_type, capacity_mw)  # (M, 24)
        return {
            "p10": [round(float(x), 2) for x in np.percentile(mat, 10, axis=0)],
            "p25": [round(float(x), 2) for x in np.percentile(mat, 25, axis=0)],
            "p50": [round(float(x), 2) for x in np.percentile(mat, 50, axis=0)],
            "p75": [round(float(x), 2) for x in np.percentile(mat, 75, axis=0)],
            "p90": [round(float(x), 2) for x in np.percentile(mat, 90, axis=0)],
            "mean": [round(float(x), 2) for x in np.mean(mat, axis=0)],
            "std": [round(float(x), 2) for x in np.std(mat, axis=0)],
        }


def fetch_tomorrow_ensemble(
    zone: str = "SE3",
    model: str = "ecmwf_ifs025",
    timeout: int = 15,
) -> EnsembleForecastDay:
    """Hämtar morgondagens 24-timmars ensemble-prognos (50 medlemmar från ECMWF IFS) för ett elområde."""
    if zone not in ZONE_COORDINATES:
        raise ValueError(f"Okänt elområde: {zone}")

    lat, lon, loc_name = ZONE_COORDINATES[zone]
    tomorrow = date.today() + timedelta(days=1)
    tomorrow_str = tomorrow.isoformat()

    url = "https://ensemble-api.open-meteo.com/v1/ensemble"
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,wind_speed_100m,shortwave_radiation",
        "models": model,
        "wind_speed_unit": "ms",
        "forecast_days": 2,
        "timezone": "Europe/Stockholm",
    }

    resp = requests.get(url, params=params, timeout=timeout)
    resp.raise_for_status()
    hourly = resp.json().get("hourly", {})
    times: List[str] = hourly.get("time", [])

    # Hitta index för morgondagens 24 timmar
    idx_tomorrow = [i for i, t in enumerate(times) if t.startswith(tomorrow_str)]
    if len(idx_tomorrow) < 24:
        # Fallback: ta de sista 24 timmarna om tidszon/dygnsskifte skjutit något
        idx_tomorrow = list(range(max(0, len(times) - 24), len(times)))

    hours = [times[i][-5:] for i in idx_tomorrow[:24]]

    # Hitta alla member-suffix (t.ex. member01 .. member50)
    member_keys = sorted(
        k for k in hourly.keys() if k.startswith("wind_speed_100m_member")
    )
    if not member_keys:
        member_keys = ["wind_speed_100m"]

    wind_ms_members: List[List[float]] = []
    wind_cf_members: List[List[float]] = []
    solar_cf_members: List[List[float]] = []

    for wk in member_keys:
        suffix = wk.replace("wind_speed_100m", "")  # t.ex. "_member01" eller ""
        tk = f"temperature_2m{suffix}"
        rk = f"shortwave_radiation{suffix}"

        w_raw = hourly.get(wk, [])
        t_raw = hourly.get(tk, hourly.get("temperature_2m", []))
        r_raw = hourly.get(rk, hourly.get("shortwave_radiation", []))

        w_ms_day: List[float] = []
        w_cf_day: List[float] = []
        s_cf_day: List[float] = []

        for i in idx_tomorrow[:24]:
            w_val = float(w_raw[i]) if i < len(w_raw) and w_raw[i] is not None else 0.0
            t_val = float(t_raw[i]) if i < len(t_raw) and t_raw[i] is not None else 5.0
            r_val = float(r_raw[i]) if i < len(r_raw) and r_raw[i] is not None else 0.0

            w_ms_day.append(round(w_val, 2))
            w_cf_day.append(wind_speed_to_capacity_factor(w_val))
            s_cf_day.append(radiation_to_solar_factor(r_val, t_val))

        wind_ms_members.append(w_ms_day)
        wind_cf_members.append(w_cf_day)
        solar_cf_members.append(s_cf_day)

    return EnsembleForecastDay(
        target_date=tomorrow_str,
        zone=zone,
        location_name=loc_name,
        model=model,
        n_members=len(wind_cf_members),
        hours=hours,
        wind_ms_members=wind_ms_members,
        wind_cf_members=wind_cf_members,
        solar_cf_members=solar_cf_members,
    )
