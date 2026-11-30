"""Ekonomisk avräkning (Settlement) och utvärdering av budstrategier för enskilda producenter."""

from dataclasses import dataclass
from typing import List

from elbud.agents.strategies import (
    BiddingStrategy,
    DispatchPolicy,
    ProducerAsset,
    ProductionForecast,
)
from elbud.market.curve import cleared_volume_at_price


@dataclass
class HourlySettlement:
    """Fullständig ekonomisk avräkning för en producent under en leveranstimme."""

    strategy_name: str
    dispatch_name: str
    spot_price_eur: float
    imbalance_price_eur: float
    forecast_p50_mw: float
    cleared_da_mw: float        # q_DA: Såld volym på Day-Ahead
    available_weather_mw: float # W_avail: Vad vinden/solen faktiskt kunde ge
    actual_output_mw: float     # W_actual: Vad anläggningen faktiskt matade ut efter styrning
    imbalance_mw: float         # W_actual - q_DA (Negativt = kort/underskott, Positivt = lång/överskott)
    da_revenue_eur: float       # spot_price * q_DA
    imbalance_cashflow_eur: float  # imbalance_price * (W_actual - q_DA)
    production_cost_eur: float  # marginal_cost * W_actual
    net_profit_eur: float       # Nettoresultat efter obalans och driftskostnad


@dataclass
class StrategyBenchmarkSummary:
    """Sammanställt resultat för en kombination av Budstrategi + Styrstrategi över flera timmar/scenarier."""

    strategy_name: str
    dispatch_name: str
    total_da_sold_mwh: float
    total_actual_output_mwh: float
    total_abs_imbalance_mwh: float
    total_da_revenue_eur: float
    total_imbalance_cashflow_eur: float
    total_net_profit_eur: float
    capture_price_eur_mwh: float  # Nettointäkt per faktiskt producerad/tillgänglig MWh


def settle_producer_hour(
    asset: ProducerAsset,
    forecast: ProductionForecast,
    bidding_strategy: BiddingStrategy,
    dispatch_policy: DispatchPolicy,
    spot_price_eur: float,
    imbalance_price_eur: float,
    available_weather_mw: float,
) -> HourlySettlement:
    """Kör hela kedjan för en producent under en timme:
    1. Generera budkurva kl. 12:00 dagen före.
    2. Avropa budkurvan mot det faktiska Day-Ahead-spotpriset -> q_DA.
    3. Styr anläggningen fysiskt under leveranstimmen -> W_actual.
    4. Räkna ut Day-Ahead-intäkt, obalansavräkning och nettovinst.
    """
    blocks = bidding_strategy.generate_bids(asset, forecast)
    cleared_da_mw = round(cleared_volume_at_price(blocks, spot_price_eur), 3)

    actual_output_mw = round(
        dispatch_policy.decide_output_mw(
            asset=asset,
            available_weather_mw=available_weather_mw,
            cleared_da_mw=cleared_da_mw,
            spot_price_eur=spot_price_eur,
            imbalance_price_eur=imbalance_price_eur,
        ),
        3,
    )

    imbalance_mw = round(actual_output_mw - cleared_da_mw, 3)
    da_rev = cleared_da_mw * spot_price_eur
    imb_cf = imbalance_mw * imbalance_price_eur
    prod_cost = actual_output_mw * asset.marginal_cost_eur
    net_profit = da_rev + imb_cf - prod_cost

    return HourlySettlement(
        strategy_name=bidding_strategy.name,
        dispatch_name=dispatch_policy.name,
        spot_price_eur=spot_price_eur,
        imbalance_price_eur=imbalance_price_eur,
        forecast_p50_mw=forecast.mean_mw,
        cleared_da_mw=cleared_da_mw,
        available_weather_mw=round(available_weather_mw, 3),
        actual_output_mw=actual_output_mw,
        imbalance_mw=imbalance_mw,
        da_revenue_eur=round(da_rev, 2),
        imbalance_cashflow_eur=round(imb_cf, 2),
        production_cost_eur=round(prod_cost, 2),
        net_profit_eur=round(net_profit, 2),
    )


def summarize_benchmark(records: List[HourlySettlement]) -> StrategyBenchmarkSummary:
    """Summerar en strategis prestation över flera simulerade timmar/dagar."""
    if not records:
        raise ValueError("Tom lista av HourlySettlement.")

    tot_da_mwh = sum(r.cleared_da_mw for r in records)
    tot_act_mwh = sum(r.actual_output_mw for r in records)
    tot_abs_imb = sum(abs(r.imbalance_mw) for r in records)
    tot_da_rev = sum(r.da_revenue_eur for r in records)
    tot_imb_cf = sum(r.imbalance_cashflow_eur for r in records)
    tot_net = sum(r.net_profit_eur for r in records)
    denom_mwh = tot_act_mwh if tot_act_mwh > 0 else 1.0

    return StrategyBenchmarkSummary(
        strategy_name=records[0].strategy_name,
        dispatch_name=records[0].dispatch_name,
        total_da_sold_mwh=round(tot_da_mwh, 2),
        total_actual_output_mwh=round(tot_act_mwh, 2),
        total_abs_imbalance_mwh=round(tot_abs_imb, 2),
        total_da_revenue_eur=round(tot_da_rev, 2),
        total_imbalance_cashflow_eur=round(tot_imb_cf, 2),
        total_net_profit_eur=round(tot_net, 2),
        capture_price_eur_mwh=round(tot_net / denom_mwh, 2),
    )
