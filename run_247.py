"""Fristående 24/7 Paper Trading-daemon för Elbud.

Exempel:
  python run_247.py                     # Kör kontinuerligt 24/7 (kontrollerar var 15:e minut)
  python run_247.py --once              # Kör en cykel och avsluta
  python run_247.py --once --lock-now   # Lås morgondagens bud direkt + rätta väntande dygn

Tips: För att köra både webb-dashboard och 24/7 paper trading i samma process:
  python run_dashboard.py --host 0.0.0.0 --port 8050 --with-247
"""

import argparse
import logging
import signal
import sys
import time

from elbud.market.paper_trader import (
    PaperTradingScheduler,
    load_config,
    run_cycle,
    save_config,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Elbud 24/7 Live Paper Trading")
    parser.add_argument("--once", action="store_true", help="Kör en cykel och avsluta")
    parser.add_argument("--lock-now", action="store_true", help="Tillåt låsning av morgondagens bud oavsett klockslag")
    parser.add_argument("--force-lock", action="store_true", help="Skriv över morgondagens bud även om de redan låsts")
    parser.add_argument("--zone", choices=["SE1", "SE2", "SE3", "SE4"], help="Uppdatera elområde i 24/7-konfiguration")
    parser.add_argument("--asset-type", choices=["wind", "solar"], help="Uppdatera kraftslag i 24/7-konfiguration")
    parser.add_argument("--capacity", type=float, help="Uppdatera effekt (MW) i 24/7-konfiguration")
    parser.add_argument("--interval", type=int, help="Kontrollintervall i sekunder (standard: 900)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg = load_config()
    changed = False
    if args.zone:
        cfg.zone = args.zone
        changed = True
    if args.asset_type:
        cfg.asset_type = args.asset_type
        changed = True
    if args.capacity is not None:
        cfg.capacity_mw = float(args.capacity)
        changed = True
    if args.interval is not None:
        cfg.poll_interval_seconds = max(60, int(args.interval))
        changed = True
    if changed:
        save_config(cfg)

    if args.once:
        res = run_cycle(
            cfg=cfg,
            force_lock=args.force_lock,
            allow_lock_anytime=args.lock_now or args.force_lock,
        )
        print(f"Status: {res['status']}")
        for a in res["actions"]:
            print(f"  - {a}")
        if res["error"]:
            print(f"Fel: {res['error']}", file=sys.stderr)
            raise SystemExit(1)
        return

    scheduler = PaperTradingScheduler(cfg=cfg)
    scheduler.start()
    print(
        f"Elbud 24/7 Paper Trading igång ({cfg.zone}, {cfg.asset_type}, {cfg.capacity_mw:.1f} MW, "
        f"låsning kl. {cfg.lock_hour_cet:02d}:{cfg.lock_minute_cet:02d} CET, intervall {cfg.poll_interval_seconds}s). "
        "Tryck Ctrl+C för att avsluta.",
        flush=True,
    )

    stop_flag = False

    def _handle_sig(_signum, _frame):
        nonlocal stop_flag
        stop_flag = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        while not stop_flag:
            time.sleep(1)
    finally:
        scheduler.stop()
        print("Elbud 24/7 Paper Trading stoppad.", flush=True)


if __name__ == "__main__":
    main()
