"""Budkurvor och budblock för Day-Ahead-marknaden."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class BidBlock:
    """Ett enskilt pris/volym-steg i en producents eller konsuments budkurva.

    För en producent (SUPPLY):
      - price_eur_mwh: Lägsta pris (EUR/MWh) producenten accepterar för denna volym.
      - volume_mw: Hur många MW som erbjuds i detta steg.
    För en konsument/export (DEMAND):
      - price_eur_mwh: Högsta pris (EUR/MWh) köparen är villig att betala.
      - volume_mw: Hur många MW som efterfrågas i detta steg.
    """

    owner_id: str
    owner_name: str
    category: str  # t.ex. "Vindkraft", "Vattenkraft", "Kärnkraft", "Liten Producent"
    zone: str  # "SE1", "SE2", "SE3", "SE4"
    side: str  # "SUPPLY" eller "DEMAND"
    price_eur_mwh: float
    volume_mw: float
    step_label: str = ""


@dataclass
class CurveOrder:
    """En aktörs samlade budkurva (bestående av ett eller flera prissteg)."""

    owner_id: str
    owner_name: str
    zone: str
    side: str  # "SUPPLY" eller "DEMAND"
    blocks: List[BidBlock] = field(default_factory=list)

    def volume_at_price(self, clearing_price: float) -> float:
        """Hur många MW som skulle aktiveras vid ett givet spotpris."""
        active = 0.0
        for b in self.blocks:
            if self.side == "SUPPLY" and b.price_eur_mwh <= clearing_price:
                active += b.volume_mw
            elif self.side == "DEMAND" and b.price_eur_mwh >= clearing_price:
                active += b.volume_mw
        return active
