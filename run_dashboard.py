"""Startar Elbuds interaktiva webbgränssnitt (Dashboard) på http://127.0.0.1:8050."""

from elbud.web.app import run_server

if __name__ == "__main__":
    run_server(host="127.0.0.1", port=8050, debug=False)
