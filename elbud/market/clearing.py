"""Marknadsclearing (mini-Euphemia) som löser spotpriser, flöden och aktiverad produktion."""

import copy
from dataclasses import dataclass
from typing import Dict, List
import numpy as np
from scipy.optimize import linprog

from elbud.grid.cables import PhysicalCable, PowerGrid
from elbud.market.curve import BidBlock


@dataclass
class ActivatedBlock:
    block: BidBlock
    activated_mw: float

    @property
    def utilization_pct(self) -> float:
        if self.block.volume_mw <= 0:
            return 0.0
        return 100.0 * self.activated_mw / self.block.volume_mw


@dataclass
class CableFlowResult:
    cable: PhysicalCable
    flow_mw: float  # Positivt = flöde från from_zone -> to_zone, Negativt = tvärtom
    max_pos_mw: float
    max_neg_mw: float

    @property
    def is_congested(self) -> bool:
        if self.flow_mw >= 0 and self.max_pos_mw > 0:
            return abs(self.flow_mw - self.max_pos_mw) < 1e-2
        if self.flow_mw < 0 and self.max_neg_mw > 0:
            return abs(abs(self.flow_mw) - self.max_neg_mw) < 1e-2
        return not self.cable.is_operational


@dataclass
class MarketClearingResult:
    zone_prices_eur: Dict[str, float]
    activated_blocks: List[ActivatedBlock]
    cable_flows: List[CableFlowResult]


def clear_day_ahead_market(
    grid: PowerGrid,
    bid_blocks: List[BidBlock],
    external_prices_eur: Dict[str, float],
) -> MarketClearingResult:
    """Löser marknadsjämvikten över SE1-SE4 med hänsyn till alla enskilda kablars kapacitet.

    Maximerar samhällsekonomiskt överskott (Total Social Welfare):
      max sum(Demand_Price * q_demand) - sum(Supply_Price * q_supply) + sum(Ext_Price * export - Ext_Price * import)
    under villkoret att Produktion + Import = Konsumtion + Export i varje elområde (SE1..SE4).
    """
    zones = grid.zones
    zone_idx = {z: i for i, z in enumerate(zones)}
    n_blocks = len(bid_blocks)

    # Separera inrikes kablar (mellan SE1..SE4) och utlandskablar (mot FI, DE, PL, LT, DK, NO)
    internal_cables: List[PhysicalCable] = []
    border_cables: List[PhysicalCable] = []
    for c in grid.cables:
        if c.from_zone in zone_idx and c.to_zone in zone_idx:
            internal_cables.append(c)
        elif c.from_zone in zone_idx or c.to_zone in zone_idx:
            border_cables.append(c)

    # Beslutsvariabler i LP-problemet:
    # 1. q_i för varje BidBlock (0 <= q_i <= volume_mw)
    # 2. f_pos_k, f_neg_k för varje inrikes kabel (flöde i vardera riktning)
    # 3. b_exp_m, b_imp_m för varje utlandskabel (export till resp. import från grannland)
    n_int = len(internal_cables)
    n_ext = len(border_cables)
    total_vars = n_blocks + 2 * n_int + 2 * n_ext

    c_obj = np.zeros(total_vars)
    bounds = []
    A_eq = np.zeros((len(zones), total_vars))
    b_eq = np.zeros(len(zones))

    # 1. Budblock (Supply & Demand)
    for i, b in enumerate(bid_blocks):
        z_i = zone_idx[b.zone]
        bounds.append((0.0, max(0.0, b.volume_mw)))
        if b.side == "SUPPLY":
            # Kostnad att producera (vi minimerar i linprog -> positiv koefficient)
            c_obj[i] = b.price_eur_mwh
            A_eq[z_i, i] = 1.0  # Tillför effekt i zonen
        else:
            # Nytta av konsumtion (negativ i minimeringsmålfunktionen)
            c_obj[i] = -b.price_eur_mwh
            A_eq[z_i, i] = -1.0  # Förbrukar effekt i zonen

    # 2. Inrikes kablar (liten friktionsavgift 0.001 EUR/MWh för att undvika cirbelflöden)
    offset = n_blocks
    for k, cab in enumerate(internal_cables):
        idx_pos = offset + 2 * k
        idx_neg = offset + 2 * k + 1
        bounds.append((0.0, cab.available_export_mw))
        bounds.append((0.0, cab.available_import_mw))
        c_obj[idx_pos] = 0.001
        c_obj[idx_neg] = 0.001

        zf = zone_idx[cab.from_zone]
        zt = zone_idx[cab.to_zone]
        # Positivt flöde lämnar from_zone (-1) och går in i to_zone (+1)
        A_eq[zf, idx_pos] = -1.0
        A_eq[zt, idx_pos] = 1.0
        # Negativt flöde går motsatt väg
        A_eq[zf, idx_neg] = 1.0
        A_eq[zt, idx_neg] = -1.0

    # 3. Utlandskablar (handlar mot grannlandets pris så länge det lönar sig och kabeln har plats)
    offset_ext = n_blocks + 2 * n_int
    for m, cab in enumerate(border_cables):
        idx_exp = offset_ext + 2 * m
        idx_imp = offset_ext + 2 * m + 1
        se_zone = cab.from_zone if cab.from_zone in zone_idx else cab.to_zone
        ext_zone = cab.to_zone if cab.from_zone in zone_idx else cab.from_zone
        if ext_zone not in external_prices_eur:
            raise ValueError(f"Pris saknas för grannområdet '{ext_zone}' (kabel '{cab.id}') i external_prices_eur.")
        ext_price = external_prices_eur[ext_zone]

        max_exp = cab.available_export_mw if cab.from_zone == se_zone else cab.available_import_mw
        max_imp = cab.available_import_mw if cab.from_zone == se_zone else cab.available_export_mw

        bounds.append((0.0, max_exp))
        bounds.append((0.0, max_imp))

        # Export säljs till utlandspris (-ext_price i minimeringsproblemet), Import köps (+ext_price)
        c_obj[idx_exp] = -(ext_price - 0.01)
        c_obj[idx_imp] = ext_price + 0.01

        z_se = zone_idx[se_zone]
        A_eq[z_se, idx_exp] = -1.0  # Export drar el ur det svenska elområdet
        A_eq[z_se, idx_imp] = 1.0   # Import tillför el till det svenska elområdet

    res = linprog(c=c_obj, A_eq=A_eq, b_eq=b_eq, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(f"Marknadsclearing misslyckades: {res.message}")

    x = res.x
    # Skuggpriserna (dualvariablerna på effektbalansen i varje elområde) är exakt Spotpriset!
    raw_duals = res.eqlin.marginals
    zone_prices = {z: round(float(raw_duals[zone_idx[z]]), 2) for z in zones}

    activated_blocks = [
        ActivatedBlock(block=b, activated_mw=round(float(x[i]), 2))
        for i, b in enumerate(bid_blocks)
    ]

    # Resultatet får en kopia av varje kabel (en ögonblicksbild), så att det inte ändras
    # om nätet ändras efteråt – t.ex. när nästa scenario stänger en kabel.
    cable_flows: List[CableFlowResult] = []
    for k, cab in enumerate(internal_cables):
        f_pos = float(x[offset + 2 * k])
        f_neg = float(x[offset + 2 * k + 1])
        cable_flows.append(
            CableFlowResult(
                cable=copy.copy(cab),
                flow_mw=round(f_pos - f_neg, 1),
                max_pos_mw=cab.available_export_mw,
                max_neg_mw=cab.available_import_mw,
            )
        )
    for m, cab in enumerate(border_cables):
        net_export = float(x[offset_ext + 2 * m]) - float(x[offset_ext + 2 * m + 1])
        # flow_mw är alltid positivt i riktningen from_zone -> to_zone, oavsett vilken ände som är svensk.
        flow = net_export if cab.from_zone in zone_idx else -net_export
        cable_flows.append(
            CableFlowResult(
                cable=copy.copy(cab),
                flow_mw=round(flow, 1),
                max_pos_mw=cab.available_export_mw,
                max_neg_mw=cab.available_import_mw,
            )
        )

    return MarketClearingResult(
        zone_prices_eur=zone_prices,
        activated_blocks=activated_blocks,
        cable_flows=cable_flows,
    )
