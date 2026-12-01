"""Startar Elbuds interaktiva webbgränssnitt (Dashboard).

Exempel:
  python run_dashboard.py                             # Bara lokalt (http://127.0.0.1:8050)
  python run_dashboard.py --host 0.0.0.0 --port 8050  # Nåbar från hela hemnätverket (t.ex. 24/7-server)
"""

import argparse
from elbud.web.app import run_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Starta Elbud Marknadssimulator & Budlabb")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="IP-adress att lyssna på (använd 0.0.0.0 för att nå från andra enheter på nätverket)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8050,
        help="Port att lyssna på (standard: 8050)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Kör med Flask debug-läge istället för Waitress",
    )
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
