"""Flask-backend för Elbuds interaktiva marknadssimulator och budlabb."""

from datetime import date, timedelta
import logging
import socket
import threading
import time
from typing import Dict
from flask import Flask, g, jsonify, render_template, request

from elbud.agents.system import WeatherAndSystemInputs, build_swedish_system_bids
from elbud.grid.cables import create_swedish_grid
from elbud.inputs.market_data import RealDayDataset, fetch_real_swedish_day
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

# Trådsäker minnescache per datum så att parallella anrop aldrig dubbelhämtar externa API:er
_REAL_DAY_CACHE: Dict[str, RealDayDataset] = {}
_CACHE_LOCK = threading.Lock()


def _get_cached_real_day(date_str: str) -> RealDayDataset:
    with _CACHE_LOCK:
        if date_str not in _REAL_DAY_CACHE:
            target = date.fromisoformat(date_str)
            _REAL_DAY_CACHE[date_str] = fetch_real_swedish_day(target)
        return _REAL_DAY_CACHE[date_str]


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


def run_server(host: str = "127.0.0.1", port: int = 8050, debug: bool = False) -> None:
    _check_port_free(host, port)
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
