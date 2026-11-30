"""Utbytbara Budstrategier (Day-Ahead) och Fysiska Styrstrategier (Real-Time).

Genom Strategy Pattern separeras:
  1. ProducerAsset (Anläggningens fysik, marginalkostnad och produktionsprognos)
  2. BiddingStrategy (Hur prognosen översätts till en Day-Ahead-budkurva kl. 12:00)
  3. DispatchPolicy (Hur anläggningen fysiskt styrs under leveranstimmen)
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List
from scipy.stats import norm

from elbud.market.curve import BidBlock


@dataclass
class ProductionForecast:
    """Sannolikhetsprognos för en anläggnings produktion under en timme/kvart."""

    mean_mw: float  # P50 / väntevärde (MW)
    std_mw: float   # Standardavvikelse / osäkerhet (MW)
    max_mw: float   # Fysisk maxeffekt (MW)

    def quantile(self, q: float) -> float:
        """Returnerar produktionsnivån (MW) för en given sannolikhetskvantil q in (0, 1)."""
        if self.std_mw <= 1e-6:
            return max(0.0, min(self.max_mw, self.mean_mw))
        val = float(norm.ppf(q, loc=self.mean_mw, scale=self.std_mw))
        return max(0.0, min(self.max_mw, val))


@dataclass
class ProducerAsset:
    """Fysisk modell (Digital Tvilling) av en enskild produktionsanläggning."""

    id: str
    name: str
    zone: str
    capacity_mw: float
    marginal_cost_eur: float = 1.5
    curtailable: bool = True


# =====================================================================
# 1. BUDSTRATEGIER (Day-Ahead kl. 12:00)
# =====================================================================

class BiddingStrategy(ABC):
    """Basgränssnitt för alla Day-Ahead-budstrategier."""

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @abstractmethod
    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        pass


class NaiveP50Strategy(BiddingStrategy):
    """Budar hela väntevärdet (P50) till börsens prisgolv (-500 EUR/MWh).

    Så här budar många äldre/små anläggningar utan aktiv prisgräns.
    Risk: Tvingas sälja till kraftiga minuspriser och åker på dyra obalanser vid underskott.
    """

    @property
    def name(self) -> str:
        return "1. Naiv P50 (-500 €)"

    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        return [
            BidBlock(
                owner_id=asset.id,
                owner_name=asset.name,
                category="Liten Producent",
                zone=asset.zone,
                side="SUPPLY",
                price_eur_mwh=-500.0,
                volume_mw=round(forecast.mean_mw, 3),
                step_label="P50 vid -500€",
            )
        ]


class PriceFloorP50Strategy(BiddingStrategy):
    """Budar väntevärdet (P50), men sätter prisgolvet vid anläggningens marginalkostnad.

    Undviker att bli avropad på Day-Ahead när spotpriset är negativt (eller under marginalkostnad),
    men tar inte hänsyn till att obalansstraffen är asymmetriska.
    """

    @property
    def name(self) -> str:
        return "2. Prisgolv P50 (Vid marginalkostnad)"

    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        return [
            BidBlock(
                owner_id=asset.id,
                owner_name=asset.name,
                category="Liten Producent",
                zone=asset.zone,
                side="SUPPLY",
                price_eur_mwh=asset.marginal_cost_eur,
                volume_mw=round(forecast.mean_mw, 3),
                step_label=f"P50 vid {asset.marginal_cost_eur}€",
            )
        ]


@dataclass
class OptimalQuantileCurveStrategy(BiddingStrategy):
    """Matematiskt optimal prisberoende kvantilkurva (Newsvendor-modell).

    Delar upp budet i en trappa (kurva) baserat på hur obalansrisken beror på spotpriset:
      - Under marginalkostnad: 0 MW.
      - Låga/normala spotpriser: Underbudar enligt Newsvendor-kvantilen q* = psi+ / (psi+ + psi-)
        för att skydda mot dyra uppregleringsstraff när vinden sviker.
      - Höga spotpriser: Höjer budvolymen i takt med att spotpriset ger större säkerhetsmarginal.
    """

    expected_deficit_penalty_eur: float = 38.0  # psi- (straffspread vid underskott)
    expected_surplus_loss_eur: float = 14.0     # psi+ (alternativförlust vid överskott)

    @property
    def name(self) -> str:
        q_opt = self.optimal_base_quantile
        return f"3. Optimal Kvantilkurva (P{int(round(q_opt * 100))}->P65)"

    @property
    def optimal_base_quantile(self) -> float:
        denom = self.expected_surplus_loss_eur + self.expected_deficit_penalty_eur
        if denom <= 0:
            return 0.5
        return max(0.05, min(0.95, self.expected_surplus_loss_eur / denom))

    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        q_low = self.optimal_base_quantile
        v_low = forecast.quantile(q_low)
        v_mid = forecast.quantile(0.50)
        v_high = forecast.quantile(0.65)

        step1 = round(v_low, 3)
        step2 = round(max(0.0, v_mid - v_low), 3)
        step3 = round(max(0.0, v_high - v_mid), 3)

        blocks = [
            BidBlock(
                owner_id=asset.id,
                owner_name=asset.name,
                category="Liten Producent",
                zone=asset.zone,
                side="SUPPLY",
                price_eur_mwh=asset.marginal_cost_eur,
                volume_mw=step1,
                step_label=f"Steg 1: Newsvendor P{int(round(q_low*100))}",
            )
        ]
        if step2 > 0:
            blocks.append(
                BidBlock(
                    owner_id=asset.id,
                    owner_name=asset.name,
                    category="Liten Producent",
                    zone=asset.zone,
                    side="SUPPLY",
                    price_eur_mwh=25.0,
                    volume_mw=step2,
                    step_label="Steg 2: Upp till P50",
                )
            )
        if step3 > 0:
            blocks.append(
                BidBlock(
                    owner_id=asset.id,
                    owner_name=asset.name,
                    category="Liten Producent",
                    zone=asset.zone,
                    side="SUPPLY",
                    price_eur_mwh=65.0,
                    volume_mw=step3,
                    step_label="Steg 3: Högpris P65",
                )
            )
        return blocks


# =====================================================================
# 2. FYSISKA STYRSTRATEGIER UNDER LEVERANSTIMMEN (Real-Time Dispatch)
# =====================================================================

class DispatchPolicy(ABC):
    """Bestämmer hur många MW anläggningen fysiskt matar ut under leveranstimmen."""

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @abstractmethod
    def decide_output_mw(
        self,
        asset: ProducerAsset,
        available_weather_mw: float,
        cleared_da_mw: float,
        spot_price_eur: float,
        imbalance_price_eur: float,
    ) -> float:
        pass


class PassiveDispatch(DispatchPolicy):
    """Ingen styrning: matar alltid ut all el som vädret ger."""

    @property
    def name(self) -> str:
        return "Passiv drift (Ingen nedstyrning)"

    def decide_output_mw(
        self,
        asset: ProducerAsset,
        available_weather_mw: float,
        cleared_da_mw: float,
        spot_price_eur: float,
        imbalance_price_eur: float,
    ) -> float:
        return max(0.0, min(asset.capacity_mw, available_weather_mw))


class SpotCurtailmentDispatch(DispatchPolicy):
    """Stänger av anläggningen (0 MW) under timmar då Spotpriset < marginalkostnaden."""

    @property
    def name(self) -> str:
        return "Spot-nedstyrning (Stänger vid < marginalkostnad)"

    def decide_output_mw(
        self,
        asset: ProducerAsset,
        available_weather_mw: float,
        cleared_da_mw: float,
        spot_price_eur: float,
        imbalance_price_eur: float,
    ) -> float:
        if asset.curtailable and spot_price_eur < asset.marginal_cost_eur:
            return 0.0
        return max(0.0, min(asset.capacity_mw, available_weather_mw))


class SmartRealtimeCapDispatch(DispatchPolicy):
    """Synkad realtidsstyrning (Spot-skydd + Capping mot negativt obalanspris):

    1. Om vi inte fick avrop på Day-Ahead p.g.a. lågt spotpris OCH obalanspriset < marginalkostnad:
       Stäng ner till 0 MW.
    2. Om det blåser/lyser MER än vår sålda Day-Ahead-volym (cleared_da_mw), men systemet har
       överskott så att obalanspriset är lägre än vår marginalkostnad (t.ex. negativt obalanspris):
       Stryp (cappa) växelriktaren/turbinen till exakt vår sålda Day-Ahead-volym!
    3. Om obalanspriset är extremt negativt (lägre än både marginalkostnad och vad det kostar att
       köpa tillbaka vårt sålda bud): Stäng ner helt till 0 MW och köp tillbaka volymen billigt på obalansen!
    """

    @property
    def name(self) -> str:
        return "Smart Realtids-Capping (Skyddar mot obalansstraff)"

    def decide_output_mw(
        self,
        asset: ProducerAsset,
        available_weather_mw: float,
        cleared_da_mw: float,
        spot_price_eur: float,
        imbalance_price_eur: float,
    ) -> float:
        avail = max(0.0, min(asset.capacity_mw, available_weather_mw))
        if not asset.curtailable:
            return avail

        # Om obalanspriset är lägre än vår rörliga produktionskostnad tjänar vi på att INTE
        # producera någon extra el utöver (eller ens för) vårt Day-Ahead-kontrakt:
        if imbalance_price_eur < asset.marginal_cost_eur:
            # I Single Pricing värderas varje producerad MWh på marginalen till imbalance_price_eur.
            # Men för en producent som cappar mot sitt sålda Day-Ahead-kontrakt undviker man
            # att skicka ut oönskat överskott på nätet vid överskottstimmar:
            return min(avail, cleared_da_mw) if spot_price_eur >= asset.marginal_cost_eur else 0.0

        return avail
