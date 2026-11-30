"""Systemets obalansmarknad (Real-Time): Räknar ut obalansvolymer och obalanspriser i SE1-SE4.

Kopplar ihop Makroperspektivet (hur hela Sveriges vind/last-avvikelse flyttar obalanspriset)
med Mikroperspektivet (det obalanspris som den enskilda producenten möter vid avräkningen).
"""

from dataclasses import dataclass
from typing import Dict

from elbud.agents.system import WeatherAndSystemInputs, build_swedish_system_bids
from elbud.grid.cables import PowerGrid
from elbud.market.clearing import MarketClearingResult, clear_day_ahead_market


@dataclass
class ZoneImbalanceState:
    """Beskriver obalansläget i ett elområde under själva leveranstimmen."""

    zone: str
    spot_price_eur: float
    imbalance_price_eur: float
    net_system_imbalance_mw: float  # Negativt = Systemet saknar el (Uppreglering), Positivt = Överskott (Nedreglering)
    regulation_direction: str       # "UPPREGLERING (Brist)", "NEDREGLERING (Överskott)" eller "I BALANS"


def simulate_realtime_imbalance_prices(
    grid: PowerGrid,
    da_forecast_inputs: WeatherAndSystemInputs,
    da_result: MarketClearingResult,
    actual_realtime_inputs: WeatherAndSystemInputs,
    external_prices_eur: Dict[str, float],
) -> Dict[str, ZoneImbalanceState]:
    """Beräknar realtids-obalanspriser i SE1-SE4 när verkligt väder/drift avviker från Day-Ahead-prognosen.

    Hur det fungerar i praktiken:
      1. På Day-Ahead clearades marknaden utifrån `da_forecast_inputs` -> gav `da_result.zone_prices_eur`.
      2. Under leveranstimmen inträffar `actual_realtime_inputs` (t.ex. mindre vind, kallare väder, eller en
         kabel som löst ut i `grid`).
      3. Vi löser realtidsbalansen med en extra reglerfriktion (mFRR/aFRR-påslag för snabb aktivering av
         vattenkraft/reservkraft vid brist respektive nedregleringsrabatt vid överskott).
    """
    actual_bids = build_swedish_system_bids(actual_realtime_inputs)
    rt_clearing = clear_day_ahead_market(grid, actual_bids, external_prices_eur)

    # Räkna ut hur mycket tillgänglig vind + sol minus last som avvek i varje elområde
    forecast_bids = build_swedish_system_bids(da_forecast_inputs)

    def net_weather_balance(bids) -> Dict[str, float]:
        bal = {z: 0.0 for z in grid.zones}
        for b in bids:
            if b.category in ("Vindkraft", "Solkraft", "Kärnkraft"):
                bal[b.zone] += b.volume_mw
            elif b.category == "Förbrukning":
                bal[b.zone] -= b.volume_mw
        return bal

    fc_bal = net_weather_balance(forecast_bids)
    act_bal = net_weather_balance(actual_bids)

    states: Dict[str, ZoneImbalanceState] = {}
    for z in grid.zones:
        spot_p = da_result.zone_prices_eur[z]
        fundamental_rt_p = rt_clearing.zone_prices_eur[z]
        net_diff_mw = round(act_bal[z] - fc_bal[z], 1)

        # Om systemet har underskott (net_diff_mw < 0 eller högre realtidspris än spotpris)
        # krävs uppreglering (mFRR upp), vilket alltid ligger på eller över spotpriset med en aktiveringspremie.
        if net_diff_mw < -25.0 or fundamental_rt_p > spot_p + 0.5:
            deficit_severity = max(0.0, -net_diff_mw) / 100.0
            imb_price = max(spot_p, fundamental_rt_p) + 12.0 + 3.5 * deficit_severity
            direction = "UPPREGLERING (Brist)"
        elif net_diff_mw > 25.0 or fundamental_rt_p < spot_p - 0.5:
            surplus_severity = max(0.0, net_diff_mw) / 100.0
            imb_price = min(spot_p, fundamental_rt_p) - 10.0 - 2.5 * surplus_severity
            direction = "NEDREGLERING (Överskott)"
        else:
            imb_price = spot_p
            direction = "I BALANS"

        states[z] = ZoneImbalanceState(
            zone=z,
            spot_price_eur=round(spot_p, 2),
            imbalance_price_eur=round(imb_price, 2),
            net_system_imbalance_mw=net_diff_mw,
            regulation_direction=direction,
        )

    return states
