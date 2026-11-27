"""Körbar demonstration av Elbud: Visar elområden, kablar, kabelbrott, aktiverad produktion och optimal budgivning."""

from rich.console import Console
from rich.table import Table

from elbud.agents.small_producer import SmallWindOrSolarProducer
from elbud.agents.system import WeatherAndSystemInputs, build_swedish_system_bids
from elbud.grid.cables import create_swedish_grid
from elbud.market.clearing import clear_day_ahead_market

console = Console()


def run_demo() -> None:
    console.print("\n[bold cyan]=== ELBUD: Day-Ahead Marknads- & Budsimulator (SE1–SE4) ===[/bold cyan]\n")

    # 1. Skapa stamnätet med alla enskilda kablar
    grid = create_swedish_grid()

    # 2. Sätt omvärldsdata (väder, temperatur, magasinsnivå, grannländernas priser)
    inputs = WeatherAndSystemInputs(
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

    # 3. Skapa vår lilla producent i SE3 och hämta dess optimala budkurva
    my_producer = SmallWindOrSolarProducer(
        name="Min Vindpark SE3 (10 MW)", zone="SE3", capacity_mw=10.0, forecast_mean_mw=6.5, forecast_std_mw=1.8
    )
    system_bids = build_swedish_system_bids(inputs) + my_producer.create_optimal_curve_bid()

    # 4. Kör marknadsclearing (Scenario A: Alla kablar i full drift)
    res_normal = clear_day_ahead_market(grid, system_bids, external_prices)

    # 5. Scenario B: Vad händer om SydVästlänken (1200 MW SE3->SE4) och Snitt 2 Väst (4500 MW SE2->SE3) ligger nere?
    grid.set_cable_status("sydvastlanken", is_operational=False)
    grid.set_cable_status("snitt2_west", is_operational=False)
    res_outage = clear_day_ahead_market(grid, system_bids, external_prices)

    # --- TABELL 1: Spotpriser i SE1-SE4 före och efter kabelfel ---
    price_table = Table(title="Spotpriser per Elområde (EUR/MWh) – Normal drift vs. Kabelfel")
    price_table.add_column("Elområde", style="bold")
    price_table.add_column("Spotpris (Alla kablar OK)", justify="right", style="green")
    price_table.add_column("Spotpris (SydVästlänken + Snitt 2 Väst ur drift)", justify="right", style="yellow")
    for z in grid.zones:
        price_table.add_row(z, f"{res_normal.zone_prices_eur[z]:.2f} €", f"{res_outage.zone_prices_eur[z]:.2f} €")
    console.print(price_table)

    # --- TABELL 2: Status och flöden på kablarna under kabelfelet ---
    cable_table = Table(title="Fysiska Kablar & Snitt (Scenario: Kabelfel)")
    cable_table.add_column("Kabel / Snitt")
    cable_table.add_column("Från -> Till")
    cable_table.add_column("Status")
    cable_table.add_column("Flöde (MW)", justify="right")
    cable_table.add_column("Max Kapacitet", justify="right")
    for cf in res_outage.cable_flows:
        status = "[red]UR DRIFT[/red]" if not cf.cable.is_operational else (
            "[bold yellow]FLASKHALS (100%)[/bold yellow]" if cf.is_congested else "[green]OK[/green]"
        )
        max_mw = cf.max_pos_mw if cf.flow_mw >= 0 else cf.max_neg_mw  # Kapacitet i flödets riktning
        cable_table.add_row(
            cf.cable.name,
            f"{cf.cable.from_zone} -> {cf.cable.to_zone}",
            status,
            f"{cf.flow_mw:+.0f} MW",
            f"{max_mw:.0f} MW",
        )
    console.print(cable_table)

    # --- TABELL 3: Vilka producenter/kraftslag aktiverades i SE3? ---
    prod_table = Table(title=f"Aktiverad Produktion i SE3 (Spotpris: {res_outage.zone_prices_eur['SE3']:.2f} EUR/MWh)")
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


if __name__ == "__main__":
    run_demo()
