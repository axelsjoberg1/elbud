"""CLI-verktyg för flerdygns-backtest (Out-of-Sample) på riktig svensk elmarknadsdata.

Exempel:
  python run_backtest.py
  python run_backtest.py --days 21 --zone SE3 --asset-type wind --capacity 10
  python run_backtest.py --days 30 --zone SE4 --asset-type solar --save
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from elbud.market.backtester import run_multiday_backtest

BACKTEST_OUT_DIR = Path(__file__).resolve().parent / "data" / "backtests"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Kör out-of-sample flerdygns-backtest på riktig svensk data (Open-Meteo + Nord Pool + eSett)."
    )
    parser.add_argument("--days", type=int, default=14, help="Antal dagar (6–60, standard: 14)")
    parser.add_argument("--zone", default="SE3", choices=["SE1", "SE2", "SE3", "SE4"], help="Elområde (standard: SE3)")
    parser.add_argument("--asset-type", default="wind", choices=["wind", "solar"], help="Kraftslag (standard: wind)")
    parser.add_argument("--capacity", type=float, default=10.0, help="Installerad effekt i MW (standard: 10.0)")
    parser.add_argument("--mc", type=float, default=1.5, help="Marginalkostnad EUR/MWh (standard: 1.5)")
    parser.add_argument("--uncertainty", type=float, default=0.22, help="Prognososäkerhet 0.05–0.50 (standard: 0.22)")
    parser.add_argument("--beta", type=float, default=0.35, help="CVaR riskaversion beta 0–1 (standard: 0.35)")
    parser.add_argument("--trials", type=int, default=15, help="Monte Carlo-utfall per timme (standard: 15)")
    parser.add_argument("--save", action="store_true", help="Spara resultatet som JSON i data/backtests/")
    args = parser.parse_args()

    console = Console()
    console.print(
        Panel.fit(
            f"[bold cyan]Elbud Flerdygns-Backtest (Out-of-Sample)[/bold cyan]\n"
            f"Elområde: [bold]{args.zone}[/bold] | Kraftslag: [bold]{args.asset_type}[/bold] "
            f"({args.capacity:.1f} MW) | Dagar: [bold]{args.days}[/bold] | "
            f"Osäkerhet: [bold]{args.uncertainty*100:.0f}%[/bold] | CVaR β: [bold]{args.beta:.2f}[/bold]",
            border_style="cyan",
        )
    )
    console.print("[dim]Hämtar/läser cachad data (Open-Meteo + Nord Pool + eSett)...[/dim]")

    res = run_multiday_backtest(
        n_days=args.days,
        zone=args.zone,
        asset_type=args.asset_type,
        capacity_mw=args.capacity,
        marginal_cost_eur=args.mc,
        forecast_uncertainty_pct=args.uncertainty,
        risk_aversion_beta=args.beta,
        n_trials_per_hour=args.trials,
    )

    st = res["empirical_stats"]
    console.print(
        f"\n[bold]Träningsperiod (eSett-kalibrering):[/bold] {res['train_period']}\n"
        f"[bold]Testperiod (Out-of-Sample):[/bold]        {res['test_period']}\n"
        f"[bold]eSett-statistik ({st['zone']}, {st['n_hours']} h):[/bold] "
        f"ψ⁻ = +{st['mean_up_penalty_eur']:.1f} €/MWh ({st['prob_up_reg_pct']}% upp), "
        f"ψ⁺ = −{st['mean_down_loss_eur']:.1f} €/MWh ({st['prob_down_reg_pct']}% ned), "
        f"Empirisk kvantil = P{round(st['empirical_quantile_pct'])}\n"
    )

    table = Table(title=f"Resultat: {res['asset_name']}", header_style="bold cyan")
    table.add_column("Budstrategi (Day-Ahead)", style="bold")
    table.add_column("Styrstrategi (Real-Time)", style="dim")
    table.add_column("Sålt DA (MWh)", justify="right")
    table.add_column("Obalans (|MWh|)", justify="right")
    table.add_column("eSett-avgift (€)", justify="right", style="red")
    table.add_column("Nettovinst (€)", justify="right", style="bold green")
    table.add_column("Capture (€/MWh)", justify="right", style="cyan")
    table.add_column("CVaR 10% (€/h)", justify="right")

    best_net = max(s["net_profit_eur"] for s in res["summaries"])
    baseline_net = res["summaries"][0]["net_profit_eur"]

    for s in res["summaries"]:
        net_str = f"{s['net_profit_eur']:,.0f} €"
        if s["net_profit_eur"] == best_net:
            net_str = f"[bold bright_green]{net_str} ★[/bold bright_green]"
        table.add_row(
            s["strategy_name"],
            s["dispatch_name"],
            f"{s['da_sold_mwh']:.1f}",
            f"{s['abs_imbalance_mwh']:.1f}",
            f"-{s['imbalance_fee_eur']:.0f}",
            net_str,
            f"{s['capture_price_eur_mwh']:.2f}",
            f"{s['hourly_cvar10_eur']:.1f}",
        )

    console.print(table)
    diff = best_net - baseline_net
    pct = (diff / abs(baseline_net) * 100.0) if abs(baseline_net) > 1e-6 else 0.0
    console.print(
        f"\n[bold green]Merintäkt mot Naiv P50:[/bold green] +{diff:,.0f} € ({pct:+.2f}%) över testperioden.\n"
    )

    if args.save:
        BACKTEST_OUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = BACKTEST_OUT_DIR / f"backtest_{args.zone}_{args.asset_type}_{args.days}d_{stamp}.json"
        out_path.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[dim]Rapport sparad till: {out_path}[/dim]")


if __name__ == "__main__":
    main()
