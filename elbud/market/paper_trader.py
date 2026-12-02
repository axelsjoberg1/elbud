"""24/7 Live Paper Trading-motor för svenska Day-Ahead- och obalansmarknaden.

Kör kontinuerligt (inbäddad i webbservern eller fristående via run_247.py):
1. Låser morgondagens budkurvor för 4 budstrategier (Naiv P50, Prisgolv P50,
   Empirisk Newsvendor, Stokastisk LP/CVaR) utifrån riktiga 50-medlemmars
   ECMWF-väderensembles + historisk eSett-kalibrering.
   Buden sparas oföränderligt i `data/paper_trading/bids/bid_YYYY-MM-DD.json`.
2. När ett låst leveransdygn passerat och faktiska priser + väder finns tillgängliga
   (Open-Meteo + Nord Pool + eSett) avräknas alla 4 strategier mot verkligt utfall
   och sparas i `data/paper_trading/settlements/settlement_YYYY-MM-DD.json`.
3. Skriver löpande heartbeat och händelselogg till `data/paper_trading/state.json`
   så dashboarden kan visa 24/7-status och kumulativ paper-trading-vinst i realtid.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
import numpy as np

from elbud.agents.stochastic_optimizer import (
    DEFAULT_ESETT_IMBALANCE_FEE_EUR,
    EmpiricalImbalanceModel,
    EmpiricalNewsvendorStrategy,
    StochasticCVaRCurveStrategy,
)
from elbud.agents.strategies import (
    DispatchPolicy,
    NaiveP50Strategy,
    PassiveDispatch,
    PriceFloorP50Strategy,
    ProducerAsset,
    ProductionForecast,
    SmartRealtimeCapDispatch,
    SpotCurtailmentDispatch,
)
from elbud.inputs.ensemble import fetch_tomorrow_ensemble
from elbud.inputs.market_data import STOCKHOLM_TZ
from elbud.market.backtester import load_or_fetch_day, load_recent_swedish_days
from elbud.market.curve import BidBlock, cleared_volume_at_price

logger = logging.getLogger("elbud.paper_trader")

PAPER_DIR = Path(__file__).resolve().parents[2] / "data" / "paper_trading"
BIDS_DIR = PAPER_DIR / "bids"
SETTLEMENTS_DIR = PAPER_DIR / "settlements"
CONFIG_PATH = PAPER_DIR / "config.json"
STATE_PATH = PAPER_DIR / "state.json"


@dataclass
class PaperTradingConfig:
    """Konfiguration för den automatiska 24/7 paper-trading-portföljen."""

    zone: str = "SE3"
    asset_type: str = "wind"
    capacity_mw: float = 10.0
    marginal_cost_eur: float = 1.5
    risk_aversion_beta: float = 0.35
    imbalance_fee_eur: float = DEFAULT_ESETT_IMBALANCE_FEE_EUR
    calibration_days: int = 10
    lock_hour_cet: int = 10
    lock_minute_cet: int = 30
    poll_interval_seconds: int = 900  # 15 minuter

    def to_asset(self) -> ProducerAsset:
        kind = "Vindpark" if self.asset_type == "wind" else "Solpark"
        return ProducerAsset(
            id=f"paper_{self.asset_type}_{self.zone}",
            name=f"24/7 {kind} ({self.capacity_mw:.1f} MW, {self.zone})",
            zone=self.zone,
            capacity_mw=self.capacity_mw,
            marginal_cost_eur=self.marginal_cost_eur,
            curtailable=True,
        )


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_config() -> PaperTradingConfig:
    raw = _read_json(CONFIG_PATH)
    if not raw:
        cfg = PaperTradingConfig()
        save_config(cfg)
        return cfg
    valid_fields = PaperTradingConfig.__dataclass_fields__.keys()
    filtered = {k: v for k, v in raw.items() if k in valid_fields}
    return PaperTradingConfig(**filtered)


def save_config(cfg: PaperTradingConfig) -> None:
    _atomic_write_json(CONFIG_PATH, asdict(cfg))


def _dispatch_policy_from_key(key: str) -> DispatchPolicy:
    if key == "passive":
        return PassiveDispatch()
    if key == "spot_curtail":
        return SpotCurtailmentDispatch()
    return SmartRealtimeCapDispatch()


def _load_state() -> Dict[str, Any]:
    state = _read_json(STATE_PATH)
    if not state:
        return {
            "started_at_cet": None,
            "last_tick_cet": None,
            "last_status": "idle",
            "last_error": None,
            "last_locked_date": None,
            "last_settled_date": None,
            "events": [],
        }
    state.setdefault("events", [])
    return state


def _append_event(state: Dict[str, Any], level: str, message: str) -> None:
    now_str = datetime.now(STOCKHOLM_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
    events = state.setdefault("events", [])
    events.insert(0, {"ts": now_str, "level": level, "message": message})
    del events[50:]


def lock_tomorrow_bids(
    cfg: Optional[PaperTradingConfig] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Låser morgondagens Day-Ahead-budkurvor från 50 ECMWF-medlemmar + eSett-kalibrering."""
    cfg = cfg or load_config()
    now_cet = datetime.now(STOCKHOLM_TZ)
    tomorrow = now_cet.date() + timedelta(days=1)
    tomorrow_str = tomorrow.isoformat()

    bid_path = BIDS_DIR / f"bid_{tomorrow_str}.json"
    existing = _read_json(bid_path)
    if existing and not force:
        return {"status": "already_locked", "target_date": tomorrow_str, "record": existing}

    ens = fetch_tomorrow_ensemble(zone=cfg.zone)
    hist_days = load_recent_swedish_days(n_days=cfg.calibration_days)
    imb_model = EmpiricalImbalanceModel.fit_from_datasets(hist_days, zone=cfg.zone)
    asset = cfg.to_asset()

    mat_mw = ens.production_matrix_mw(cfg.asset_type, cfg.capacity_mw)
    summary = ens.hourly_summary(cfg.asset_type, cfg.capacity_mw)

    strat_specs = [
        ("naive_p50", NaiveP50Strategy(), "passive", PassiveDispatch()),
        ("price_floor_p50", PriceFloorP50Strategy(), "spot_curtail", SpotCurtailmentDispatch()),
        ("emp_newsvendor", EmpiricalNewsvendorStrategy(imb_model), "smart_cap", SmartRealtimeCapDispatch()),
        (
            "stoch_cvar",
            StochasticCVaRCurveStrategy(
                imbalance_model=imb_model,
                risk_aversion_beta=cfg.risk_aversion_beta,
                imbalance_fee_eur=cfg.imbalance_fee_eur,
                n_scenarios=100,
            ),
            "smart_cap",
            SmartRealtimeCapDispatch(),
        ),
    ]

    strategies_payload: List[Dict[str, Any]] = []
    for skey, bid_strat, dkey, disp_pol in strat_specs:
        hourly_blocks: List[List[Dict[str, float]]] = []
        hourly_vol_at_35: List[float] = []
        for h in range(24):
            if isinstance(bid_strat, StochasticCVaRCurveStrategy):
                blocks = bid_strat.optimize_curve_from_samples(asset, mat_mw[:, h], seed=100 + h)
            else:
                fc = ProductionForecast(
                    mean_mw=summary["mean"][h],
                    std_mw=max(0.05, summary["std"][h]),
                    max_mw=cfg.capacity_mw,
                )
                blocks = bid_strat.generate_bids(asset, fc)

            hourly_blocks.append(
                [
                    {"price_eur_mwh": round(float(b.price_eur_mwh), 2), "volume_mw": round(float(b.volume_mw), 4)}
                    for b in blocks
                ]
            )
            hourly_vol_at_35.append(round(cleared_volume_at_price(blocks, 35.0), 2))

        strategies_payload.append(
            {
                "key": skey,
                "strategy_name": bid_strat.name,
                "dispatch_key": dkey,
                "dispatch_name": disp_pol.name,
                "hourly_blocks": hourly_blocks,
                "hourly_vol_at_35": hourly_vol_at_35,
            }
        )

    # Nord Pool Day-Ahead gate closure är kl. 12:00 CET dagen före leverans
    locked_before_gate = (now_cet.date() < tomorrow) and (now_cet.hour < 12)

    record = {
        "target_date": ens.target_date,
        "locked_at_cet": now_cet.isoformat(timespec="seconds"),
        "locked_before_gate_closure": locked_before_gate,
        "config": asdict(cfg),
        "asset_name": asset.name,
        "ensemble": {
            "model": ens.model,
            "location_name": ens.location_name,
            "n_members": ens.n_members,
            "hours": ens.hours,
            "summary": summary,
        },
        "empirical_stats": {
            "zone": cfg.zone,
            "n_hours": imb_model.n_hours,
            "mean_up_penalty_eur": imb_model.mean_up_penalty_eur,
            "mean_down_loss_eur": imb_model.mean_down_loss_eur,
            "prob_up_reg_pct": round(imb_model.prob_up_reg * 100, 1),
            "prob_down_reg_pct": round(imb_model.prob_down_reg * 100, 1),
            "empirical_quantile_pct": round(imb_model.empirical_quantile * 100, 1),
        },
        "strategies": strategies_payload,
    }

    _atomic_write_json(bid_path, record)
    return {"status": "locked", "target_date": ens.target_date, "record": record}


def settle_locked_day(target_date_str: str, force: bool = False) -> Optional[Dict[str, Any]]:
    """Avräknar ett tidigare låst dygn mot faktiskt väder, Nord Pool-spot och eSett-obalanspris."""
    bid_path = BIDS_DIR / f"bid_{target_date_str}.json"
    bid_rec = _read_json(bid_path)
    if not bid_rec:
        return None

    settle_path = SETTLEMENTS_DIR / f"settlement_{target_date_str}.json"
    existing = _read_json(settle_path)
    if existing and not force:
        return existing

    target_d = date.fromisoformat(target_date_str)
    today_cet = datetime.now(STOCKHOLM_TZ).date()
    if target_d >= today_cet:
        return None

    cfg_raw = bid_rec.get("config", {})
    valid_fields = PaperTradingConfig.__dataclass_fields__.keys()
    cfg = PaperTradingConfig(**{k: v for k, v in cfg_raw.items() if k in valid_fields})
    asset = cfg.to_asset()

    ds = load_or_fetch_day(target_d)
    spot_series = ds.actual_spot_eur.get(cfg.zone, [])
    imb_obj = ds.actual_imbalance.get(cfg.zone)
    imb_series = imb_obj.imbalance_price_eur if imb_obj else []
    w_zone = ds.weather.get(cfg.zone)

    valid_hours = [
        h
        for h in range(min(24, len(spot_series), len(imb_series)))
        if spot_series[h] is not None and imb_series[h] is not None
    ]
    # Vänta tills dygnet har minst 20 timmar komplett Nord Pool + eSett-data
    if len(valid_hours) < 20 or w_zone is None:
        return None

    factors = w_zone.wind_factors if cfg.asset_type == "wind" else w_zone.solar_factors
    actual_avail_mw = [round(cfg.capacity_mw * float(factors[h]), 3) for h in range(24)]

    summaries: List[Dict[str, Any]] = []
    hourly_by_strategy: Dict[str, List[Dict[str, Any]]] = {}

    for strat_rec in bid_rec["strategies"]:
        skey = strat_rec["key"]
        disp_pol = _dispatch_policy_from_key(strat_rec["dispatch_key"])

        tot_da_mwh = 0.0
        tot_act_mwh = 0.0
        tot_abs_imb = 0.0
        tot_da_rev = 0.0
        tot_imb_cf = 0.0
        tot_fee = 0.0
        tot_net = 0.0
        hourly_rows: List[Dict[str, Any]] = []

        for h in valid_hours:
            spot_p = float(spot_series[h])
            imb_p = float(imb_series[h])
            w_avail = actual_avail_mw[h]

            blocks = [
                BidBlock(
                    owner_id=asset.id,
                    owner_name=asset.name,
                    category="Liten Producent",
                    zone=cfg.zone,
                    side="SUPPLY",
                    price_eur_mwh=float(b["price_eur_mwh"]),
                    volume_mw=float(b["volume_mw"]),
                )
                for b in strat_rec["hourly_blocks"][h]
            ]
            q_da = round(cleared_volume_at_price(blocks, spot_p), 3)
            w_act = round(disp_pol.decide_output_mw(asset, w_avail, q_da, spot_p, imb_p), 3)
            imb_mw = w_act - q_da
            da_rev = q_da * spot_p
            imb_cf = imb_mw * imb_p
            fee_cost = abs(imb_mw) * cfg.imbalance_fee_eur
            prod_cost = w_act * cfg.marginal_cost_eur
            net_p = da_rev + imb_cf - fee_cost - prod_cost

            tot_da_mwh += q_da
            tot_act_mwh += w_act
            tot_abs_imb += abs(imb_mw)
            tot_da_rev += da_rev
            tot_imb_cf += imb_cf
            tot_fee += fee_cost
            tot_net += net_p

            hourly_rows.append(
                {
                    "hour": f"{h:02d}:00",
                    "spot_eur": round(spot_p, 2),
                    "imbalance_eur": round(imb_p, 2),
                    "actual_avail_mw": round(w_avail, 2),
                    "da_cleared_mw": round(q_da, 2),
                    "actual_output_mw": round(w_act, 2),
                    "imbalance_mw": round(imb_mw, 2),
                    "net_profit_eur": round(net_p, 2),
                }
            )

        denom = tot_act_mwh if tot_act_mwh > 0 else 1.0
        summaries.append(
            {
                "key": skey,
                "strategy_name": strat_rec["strategy_name"],
                "dispatch_name": strat_rec["dispatch_name"],
                "da_sold_mwh": round(tot_da_mwh, 2),
                "actual_output_mwh": round(tot_act_mwh, 2),
                "abs_imbalance_mwh": round(tot_abs_imb, 2),
                "da_revenue_eur": round(tot_da_rev, 2),
                "imbalance_cashflow_eur": round(tot_imb_cf, 2),
                "imbalance_fee_eur": round(tot_fee, 2),
                "net_profit_eur": round(tot_net, 2),
                "capture_price_eur_mwh": round(tot_net / denom, 2),
            }
        )
        hourly_by_strategy[skey] = hourly_rows

    settlement = {
        "target_date": target_date_str,
        "settled_at_cet": datetime.now(STOCKHOLM_TZ).isoformat(timespec="seconds"),
        "locked_at_cet": bid_rec.get("locked_at_cet"),
        "locked_before_gate_closure": bid_rec.get("locked_before_gate_closure", False),
        "zone": cfg.zone,
        "asset_name": asset.name,
        "valid_hours": len(valid_hours),
        "avg_spot_eur": round(float(np.mean([spot_series[h] for h in valid_hours])), 2),
        "avg_imbalance_eur": round(float(np.mean([imb_series[h] for h in valid_hours])), 2),
        "summaries": summaries,
        "hourly_by_strategy": hourly_by_strategy,
    }
    _atomic_write_json(settle_path, settlement)
    return settlement


def settle_all_pending() -> List[str]:
    """Avräknar alla låsta historiska dygn som ännu inte har rättats."""
    settled_dates: List[str] = []
    if not BIDS_DIR.exists():
        return settled_dates

    today_str = datetime.now(STOCKHOLM_TZ).date().isoformat()
    for p in sorted(BIDS_DIR.glob("bid_*.json")):
        d_str = p.stem.replace("bid_", "")
        if d_str >= today_str:
            continue
        if (SETTLEMENTS_DIR / f"settlement_{d_str}.json").exists():
            continue
        res = settle_locked_day(d_str)
        if res is not None:
            settled_dates.append(d_str)
    return settled_dates


def run_cycle(
    cfg: Optional[PaperTradingConfig] = None,
    force_lock: bool = False,
    allow_lock_anytime: bool = False,
) -> Dict[str, Any]:
    """Kör en komplett 24/7-cykel: cache-värmning, låsning av morgondagens bud och rättning."""
    cfg = cfg or load_config()
    state = _load_state()
    now_cet = datetime.now(STOCKHOLM_TZ)
    state["last_tick_cet"] = now_cet.isoformat(timespec="seconds")

    actions: List[str] = []
    try:
        # 1. Värm lokal cache med näst senaste färdiga dygnet
        recent_d = now_cet.date() - timedelta(days=2)
        try:
            load_or_fetch_day(recent_d)
        except Exception as exc:
            logger.warning("Kunde inte cache-värma %s: %s", recent_d, exc)

        # 2. Lås morgondagens bud om klockan nått schemalagd tid (eller vid manuell körning)
        tomorrow_str = (now_cet.date() + timedelta(days=1)).isoformat()
        bid_exists = (BIDS_DIR / f"bid_{tomorrow_str}.json").exists()
        past_lock_time = (now_cet.hour > cfg.lock_hour_cet) or (
            now_cet.hour == cfg.lock_hour_cet and now_cet.minute >= cfg.lock_minute_cet
        )
        if force_lock or (not bid_exists and (allow_lock_anytime or past_lock_time)):
            lock_res = lock_tomorrow_bids(cfg=cfg, force=force_lock)
            if lock_res["status"] == "locked":
                state["last_locked_date"] = lock_res["target_date"]
                gate_txt = (
                    "före 12:00 gate closure"
                    if lock_res["record"]["locked_before_gate_closure"]
                    else "efter 12:00 (test/sen låsning)"
                )
                msg = f"Låste morgondagens bud för {lock_res['target_date']} ({cfg.zone}, {gate_txt})."
                actions.append(msg)
                _append_event(state, "info", msg)

        # 3. Rätta eventuella avslutade dygn som har fått riktiga Nord Pool + eSett-priser
        newly_settled = settle_all_pending()
        for d_str in newly_settled:
            state["last_settled_date"] = d_str
            msg = f"Avräknade {d_str} mot faktiska Nord Pool-spotpriser & eSett-obalanspriser."
            actions.append(msg)
            _append_event(state, "success", msg)

        if not actions:
            _append_event(
                state,
                "tick",
                f"Heartbeat OK (imorgon {tomorrow_str}: {'låst' if bid_exists else 'väntar till ' + f'{cfg.lock_hour_cet:02d}:{cfg.lock_minute_cet:02d}'}).",
            )

        state["last_status"] = "ok"
        state["last_error"] = None
    except Exception as exc:
        logger.exception("Fel i 24/7 paper-trading-cykel")
        state["last_status"] = "error"
        state["last_error"] = str(exc)
        _append_event(state, "error", f"Fel i 24/7-cykel: {exc}")

    _atomic_write_json(STATE_PATH, state)
    return {"status": state["last_status"], "actions": actions, "error": state["last_error"]}


def get_paper_trading_overview(scheduler_running: bool = False) -> Dict[str, Any]:
    """Sammanställer 24/7-status, låsta bud och kumulativa paper-trading-resultat för dashboarden."""
    cfg = load_config()
    state = _load_state()
    now_cet = datetime.now(STOCKHOLM_TZ)
    tomorrow_str = (now_cet.date() + timedelta(days=1)).isoformat()

    bid_files = sorted(BIDS_DIR.glob("bid_*.json")) if BIDS_DIR.exists() else []
    settle_files = sorted(SETTLEMENTS_DIR.glob("settlement_*.json")) if SETTLEMENTS_DIR.exists() else []

    settlements_by_date: Dict[str, Dict[str, Any]] = {}
    for sp in settle_files:
        rec = _read_json(sp)
        if rec:
            settlements_by_date[rec["target_date"]] = rec

    days_log: List[Dict[str, Any]] = []
    for bp in reversed(bid_files):
        brec = _read_json(bp)
        if not brec:
            continue
        d_str = brec["target_date"]
        srec = settlements_by_date.get(d_str)
        row: Dict[str, Any] = {
            "target_date": d_str,
            "zone": brec.get("config", {}).get("zone", cfg.zone),
            "asset_name": brec.get("asset_name", cfg.to_asset().name),
            "locked_at_cet": brec.get("locked_at_cet"),
            "locked_before_gate_closure": brec.get("locked_before_gate_closure", False),
            "status": "settled" if srec else ("pending_settlement" if d_str < now_cet.date().isoformat() else "locked_active"),
            "avg_spot_eur": srec.get("avg_spot_eur") if srec else None,
            "avg_imbalance_eur": srec.get("avg_imbalance_eur") if srec else None,
            "naive_net_eur": None,
            "cvar_net_eur": None,
            "cvar_edge_eur": None,
        }
        if srec and srec.get("summaries"):
            by_key = {s["key"]: s for s in srec["summaries"]}
            n_net = by_key.get("naive_p50", {}).get("net_profit_eur")
            c_net = by_key.get("stoch_cvar", {}).get("net_profit_eur")
            row["naive_net_eur"] = n_net
            row["cvar_net_eur"] = c_net
            if n_net is not None and c_net is not None:
                row["cvar_edge_eur"] = round(c_net - n_net, 2)
        days_log.append(row)

    # Kumulativa serier över alla avräknade dygn
    settled_dates = sorted(settlements_by_date.keys())
    strat_order = ["naive_p50", "price_floor_p50", "emp_newsvendor", "stoch_cvar"]
    totals: Dict[str, Dict[str, Any]] = {}
    daily_series: Dict[str, List[float]] = {k: [] for k in strat_order}

    for d_str in settled_dates:
        srec = settlements_by_date[d_str]
        by_key = {s["key"]: s for s in srec.get("summaries", [])}
        for k in strat_order:
            s = by_key.get(k)
            if not s:
                daily_series[k].append(0.0)
                continue
            daily_series[k].append(float(s["net_profit_eur"]))
            acc = totals.setdefault(
                k,
                {
                    "key": k,
                    "strategy_name": s["strategy_name"],
                    "dispatch_name": s["dispatch_name"],
                    "days": 0,
                    "da_sold_mwh": 0.0,
                    "actual_output_mwh": 0.0,
                    "abs_imbalance_mwh": 0.0,
                    "imbalance_fee_eur": 0.0,
                    "net_profit_eur": 0.0,
                },
            )
            acc["days"] += 1
            acc["da_sold_mwh"] += float(s["da_sold_mwh"])
            acc["actual_output_mwh"] += float(s["actual_output_mwh"])
            acc["abs_imbalance_mwh"] += float(s["abs_imbalance_mwh"])
            acc["imbalance_fee_eur"] += float(s["imbalance_fee_eur"])
            acc["net_profit_eur"] += float(s["net_profit_eur"])

    cumulative_series: List[Dict[str, Any]] = []
    cumulative_summaries: List[Dict[str, Any]] = []
    for k in strat_order:
        if k not in totals:
            continue
        acc = totals[k]
        cum = np.cumsum(daily_series[k]).tolist()
        cumulative_series.append(
            {
                "key": k,
                "name": acc["strategy_name"],
                "daily_eur": [round(x, 1) for x in daily_series[k]],
                "cumulative_eur": [round(x, 1) for x in cum],
            }
        )
        denom = acc["actual_output_mwh"] if acc["actual_output_mwh"] > 0 else 1.0
        cumulative_summaries.append(
            {
                "key": k,
                "strategy_name": acc["strategy_name"],
                "dispatch_name": acc["dispatch_name"],
                "days": acc["days"],
                "da_sold_mwh": round(acc["da_sold_mwh"], 1),
                "actual_output_mwh": round(acc["actual_output_mwh"], 1),
                "abs_imbalance_mwh": round(acc["abs_imbalance_mwh"], 1),
                "imbalance_fee_eur": round(acc["imbalance_fee_eur"], 1),
                "net_profit_eur": round(acc["net_profit_eur"], 1),
                "capture_price_eur_mwh": round(acc["net_profit_eur"] / denom, 2),
            }
        )

    tomorrow_bid = _read_json(BIDS_DIR / f"bid_{tomorrow_str}.json")
    tomorrow_preview = None
    if tomorrow_bid:
        cvar_strat = next((s for s in tomorrow_bid["strategies"] if s["key"] == "stoch_cvar"), None)
        ens_sum = tomorrow_bid["ensemble"]["summary"]
        tomorrow_preview = {
            "target_date": tomorrow_bid["target_date"],
            "locked_at_cet": tomorrow_bid["locked_at_cet"],
            "locked_before_gate_closure": tomorrow_bid["locked_before_gate_closure"],
            "hours": tomorrow_bid["ensemble"]["hours"],
            "p10_mw": ens_sum["p10"],
            "p50_mw": ens_sum["p50"],
            "p90_mw": ens_sum["p90"],
            "cvar_bid_at_35": cvar_strat["hourly_vol_at_35"] if cvar_strat else [],
        }

    return {
        "scheduler_running": scheduler_running,
        "server_time_cet": now_cet.isoformat(timespec="seconds"),
        "config": asdict(cfg),
        "state": state,
        "counts": {
            "locked_days": len(bid_files),
            "settled_days": len(settled_dates),
            "pending_days": sum(1 for r in days_log if r["status"] == "pending_settlement"),
        },
        "settled_dates": settled_dates,
        "cumulative_series": cumulative_series,
        "cumulative_summaries": cumulative_summaries,
        "days_log": days_log[:30],
        "tomorrow_preview": tomorrow_preview,
    }


class PaperTradingScheduler:
    """Trådsäker 24/7 bakgrundsschemaläggare för live paper trading."""

    def __init__(self, cfg: Optional[PaperTradingConfig] = None) -> None:
        self._cfg = cfg
        self._stop_event = threading.Event()
        self._cycle_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running:
            return
        state = _load_state()
        state["started_at_cet"] = datetime.now(STOCKHOLM_TZ).isoformat(timespec="seconds")
        _append_event(state, "info", "24/7 Paper Trading-schemaläggare startad.")
        _atomic_write_json(STATE_PATH, state)

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="elbud-247-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def trigger_now(self, force_lock: bool = False, allow_lock_anytime: bool = True) -> Dict[str, Any]:
        with self._cycle_lock:
            cfg = self._cfg or load_config()
            return run_cycle(cfg=cfg, force_lock=force_lock, allow_lock_anytime=allow_lock_anytime)

    def _loop(self) -> None:
        # Kör första cykeln direkt vid start (låser om det är dags och rättar väntande dygn)
        while not self._stop_event.is_set():
            cfg = self._cfg or load_config()
            with self._cycle_lock:
                run_cycle(cfg=cfg, force_lock=False, allow_lock_anytime=False)
            self._stop_event.wait(timeout=max(60, int(cfg.poll_interval_seconds)))
