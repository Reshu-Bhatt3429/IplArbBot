"""
Trade logger -- CSV logging for all detected arb opportunities.
"""

import csv
import os
import time
from datetime import datetime, timezone

from config import LOG_DIR
from models import ArbOpportunity


class TradeLog:
    """Logs arb opportunities to CSV for analysis."""

    def __init__(self):
        self._csv_path = os.path.join(LOG_DIR, "arb_opportunities.csv")
        self._initialized = False

    def _init_csv(self):
        if self._initialized:
            return
        if not os.path.exists(self._csv_path):
            with open(self._csv_path, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "timestamp", "match", "market_type",
                    "poly_outcome", "poly_price", "poly_implied",
                    "stake_outcome", "stake_odds", "stake_implied",
                    "combined_implied", "margin_pct",
                    "optimal_poly_stake", "optimal_stake_stake",
                    "expected_profit", "budget",
                ])
        self._initialized = True

    def log_opportunity(self, arb: ArbOpportunity):
        """Append an arb opportunity to the CSV log."""
        self._init_csv()

        ts = datetime.fromtimestamp(arb.detected_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        # Identify which leg is poly and which is stake
        if arb.leg_a.platform == "polymarket":
            poly_leg, stake_leg = arb.leg_a, arb.leg_b
            poly_stake_usd, stake_stake_usd = arb.optimal_stake_a, arb.optimal_stake_b
        else:
            poly_leg, stake_leg = arb.leg_b, arb.leg_a
            poly_stake_usd, stake_stake_usd = arb.optimal_stake_b, arb.optimal_stake_a

        with open(self._csv_path, "a", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                ts,
                arb.pair.match_name,
                arb.pair.market_type,
                poly_leg.outcome,
                f"{poly_leg.raw_price:.4f}",
                f"{poly_leg.implied_prob:.4f}",
                stake_leg.outcome,
                f"{stake_leg.raw_price:.3f}",
                f"{stake_leg.implied_prob:.4f}",
                f"{arb.combined_implied:.4f}",
                f"{arb.margin * 100:.2f}",
                f"{poly_stake_usd:.2f}",
                f"{stake_stake_usd:.2f}",
                f"{arb.expected_profit:.2f}",
                f"{arb.optimal_stake_a + arb.optimal_stake_b:.2f}",
            ])

    def log_odds_snapshot(self, matched_pairs, poly_odds, stake_odds):
        """Log every scan's odds for all matched pairs — full price history."""
        snapshot_path = os.path.join(LOG_DIR, "odds_history.csv")
        is_new = not os.path.exists(snapshot_path)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with open(snapshot_path, "a", newline="") as f:
            writer = csv.writer(f)
            if is_new:
                writer.writerow([
                    "timestamp", "match", "market_type",
                    "poly_outcome_a", "poly_price_a", "poly_outcome_b", "poly_price_b",
                    "stake_outcome_a", "stake_odds_a", "stake_outcome_b", "stake_odds_b",
                    "best_combined_implied", "margin_pct",
                ])
            for pair in matched_pairs:
                p_cid = pair.poly_market.get("condition_id", "")
                s_mid = pair.stake_market.get("id", "")
                p_odds = poly_odds.get(p_cid, [])
                s_odds = stake_odds.get(s_mid, [])
                if not p_odds or not s_odds:
                    continue
                # Find best cross-platform combo
                best_combined = 2.0
                for po in p_odds:
                    for so in s_odds:
                        from market_matcher import normalize_team
                        pt = normalize_team(po.outcome)
                        st = normalize_team(so.outcome)
                        if pt and st and pt != st:
                            combined = po.implied_prob + so.implied_prob
                            if combined < best_combined:
                                best_combined = combined
                margin = (1.0 - best_combined) * 100
                pa = p_odds[0] if len(p_odds) > 0 else None
                pb = p_odds[1] if len(p_odds) > 1 else None
                sa = s_odds[0] if len(s_odds) > 0 else None
                sb = s_odds[1] if len(s_odds) > 1 else None
                writer.writerow([
                    ts, pair.match_name, pair.market_type,
                    pa.outcome if pa else "", f"{pa.raw_price:.4f}" if pa else "",
                    pb.outcome if pb else "", f"{pb.raw_price:.4f}" if pb else "",
                    sa.outcome if sa else "", f"{sa.raw_price:.3f}" if sa else "",
                    sb.outcome if sb else "", f"{sb.raw_price:.3f}" if sb else "",
                    f"{best_combined:.4f}", f"{margin:.2f}",
                ])

    def log_scan_summary(self, n_poly_markets: int, n_stake_fixtures: int,
                         n_pairs: int, n_arbs: int):
        """Log a scan cycle summary to a separate file."""
        summary_path = os.path.join(LOG_DIR, "scan_summary.csv")
        is_new = not os.path.exists(summary_path)
        with open(summary_path, "a", newline="") as f:
            writer = csv.writer(f)
            if is_new:
                writer.writerow([
                    "timestamp", "poly_markets", "stake_fixtures",
                    "matched_pairs", "arb_opportunities",
                ])
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            writer.writerow([ts, n_poly_markets, n_stake_fixtures, n_pairs, n_arbs])
