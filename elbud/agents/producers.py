"""Aktörer på elmarknaden: både hela kraftslag per elområde och enskilda producenter."""

from dataclasses import dataclass
from typing import Dict, List
from scipy.stats import norm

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


def build_swedish_system_bids(inp: WeatherAndSystemInputs) -> List[BidBlock]:
    """Genererar realistiska budkurvor för samtliga kraftslag och konsumenter i SE1-SE4."""
    blocks: List[BidBlock] = []

    # 1. VINDKRAFT (ca 16 500 MW installerat i Sverige fördelat SE1-SE4)
    # En del har äldre PPA/stöd och budar ner till -10 EUR, resten budar runt 0-2 EUR.
    wind_cap = {"SE1": 2800.0, "SE2": 6800.0, "SE3": 4600.0, "SE4": 2300.0}
    for z, cap in wind_cap.items():
        wf = inp.wind_factor_north if z in ("SE1", "SE2") else inp.wind_factor_south
        avail_mw = cap * wf
        blocks.append(
            BidBlock(f"wind_{z}_ppa", f"Vindkraft {z} (PPA)", "Vindkraft", z, "SUPPLY", -8.0, avail_mw * 0.25, "PPA-volym")
        )
        blocks.append(
            BidBlock(f"wind_{z}_spot", f"Vindkraft {z} (Spot)", "Vindkraft", z, "SUPPLY", 1.0, avail_mw * 0.75, "Styrbar vid <1€")
        )

    # 2. SOLKRAFT (mest i SE3 och SE4)
    solar_cap = {"SE1": 50.0, "SE2": 200.0, "SE3": 2400.0, "SE4": 1500.0}
    for z, cap in solar_cap.items():
        avail_mw = cap * inp.solar_factor
        if avail_mw > 1.0:
            blocks.append(
                BidBlock(f"solar_{z}", f"Solkraft {z}", "Solkraft", z, "SUPPLY", 0.5, avail_mw, "Solproduktion")
            )

    # 3. KÄRNKRAFT (Finns enbart i SE3: Forsmark 1-3, Ringhals 3-4, Oskarshamn 3 ~ 6 885 MW)
    nuc_mw = 6885.0 * inp.nuclear_availability
    blocks.append(
        BidBlock("nuclear_se3", "Kärnkraft SE3 (F1-3, R3-4, O3)", "Kärnkraft", "SE3", "SUPPLY", 12.0, nuc_mw, "Baslast")
    )

    # 4. VATTENKRAFT (Ca 16 300 MW: mest i SE1 & SE2, mindre i SE3/SE4)
    # Vattenkraften budar i en trappa baserat på Vattenvärdet (högre bud om magasinen är låga!)
    hydro_cap = {"SE1": 5300.0, "SE2": 8200.0, "SE3": 2500.0, "SE4": 300.0}
    # Bas-vattenvärde styrs av magasinsfyllnad och gaspris
    water_value_base = 18.0 + (1.0 - inp.hydro_reservoir_fill) * 65.0 + 0.25 * inp.gas_price_eur_mwh
    for z, cap in hydro_cap.items():
        # Steg 1: Måste-körning (minimitappning / älvreglering) -> lågt pris
        blocks.append(
            BidBlock(f"hydro_{z}_min", f"Vattenkraft {z} (Minitappning)", "Vattenkraft", z, "SUPPLY", 2.0, cap * 0.20, "Fysisk min-tappning")
        )
        # Steg 2: Ekonomisk drift (normalt vattenvärde)
        blocks.append(
            BidBlock(f"hydro_{z}_mid", f"Vattenkraft {z} (Normal)", "Vattenkraft", z, "SUPPLY", round(water_value_base * 0.85, 1), cap * 0.45, "Vattenvärde Bas")
        )
        # Steg 3: Topplast-vatten (sparas till dyra timmar)
        blocks.append(
            BidBlock(f"hydro_{z}_peak", f"Vattenkraft {z} (Topp)", "Vattenkraft", z, "SUPPLY", round(water_value_base * 1.35, 1), cap * 0.35, "Vattenvärde Topp")
        )

    # 5. KRAFTVÄRME (CHP) & GASTURBINER/PEAKERS (Mer aktiverat när det är kallt ute)
    chp_cap = {"SE1": 250.0, "SE2": 600.0, "SE3": 2600.0, "SE4": 1100.0}
    for z, cap in chp_cap.items():
        temp = inp.temp_c_north if z in ("SE1", "SE2") else inp.temp_c_south
        cold_boost = max(0.3, min(1.0, (15.0 - temp) / 25.0))
        blocks.append(
            BidBlock(f"chp_{z}", f"Kraftvärme {z} (Bio/Avfall)", "Kraftvärme", z, "SUPPLY", 32.0, cap * cold_boost, "Fjärrvärmekopplad")
        )
        # Reserv-/gasturbiner och oljekondens (t.ex. Karlshamn i SE4)
        peaker_mw = 650.0 if z == "SE4" else 300.0
        blocks.append(
            BidBlock(f"peaker_{z}", f"Reserv/Gasturbin {z}", "Reservkraft", z, "SUPPLY", round(inp.gas_price_eur_mwh * 2.4 + 45.0, 1), peaker_mw, "Spetslast")
        )

    # 6. EFTERFRÅGAN / FÖRBRUKNING PER ELOMRÅDE (Ökar vid kyla, viss priskänslig industri)
    base_load = {"SE1": 1600.0, "SE2": 2100.0, "SE3": 10200.0, "SE4": 3400.0}
    for z, load in base_load.items():
        temp = inp.temp_c_north if z in ("SE1", "SE2") else inp.temp_c_south
        heating_mw = max(0.0, (10.0 - temp) * (load * 0.025))
        total_load = load + heating_mw
        # Hushåll och basindustri (betalar nästan vad som helst upp till pristaket 4000 EUR)
        blocks.append(
            BidBlock(f"load_{z}_inelastic", f"Basförbrukning {z}", "Förbrukning", z, "DEMAND", 3000.0, total_load * 0.90, "Oelastisk last")
        )
        # Priskänslig industri/elpannor/elbilsladdning (stänger av vid höga priser)
        blocks.append(
            BidBlock(f"load_{z}_flex1", f"Priskänslig industri {z}", "Förbrukning", z, "DEMAND", 95.0, total_load * 0.06, "Stänger >95€")
        )
        blocks.append(
            BidBlock(f"load_{z}_flex2", f"Elpannor / Flexlast {z}", "Förbrukning", z, "DEMAND", 28.0, total_load * 0.04, "Köper vid <28€")
        )

    return blocks


@dataclass
class SmallWindOrSolarProducer:
    """En enskild liten producent (t.ex. en sol-/vindpark på 10 MW) som vill buda optimalt."""

    id: str = "my_producer"
    name: str = "Min Vindpark (10 MW)"
    zone: str = "SE3"
    capacity_mw: float = 10.0
    marginal_cost_eur: float = 1.5      # Rörlig kostnad (slitage/nätavgift)
    forecast_mean_mw: float = 6.5       # P50-prognos (väntevärde)
    forecast_std_mw: float = 1.8        # Osäkerhet (standardavvikelse i MW)

    def create_naive_bid(self) -> List[BidBlock]:
        """Strategi 1 (Naiv): Budar in hela P50-prognosen till -500 EUR/MWh oavsett pris."""
        return [
            BidBlock(
                self.id, self.name, "Liten Producent", self.zone, "SUPPLY",
                price_eur_mwh=-500.0, volume_mw=round(self.forecast_mean_mw, 2),
                step_label="Naiv P50 (-500€)"
            )
        ]

    def create_optimal_curve_bid(
        self, expected_up_penalty_eur: float = 35.0, expected_down_cost_eur: float = 15.0
    ) -> List[BidBlock]:
        """Strategi 2 (Optimal prisberoende kvantilkurva):

        1. Under marginalkostnaden (1.5 EUR/MWh): Budar 0 MW (stänger av verket vid minuspris).
        2. Vid låga pluspriser (1.5 - 25 EUR/MWh): Budar Newsvendor-kvantilen q* för att undvika
           dyra underskottsstraff på obalansmarknaden.
        3. Vid höga spotpriser (> 60 EUR/MWh): Spot-intäkten väger tyngre än obalansrisken -> budar högre kvantil.
        """
        # Newsvendor-kvantil: F(q*) = psi+ / (psi+ + psi-)
        optimal_quantile = expected_down_cost_eur / (expected_down_cost_eur + expected_up_penalty_eur)
        q_conservative = max(0.0, float(norm.ppf(optimal_quantile, loc=self.forecast_mean_mw, scale=self.forecast_std_mw)))
        q_medium = self.forecast_mean_mw
        q_high = min(self.capacity_mw, float(norm.ppf(0.65, loc=self.forecast_mean_mw, scale=self.forecast_std_mw)))

        step1_mw = round(q_conservative, 2)
        step2_mw = round(max(0.0, q_medium - q_conservative), 2)
        step3_mw = round(max(0.0, q_high - q_medium), 2)

        return [
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY", self.marginal_cost_eur, step1_mw, f"Steg 1: P{int(optimal_quantile*100)}-kvantil"),
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY", 25.0, step2_mw, "Steg 2: Upp till P50"),
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY", 65.0, step3_mw, "Steg 3: Högpris-kvantil P65"),
        ]
