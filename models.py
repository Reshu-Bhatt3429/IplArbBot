"""
Data models for cross-platform IPL arbitrage.
"""

from dataclasses import dataclass, field
import time


@dataclass
class NormalizedOdds:
    """Odds from one platform, normalized to implied probability."""
    platform: str           # "polymarket" or "stake"
    outcome: str            # "MI", "KKR", "Over 160.5", etc.
    implied_prob: float     # 0.0 - 1.0
    raw_price: float        # cents for Poly, decimal odds for Stake
    liquidity: float        # available size at this price (USD)
    timestamp: float = field(default_factory=time.time)


@dataclass
class MarketPair:
    """A matched market across both platforms."""
    match_name: str         # "MI vs KKR"
    match_date: str         # "2026-03-29"
    market_type: str        # "match_winner", "toss_winner", "total_runs", "player_prop"
    poly_market: dict       # Polymarket market data + token_ids
    stake_market: dict      # Stake market data + outcome_ids
    outcomes: list[str] = field(default_factory=list)  # Normalized: ["MI", "KKR"]


@dataclass
class ArbOpportunity:
    """A detected arbitrage opportunity."""
    pair: MarketPair
    leg_a: NormalizedOdds   # Buy this on platform A
    leg_b: NormalizedOdds   # Buy this on platform B
    combined_implied: float # Must be < 1.0 for arb
    margin: float           # 1.0 - combined_implied
    optimal_stake_a: float  # USD on leg A
    optimal_stake_b: float  # USD on leg B
    expected_profit: float
    detected_at: float = field(default_factory=time.time)

    def summary(self) -> str:
        return (
            f"ARB {self.margin:.2%} | {self.pair.match_name} [{self.pair.market_type}] | "
            f"{self.leg_a.platform}:{self.leg_a.outcome}@{self.leg_a.raw_price:.3f} + "
            f"{self.leg_b.platform}:{self.leg_b.outcome}@{self.leg_b.raw_price:.3f} | "
            f"Profit: ${self.expected_profit:.2f}"
        )


# -- Odds conversion helpers --

def poly_price_to_implied(price: float) -> float:
    """Polymarket price in cents IS the implied probability."""
    return max(0.001, min(0.999, price))


def stake_decimal_to_implied(decimal_odds: float) -> float:
    """Stake decimal odds -> implied probability."""
    if decimal_odds <= 1.0:
        return 1.0
    return 1.0 / decimal_odds


def implied_to_poly_price(implied: float) -> float:
    return round(max(0.01, min(0.99, implied)), 2)


def implied_to_stake_decimal(implied: float) -> float:
    if implied <= 0:
        return 100.0
    return round(1.0 / implied, 3)
