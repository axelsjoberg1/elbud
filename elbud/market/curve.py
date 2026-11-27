"""Budblock för Day-Ahead-marknaden – byggstenen i alla budkurvor.

En aktörs budkurva är helt enkelt en lista av BidBlock med samma owner_id,
där varje block är ett pris/volym-steg.
"""

from dataclasses import dataclass
from typing import Literal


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

    owner_id: str  # Aktörens id – samma för alla steg i aktörens budkurva
    owner_name: str
    category: str  # t.ex. "Vindkraft", "Vattenkraft", "Kärnkraft", "Liten Producent"
    zone: str  # "SE1", "SE2", "SE3", "SE4"
    side: Literal["SUPPLY", "DEMAND"]
    price_eur_mwh: float
    volume_mw: float
    step_label: str = ""  # Vilket steg i kurvan, t.ex. "PPA-volym" eller "Topplast (vattenvärde topp)"

    def __post_init__(self) -> None:
        # Fånga stavfel direkt – annars skulle t.ex. "supply" tyst räknas som förbrukning i clearingen.
        if self.side not in ("SUPPLY", "DEMAND"):
            raise ValueError(f"Bud '{self.owner_id}': side måste vara 'SUPPLY' eller 'DEMAND', inte '{self.side}'.")
