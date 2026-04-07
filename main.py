"""
IPL Arb Bot -- Main loop (Phase 1: Monitor Only)

Continuously scans Polymarket and Stake.com for IPL markets,
matches them, detects arbitrage opportunities, and logs everything.
"""

import asyncio
import logging
import signal
import time
from datetime import datetime, timezone

from config import (
    POLY_SCAN_INTERVAL_SEC, STAKE_POLL_INTERVAL_SEC,
    ARB_CHECK_INTERVAL_SEC, MAIN_LOOP_INTERVAL,
    MONITOR_ONLY, LOG_DIR,
)
from poly_client import PolyClient
from stake_client import StakeClient
from cloudbet_client import CloudbetClient
from market_matcher import MarketMatcher
from arb_detector import ArbDetector
from arb_executor import ArbExecutor
from trade_log import TradeLog
from models import NormalizedOdds

logger = logging.getLogger("main")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/main.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


class ArbBot:
    """
    Main orchestrator for IPL cross-platform arb detection.
    Phase 1: monitor-only (scan, match, detect, log).
    """

    def __init__(self):
        self.poly = PolyClient()
        self.stake = StakeClient()
        self.cloudbet = CloudbetClient()
        self.matcher = MarketMatcher()
        self.detector = ArbDetector()
        self.executor = ArbExecutor(self.poly)
        self.trade_log = TradeLog()

        self._running = False
        self._last_poly_scan = 0.0
        self._last_stake_poll = 0.0
        self._last_arb_check = 0.0

        # Cached state
        self._poly_markets: list[dict] = []
        self._stake_fixtures: list[dict] = []
        self._matched_pairs = []
        self._poly_odds: dict[str, list[NormalizedOdds]] = {}
        self._stake_odds: dict[str, list[NormalizedOdds]] = {}
        self._total_arbs_found = 0
        self._scan_count = 0
        self._cloudbet_fixtures: list[dict] = []
        self._cloudbet_odds: dict[str, list[NormalizedOdds]] = {}

    async def start(self):
        """Initialize clients and start the main loop."""
        logger.info("=" * 60)
        logger.info("  IPL ARB BOT -- Phase 1: Monitor Only")
        logger.info(f"  Mode: {'MONITOR' if MONITOR_ONLY else 'LIVE'}")
        logger.info("=" * 60)

        await self.poly.start()
        await self.stake.start()
        await self.cloudbet.start()
        self.executor.setup()

        self._running = True

        # Handle graceful shutdown
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, lambda: asyncio.create_task(self.stop()))

        try:
            await self._main_loop()
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()

    async def stop(self):
        logger.info("Shutting down...")
        self._running = False
        await self.poly.stop()
        await self.stake.stop()
        await self.cloudbet.stop()

    async def _main_loop(self):
        while self._running:
            now = time.time()

            # 1. Polymarket market discovery (every POLY_SCAN_INTERVAL_SEC)
            if now - self._last_poly_scan >= POLY_SCAN_INTERVAL_SEC:
                await self._scan_poly()
                self._last_poly_scan = now

            # 2. Stake odds polling (every STAKE_POLL_INTERVAL_SEC)
            if now - self._last_stake_poll >= STAKE_POLL_INTERVAL_SEC:
                await self._poll_stake()
                await self._poll_cloudbet()
                self._last_stake_poll = now

            # 3. Arb detection (every ARB_CHECK_INTERVAL_SEC)
            if now - self._last_arb_check >= ARB_CHECK_INTERVAL_SEC:
                await self._check_arb()
                self._last_arb_check = now

            await asyncio.sleep(MAIN_LOOP_INTERVAL)

    # ── Polymarket scanning ──

    async def _scan_poly(self):
        """Discover IPL markets and fetch current prices."""
        try:
            markets = await self.poly.scan_ipl_markets()
            if markets:
                self._poly_markets = markets
                # Fetch orderbook prices for all markets
                for mkt in markets:
                    cid = mkt.get("condition_id", "")
                    odds = await self.poly.get_market_odds(mkt)
                    if odds:
                        self._poly_odds[cid] = odds
        except Exception as e:
            logger.error(f"Poly scan error: {e}")

    # ── Stake polling ──

    async def _poll_stake(self):
        """Fetch IPL fixtures and odds from Stake."""
        if not self.stake.is_ready:
            logger.warning("Stake browser not ready yet, skipping poll")
            return
        try:
            fixtures = await self.stake.get_ipl_fixtures()
            parsed = []
            for f in fixtures:
                p = self.stake.parse_fixture(f)
                parsed.append(p)
                # Extract odds per market
                for mkt in p.get("markets", []):
                    mid = mkt.get("id", "")
                    odds = self.stake.get_market_odds(mkt)
                    if odds:
                        self._stake_odds[mid] = odds
            if parsed:
                self._stake_fixtures = parsed
        except Exception as e:
            logger.error(f"Stake poll error: {e}")

    # ── Cloudbet polling ──

    async def _poll_cloudbet(self):
        """Fetch IPL fixtures and odds from Cloudbet."""
        if not self.cloudbet.is_ready:
            return
        try:
            fixtures = await self.cloudbet.get_ipl_fixtures()
            parsed = []
            for f in fixtures:
                p = self.cloudbet.parse_fixture(f)
                parsed.append(p)
                for mkt in p.get("markets", []):
                    mid = mkt.get("id", "")
                    odds = self.cloudbet.get_market_odds(mkt)
                    if odds:
                        self._cloudbet_odds[mid] = odds
            if parsed:
                self._cloudbet_fixtures = parsed
        except Exception as e:
            logger.error(f"Cloudbet poll error: {e}")

    # ── Arb detection ──

    async def _check_arb(self):
        """Match markets across platforms and scan for arb."""
        if not self._poly_markets:
            return
        if not self._stake_fixtures and not self._cloudbet_fixtures:
            return

        self._scan_count += 1

        # Match markets — Poly vs Stake + Poly vs Cloudbet
        all_sportsbook_fixtures = self._stake_fixtures + self._cloudbet_fixtures
        self._matched_pairs = self.matcher.match_events(
            self._poly_markets, all_sportsbook_fixtures
        )

        if not self._matched_pairs:
            if self._scan_count % 10 == 0:
                self._display_status()
            return

        # Refresh Poly prices for matched markets
        for pair in self._matched_pairs:
            cid = pair.poly_market.get("condition_id", "")
            if cid and cid not in self._poly_odds:
                odds = await self.poly.get_market_odds(pair.poly_market)
                if odds:
                    self._poly_odds[cid] = odds

        # Merge all sportsbook odds
        all_book_odds = {**self._stake_odds, **self._cloudbet_odds}

        # Detect arbs
        arbs = self.detector.scan(
            self._matched_pairs, self._poly_odds, all_book_odds
        )

        if arbs:
            self._total_arbs_found += len(arbs)
            for arb in arbs:
                self.trade_log.log_opportunity(arb)
                logger.info(f"\n{'*' * 50}")
                logger.info(f"  ARB FOUND: {arb.summary()}")
                logger.info(f"{'*' * 50}\n")
                # Execute or alert
                await self.executor.execute(arb)

        # Log odds snapshot (every scan, for post-match analysis)
        all_book_odds_snapshot = {**self._stake_odds, **self._cloudbet_odds}
        self.trade_log.log_odds_snapshot(
            self._matched_pairs, self._poly_odds, all_book_odds_snapshot
        )

        # Log scan summary
        self.trade_log.log_scan_summary(
            n_poly_markets=len(self._poly_markets),
            n_stake_fixtures=len(self._stake_fixtures),
            n_pairs=len(self._matched_pairs),
            n_arbs=len(arbs),
        )

        self._display_status()

    def _display_status(self):
        """Print live dashboard."""
        now = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
        print(f"\n{'─' * 60}")
        print(f"  IPL ARB MONITOR | {now} | Scan #{self._scan_count}")
        print(f"{'─' * 60}")
        print(f"  Polymarket markets: {len(self._poly_markets)}")
        print(f"  Stake fixtures:     {len(self._stake_fixtures)}")
        print(f"  Matched pairs:      {len(self._matched_pairs)}")
        print(f"  Total arbs found:   {self._total_arbs_found}")
        print()

        # Show matched pairs with current odds
        for pair in self._matched_pairs[:10]:
            p_cid = pair.poly_market.get("condition_id", "")
            s_mid = pair.stake_market.get("id", "")
            p_odds = self._poly_odds.get(p_cid, [])
            s_odds = self._stake_odds.get(s_mid, [])

            p_str = " | ".join(f"{o.outcome}:{o.raw_price:.2f}" for o in p_odds) if p_odds else "no data"
            s_str = " | ".join(f"{o.outcome}:{o.raw_price:.2f}" for o in s_odds) if s_odds else "no data"

            print(f"  {pair.match_name} [{pair.market_type}]")
            print(f"    Poly:  {p_str}")
            print(f"    Stake: {s_str}")

            # Quick arb check display (cross-platform, different outcomes)
            if p_odds and s_odds:
                best_combined = 2.0
                best_info = ""
                for po in p_odds:
                    for so in s_odds:
                        from market_matcher import normalize_team
                        pt = normalize_team(po.outcome)
                        st = normalize_team(so.outcome)
                        if pt and st and pt != st:
                            combined = po.implied_prob + so.implied_prob
                            if combined < best_combined:
                                best_combined = combined
                                best_info = f"Poly:{po.outcome}@{po.raw_price:.2f} + Stake:{so.outcome}@{so.raw_price:.2f}"
                if best_combined < 1.0:
                    margin = (1.0 - best_combined) * 100
                    print(f"    >>> ARB: {margin:.2f}% | {best_info}")
                else:
                    overround = (best_combined - 1.0) * 100
                    print(f"    Overround: {overround:.2f}% | {best_info}")
            print()

        print(f"{'─' * 60}\n")


async def main():
    bot = ArbBot()
    await bot.start()


if __name__ == "__main__":
    asyncio.run(main())
