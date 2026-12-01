"""Makroperspektivet: alla kraftslag och all förbrukning i SE1–SE4 som budkurvor.

Varje aktör (t.ex. "Vattenkraft SE1") har ett eget owner_id och kan ha flera prissteg,
som skiljs åt med step_label.
"""

from dataclasses import dataclass
from typing import List

from elbud.market.curve import BidBlock


@dataclass
class WeatherAndSystemInputs:
    """Omvärldsdata som styr vad aktörerna i SE1-SE4 kan och vill buda."""

    wind_factor_north: float = 0.45   # 0.0 - 1.0 av installerad vind i SE1/SE2
    wind_factor_south: float = 0.35   # 0.0 - 1.0 av installerad vind i SE3/SE4
    solar_factor: float = 0.25        # 0.0 - 1.0 av installerad solkraft
    temp_c_north: float = -3.0        # Temperatur i SE1/SE2 (°C)
    temp_c_south: float = 2.0         # Temperatur i SE3/SE4 (°C)
    hydro_reservoir_fill: float = 0.65  # Magasinsfyllnad 0.0 - 1.0 (styr vattenvärdet!)
    nuclear_availability: float = 1.0   # 1.0 = alla 6 reaktorer (~6885 MW) i SE3 i drift
    gas_price_eur_mwh: float = 42.0     # Styr kontinentala priser och gaskraft/peakers
    hour_of_day: int | None = None      # 0-23 för dygnsprofil på elförbrukningen (None = normal dagtimme)


# Typisk svensk dygnsprofil för elförbrukning (låglast på natten, morgon- och kvällstopp)
SWEDISH_HOURLY_LOAD_PROFILE = [
    0.80, 0.77, 0.76, 0.76, 0.78, 0.84,  # 00-05: Natt
    0.94, 1.05, 1.12, 1.12, 1.10, 1.08,  # 06-11: Morgontopp
    1.06, 1.05, 1.04, 1.06, 1.12, 1.17,  # 12-17: Eftermiddag -> Kväll
    1.16, 1.11, 1.05, 0.99, 0.92, 0.85,  # 18-23: Kvällstopp -> Avtagande
]


def build_swedish_system_bids(inp: WeatherAndSystemInputs) -> List[BidBlock]:
    """Genererar realistiska budkurvor för samtliga kraftslag och konsumenter i SE1-SE4."""
    blocks: List[BidBlock] = []

    # 1. VINDKRAFT (ca 16 500 MW installerat i Sverige fördelat SE1-SE4)
    # En del har äldre PPA/stöd och budar ner till -10 EUR, resten budar runt 0-2 EUR.
    wind_cap = {"SE1": 2800.0, "SE2": 6800.0, "SE3": 4600.0, "SE4": 2300.0}
    for z, cap in wind_cap.items():
        wf = inp.wind_factor_north if z in ("SE1", "SE2") else inp.wind_factor_south
        avail_mw = cap * wf
        blocks.append(BidBlock(f"wind_{z}", f"Vindkraft {z}", "Vindkraft", z, "SUPPLY",
                               price_eur_mwh=-8.0, volume_mw=avail_mw * 0.25, step_label="PPA-volym"))
        blocks.append(BidBlock(f"wind_{z}", f"Vindkraft {z}", "Vindkraft", z, "SUPPLY",
                               price_eur_mwh=1.0, volume_mw=avail_mw * 0.75, step_label="Spot (styrbar vid <1€)"))

    # 2. SOLKRAFT (mest i SE3 och SE4)
    solar_cap = {"SE1": 50.0, "SE2": 200.0, "SE3": 2400.0, "SE4": 1500.0}
    for z, cap in solar_cap.items():
        avail_mw = cap * inp.solar_factor
        if avail_mw > 1.0:
            blocks.append(BidBlock(f"solar_{z}", f"Solkraft {z}", "Solkraft", z, "SUPPLY",
                                   price_eur_mwh=0.5, volume_mw=avail_mw, step_label="Solproduktion"))

    # 3. KÄRNKRAFT (Finns enbart i SE3: Forsmark 1-3, Ringhals 3-4, Oskarshamn 3 ~ 6 885 MW)
    nuc_mw = 6885.0 * inp.nuclear_availability
    blocks.append(BidBlock("nuclear_SE3", "Kärnkraft SE3 (F1-3, R3-4, O3)", "Kärnkraft", "SE3", "SUPPLY",
                           price_eur_mwh=12.0, volume_mw=nuc_mw, step_label="Baslast"))

    # 4. VATTENKRAFT (Ca 16 300 MW: mest i SE1 & SE2, mindre i SE3/SE4)
    # Vattenkraften budar i en trappa baserat på Vattenvärdet (högre bud om magasinen är låga!)
    hydro_cap = {"SE1": 5300.0, "SE2": 8200.0, "SE3": 2500.0, "SE4": 300.0}
    # Bas-vattenvärde styrs av magasinsfyllnad och gaspris
    water_value_base = 18.0 + (1.0 - inp.hydro_reservoir_fill) * 65.0 + 0.25 * inp.gas_price_eur_mwh
    for z, cap in hydro_cap.items():
        # Steg 1: Måste-körning (minimitappning / älvreglering) -> lågt pris
        blocks.append(BidBlock(f"hydro_{z}", f"Vattenkraft {z}", "Vattenkraft", z, "SUPPLY",
                               price_eur_mwh=2.0, volume_mw=cap * 0.20, step_label="Minitappning (fysisk)"))
        # Steg 2: Ekonomisk drift (normalt vattenvärde)
        blocks.append(BidBlock(f"hydro_{z}", f"Vattenkraft {z}", "Vattenkraft", z, "SUPPLY",
                               price_eur_mwh=round(water_value_base * 0.85, 1), volume_mw=cap * 0.45,
                               step_label="Normal drift (vattenvärde bas)"))
        # Steg 3: Topplast-vatten (sparas till dyra timmar)
        blocks.append(BidBlock(f"hydro_{z}", f"Vattenkraft {z}", "Vattenkraft", z, "SUPPLY",
                               price_eur_mwh=round(water_value_base * 1.35, 1), volume_mw=cap * 0.35,
                               step_label="Topplast (vattenvärde topp)"))

    # 5. KRAFTVÄRME (CHP) & GASTURBINER/PEAKERS (Mer aktiverat när det är kallt ute)
    chp_cap = {"SE1": 250.0, "SE2": 600.0, "SE3": 2600.0, "SE4": 1100.0}
    for z, cap in chp_cap.items():
        temp = inp.temp_c_north if z in ("SE1", "SE2") else inp.temp_c_south
        cold_boost = max(0.3, min(1.0, (15.0 - temp) / 25.0))
        blocks.append(BidBlock(f"chp_{z}", f"Kraftvärme {z} (Bio/Avfall)", "Kraftvärme", z, "SUPPLY",
                               price_eur_mwh=32.0, volume_mw=cap * cold_boost, step_label="Fjärrvärmekopplad"))
        # Reserv-/gasturbiner och oljekondens (t.ex. Karlshamn i SE4)
        peaker_mw = 650.0 if z == "SE4" else 300.0
        blocks.append(BidBlock(f"peaker_{z}", f"Reserv/Gasturbin {z}", "Reservkraft", z, "SUPPLY",
                               price_eur_mwh=round(inp.gas_price_eur_mwh * 2.4 + 45.0, 1), volume_mw=peaker_mw,
                               step_label="Spetslast"))

    # 6. EFTERFRÅGAN / FÖRBRUKNING PER ELOMRÅDE (Ökar vid kyla, dygnsrytm och priskänslig industri)
    base_load = {"SE1": 1600.0, "SE2": 2100.0, "SE3": 10200.0, "SE4": 3400.0}
    diurnal_factor = (
        SWEDISH_HOURLY_LOAD_PROFILE[inp.hour_of_day % 24]
        if inp.hour_of_day is not None
        else 1.0
    )
    for z, load in base_load.items():
        temp = inp.temp_c_north if z in ("SE1", "SE2") else inp.temp_c_south
        heating_mw = max(0.0, (10.0 - temp) * (load * 0.025))
        total_load = (load + heating_mw) * diurnal_factor
        # Hushåll och basindustri (betalar nästan vad som helst upp till pristaket 4000 EUR)
        blocks.append(BidBlock(f"load_{z}_inelastic", f"Basförbrukning {z}", "Förbrukning", z, "DEMAND",
                               price_eur_mwh=3000.0, volume_mw=total_load * 0.90, step_label="Oelastisk last"))
        # Priskänslig industri/elpannor/elbilsladdning (stänger av vid höga priser)
        blocks.append(BidBlock(f"load_{z}_industry", f"Priskänslig industri {z}", "Förbrukning", z, "DEMAND",
                               price_eur_mwh=95.0, volume_mw=total_load * 0.06, step_label="Stänger >95€"))
        blocks.append(BidBlock(f"load_{z}_flex", f"Elpannor / Flexlast {z}", "Förbrukning", z, "DEMAND",
                               price_eur_mwh=28.0, volume_mw=total_load * 0.04, step_label="Köper vid <28€"))

    return blocks
