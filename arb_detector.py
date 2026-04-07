"""
Arb Detector -- Scans matched market pairs for cross-platform arbitrage.

For each MarketPair, checks all cross-platform outcome combinations:
  - Outcome A on Polymarket + Outcome B on Stake
  - Outcome A on Stake + Outcome B on Polymarket

If combined implied probability < 1.0, an arb exists.
"""

import logging
import time

from config import MIN_ARB_MARGIN_MONITOR, MAX_STAKE_PER_ARB, MIN_STAKE_PER_LEG, LOG_DIR
from models import (
    MarketPair, ArbOpportunity, NormalizedOdds,
    poly_price_to_implied, stake_decimal_to_implied,
)
from market_matcher import match_outcome_to_team

logger = logging.getLogger("arb")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/arb.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


class ArbDetector:
    """Scans MarketPairs for arbitrage opportunities."""

    def scan(
        self,
        pairs: list[MarketPair],
        poly_odds: dict[str, list[NormalizedOdds]],   # condition_id -> odds
        stake_odds: dict[str, list[NormalizedOdds]],   # stake market_id -> odds
    ) -> list[ArbOpportunity]:
        """
        Scan all matched pairs for arb.
        Returns list of ArbOpportunity sorted by margin (best first).
        """
        opportunities = []

        for pair in pairs:
            p_cid = pair.poly_market.get("condition_id", "")
            s_mid = pair.stake_market.get("id", "")

            p_odds = poly_odds.get(p_cid, [])
            s_odds = stake_odds.get(s_mid, [])

            if not p_odds or not s_odds:
                continue

            arb = self._check_pair(pair, p_odds, s_odds)
            if arb:
                opportunities.append(arb)

        opportunities.sort(key=lambda a: a.margin, reverse=True)
        return opportunities

    def _check_pair(
        self,
        pair: MarketPair,
        p_odds: list[NormalizedOdds],
        s_odds: list[NormalizedOdds],
    ) -> ArbOpportunity | None:
        """
        Check a single market pair for arb across all outcome combinations.
        Handles both team-based (MI/KKR) and generic (Yes/No) outcomes.
        """
        # Try team-based matching first
        poly_by_team: dict[str, NormalizedOdds] = {}
        for o in p_odds:
            team = match_outcome_to_team(o.outcome)
            if team and team in pair.outcomes:
                if team not in poly_by_team or o.implied_prob < poly_by_team[team].implied_prob:
                    poly_by_team[team] = o

        stake_by_team: dict[str, NormalizedOdds] = {}
        for o in s_odds:
            team = match_outcome_to_team(o.outcome)
            if team and team in pair.outcomes:
                if team not in stake_by_team or o.implied_prob < stake_by_team[team].implied_prob:
                    stake_by_team[team] = o

        best_arb: ArbOpportunity | None = None
        best_margin = 0.0

        # Method 1: Team-based matching (match winner, toss winner)
        if len(pair.outcomes) >= 2:
            for i, outcome_a in enumerate(pair.outcomes):
                for outcome_b in pair.outcomes[i + 1:]:
                    if outcome_a in poly_by_team and outcome_b in stake_by_team:
                        arb = self._calc_arb(pair, poly_by_team[outcome_a], stake_by_team[outcome_b])
                        if arb and arb.margin > best_margin:
                            best_arb = arb
                            best_margin = arb.margin
                    if outcome_a in stake_by_team and outcome_b in poly_by_team:
                        arb = self._calc_arb(pair, poly_by_team[outcome_b], stake_by_team[outcome_a])
                        if arb and arb.margin > best_margin:
                            best_arb = arb
                            best_margin = arb.margin

        # Method 2: Direct outcome matching for non-team markets
        # For each Poly outcome, find the complement on Stake
        if not best_arb and len(p_odds) >= 1 and len(s_odds) >= 2:
            for po in p_odds:
                for so in s_odds:
                    # They must be DIFFERENT outcomes on the same market
                    po_team = match_outcome_to_team(po.outcome)
                    so_team = match_outcome_to_team(so.outcome)
                    # Skip if same team/outcome
                    if po_team and so_team and po_team == so_team:
                        continue
                    if po.outcome == so.outcome:
                        continue
                    arb = self._calc_arb(pair, po, so)
                    if arb and arb.margin > best_margin:
                        best_arb = arb
                        best_margin = arb.margin

        return best_arb

    def _calc_arb(
        self,
        pair: MarketPair,
        poly_leg: NormalizedOdds,
        stake_leg: NormalizedOdds,
    ) -> ArbOpportunity | None:
        """
        Calculate arb from one specific combination.

        Arb formula:
          implied_a + implied_b < 1.0
          stake_a = budget * implied_a / (implied_a + implied_b)
          stake_b = budget * implied_b / (implied_a + implied_b)
          guaranteed_return = budget / (implied_a + implied_b)
          profit = guaranteed_return - budget
        """
        imp_a = poly_leg.implied_prob
        imp_b = stake_leg.implied_prob
        combined = imp_a + imp_b

        if combined >= 1.0:
            return None

        # Deduct Polymarket taker fee from margin
        # Sports fee rate = 0.03 (effective Mar 30, 2026), peak at 50% prob = 0.75%
        # Fee formula: fee = price * feeRate * (price * (1-price))^exponent
        # Simplified: ~0.75% at 50c, ~0.5% at 35c or 65c, ~0.2% at 15c or 85c
        poly_price = poly_leg.raw_price
        POLY_FEE_RATE = 0.03
        poly_fee_pct = POLY_FEE_RATE * (poly_price * (1 - poly_price))
        # Also account for ~0.3% slippage on FOK fills
        total_drag = poly_fee_pct + 0.003

        margin = 1.0 - combined - total_drag
        if margin < MIN_ARB_MARGIN_MONITOR:
            return None

        budget = MAX_STAKE_PER_ARB
        stake_a = budget * imp_a / combined
        stake_b = budget * imp_b / combined

        if stake_a < MIN_STAKE_PER_LEG or stake_b < MIN_STAKE_PER_LEG:
            return None

        guaranteed_return = budget / combined
        profit = guaranteed_return - budget

        arb = ArbOpportunity(
            pair=pair,
            leg_a=poly_leg,
            leg_b=stake_leg,
            combined_implied=combined,
            margin=margin,
            optimal_stake_a=round(stake_a, 2),
            optimal_stake_b=round(stake_b, 2),
            expected_profit=round(profit, 2),
            detected_at=time.time(),
        )

        logger.info(f"  >>> {arb.summary()}")
        return arb
