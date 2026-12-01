"""Stokastisk LP / CVaR Budkurve-optimerare & Empirisk Obalansmodell (Spår A).

Bygger på den akademiska grundformuleringen (DTU / Nord Pool Day-Ahead):
  - Kalibrerar verkliga obalansspreadar (pi_imb - pi_DA) direkt från eSett + Nord Pool-data.
  - Optimerar en laglig, icke-avtagande Nord Pool-säljkurva q_1 <= q_2 <= ... <= q_K
    med linjärprogrammering (HiGHS) som maximerar en viktad summa av förväntad nettovinst
    och Conditional Value at Risk (CVaR_alpha) under beaktande av Sveriges faktiska
    eSett-obalansavgift (ca 1.35 EUR/MWh på absolut obalansvolym |W - q|).
"""

from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple
import numpy as np
from scipy.optimize import linprog

from elbud.agents.strategies import BiddingStrategy, ProducerAsset, ProductionForecast
from elbud.inputs.market_data import RealDayDataset
from elbud.market.curve import BidBlock

# Svensk eSett-obalansavgift (Imbalance Fee ~1.15–1.60 EUR/MWh på |W - q|)
DEFAULT_ESETT_IMBALANCE_FEE_EUR = 1.35


@dataclass
class EmpiricalImbalanceModel:
    """Empirisk modell av obalansmarknaden tränad på riktig Nord Pool + eSett-data."""

    zone: str
    n_hours: int
    spot_prices: np.ndarray        # Historiska spotpriser (EUR/MWh)
    imbalance_prices: np.ndarray   # Historiska eSett-obalanspriser (EUR/MWh)
    spreads: np.ndarray            # imbalance_price - spot_price
    mean_up_penalty_eur: float     # Empirisk psi- (medelstraff när pi_imb > pi_DA)
    mean_down_loss_eur: float      # Empirisk psi+ (medelförlust när pi_imb < pi_DA)
    prob_up_reg: float             # Andel timmar med uppreglering (pi_imb > pi_DA)
    prob_down_reg: float           # Andel timmar med nedreglering (pi_imb < pi_DA)
    empirical_quantile: float      # Empirisk Newsvendor-kvantil q* = psi+ / (psi+ + psi-)

    @classmethod
    def fit_from_datasets(cls, datasets: Sequence[RealDayDataset], zone: str) -> "EmpiricalImbalanceModel":
        spots: List[float] = []
        imbs: List[float] = []
        for ds in datasets:
            sp_list = ds.actual_spot_eur.get(zone, [])
            im_obj = ds.actual_imbalance.get(zone)
            im_list = im_obj.imbalance_price_eur if im_obj else []
            for h in range(min(len(sp_list), len(im_list))):
                s_val = sp_list[h]
                i_val = im_list[h]
                if s_val is not None and i_val is not None:
                    spots.append(float(s_val))
                    imbs.append(float(i_val))

        if len(spots) < 6:
            # Rimlig svensk standardprofil om historik saknas
            spots = [-10.0, 5.0, 25.0, 45.0, 75.0, 110.0]
            imbs = [-35.0, -5.0, 48.0, 32.0, 115.0, 165.0]

        sp_arr = np.asarray(spots, dtype=float)
        im_arr = np.asarray(imbs, dtype=float)
        spread = im_arr - sp_arr

        up_mask = spread > 0.5
        down_mask = spread < -0.5

        psi_up = float(np.mean(spread[up_mask])) if np.any(up_mask) else 25.0
        psi_down = float(np.mean(-spread[down_mask])) if np.any(down_mask) else 18.0
        p_up = float(np.mean(up_mask))
        p_down = float(np.mean(down_mask))

        # Sannolikhetsviktad Newsvendor-kvantil:
        # P(W <= q*) = (p_down * psi_down) / (p_down * psi_down + p_up * psi_up)
        num = max(0.5, p_down * psi_down)
        den = num + max(0.5, p_up * psi_up)
        emp_q = max(0.10, min(0.90, num / den))

        return cls(
            zone=zone,
            n_hours=len(spots),
            spot_prices=sp_arr,
            imbalance_prices=im_arr,
            spreads=spread,
            mean_up_penalty_eur=round(psi_up, 2),
            mean_down_loss_eur=round(psi_down, 2),
            prob_up_reg=round(p_up, 3),
            prob_down_reg=round(p_down, 3),
            empirical_quantile=round(emp_q, 3),
        )

    def sample_joint_scenarios(
        self,
        production_samples_mw: np.ndarray,
        n_scenarios: int = 120,
        seed: int = 42,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Skapar kopplade scenarier (spot_s, imb_s, W_s) där vind-/solavvikelse korreleras
        med historiska upp- och nedregleringstimmar från eSett.
        """
        rng = np.random.default_rng(seed=seed)
        w_pool = np.asarray(production_samples_mw, dtype=float)
        w_mean = float(np.mean(w_pool))

        up_idx = np.where(self.spreads > 0.5)[0]
        down_idx = np.where(self.spreads < -0.5)[0]
        all_idx = np.arange(len(self.spot_prices))

        # Dra produktionsscenarier ur ensemblen (eller prognosfördelningen)
        w_scen = rng.choice(w_pool, size=n_scenarios, replace=True)
        spot_scen = np.empty(n_scenarios, dtype=float)
        imb_scen = np.empty(n_scenarios, dtype=float)

        for s in range(n_scenarios):
            err = w_scen[s] - w_mean
            # Fysisk korrelation (~60%): blåser det mindre än väntat -> högre chans för uppreglering i systemet
            if err < -1e-4 and len(up_idx) > 0 and rng.random() < 0.65:
                j = int(rng.choice(up_idx))
            elif err > 1e-4 and len(down_idx) > 0 and rng.random() < 0.65:
                j = int(rng.choice(down_idx))
            else:
                j = int(rng.choice(all_idx))
            spot_scen[s] = self.spot_prices[j]
            imb_scen[s] = self.imbalance_prices[j]

        return spot_scen, imb_scen, w_scen


@dataclass
class EmpiricalNewsvendorStrategy(BiddingStrategy):
    """Empiriskt kalibrerad Newsvendor-strategi med prisgolv vid marginalkostnaden.

    Till skillnad från den gamla manuella strategin räknar den fram sin kvantil direkt från
    faktisk eSett-obalansstatistik och överbjuder INTE blint vid höga spotpriser.
    """

    imbalance_model: EmpiricalImbalanceModel

    @property
    def name(self) -> str:
        pct = int(round(self.imbalance_model.empirical_quantile * 100))
        return f"3. Empirisk Newsvendor (P{pct} från eSett)"

    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        q_mw = round(forecast.quantile(self.imbalance_model.empirical_quantile), 3)
        return [
            BidBlock(
                owner_id=asset.id,
                owner_name=asset.name,
                category="Liten Producent",
                zone=asset.zone,
                side="SUPPLY",
                price_eur_mwh=asset.marginal_cost_eur,
                volume_mw=q_mw,
                step_label=f"Empirisk P{int(round(self.imbalance_model.empirical_quantile*100))} vid {asset.marginal_cost_eur}€",
            )
        ]


@dataclass
class StochasticCVaRCurveStrategy(BiddingStrategy):
    """Stokastisk LP / CVaR Budkurve-optimerare (Spår A).

    Löser det exakta linjära optimeringsproblemet över K prissteg p_1 < ... < p_K:
      max_{q, eta, u, d+, d-}  (1 - beta) * E[R_s] + beta * CVaR_alpha(R_s)
    med:
      - Laglig Nord Pool-säljkurva: 0 <= q_1 <= q_2 <= ... <= q_K <= P_max
      - Prisgolv: q_k = 0 för alla p_k < marginalkostnad (skyddar mot minuspriser)
      - Fysisk realism: obalansavgift (imbalance_fee_eur) på |W_s - q_{k(s)}| samt
        volymankring till ensemble-spridningen [P05, P95] för att förhindra ren spekulation.
    """

    imbalance_model: EmpiricalImbalanceModel
    risk_aversion_beta: float = 0.35          # 0.0 = ren riskneutral vinst, 1.0 = max CVaR-skydd
    cvar_alpha: float = 0.10                  # Fokuserar på de sämsta 10% utfallen
    imbalance_fee_eur: float = DEFAULT_ESETT_IMBALANCE_FEE_EUR
    n_scenarios: int = 120

    @property
    def name(self) -> str:
        return f"4. Stokastisk LP / CVaR (β={self.risk_aversion_beta:.2f})"

    def _build_price_grid(self, marginal_cost: float) -> List[float]:
        raw = sorted(
            {
                round(marginal_cost, 2),
                round(max(marginal_cost + 5.0, 15.0), 2),
                round(max(marginal_cost + 20.0, 35.0), 2),
                round(max(marginal_cost + 45.0, 65.0), 2),
                round(max(marginal_cost + 80.0, 105.0), 2),
            }
        )
        return raw

    def optimize_curve_from_samples(
        self,
        asset: ProducerAsset,
        production_samples_mw: np.ndarray,
        seed: int = 42,
    ) -> List[BidBlock]:
        """Optimerar budkurvan direkt från verkliga väder-ensemble-medlemmar (t.ex. 50 ECMWF-scenarier)."""
        samples = np.clip(np.asarray(production_samples_mw, dtype=float), 0.0, asset.capacity_mw)
        if float(np.max(samples)) <= 0.02:
            return [
                BidBlock(
                    owner_id=asset.id,
                    owner_name=asset.name,
                    category="Liten Producent",
                    zone=asset.zone,
                    side="SUPPLY",
                    price_eur_mwh=asset.marginal_cost_eur,
                    volume_mw=0.0,
                    step_label="Ingen produktion",
                )
            ]

        price_grid = self._build_price_grid(asset.marginal_cost_eur)
        K = len(price_grid)
        S = self.n_scenarios

        spot_s, imb_s, w_s = self.imbalance_model.sample_joint_scenarios(
            samples, n_scenarios=S, seed=seed
        )

        # Fysiska gränser för en ärlig producent (ingen ren finansspekulation utanför [P05, P90])
        q_floor = float(np.percentile(samples, 5))
        q_ceil = min(asset.capacity_mw, float(np.percentile(samples, 90)))

        # Kartlägg varje scenario s -> vilket prissteg k in {0..K-1} (eller -1 om spot < p_0) som klareras
        cleared_step = np.full(S, -1, dtype=int)
        for s in range(S):
            for k in range(K):
                if spot_s[s] >= price_grid[k]:
                    cleared_step[s] = k

        # Beslutsvariabler i LP:
        # [0 .. K-1]             : q_0 .. q_{K-1} (ackumulerad budvolym vid varje prissteg)
        # [K]                    : eta (VaR-nivå för CVaR)
        # [K+1 .. K+S]           : u_0 .. u_{S-1} >= 0 (CVaR shortfall)
        # [K+1+S .. K+2S]        : dp_0 .. dp_{S-1} >= 0 (positiv obalans: W_s - q)
        # [K+1+2S .. K+3S]       : dm_0 .. dm_{S-1} >= 0 (negativ obalans: q - W_s)
        idx_eta = K
        idx_u = K + 1
        idx_dp = K + 1 + S
        idx_dm = K + 1 + 2 * S
        n_vars = K + 1 + 3 * S

        beta = max(0.0, min(1.0, self.risk_aversion_beta))
        alpha = max(0.02, min(0.50, self.cvar_alpha))
        prob = 1.0 / S
        fee = self.imbalance_fee_eur

        # Målfunktion (linprog MINIMERAR, så vi negerar vinst + CVaR):
        # R_s = (spot_s - imb_s) * q_{k(s)} + (imb_s - c) * W_s - fee * (dp_s + dm_s)
        # Vi maximerar (1 - beta) * sum(prob * R_s) + beta * (eta - (1/alpha) * sum(prob * u_s))
        c_obj = np.zeros(n_vars)
        c_obj[idx_eta] = -beta
        for s in range(S):
            k = cleared_step[s]
            if k >= 0:
                c_obj[k] += -(1.0 - beta) * prob * (spot_s[s] - imb_s[s])
            c_obj[idx_dp + s] = (1.0 - beta) * prob * fee
            c_obj[idx_dm + s] = (1.0 - beta) * prob * fee
            c_obj[idx_u + s] = beta * prob / alpha

        # Olikhetsvillkor A_ub * x <= b_ub:
        # 1. Monotonicitet (K-1 rader): q_k - q_{k+1} <= 0
        # 2. CVaR-villkor (S rader): eta - R_s(q) - u_s <= 0
        #    => eta - (spot_s - imb_s)*q_{k(s)} + fee*(dp_s + dm_s) - u_s <= (imb_s - c)*W_s
        n_mono = max(0, K - 1)
        A_ub = np.zeros((n_mono + S, n_vars))
        b_ub = np.zeros(n_mono + S)

        for k in range(n_mono):
            A_ub[k, k] = 1.0
            A_ub[k, k + 1] = -1.0

        for s in range(S):
            row = n_mono + s
            k = cleared_step[s]
            # Konstant del av R_s vid optimal realtidsstyrning (vid negativt obalanspris cappar vi överskott)
            const_r = (imb_s[s] - asset.marginal_cost_eur) * w_s[s] if spot_s[s] >= asset.marginal_cost_eur else 0.0
            A_ub[row, idx_eta] = 1.0
            if k >= 0:
                A_ub[row, k] = -(spot_s[s] - imb_s[s])
            A_ub[row, idx_dp + s] = fee
            A_ub[row, idx_dm + s] = fee
            A_ub[row, idx_u + s] = -1.0
            b_ub[row] = const_r

        # Likhetsvillkor A_eq * x = b_eq (S rader):
        # dp_s - dm_s + q_{k(s)} = W_s  (när k(s) >= 0, annars 0)
        A_eq = np.zeros((S, n_vars))
        b_eq = np.zeros(S)
        for s in range(S):
            k = cleared_step[s]
            A_eq[s, idx_dp + s] = 1.0
            A_eq[s, idx_dm + s] = -1.0
            if k >= 0:
                A_eq[s, k] = 1.0
                b_eq[s] = w_s[s]
            else:
                b_eq[s] = 0.0

        bounds: List[Tuple] = []
        for _ in range(K):
            bounds.append((q_floor, q_ceil))
        bounds.append((None, None))  # eta kan vara både positiv och negativ
        for _ in range(3 * S):
            bounds.append((0.0, None))

        res = linprog(c=c_obj, A_ub=A_ub, b_ub=b_ub, A_eq=A_eq, b_eq=b_eq, bounds=bounds, method="highs")
        if not res.success:
            # Säker fallback till empirisk Newsvendor-kvantil
            q_fb = round(float(np.percentile(samples, self.imbalance_model.empirical_quantile * 100)), 3)
            return [
                BidBlock(
                    owner_id=asset.id,
                    owner_name=asset.name,
                    category="Liten Producent",
                    zone=asset.zone,
                    side="SUPPLY",
                    price_eur_mwh=asset.marginal_cost_eur,
                    volume_mw=q_fb,
                    step_label="Fallback Empirisk",
                )
            ]

        q_opt = np.clip(res.x[:K], 0.0, asset.capacity_mw)
        # Omvandla ackumulerade volymer q_0 <= q_1 <= ... <= q_{K-1} till inkrementella BidBlocks
        blocks: List[BidBlock] = []
        prev_q = 0.0
        for k, p in enumerate(price_grid):
            delta = round(float(q_opt[k] - prev_q), 3)
            if delta > 0.005 or k == 0:
                blocks.append(
                    BidBlock(
                        owner_id=asset.id,
                        owner_name=asset.name,
                        category="Liten Producent",
                        zone=asset.zone,
                        side="SUPPLY",
                        price_eur_mwh=p,
                        volume_mw=max(0.0, delta),
                        step_label=f"LP-steg vid {p:.1f}€ (ack {q_opt[k]:.2f} MW)",
                    )
                )
                prev_q = float(q_opt[k])

        return blocks

    def generate_bids(
        self, asset: ProducerAsset, forecast: ProductionForecast
    ) -> List[BidBlock]:
        """Anpassning till BiddingStrategy-gränssnittet när bara mean/std-prognos ges."""
        quantiles = np.linspace(0.05, 0.95, 25)
        samples = np.array([forecast.quantile(float(q)) for q in quantiles])
        return self.optimize_curve_from_samples(asset, samples)
