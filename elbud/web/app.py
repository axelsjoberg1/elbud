"""Flask-backend för Elbuds interaktiva marknadssimulator och budlabb."""

from datetime import date, timedelta
import logging
import socket
import threading
import time
from typing import Dict
from flask import Flask, g, jsonify, render_template, request

from elbud.agents.stochastic_optimizer import (
    EmpiricalImbalanceModel,
    EmpiricalNewsvendorStrategy,
    StochasticCVaRCurveStrategy,
)
from elbud.agents.strategies import (
    NaiveP50Strategy,
    PriceFloorP50Strategy,
    ProducerAsset,
    ProductionForecast,
)
from elbud.agents.system import WeatherAndSystemInputs, build_swedish_system_bids
from elbud.grid.cables import create_swedish_grid
from elbud.inputs.ensemble import EnsembleForecastDay, fetch_tomorrow_ensemble
from elbud.inputs.market_data import RealDayDataset
from elbud.market.backtester import (
    load_or_fetch_day,
    load_recent_swedish_days,
    run_multiday_backtest,
)
from elbud.market.paper_trader import (
    PaperTradingConfig,
    PaperTradingScheduler,
    get_paper_trading_overview,
    load_config as load_paper_config,
    save_config as save_paper_config,
)
from elbud.market.clearing import clear_day_ahead_market
from elbud.market.day_simulator import (
    CalibrationParams,
    benchmark_producer_on_real_day,
    build_merit_order_data,
    simulate_day_against_real_data,
)

app = Flask(__name__, template_folder="templates")


@app.before_request
def _start_timer():
    g._t0 = time.perf_counter()


@app.after_request
def _add_timing_header(response):
    if hasattr(g, "_t0"):
        ms = (time.perf_counter() - g._t0) * 1000.0
        response.headers["X-Elapsed-Ms"] = f"{ms:.1f}"
    return response

# Trådsäker minnescache (backad av diskcache i data/cache/)
_REAL_DAY_CACHE: Dict[str, RealDayDataset] = {}
_ENSEMBLE_CACHE: Dict[str, EnsembleForecastDay] = {}
_CACHE_LOCK = threading.Lock()


def _get_cached_real_day(date_str: str) -> RealDayDataset:
    with _CACHE_LOCK:
        if date_str not in _REAL_DAY_CACHE:
            target = date.fromisoformat(date_str)
            _REAL_DAY_CACHE[date_str] = load_or_fetch_day(target)
        return _REAL_DAY_CACHE[date_str]


def _get_cached_ensemble(zone: str) -> EnsembleForecastDay:
    key = f"{date.today().isoformat()}_{zone}"
    with _CACHE_LOCK:
        if key not in _ENSEMBLE_CACHE:
            _ENSEMBLE_CACHE[key] = fetch_tomorrow_ensemble(zone=zone)
        return _ENSEMBLE_CACHE[key]


@app.route("/")
def index():
    default_date = (date.today() - timedelta(days=2)).isoformat()
    grid = create_swedish_grid()
    cables_meta = [
        {
            "id": c.id,
            "name": c.name,
            "from_zone": c.from_zone,
            "to_zone": c.to_zone,
            "max_export_mw": c.max_export_mw,
            "cable_type": c.cable_type,
        }
        for c in grid.cables
    ]
    return render_template("index.html", default_date=default_date, cables=cables_meta)


@app.route("/api/simulate_hour", methods=["POST"])
def api_simulate_hour():
    data = request.get_json(force=True) or {}

    grid = create_swedish_grid()
    disabled_cables = set(data.get("disabled_cables", []))
    for cid in disabled_cables:
        try:
            grid.set_cable_status(cid, is_operational=False)
        except KeyError:
            pass

    inp = WeatherAndSystemInputs(
        wind_factor_north=float(data.get("wind_factor_north", 0.45)),
        wind_factor_south=float(data.get("wind_factor_south", 0.30)),
        solar_factor=float(data.get("solar_factor", 0.20)),
        temp_c_north=float(data.get("temp_c_north", -3.0)),
        temp_c_south=float(data.get("temp_c_south", 2.0)),
        hydro_reservoir_fill=float(data.get("hydro_reservoir_fill", 0.65)),
        nuclear_availability=float(data.get("nuclear_availability", 1.0)),
        gas_price_eur_mwh=float(data.get("gas_price_eur_mwh", 42.0)),
        hour_of_day=int(data.get("hour_of_day", 12)),
    )

    de_price = float(data.get("de_price_eur", 95.0))
    fi_price = float(data.get("fi_price_eur", 60.0))
    no1_price = float(data.get("no1_price_eur", 48.0))
    external_prices = {
        "FI": fi_price,
        "NO1": no1_price,
        "DK1": round(de_price * 0.88, 1),
        "DK2": round(de_price * 0.92, 1),
        "DE": de_price,
        "PL": round(de_price * 0.96, 1),
        "LT": round(de_price * 0.93, 1),
    }

    bids = build_swedish_system_bids(inp)
    res = clear_day_ahead_market(grid, bids, external_prices)

    merit_by_zone = {z: build_merit_order_data(z, bids, res) for z in grid.zones}

    cables_out = [
        {
            "id": cf.cable.id,
            "name": cf.cable.name,
            "from_zone": cf.cable.from_zone,
            "to_zone": cf.cable.to_zone,
            "flow_mw": cf.flow_mw,
            "max_pos_mw": cf.max_pos_mw,
            "max_neg_mw": cf.max_neg_mw,
            "is_operational": cf.cable.is_operational,
            "is_congested": cf.is_congested,
            "cable_type": cf.cable.cable_type,
        }
        for cf in res.cable_flows
    ]

    activated_by_zone = {z: [] for z in grid.zones}
    for ab in res.activated_blocks:
        b = ab.block
        if b.side == "SUPPLY" and b.volume_mw > 0.01:
            activated_by_zone[b.zone].append(
                {
                    "owner_name": b.owner_name,
                    "category": b.category,
                    "step_label": b.step_label,
                    "price_eur_mwh": b.price_eur_mwh,
                    "volume_mw": round(b.volume_mw, 1),
                    "activated_mw": round(ab.activated_mw, 1),
                    "utilization_pct": round(ab.utilization_pct, 1),
                }
            )

    return jsonify(
        {
            "zone_prices_eur": res.zone_prices_eur,
            "external_prices_eur": external_prices,
            "cables": cables_out,
            "merit_order": merit_by_zone,
            "activated_by_zone": activated_by_zone,
        }
    )


@app.route("/api/real_day", methods=["POST"])
def api_real_day():
    data = request.get_json(force=True) or {}
    default_date = (date.today() - timedelta(days=2)).isoformat()
    date_str = str(data.get("date", default_date))

    try:
        dataset = _get_cached_real_day(date_str)
    except Exception as exc:
        return jsonify({"error": f"Kunde inte hämta data för {date_str}: {exc}"}), 502

    grid = create_swedish_grid()
    for cid in data.get("disabled_cables", []):
        try:
            grid.set_cable_status(cid, is_operational=False)
        except KeyError:
            pass

    cal = CalibrationParams(
        hydro_reservoir_fill=float(data.get("hydro_reservoir_fill", 0.65)),
        nuclear_availability=float(data.get("nuclear_availability", 1.0)),
        gas_price_eur_mwh=float(data.get("gas_price_eur_mwh", 42.0)),
    )
    sim = simulate_day_against_real_data(dataset, grid, cal)
    return jsonify(sim)


@app.route("/api/producer_benchmark", methods=["POST"])
def api_producer_benchmark():
    data = request.get_json(force=True) or {}
    default_date = (date.today() - timedelta(days=2)).isoformat()
    date_str = str(data.get("date", default_date))

    try:
        dataset = _get_cached_real_day(date_str)
    except Exception as exc:
        return jsonify({"error": f"Kunde inte hämta data för {date_str}: {exc}"}), 502

    bench = benchmark_producer_on_real_day(
        dataset=dataset,
        zone=str(data.get("zone", "SE3")),
        asset_type=str(data.get("asset_type", "wind")),
        capacity_mw=float(data.get("capacity_mw", 10.0)),
        marginal_cost_eur=float(data.get("marginal_cost_eur", 1.5)),
        forecast_uncertainty_pct=float(data.get("forecast_uncertainty_pct", 0.22)),
        deficit_penalty_eur=float(data.get("deficit_penalty_eur", 38.0)),
        surplus_loss_eur=float(data.get("surplus_loss_eur", 14.0)),
    )
    return jsonify(bench)


@app.route("/api/tomorrow_ensemble_bid", methods=["POST"])
def api_tomorrow_ensemble_bid():
    """Spår A: Hämtar 50 riktiga ECMWF-väderscenarier för imorgon och optimerar
    en skarp Nord Pool Day-Ahead-budmatris med Stokastisk LP / CVaR.
    """
    data = request.get_json(force=True) or {}
    zone = str(data.get("zone", "SE3"))
    asset_type = str(data.get("asset_type", "wind"))
    capacity_mw = float(data.get("capacity_mw", 10.0))
    marginal_cost_eur = float(data.get("marginal_cost_eur", 1.5))
    risk_beta = float(data.get("risk_aversion_beta", 0.35))
    inspect_hour = int(data.get("inspect_hour", 12)) % 24

    try:
        ens = _get_cached_ensemble(zone)
        recent_days = load_recent_swedish_days(n_days=7)
    except Exception as exc:
        return jsonify({"error": f"Kunde inte hämta ensemble-/marknadsdata: {exc}"}), 502

    imb_model = EmpiricalImbalanceModel.fit_from_datasets(recent_days, zone=zone)
    asset = ProducerAsset(
        id=f"live_{asset_type}_{zone}",
        name=f"Min {'Vindpark' if asset_type == 'wind' else 'Solpark'} ({capacity_mw:.1f} MW, {zone})",
        zone=zone,
        capacity_mw=capacity_mw,
        marginal_cost_eur=marginal_cost_eur,
        curtailable=True,
    )

    mat_mw = ens.production_matrix_mw(asset_type, capacity_mw)  # (M, 24)
    summary = ens.hourly_summary(asset_type, capacity_mw)
    opt_strat = StochasticCVaRCurveStrategy(
        imbalance_model=imb_model,
        risk_aversion_beta=risk_beta,
        n_scenarios=100,
    )

    # Optimera morgondagens 24 timmar -> Nord Pool budmatris
    bid_matrix_rows = []
    opt_bid_at_35 = []
    opt_bid_at_105 = []
    inspect_opt_blocks = []

    for h in range(24):
        samples_h = mat_mw[:, h]
        blocks = opt_strat.optimize_curve_from_samples(asset, samples_h, seed=100 + h)
        if h == inspect_hour:
            inspect_opt_blocks = blocks

        def vol_at(p: float) -> float:
            return round(sum(b.volume_mw for b in blocks if b.price_eur_mwh <= p), 2)

        v_mc = vol_at(marginal_cost_eur)
        v_35 = vol_at(35.0)
        v_65 = vol_at(65.0)
        v_105 = vol_at(105.0)
        opt_bid_at_35.append(v_35)
        opt_bid_at_105.append(v_105)

        bid_matrix_rows.append(
            {
                "hour": ens.hours[h],
                "p10_mw": summary["p10"][h],
                "p50_mw": summary["p50"][h],
                "p90_mw": summary["p90"][h],
                "spread_mw": round(summary["p90"][h] - summary["p10"][h], 2),
                "bid_at_mc_mw": v_mc,
                "bid_at_35_mw": v_35,
                "bid_at_65_mw": v_65,
                "bid_at_105_mw": v_105,
            }
        )

    # Jämför budkurvor för den valda timmen (inspect_hour)
    fc_h = ProductionForecast(
        mean_mw=summary["mean"][inspect_hour],
        std_mw=max(0.05, summary["std"][inspect_hour]),
        max_mw=capacity_mw,
    )
    price_grid = list(range(-30, 141, 5))
    compare_strats = [
        ("1. Naiv P50 (-500 €)", NaiveP50Strategy().generate_bids(asset, fc_h)),
        ("2. Prisgolv P50", PriceFloorP50Strategy().generate_bids(asset, fc_h)),
        (
            f"3. Empirisk Newsvendor (P{int(round(imb_model.empirical_quantile*100))})",
            EmpiricalNewsvendorStrategy(imb_model).generate_bids(asset, fc_h),
        ),
        (opt_strat.name, inspect_opt_blocks),
    ]
    inspect_curves = []
    for name, blks in compare_strats:
        vols = [round(sum(b.volume_mw for b in blks if b.price_eur_mwh <= p), 2) for p in price_grid]
        inspect_curves.append({"name": name, "prices": price_grid, "volumes_mw": vols})

    # Skicka 15 exempel-medlemmar för snygg "spaghetti-fläkt" i grafen
    sample_members = [
        [round(float(x), 2) for x in mat_mw[m, :]]
        for m in range(min(15, mat_mw.shape[0]))
    ]

    return jsonify(
        {
            "target_date": ens.target_date,
            "zone": ens.zone,
            "location_name": ens.location_name,
            "model": ens.model,
            "n_members": ens.n_members,
            "asset_name": asset.name,
            "hours": ens.hours,
            "summary": summary,
            "sample_members": sample_members,
            "opt_bid_at_35": opt_bid_at_35,
            "opt_bid_at_105": opt_bid_at_105,
            "bid_matrix": bid_matrix_rows,
            "inspect_hour": ens.hours[inspect_hour],
            "inspect_curves": inspect_curves,
            "empirical_stats": {
                "n_hours": imb_model.n_hours,
                "mean_up_penalty_eur": imb_model.mean_up_penalty_eur,
                "mean_down_loss_eur": imb_model.mean_down_loss_eur,
                "prob_up_reg_pct": round(imb_model.prob_up_reg * 100, 1),
                "prob_down_reg_pct": round(imb_model.prob_down_reg * 100, 1),
                "empirical_quantile_pct": round(imb_model.empirical_quantile * 100, 1),
            },
        }
    )


@app.route("/api/multiday_backtest", methods=["POST"])
def api_multiday_backtest():
    """Spår A: Flerdygns-backtest (out-of-sample) på riktig svensk data (Open-Meteo + Nord Pool + eSett)."""
    data = request.get_json(force=True) or {}
    try:
        res = run_multiday_backtest(
            n_days=int(data.get("n_days", 14)),
            zone=str(data.get("zone", "SE3")),
            asset_type=str(data.get("asset_type", "wind")),
            capacity_mw=float(data.get("capacity_mw", 10.0)),
            marginal_cost_eur=float(data.get("marginal_cost_eur", 1.5)),
            forecast_uncertainty_pct=float(data.get("forecast_uncertainty_pct", 0.22)),
            risk_aversion_beta=float(data.get("risk_aversion_beta", 0.35)),
        )
    except Exception as exc:
        return jsonify({"error": f"Backtest misslyckades: {exc}"}), 502
    return jsonify(res)


_PAPER_SCHEDULER = PaperTradingScheduler()


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify(
        {
            "status": "ok",
            "scheduler_247_running": _PAPER_SCHEDULER.is_running,
        }
    )


@app.route("/api/paper_trading/status", methods=["GET"])
def api_paper_trading_status():
    return jsonify(get_paper_trading_overview(scheduler_running=_PAPER_SCHEDULER.is_running))


@app.route("/api/paper_trading/config", methods=["POST"])
def api_paper_trading_config():
    data = request.get_json(force=True) or {}
    cfg = load_paper_config()
    if "zone" in data and data["zone"] in ("SE1", "SE2", "SE3", "SE4"):
        cfg.zone = str(data["zone"])
    if "asset_type" in data and data["asset_type"] in ("wind", "solar"):
        cfg.asset_type = str(data["asset_type"])
    if "capacity_mw" in data:
        cfg.capacity_mw = max(0.5, float(data["capacity_mw"]))
    if "marginal_cost_eur" in data:
        cfg.marginal_cost_eur = float(data["marginal_cost_eur"])
    if "risk_aversion_beta" in data:
        cfg.risk_aversion_beta = max(0.0, min(1.0, float(data["risk_aversion_beta"])))
    if "lock_hour_cet" in data:
        cfg.lock_hour_cet = max(0, min(23, int(data["lock_hour_cet"])))
    if "lock_minute_cet" in data:
        cfg.lock_minute_cet = max(0, min(59, int(data["lock_minute_cet"])))
    save_paper_config(cfg)
    return jsonify(get_paper_trading_overview(scheduler_running=_PAPER_SCHEDULER.is_running))


@app.route("/api/paper_trading/run_now", methods=["POST"])
def api_paper_trading_run_now():
    data = request.get_json(silent=True) or {}
    force_lock = bool(data.get("force_lock", False))
    try:
        cycle_res = _PAPER_SCHEDULER.trigger_now(force_lock=force_lock, allow_lock_anytime=True)
        overview = get_paper_trading_overview(scheduler_running=_PAPER_SCHEDULER.is_running)
        overview["last_cycle"] = cycle_res
        return jsonify(overview)
    except Exception as exc:
        return jsonify({"error": f"Kunde inte köra 24/7-cykel: {exc}"}), 502


def _check_port_free(host: str, port: int) -> None:
    """Kontrollerar på Windows/Unix att ingen annan process redan ligger och håller porten."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind((host, port))
        except OSError as exc:
            raise SystemExit(
                f"Port {port} används redan av en annan process! Stäng den gamla servern först."
            ) from exc


def run_server(
    host: str = "127.0.0.1",
    port: int = 8050,
    debug: bool = False,
    with_247: bool = False,
) -> None:
    _check_port_free(host, port)
    if with_247:
        _PAPER_SCHEDULER.start()
        print("24/7 Paper Trading-schemaläggare startad i bakgrunden.", flush=True)
    print(f"\nElbud Dashboard startad på http://{host}:{port}\n", flush=True)
    if not debug:
        try:
            from waitress import serve
            serve(app, host=host, port=port, threads=6, channel_timeout=30)
            return
        except ImportError:
            pass
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    app.run(host=host, port=port, debug=debug, threaded=True, use_reloader=False)
