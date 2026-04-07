"""
Arb Executor -- Places both legs of a cross-platform arb.

Execution flow:
  1. DETECTED → verify odds still valid
  2. STAKE_LEG → send bet command to extension (via relay)
  3. POLY_LEG → place order on Polymarket CLOB
  4. LOCKED → both legs confirmed
  5. SETTLED → match resolves, profit collected

Stake bets are placed via the Chrome extension (injects into the page).
Poly bets are placed directly via CLOB API.
"""

import asyncio
import logging
import time
import random

from config import (
    MAX_STAKE_PER_ARB, MIN_STAKE_PER_LEG, MIN_ARB_MARGIN_EXECUTE,
    BET_SIZE_NOISE_PCT, MAX_ARBS_PER_MATCH, STAKE_MIN_DELAY_SEC,
    LIVE_TRADING, MONITOR_ONLY, STAKE_EXEC_MODE, LOG_DIR,
)
from models import ArbOpportunity, NormalizedOdds
from market_matcher import match_outcome_to_team

logger = logging.getLogger("executor")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/executor.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


RELAY_PORT = 8899


class ArbExecutor:
    """Executes cross-platform arb by placing both legs."""

    def __init__(self, poly_client):
        self.poly = poly_client
        self._active_arbs: list[dict] = []
        self._total_executed = 0
        self._total_profit = 0.0
        self._clob_ready = False
        self._match_arb_count = 0          # arbs executed this match
        self._last_stake_bet_time = 0.0    # anti-detection: pace Stake bets
        self._seen_arbs: set = set()       # dedup: don't alert same arb repeatedly

    def setup(self) -> bool:
        """Initialize CLOB client for Poly execution."""
        self._clob_ready = self.poly.setup_clob()
        return self._clob_ready

    async def execute(self, arb: ArbOpportunity, budget: float = None) -> dict:
        """
        Execute an arb opportunity.
        Returns result dict with status and details.
        """
        # Dedup: don't fire on the same arb repeatedly
        arb_key = f"{arb.pair.match_name}_{arb.pair.market_type}_{arb.leg_a.outcome}_{arb.leg_b.outcome}"
        if arb_key in self._seen_arbs:
            return {"status": "skip", "reason": "duplicate"}
        self._seen_arbs.add(arb_key)
        # Clear seen arbs after 60s so we can catch it again if margin changes
        asyncio.get_event_loop().call_later(60, lambda: self._seen_arbs.discard(arb_key))

        # Anti-detection: cap arbs per match
        if self._match_arb_count >= MAX_ARBS_PER_MATCH and not MONITOR_ONLY:
            logger.info(f"Max arbs per match reached ({MAX_ARBS_PER_MATCH}), skipping")
            return {"status": "skip", "reason": "max_arbs_per_match"}

        # Anti-detection: pace Stake bets
        since_last = time.time() - self._last_stake_bet_time
        if since_last < STAKE_MIN_DELAY_SEC and not MONITOR_ONLY:
            logger.info(f"Too soon since last Stake bet ({since_last:.0f}s < {STAKE_MIN_DELAY_SEC}s)")
            return {"status": "skip", "reason": "rate_limited"}

        if MONITOR_ONLY:
            return await self._alert_only(arb, budget)

        if not self._clob_ready:
            logger.error("CLOB not initialized — can't execute Poly leg")
            return {"status": "error", "reason": "clob_not_ready"}

        budget = budget or MAX_STAKE_PER_ARB

        # Verify margin still above threshold
        if arb.margin < MIN_ARB_MARGIN_EXECUTE:
            return {"status": "skip", "reason": f"margin {arb.margin:.3f} below threshold"}

        # Calculate stakes
        imp_a = arb.leg_a.implied_prob
        imp_b = arb.leg_b.implied_prob
        combined = imp_a + imp_b
        stake_a = budget * imp_a / combined
        stake_b = budget * imp_b / combined

        if stake_a < MIN_STAKE_PER_LEG or stake_b < MIN_STAKE_PER_LEG:
            return {"status": "skip", "reason": "stake below minimum"}

        # Identify which leg is Poly and which is Stake
        if arb.leg_a.platform == "polymarket":
            poly_leg, stake_leg = arb.leg_a, arb.leg_b
            poly_stake, stake_stake = stake_a, stake_b
        else:
            poly_leg, stake_leg = arb.leg_b, arb.leg_a
            poly_stake, stake_stake = stake_b, stake_a

        logger.info(f"\n{'!'*60}")
        logger.info(f"  EXECUTING ARB: {arb.margin:.2%} margin")
        logger.info(f"  Poly: {poly_leg.outcome} ${poly_stake:.2f} @ {poly_leg.raw_price:.2f}")
        logger.info(f"  Stake: {stake_leg.outcome} ${stake_stake:.2f} @ {stake_leg.raw_price:.2f}")
        logger.info(f"{'!'*60}")

        # Step 1: Send Stake bet command to extension
        stake_result = await self._execute_stake_leg(stake_leg, stake_stake, arb)

        # Step 2: Place Poly order
        poly_result = await self._execute_poly_leg(poly_leg, poly_stake, arb)

        result = {
            "status": "executed",
            "arb": arb.summary(),
            "poly": poly_result,
            "stake": stake_result,
            "budget": budget,
            "expected_profit": arb.expected_profit,
        }

        self._active_arbs.append(result)
        self._total_executed += 1
        self._match_arb_count += 1
        self._last_stake_bet_time = time.time()
        logger.info(f"Execution complete: {result['status']} ({self._match_arb_count}/{MAX_ARBS_PER_MATCH} this match)")

        return result

    async def _alert_only(self, arb: ArbOpportunity, budget: float = None) -> dict:
        """Monitor mode — alert but don't execute."""
        budget = budget or MAX_STAKE_PER_ARB
        imp_a = arb.leg_a.implied_prob
        imp_b = arb.leg_b.implied_prob
        combined = imp_a + imp_b
        stake_a = budget * imp_a / combined
        stake_b = budget * imp_b / combined

        if arb.leg_a.platform == "polymarket":
            poly_leg, stake_leg = arb.leg_a, arb.leg_b
            poly_stake, stake_stake = stake_a, stake_b
        else:
            poly_leg, stake_leg = arb.leg_b, arb.leg_a
            poly_stake, stake_stake = stake_b, stake_a

        # Find the token_id for the Poly outcome
        token_id = self._find_token_id(arb, poly_leg.outcome)

        # Generate the noisy Stake amount (what you'd actually type)
        noise = random.uniform(-BET_SIZE_NOISE_PCT, BET_SIZE_NOISE_PCT)
        stake_noisy = round(stake_stake * (1 + noise), 2)

        logger.info(f"\n{'$'*60}")
        logger.info(f"  ARB ALERT — {arb.margin:.2%} net margin (after fees)")
        logger.info(f"  Match: {arb.pair.match_name} [{arb.pair.market_type}]")
        logger.info(f"  ")
        logger.info(f"  ┌─ POLYMARKET: Buy {poly_leg.outcome} @ {poly_leg.raw_price:.2f}c")
        logger.info(f"  │  Amount: ${poly_stake:.2f}")
        logger.info(f"  │")
        logger.info(f"  └─ STAKE: Bet on {stake_leg.outcome} @ {stake_leg.raw_price:.2f}")
        logger.info(f"     Type this amount: ${stake_noisy:.2f}")
        logger.info(f"  ")
        logger.info(f"  Guaranteed profit: ~${arb.expected_profit:.2f}")
        logger.info(f"  Arb #{self._match_arb_count + 1}/{MAX_ARBS_PER_MATCH} this match")
        logger.info(f"{'$'*60}\n")

        # Send Stake bet details to relay for extension to display
        await self._send_stake_alert(stake_leg, stake_stake, arb)

        return {"status": "alert", "arb": arb.summary()}

    async def _execute_poly_leg(self, leg: NormalizedOdds, stake_usd: float,
                                arb: ArbOpportunity) -> dict:
        """Place Poly CLOB order."""
        token_id = self._find_token_id(arb, leg.outcome)
        if not token_id:
            logger.error(f"Can't find token_id for {leg.outcome}")
            return {"status": "error", "reason": "no_token_id"}

        neg_risk = arb.pair.poly_market.get("neg_risk", False)

        # Try FOK first (instant fill)
        result = await self.poly.buy_fok(token_id, stake_usd, neg_risk)
        if result:
            logger.info(f"Poly FOK filled: ${stake_usd:.2f} on {leg.outcome}")
            return {"status": "filled", "order_id": result.get("order_id"), "amount": stake_usd}

        # Fallback: GTC at the current ask price + 1c
        price = min(leg.raw_price + 0.01, 0.95)
        result = await self.poly.buy_gtc(token_id, stake_usd, price, neg_risk)
        if result:
            logger.info(f"Poly GTC placed: ${stake_usd:.2f} @ {price:.2f} on {leg.outcome}")
            return {"status": "placed", "order_id": result.get("order_id"), "amount": stake_usd, "price": price}

        logger.error(f"Poly execution FAILED for {leg.outcome}")
        return {"status": "failed"}

    async def _execute_stake_leg(self, leg: NormalizedOdds, stake_usd: float,
                                 arb: ArbOpportunity) -> dict:
        """Send Stake bet command to the extension via relay."""
        # Add noise to bet size (anti-detection)
        noise = random.uniform(-BET_SIZE_NOISE_PCT, BET_SIZE_NOISE_PCT)
        noisy_stake = round(stake_usd * (1 + noise), 2)

        # STAKE_EXEC_MODE: "auto" = extension clicks buttons, "alert" = just show popup
        action = "place_bet" if STAKE_EXEC_MODE == "auto" else "alert"
        bet_command = {
            "action": action,
            "outcome": leg.outcome,
            "amount": noisy_stake,
            "odds": leg.raw_price,
            "match": arb.pair.match_name,
            "market": arb.pair.stake_market.get("name", ""),
            "timestamp": time.time(),
        }

        try:
            import aiohttp
            async with aiohttp.ClientSession() as s:
                async with s.post(
                    f"http://localhost:{RELAY_PORT}/execute",
                    json=bet_command,
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as resp:
                    if resp.status == 200:
                        logger.info(f"Stake bet command sent: {leg.outcome} ${noisy_stake:.2f} @ {leg.raw_price}")
                        return {"status": "sent", "amount": noisy_stake, "odds": leg.raw_price}
        except Exception as e:
            logger.error(f"Failed to send Stake bet command: {e}")

        return {"status": "manual", "amount": noisy_stake, "odds": leg.raw_price,
                "instruction": f"MANUALLY BET ${noisy_stake:.2f} on {leg.outcome} @ {leg.raw_price} on Stake"}

    async def _send_stake_alert(self, leg: NormalizedOdds, stake_usd: float,
                                arb: ArbOpportunity):
        """Send alert to relay so extension can show it."""
        try:
            import aiohttp
            async with aiohttp.ClientSession() as s:
                await s.post(
                    f"http://localhost:{RELAY_PORT}/execute",
                    json={
                        "action": "alert",
                        "outcome": leg.outcome,
                        "amount": round(stake_usd, 2),
                        "odds": leg.raw_price,
                        "match": arb.pair.match_name,
                        "margin": arb.margin,
                    },
                    timeout=aiohttp.ClientTimeout(total=3),
                )
        except Exception:
            pass

    def _find_token_id(self, arb: ArbOpportunity, outcome_name: str) -> str | None:
        """Find the Polymarket token_id for a given outcome."""
        poly_mkt = arb.pair.poly_market
        for token in poly_mkt.get("tokens", []):
            if token["outcome"] == outcome_name:
                return token["token_id"]
            # Try team normalization
            from market_matcher import normalize_team
            if normalize_team(token["outcome"]) == normalize_team(outcome_name):
                return token["token_id"]
        return None

    def reset_match(self):
        """Call between matches to reset per-match counters."""
        self._match_arb_count = 0
        self._seen_arbs.clear()
        logger.info("Match counters reset")

    @property
    def stats(self) -> dict:
        return {
            "executed": self._total_executed,
            "active": len(self._active_arbs),
            "total_profit": self._total_profit,
        }
