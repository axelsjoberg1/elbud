"""Körbar demonstration av Elbud (Steg 1 & Steg 2):
- Del 1: Day-Ahead Marknadsclearing i SE1-SE4, fysiska kablar/kabelfel och aktiverad produktion.
- Del 2: Realtids-obalanspriser i SE1-SE4 och utvärdering av budstrategier för en enskild producent.
"""

import numpy as np
from rich.console import Console
from rich.table import Table

from elbud.agents.small_producer import SmallWindOrSolarProducer
from elbud.agents.system import (
    WeatherAndSystemInputs,
    build_swedish_system_bids,
)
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
from elbud.grid.cables import create_swedish_grid
from elbud.market.clearing import clear_day_ahead_market
from elbud.market.imbalance import simulate_realtime_imbalance_prices
from elbud.market.settlement import settle_producer_hour, summarize_benchmark

console = Console()


def run_demo() -> None:
    console.print("\n[bold cyan]=== ELBUD: Day-Ahead & Obalanssimulator (SE1–SE4) ===[/bold cyan]\n")

    # =========================================================================
    # DEL 1: DAY-AHEAD MARKNADSCLEARING, KABELBROTT & AKTIVERAD PRODUKTION
    # =========================================================================
    grid = create_swedish_grid()

    da_forecast_inputs = WeatherAndSystemInputs(
        wind_factor_north=0.50,
        wind_factor_south=0.25,
        solar_factor=0.20,
        temp_c_north=-4.0,
        temp_c_south=1.0,
        hydro_reservoir_fill=0.60,
        nuclear_availability=1.0,
        gas_price_eur_mwh=45.0,
    )
    external_prices = {
        "FI": 68.0,
        "NO1": 52.0,
        "DK1": 88.0,
        "DK2": 92.0,
        "DE": 115.0,
        "PL": 110.0,
        "LT": 105.0,
    }

    my_producer = SmallWindOrSolarProducer(
        name="Min Vindpark SE3 (10 MW)",
        zone="SE3",
        capacity_mw=10.0,
        forecast_mean_mw=6.5,
        forecast_std_mw=1.8,
    )
    system_bids = build_swedish_system_bids(da_forecast_inputs) + my_producer.create_optimal_curve_bid()

    # Scenario A: Alla kablar i full drift
    res_normal = clear_day_ahead_market(grid, system_bids, external_prices)

    # Scenario B: SydVästlänken (SE3->SE4) och Snitt 2 Väst (SE2->SE3) ur drift
    grid.set_cable_status("sydvastlanken", is_operational=False)
    grid.set_cable_status("snitt2_west", is_operational=False)
    res_outage = clear_day_ahead_market(grid, system_bids, external_prices)

    price_table = Table(title="1. Day-Ahead Spotpriser per Elområde (EUR/MWh) – Normal drift vs. Kabelfel")
    price_table.add_column("Elområde", style="bold")
    price_table.add_column("Spotpris (Alla kablar OK)", justify="right", style="green")
    price_table.add_column("Spotpris (SydVästlänken + Snitt 2 Väst ur drift)", justify="right", style="yellow")
    for z in grid.zones:
        price_table.add_row(z, f"{res_normal.zone_prices_eur[z]:.2f} €", f"{res_outage.zone_prices_eur[z]:.2f} €")
    console.print(price_table)

    prod_table = Table(title=f"2. Aktiverad Produktion i SE3 vid Kabelfel (Spotpris: {res_outage.zone_prices_eur['SE3']:.2f} EUR/MWh)")
    prod_table.add_column("Aktör / Kraftslag")
    prod_table.add_column("Steg / Kommentar")
    prod_table.add_column("Budpris", justify="right")
    prod_table.add_column("Tillgänglig MW", justify="right")
    prod_table.add_column("Aktiverad MW", justify="right", style="bold cyan")
    for ab in res_outage.activated_blocks:
        b = ab.block
        if b.zone == "SE3" and b.side == "SUPPLY":
            prod_table.add_row(
                b.owner_name,
                b.step_label,
                f"{b.price_eur_mwh:.1f} €",
                f"{b.volume_mw:.2f} MW",
                f"{ab.activated_mw:.2f} MW ({ab.utilization_pct:.0f}%)",
            )
    console.print(prod_table)

    # =========================================================================
    # DEL 2 (STEG 2): SYSTEMETS OBALANS & TÄVLING MELLAN BUDSTRATEGIER
    # =========================================================================
    # Återställ kablarna och simulera vad som händer under leveranstimmen när det
    # faktiskt blåser MINDRE i södra Sverige (0.16 istället för prognosens 0.25)
    grid_rt = create_swedish_grid()
    actual_rt_inputs = WeatherAndSystemInputs(
        wind_factor_north=0.48,
        wind_factor_south=0.16,  # Vinden svek i SE3/SE4!
        solar_factor=0.18,
        temp_c_north=-4.0,
        temp_c_south=0.0,        # 1 grad kallare -> högre förbrukning
        hydro_reservoir_fill=0.60,
        nuclear_availability=1.0,
        gas_price_eur_mwh=45.0,
    )
    imbalance_states = simulate_realtime_imbalance_prices(
        grid=grid_rt,
        da_forecast_inputs=da_forecast_inputs,
        da_result=res_normal,
        actual_realtime_inputs=actual_rt_inputs,
        external_prices_eur=external_prices,
    )

    imb_table = Table(title="3. Systemets Obalansmarknad i Realtid (När vinden blev lägre än prognos)")
    imb_table.add_column("Elområde", style="bold")
    imb_table.add_column("Day-Ahead Spotpris", justify="right")
    imb_table.add_column("Systemets Obalans (MW)", justify="right")
    imb_table.add_column("Reglerriktning")
    imb_table.add_column("Obalanspris (Real-Time)", justify="right", style="bold magenta")
    for z, st in imbalance_states.items():
        imb_table.add_row(
            z,
            f"{st.spot_price_eur:.2f} €",
            f"{st.net_system_imbalance_mw:+.0f} MW",
            st.regulation_direction,
            f"{st.imbalance_price_eur:.2f} €",
        )
    console.print(imb_table)

    # --- Simulera 200 timmar med varierande prognosfel, minuspriser och pristoppar ---
    asset = ProducerAsset(
        id="wind_se3_10mw",
        name="Min Vindpark SE3 (10 MW)",
        zone="SE3",
        capacity_mw=10.0,
        marginal_cost_eur=1.5,
        curtailable=True,
    )

    competitors = [
        (NaiveP50Strategy(), PassiveDispatch()),
        (PriceFloorP50Strategy(), SpotCurtailmentDispatch()),
        (OptimalQuantileCurveStrategy(expected_deficit_penalty_eur=38.0, expected_surplus_loss_eur=14.0), SmartRealtimeCapDispatch()),
    ]

    rng = np.random.default_rng(seed=42)
    n_hours = 200
    records_by_comp = {i: [] for i in range(len(competitors))}

    for _ in range(n_hours):
        # Prognos kl 12:00 dagen före
        fc_mean = float(rng.uniform(2.5, 8.0))
        fc_std = float(rng.uniform(1.0, 2.2))
        forecast = ProductionForecast(mean_mw=fc_mean, std_mw=fc_std, max_mw=asset.capacity_mw)

        # Faktiskt vindutfall nästa dag (korrelerat med systemets vindöverskott/underskott!)
        forecast_error = float(rng.normal(0.0, fc_std))
        actual_avail_mw = max(0.0, min(asset.capacity_mw, fc_mean + forecast_error))

        # Spotpris (inklusive ~15% timmar med minuspriser när det blåser mycket)
        if rng.random() < 0.16:
            spot_p = float(rng.uniform(-35.0, -2.0))
        else:
            spot_p = float(rng.uniform(8.0, 95.0))

        # Asymmetriskt obalanspris:
        # När det blåser MINDRE än prognos (forecast_error < 0) har hela systemet brist -> Dyr uppreglering!
        # När det blåser MER än prognos (forecast_error > 0) har systemet överskott -> Lågt/negativt obalanspris!
        if forecast_error < -0.2:
            imb_p = spot_p + float(rng.uniform(22.0, 60.0))
        elif forecast_error > 0.2:
            imb_p = spot_p - float(rng.uniform(12.0, 32.0))
        else:
            imb_p = spot_p

        for idx, (bid_strat, disp_pol) in enumerate(competitors):
            rec = settle_producer_hour(
                asset=asset,
                forecast=forecast,
                bidding_strategy=bid_strat,
                dispatch_policy=disp_pol,
                spot_price_eur=round(spot_p, 2),
                imbalance_price_eur=round(imb_p, 2),
                available_weather_mw=actual_avail_mw,
            )
            records_by_comp[idx].append(rec)

    bench_table = Table(title=f"4. Utvärdering av Budstrategier över {n_hours} leveranstimmar (Min Vindpark 10 MW i SE3)")
    bench_table.add_column("Budstrategi (Day-Ahead)", style="bold")
    bench_table.add_column("Styrstrategi (Real-Time)")
    bench_table.add_column("Sålt DA (MWh)", justify="right")
    bench_table.add_column("Producerat (MWh)", justify="right")
    bench_table.add_column("DA-Intäkt (€)", justify="right")
    bench_table.add_column("Obalansnetto (€)", justify="right")
    bench_table.add_column("Nettovinst (€)", justify="right", style="bold green")
    bench_table.add_column("Capture Price", justify="right", style="bold cyan")

    for idx in range(len(competitors)):
        s = summarize_benchmark(records_by_comp[idx])
        bench_table.add_row(
            s.strategy_name,
            s.dispatch_name,
            f"{s.total_da_sold_mwh:.1f}",
            f"{s.total_actual_output_mwh:.1f}",
            f"{s.total_da_revenue_eur:,.0f} €",
            f"{s.total_imbalance_cashflow_eur:+,.0f} €",
            f"{s.total_net_profit_eur:,.0f} €",
            f"{s.capture_price_eur_mwh:.2f} €/MWh",
        )

    console.print(bench_table)


if __name__ == "__main__":
    run_demo()
