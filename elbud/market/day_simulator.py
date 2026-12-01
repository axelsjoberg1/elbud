"""24-timmars dygns- och kalibreringssimulator samt Merit Order-kurvbyggare (Steg 3 & 4)."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np

from elbud.agents.strategies import (
    NaiveP50Strategy,
    OptimalQuantileCurveStrategy,
    PassiveDispatch,
    PriceFloorP50Strategy,
    ProducerAsset,
    ProductionForecast,
    SmartRealtimeCapDispatch,
    SpotCurtailmentDispatch,
)
from elbud.agents.system import WeatherAndSystemInputs, build_swedish_system_bids
from elbud.grid.cables import PowerGrid
from elbud.inputs.market_data import RealDayDataset
from elbud.market.clearing import MarketClearingResult, clear_day_ahead_market
from elbud.market.curve import BidBlock, cleared_volume_at_price
from elbud.market.settlement import (
    HourlySettlement,
    StrategyBenchmarkSummary,
    summarize_benchmark,
)


@dataclass
class CalibrationParams:
    """Kalibrerbara systemparametrar för att matcha modellen mot riktiga utfall."""

    hydro_reservoir_fill: float = 0.65
    nuclear_availability: float = 1.0
    gas_price_eur_mwh: float = 42.0
    external_prices_eur: Optional[Dict[str, float]] = None

    def get_external_prices(self) -> Dict[str, float]:
        if self.external_prices_eur is not None:
            return self.external_prices_eur
        base = self.gas_price_eur_mwh
        return {
            "FI": round(base * 1.4, 1),
            "NO1": round(base * 1.15, 1),
            "DK1": round(base * 1.9, 1),
            "DK2": round(base * 2.0, 1),
            "DE": round(base * 2.3, 1),
            "PL": round(base * 2.2, 1),
            "LT": round(base * 2.1, 1),
        }


def build_merit_order_data(
    zone: str,
    bid_blocks: List[BidBlock],
    clearing_result: MarketClearingResult,
) -> Dict:
    """Bygger färdiga stegkurvor för Merit Order (Utbud) och Efterfrågan i ett elområde.

    Inkluderar nettoimport (på utbudssidan) respektive nettoexport (på efterfrågesidan)
    så att skärningspunkten i grafen visuellt träffar exakt det lokala spotpriset.
    """
    spot_price = clearing_result.zone_prices_eur[zone]
    activated_map = {id(ab.block): ab.activated_mw for ab in clearing_result.activated_blocks}

    # Räkna ut nettoflöde in i (+) eller ut ur (-) elområdet
    net_import_mw = 0.0
    for cf in clearing_result.cable_flows:
        if cf.cable.to_zone == zone:
            net_import_mw += cf.flow_mw
        elif cf.cable.from_zone == zone:
            net_import_mw -= cf.flow_mw

    supply_blocks = [b for b in bid_blocks if b.zone == zone and b.side == "SUPPLY" and b.volume_mw > 0.01]
    demand_blocks = [b for b in bid_blocks if b.zone == zone and b.side == "DEMAND" and b.volume_mw > 0.01]

    # Sortera utbud billigast -> dyrast; efterfrågan högst betalningsvilja -> lägst
    supply_blocks.sort(key=lambda b: b.price_eur_mwh)
    demand_blocks.sort(key=lambda b: -b.price_eur_mwh)

    supply_segments = []
    cum_mw = 0.0

    # Nettoimport visas längst till vänster som inflöde till zonen
    if net_import_mw > 1.0:
        supply_segments.append(
            {
                "x0": 0.0,
                "x1": round(net_import_mw, 1),
                "price": round(min(spot_price, -15.0), 1),
                "category": "Nettoimport (Kablar)",
                "label": f"Nettoimport via kablar ({net_import_mw:.0f} MW)",
                "activated_mw": round(net_import_mw, 1),
                "volume_mw": round(net_import_mw, 1),
            }
        )
        cum_mw += net_import_mw

    for b in supply_blocks:
        x0 = cum_mw
        x1 = cum_mw + b.volume_mw
        supply_segments.append(
            {
                "x0": round(x0, 1),
                "x1": round(x1, 1),
                "price": round(b.price_eur_mwh, 2),
                "category": b.category,
                "label": f"{b.owner_name} – {b.step_label}" if b.step_label else b.owner_name,
                "activated_mw": round(activated_map.get(id(b), 0.0), 1),
                "volume_mw": round(b.volume_mw, 1),
            }
        )
        cum_mw = x1

    # Efterfrågekurva (klippt visuellt till rimligt y-tak så grafen förblir lättläst)
    demand_points_x: List[float] = []
    demand_points_y: List[float] = []
    dem_cum = 0.0

    # Nettoexport drar el ur zonen -> läggs till på efterfrågesidan
    if net_import_mw < -1.0:
        exp_mw = abs(net_import_mw)
        cap_y = max(250.0, spot_price + 80.0)
        demand_points_x.extend([0.0, round(exp_mw, 1)])
        demand_points_y.extend([round(cap_y, 1), round(cap_y, 1)])
        dem_cum += exp_mw

    for b in demand_blocks:
        vis_price = min(b.price_eur_mwh, max(250.0, spot_price + 80.0))
        demand_points_x.extend([round(dem_cum, 1), round(dem_cum + b.volume_mw, 1)])
        demand_points_y.extend([round(vis_price, 1), round(vis_price, 1)])
        dem_cum += b.volume_mw

    # Beräkna total klarerad volym i zonen (lokal produktion + ev. nettoimport)
    local_prod_mw = sum(
        ab.activated_mw
        for ab in clearing_result.activated_blocks
        if ab.block.zone == zone and ab.block.side == "SUPPLY"
    )
    cleared_x = round(local_prod_mw + max(0.0, net_import_mw), 1)

    return {
        "zone": zone,
        "spot_price_eur": spot_price,
        "net_import_mw": round(net_import_mw, 1),
        "cleared_volume_mw": cleared_x,
        "supply_segments": supply_segments,
        "demand_x": demand_points_x,
        "demand_y": demand_points_y,
    }


def simulate_day_against_real_data(
    dataset: RealDayDataset,
    grid: PowerGrid,
    calibration: CalibrationParams,
) -> Dict:
    """Kör vår Day-Ahead-marknadsmotor timme för timme (00–23) med riktigt svenskt väder
    och jämför modellens simulerade spotpriser med verkliga Nord Pool-priser.
    """
    hours = [f"{h:02d}:00" for h in range(24)]
    sim_prices: Dict[str, List[float]] = {z: [] for z in grid.zones}
    # Aktiverad produktion per zon och kraftslag: zone -> category -> [24 floats]
    gen_by_zone_cat: Dict[str, Dict[str, List[float]]] = {
        z: defaultdict(lambda: [0.0] * 24) for z in grid.zones
    }

    ext_prices = calibration.get_external_prices()

    for h in range(24):
        # Kombinera norra (SE1/SE2) och södra (SE3/SE4) väderfaktorer från Open-Meteo
        w_n = 0.35 * dataset.weather["SE1"].wind_factors[h] + 0.65 * dataset.weather["SE2"].wind_factors[h]
        w_s = 0.65 * dataset.weather["SE3"].wind_factors[h] + 0.35 * dataset.weather["SE4"].wind_factors[h]
        sol = 0.60 * dataset.weather["SE3"].solar_factors[h] + 0.40 * dataset.weather["SE4"].solar_factors[h]
        t_n = 0.4 * dataset.weather["SE1"].temp_c[h] + 0.6 * dataset.weather["SE2"].temp_c[h]
        t_s = 0.65 * dataset.weather["SE3"].temp_c[h] + 0.35 * dataset.weather["SE4"].temp_c[h]

        # Enkel dygnsvariation på utlandspriserna (dyrare morgon/kväll, billigare natt/mitt på dagen)
        diurnal_ext = 0.85 if h < 6 else (1.15 if (7 <= h <= 10 or 17 <= h <= 20) else 0.98)
        hourly_ext = {k: round(v * diurnal_ext, 1) for k, v in ext_prices.items()}

        inp = WeatherAndSystemInputs(
            wind_factor_north=w_n,
            wind_factor_south=w_s,
            solar_factor=sol,
            temp_c_north=t_n,
            temp_c_south=t_s,
            hydro_reservoir_fill=calibration.hydro_reservoir_fill,
            nuclear_availability=calibration.nuclear_availability,
            gas_price_eur_mwh=calibration.gas_price_eur_mwh,
            hour_of_day=h,
        )
        bids = build_swedish_system_bids(inp)
        res = clear_day_ahead_market(grid, bids, hourly_ext)

        for z in grid.zones:
            sim_prices[z].append(res.zone_prices_eur[z])

        for ab in res.activated_blocks:
            b = ab.block
            if b.side == "SUPPLY":
                gen_by_zone_cat[b.zone][b.category][h] = round(
                    gen_by_zone_cat[b.zone][b.category][h] + ab.activated_mw, 1
                )

    # Beräkna kalibreringsmått (MAE och medelfel/bias) mot faktiska Nord Pool-priser
    metrics: Dict[str, Dict[str, Optional[float]]] = {}
    for z in grid.zones:
        act = dataset.actual_spot_eur[z]
        sim = sim_prices[z]
        pairs = [(s, a) for s, a in zip(sim, act) if a is not None]
        if pairs:
            mae = round(sum(abs(s - a) for s, a in pairs) / len(pairs), 2)
            bias = round(sum(s - a for s, a in pairs) / len(pairs), 2)
            act_avg = round(sum(a for _, a in pairs) / len(pairs), 2)
        else:
            mae, bias, act_avg = None, None, None
        sim_avg = round(sum(sim) / len(sim), 2)
        metrics[z] = {
            "mae_eur": mae,
            "bias_eur": bias,
            "actual_avg_eur": act_avg,
            "sim_avg_eur": sim_avg,
        }

    return {
        "date": dataset.target_date,
        "source_note": dataset.source_note,
        "hours": hours,
        "simulated_spot_eur": sim_prices,
        "actual_spot_eur": dataset.actual_spot_eur,
        "actual_imbalance_eur": {z: dataset.actual_imbalance[z].imbalance_price_eur for z in grid.zones},
        "generation_by_zone": {z: dict(cats) for z, cats in gen_by_zone_cat.items()},
        "weather": {
            z: {
                "location": w.location_name,
                "temp_c": w.temp_c,
                "wind_ms": w.wind_speed_100m_ms,
                "solar_wm2": w.solar_rad_wm2,
                "wind_factors": w.wind_factors,
                "solar_factors": w.solar_factors,
            }
            for z, w in dataset.weather.items()
        },
        "metrics": metrics,
    }


def benchmark_producer_on_real_day(
    dataset: RealDayDataset,
    zone: str = "SE3",
    asset_type: str = "wind",
    capacity_mw: float = 10.0,
    marginal_cost_eur: float = 1.5,
    forecast_uncertainty_pct: float = 0.22,
    deficit_penalty_eur: float = 38.0,
    surplus_loss_eur: float = 14.0,
    n_trials: int = 30,
) -> Dict:
    """Utvärderar de tre budstrategierna på ett riktigt svenskt dygn (faktiska spot- & eSett-obalanspriser).

    Kör `n_trials` stokastiska prognosfels-utfall per timme och redovisar både förväntat
    dygnsresultat (snitt över utfallen) och ett exempel på budkurvan vid dagens starkaste timme.
    """
    asset = ProducerAsset(
        id=f"my_{asset_type}_{zone}",
        name=f"Min {'Vindpark' if asset_type == 'wind' else 'Solpark'} ({capacity_mw:.1f} MW, {zone})",
        zone=zone,
        capacity_mw=capacity_mw,
        marginal_cost_eur=marginal_cost_eur,
        curtailable=True,
    )

    competitors = [
        (NaiveP50Strategy(), PassiveDispatch()),
        (PriceFloorP50Strategy(), SpotCurtailmentDispatch()),
        (
            OptimalQuantileCurveStrategy(
                expected_deficit_penalty_eur=deficit_penalty_eur,
                expected_surplus_loss_eur=surplus_loss_eur,
            ),
            SmartRealtimeCapDispatch(),
        ),
    ]

    w_zone = dataset.weather[zone]
    factors = w_zone.wind_factors if asset_type == "wind" else w_zone.solar_factors
    spot_series = dataset.actual_spot_eur[zone]
    imb_series = dataset.actual_imbalance[zone].imbalance_price_eur
    dir_series = dataset.actual_imbalance[zone].main_direction

    rng = np.random.default_rng(seed=2026)
    records_by_comp: Dict[int, List[HourlySettlement]] = {i: [] for i in range(len(competitors))}

    # Hitta den mest representativa timmen (högst produktion) för att rita exempel-budkurvan
    peak_hour = int(np.argmax(factors))
    peak_mean = max(0.5, capacity_mw * factors[peak_hour])
    peak_std = max(0.2, peak_mean * forecast_uncertainty_pct)
    peak_forecast = ProductionForecast(mean_mw=peak_mean, std_mw=peak_std, max_mw=capacity_mw)

    # Bygg jämförande kurvpunkter (pris -40 till 120 EUR/MWh) för visualisering av budkurvan
    price_grid = list(range(-40, 121, 5))
    bid_curves_plot = []
    for bid_strat, _ in competitors:
        blocks = bid_strat.generate_bids(asset, peak_forecast)
        vols = []
        for p in price_grid:
            v = sum(b.volume_mw for b in blocks if b.price_eur_mwh <= p)
            vols.append(round(v, 2))
        bid_curves_plot.append({"name": bid_strat.name, "prices": price_grid, "volumes_mw": vols})

    valid_hours = 0
    for h in range(24):
        spot_p = spot_series[h]
        imb_p = imb_series[h]
        if spot_p is None:
            continue
        if imb_p is None:
            imb_p = spot_p
        valid_hours += 1

        mean_mw = capacity_mw * factors[h]
        std_mw = max(0.05, mean_mw * forecast_uncertainty_pct)
        forecast = ProductionForecast(mean_mw=mean_mw, std_mw=std_mw, max_mw=capacity_mw)

        # Beräkna budkurvan och avropad Day-Ahead-volym EN gång per timme (istället för n_trials gånger!)
        cleared_by_comp = []
        for bid_strat, _ in competitors:
            blocks = bid_strat.generate_bids(asset, forecast)
            cleared_by_comp.append(round(cleared_volume_at_price(blocks, spot_p), 3))

        # Korrelera delvis producentens prognosfel med systemets faktiska reglerriktning (dir_series[h])
        # dir > 0 betyder uppreglering (systemet saknar el -> vinden blåste ofta mindre än prognos)
        sys_dir = dir_series[h] if h < len(dir_series) else 0.0
        bias_shift = -0.35 * std_mw * np.sign(sys_dir) if abs(sys_dir) > 0.1 else 0.0

        errs = rng.normal(bias_shift, std_mw, size=n_trials)
        for err in errs:
            actual_mw = max(0.0, min(capacity_mw, mean_mw + float(err)))
            for idx, (bid_strat, disp_pol) in enumerate(competitors):
                q_da = cleared_by_comp[idx]
                w_act = round(
                    disp_pol.decide_output_mw(
                        asset=asset,
                        available_weather_mw=actual_mw,
                        cleared_da_mw=q_da,
                        spot_price_eur=spot_p,
                        imbalance_price_eur=imb_p,
                    ),
                    3,
                )
                imb_mw = round(w_act - q_da, 3)
                da_rev = q_da * spot_p
                imb_cf = imb_mw * imb_p
                cost = w_act * asset.marginal_cost_eur
                records_by_comp[idx].append(
                    HourlySettlement(
                        strategy_name=bid_strat.name,
                        dispatch_name=disp_pol.name,
                        spot_price_eur=spot_p,
                        imbalance_price_eur=imb_p,
                        forecast_p50_mw=mean_mw,
                        cleared_da_mw=q_da,
                        available_weather_mw=round(actual_mw, 3),
                        actual_output_mw=w_act,
                        imbalance_mw=imb_mw,
                        da_revenue_eur=round(da_rev, 2),
                        imbalance_cashflow_eur=round(imb_cf, 2),
                        production_cost_eur=round(cost, 2),
                        net_profit_eur=round(da_rev + imb_cf - cost, 2),
                    )
                )

    summaries: List[Dict] = []
    if valid_hours > 0:
        for idx in range(len(competitors)):
            s: StrategyBenchmarkSummary = summarize_benchmark(records_by_comp[idx])
            # Dela med n_trials för att visa genomsnittligt resultat för 1 dygn (24 timmar)
            summaries.append(
                {
                    "strategy_name": s.strategy_name,
                    "dispatch_name": s.dispatch_name,
                    "da_sold_mwh": round(s.total_da_sold_mwh / n_trials, 2),
                    "actual_output_mwh": round(s.total_actual_output_mwh / n_trials, 2),
                    "abs_imbalance_mwh": round(s.total_abs_imbalance_mwh / n_trials, 2),
                    "da_revenue_eur": round(s.total_da_revenue_eur / n_trials, 1),
                    "imbalance_cashflow_eur": round(s.total_imbalance_cashflow_eur / n_trials, 1),
                    "net_profit_eur": round(s.total_net_profit_eur / n_trials, 1),
                    "capture_price_eur_mwh": s.capture_price_eur_mwh,
                }
            )

    return {
        "asset_name": asset.name,
        "date": dataset.target_date,
        "zone": zone,
        "valid_hours": valid_hours,
        "peak_hour": f"{peak_hour:02d}:00",
        "peak_forecast_mean_mw": round(peak_mean, 2),
        "peak_forecast_std_mw": round(peak_std, 2),
        "bid_curves": bid_curves_plot,
        "summaries": summaries,
    }
