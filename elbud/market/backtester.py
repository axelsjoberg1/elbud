"""Flerdygns-backtester (Spår A) på riktig svensk data med lokal JSON-diskcache.

Hämtar valfritt antal historiska svenska dygn (Open-Meteo + Nord Pool + eSett), cachar dem lokalt
i `data/cache/` så att återkörningar går på millisekunder, tränar den empiriska obalansmodellen
out-of-sample (på tidigare dagar) och jämför 4 budstrategier över hela testperioden.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Dict, List
import numpy as np

from elbud.agents.stochastic_optimizer import (
    DEFAULT_ESETT_IMBALANCE_FEE_EUR,
    EmpiricalImbalanceModel,
    EmpiricalNewsvendorStrategy,
    StochasticCVaRCurveStrategy,
)
from elbud.agents.strategies import (
    NaiveP50Strategy,
    PassiveDispatch,
    PriceFloorP50Strategy,
    ProducerAsset,
    ProductionForecast,
    SmartRealtimeCapDispatch,
    SpotCurtailmentDispatch,
)
from elbud.inputs.market_data import (
    HourlyImbalanceSeries,
    RealDayDataset,
    fetch_real_swedish_day,
)
from elbud.inputs.weather import HourlyZoneWeather
from elbud.market.curve import cleared_volume_at_price

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "cache"


def _save_dataset_to_cache(ds: RealDayDataset) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"day_{ds.target_date}.json"
    payload = {
        "target_date": ds.target_date,
        "source_note": ds.source_note,
        "weather": {z: asdict(w) for z, w in ds.weather.items()},
        "actual_spot_eur": ds.actual_spot_eur,
        "actual_imbalance": {z: asdict(im) for z, im in ds.actual_imbalance.items()},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _load_dataset_from_cache(target_date: date) -> RealDayDataset | None:
    path = CACHE_DIR / f"day_{target_date.isoformat()}.json"
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        weather = {z: HourlyZoneWeather(**w) for z, w in raw["weather"].items()}
        imbalance = {z: HourlyImbalanceSeries(**im) for z, im in raw["actual_imbalance"].items()}
        return RealDayDataset(
            target_date=raw["target_date"],
            source_note=raw["source_note"],
            weather=weather,
            actual_spot_eur=raw["actual_spot_eur"],
            actual_imbalance=imbalance,
        )
    except Exception:
        return None


def load_or_fetch_day(target_date: date) -> RealDayDataset:
    """Laddar ett dygn från lokal diskcache eller hämtar det skarpt från öppna API:er."""
    cached = _load_dataset_from_cache(target_date)
    if cached is not None:
        return cached
    ds = fetch_real_swedish_day(target_date)
    # Cacha endast kompletta dygn (som har både spot- och obalansdata)
    has_spot = any(v is not None for v in ds.actual_spot_eur.get("SE3", []))
    has_imb = any(v is not None for v in ds.actual_imbalance["SE3"].imbalance_price_eur)
    if has_spot and has_imb:
        _save_dataset_to_cache(ds)
    return ds


def load_recent_swedish_days(n_days: int = 14, end_date: date | None = None) -> List[RealDayDataset]:
    """Hämtar `n_days` riktiga svenska dygn parallellt (med lokal cache)."""
    if end_date is None:
        end_date = date.today() - timedelta(days=2)
    dates = [end_date - timedelta(days=i) for i in range(n_days - 1, -1, -1)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(load_or_fetch_day, d) for d in dates]
        return [f.result() for f in futs]


def run_multiday_backtest(
    n_days: int = 14,
    zone: str = "SE3",
    asset_type: str = "wind",
    capacity_mw: float = 10.0,
    marginal_cost_eur: float = 1.5,
    forecast_uncertainty_pct: float = 0.22,
    risk_aversion_beta: float = 0.35,
    imbalance_fee_eur: float = DEFAULT_ESETT_IMBALANCE_FEE_EUR,
    n_trials_per_hour: int = 15,
) -> Dict:
    """Kör ett ärligt (out-of-sample) flerdygns-backtest på riktig svensk elmarknadsdata.

    - De första ~35% av dagarna används för att kalibrera `EmpiricalImbalanceModel` (träningsperiod).
    - Resterande dagar används för att utvärdera 4 budstrategier sida vid sida (testperiod).
    """
    n_days = max(6, min(30, int(n_days)))
    datasets = load_recent_swedish_days(n_days=n_days)

    split_idx = max(3, int(round(len(datasets) * 0.35)))
    train_days = datasets[:split_idx]
    test_days = datasets[split_idx:]

    imb_model = EmpiricalImbalanceModel.fit_from_datasets(train_days, zone=zone)

    asset = ProducerAsset(
        id=f"bt_{asset_type}_{zone}",
        name=f"Min {'Vindpark' if asset_type == 'wind' else 'Solpark'} ({capacity_mw:.1f} MW, {zone})",
        zone=zone,
        capacity_mw=capacity_mw,
        marginal_cost_eur=marginal_cost_eur,
        curtailable=True,
    )

    competitors = [
        (NaiveP50Strategy(), PassiveDispatch()),
        (PriceFloorP50Strategy(), SpotCurtailmentDispatch()),
        (EmpiricalNewsvendorStrategy(imb_model), SmartRealtimeCapDispatch()),
        (
            StochasticCVaRCurveStrategy(
                imbalance_model=imb_model,
                risk_aversion_beta=risk_aversion_beta,
                imbalance_fee_eur=imbalance_fee_eur,
                n_scenarios=100,
            ),
            SmartRealtimeCapDispatch(),
        ),
    ]

    rng = np.random.default_rng(seed=202612)
    n_comp = len(competitors)

    test_dates: List[str] = []
    daily_net_by_comp: List[List[float]] = [[] for _ in range(n_comp)]
    tot_da_mwh = [0.0] * n_comp
    tot_act_mwh = [0.0] * n_comp
    tot_abs_imb = [0.0] * n_comp
    tot_da_rev = [0.0] * n_comp
    tot_imb_cf = [0.0] * n_comp
    tot_fee = [0.0] * n_comp
    tot_net = [0.0] * n_comp
    hourly_trial_profits: List[List[float]] = [[] for _ in range(n_comp)]

    for ds in test_days:
        test_dates.append(ds.target_date)
        day_profit_acc = [0.0] * n_comp

        w_zone = ds.weather[zone]
        factors = w_zone.wind_factors if asset_type == "wind" else w_zone.solar_factors
        spot_series = ds.actual_spot_eur[zone]
        imb_series = ds.actual_imbalance[zone].imbalance_price_eur
        dir_series = ds.actual_imbalance[zone].main_direction

        for h in range(24):
            spot_p = spot_series[h]
            imb_p = imb_series[h]
            if spot_p is None:
                continue
            if imb_p is None:
                imb_p = spot_p

            mean_mw = capacity_mw * factors[h]
            std_mw = max(0.05, mean_mw * forecast_uncertainty_pct)
            forecast = ProductionForecast(mean_mw=mean_mw, std_mw=std_mw, max_mw=capacity_mw)

            # Generera budkurva EN gång per timme och strategi
            cleared_q = []
            for bid_strat, _ in competitors:
                blocks = bid_strat.generate_bids(asset, forecast)
                cleared_q.append(round(cleared_volume_at_price(blocks, spot_p), 3))

            sys_dir = dir_series[h] if h < len(dir_series) else 0.0
            bias_shift = -0.35 * std_mw * np.sign(sys_dir) if abs(sys_dir) > 0.1 else 0.0
            errs = rng.normal(bias_shift, std_mw, size=n_trials_per_hour)

            for err in errs:
                actual_mw = max(0.0, min(capacity_mw, mean_mw + float(err)))
                for idx, (_, disp_pol) in enumerate(competitors):
                    q_da = cleared_q[idx]
                    w_act = disp_pol.decide_output_mw(asset, actual_mw, q_da, spot_p, imb_p)
                    imb_mw = w_act - q_da
                    da_rev = q_da * spot_p
                    imb_cf = imb_mw * imb_p
                    fee_cost = abs(imb_mw) * imbalance_fee_eur
                    prod_cost = w_act * marginal_cost_eur
                    net_p = da_rev + imb_cf - fee_cost - prod_cost

                    w_scale = 1.0 / n_trials_per_hour
                    day_profit_acc[idx] += net_p * w_scale
                    tot_da_mwh[idx] += q_da * w_scale
                    tot_act_mwh[idx] += w_act * w_scale
                    tot_abs_imb[idx] += abs(imb_mw) * w_scale
                    tot_da_rev[idx] += da_rev * w_scale
                    tot_imb_cf[idx] += imb_cf * w_scale
                    tot_fee[idx] += fee_cost * w_scale
                    tot_net[idx] += net_p * w_scale
                    hourly_trial_profits[idx].append(net_p)

        for idx in range(n_comp):
            daily_net_by_comp[idx].append(round(day_profit_acc[idx], 1))

    # Kumulativa vinstkurvor + CVaR (10% sämsta timmarna)
    cumulative_series = []
    summaries = []
    for idx, (bid_strat, disp_pol) in enumerate(competitors):
        cum = np.cumsum(daily_net_by_comp[idx]).tolist()
        cumulative_series.append(
            {
                "name": bid_strat.name,
                "daily_eur": daily_net_by_comp[idx],
                "cumulative_eur": [round(x, 1) for x in cum],
            }
        )
        hp = np.asarray(hourly_trial_profits[idx], dtype=float)
        if len(hp) > 0:
            cut = np.percentile(hp, 10)
            cvar_10 = round(float(np.mean(hp[hp <= cut])), 2)
        else:
            cvar_10 = 0.0
        denom = tot_act_mwh[idx] if tot_act_mwh[idx] > 0 else 1.0
        summaries.append(
            {
                "strategy_name": bid_strat.name,
                "dispatch_name": disp_pol.name,
                "da_sold_mwh": round(tot_da_mwh[idx], 1),
                "actual_output_mwh": round(tot_act_mwh[idx], 1),
                "abs_imbalance_mwh": round(tot_abs_imb[idx], 1),
                "da_revenue_eur": round(tot_da_rev[idx], 0),
                "imbalance_cashflow_eur": round(tot_imb_cf[idx], 0),
                "imbalance_fee_eur": round(tot_fee[idx], 0),
                "net_profit_eur": round(tot_net[idx], 0),
                "capture_price_eur_mwh": round(tot_net[idx] / denom, 2),
                "hourly_cvar10_eur": cvar_10,
            }
        )

    return {
        "asset_name": asset.name,
        "zone": zone,
        "train_period": f"{train_days[0].target_date} – {train_days[-1].target_date} ({len(train_days)} dagar)",
        "test_period": f"{test_days[0].target_date} – {test_days[-1].target_date} ({len(test_days)} dagar)",
        "test_dates": test_dates,
        "empirical_stats": {
            "zone": zone,
            "n_hours": imb_model.n_hours,
            "mean_up_penalty_eur": imb_model.mean_up_penalty_eur,
            "mean_down_loss_eur": imb_model.mean_down_loss_eur,
            "prob_up_reg_pct": round(imb_model.prob_up_reg * 100, 1),
            "prob_down_reg_pct": round(imb_model.prob_down_reg * 100, 1),
            "empirical_quantile_pct": round(imb_model.empirical_quantile * 100, 1),
        },
        "cumulative_series": cumulative_series,
        "summaries": summaries,
    }
