"""Mikroperspektivet: en enskild liten producent och dess budstrategier (naiv vs. optimal)."""

from dataclasses import dataclass
from typing import List

from scipy.stats import norm

from elbud.market.curve import BidBlock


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
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY",
                     price_eur_mwh=self.marginal_cost_eur, volume_mw=step1_mw,
                     step_label=f"Steg 1: P{int(optimal_quantile*100)}-kvantil"),
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY",
                     price_eur_mwh=25.0, volume_mw=step2_mw, step_label="Steg 2: Upp till P50"),
            BidBlock(self.id, self.name, "Liten Producent", self.zone, "SUPPLY",
                     price_eur_mwh=65.0, volume_mw=step3_mw, step_label="Steg 3: Högpris-kvantil P65"),
        ]
