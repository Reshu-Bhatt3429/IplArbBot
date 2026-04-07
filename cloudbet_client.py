"""
Cloudbet client — IPL odds via their documented REST API.

Unlike Stake (Cloudflare-blocked, needs extension), Cloudbet has a
public API with proper auth. Direct HTTP calls, no browser needed.

API docs: https://cloudbet.github.io/wiki/en/docs/sports/api/
Base URL: https://sports-api.cloudbet.com/pub/v2
Auth: X-API-Key header

Setup:
1. Create Cloudbet account
2. Deposit equivalent of 10 EUR (required for API key)
3. Go to account settings → API → generate Trading API key
4. Set CLOUDBET_API_KEY in .env
"""

import asyncio
import logging
import time

import aiohttp

from config import LOG_DIR
from models import NormalizedOdds, stake_decimal_to_implied

logger = logging.getLogger("cloudbet")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/cloudbet.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)

import os
CLOUDBET_API_KEY = os.environ.get("CLOUDBET_API_KEY", "").strip()
CLOUDBET_BASE = "https://sports-api.cloudbet.com/pub/v2"


def _classify_market(market_key: str) -> str:
    mk = market_key.lower()
    if "toss" in mk:
        return "toss_winner"
    if "match_odds" in mk or "moneyline" in mk or "match.winner" in mk or "to_win" in mk:
        return "match_winner"
    if "total" in mk or "over_under" in mk:
        return "total_runs"
    if "top" in mk or "most" in mk:
        return "player_prop"
    return "other"


class CloudbetClient:
    """
    Fetches IPL odds from Cloudbet via their public API.
    No Cloudflare issues — proper API key auth.
    """

    def __init__(self):
        self._session: aiohttp.ClientSession | None = None
        self._fixtures: dict[str, dict] = {}
        self._cricket_key = "cricket"
        self._ipl_comp_key = ""  # Discovered at runtime
        self._last_poll = 0.0
        self._ready = False

    async def start(self):
        if not CLOUDBET_API_KEY:
            logger.warning("CLOUDBET_API_KEY not set — Cloudbet disabled")
            return

        self._session = aiohttp.ClientSession(headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-API-Key": CLOUDBET_API_KEY,
        })

        # Discover cricket sport key and IPL competition
        await self._discover_ipl()
        self._ready = bool(self._ipl_comp_key)

    async def stop(self):
        if self._session:
            await self._session.close()

    async def _api_get(self, path: str, params: dict = None) -> dict | None:
        if not self._session:
            return None
        try:
            url = f"{CLOUDBET_BASE}{path}"
            async with self._session.get(url, params=params,
                                         timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status != 200:
                    logger.error(f"Cloudbet API {resp.status}: {path}")
                    return None
                return await resp.json()
        except Exception as e:
            logger.error(f"Cloudbet API error: {e}")
            return None

    async def _discover_ipl(self):
        """Find the IPL competition key."""
        data = await self._api_get(f"/odds/sports/{self._cricket_key}")
        if not data:
            # Try alternate sport keys
            sports = await self._api_get("/odds/sports")
            if sports:
                for s in sports.get("sports", []):
                    if "cricket" in s.get("name", "").lower():
                        self._cricket_key = s["key"]
                        logger.info(f"Found cricket sport key: {self._cricket_key}")
                        data = await self._api_get(f"/odds/sports/{self._cricket_key}")
                        break

        if not data:
            logger.warning("Cricket sport not found on Cloudbet")
            return

        # Search for IPL competition
        for category in data.get("categories", []):
            for comp in category.get("competitions", []):
                name = comp.get("name", "").lower()
                if "ipl" in name or "indian premier league" in name:
                    self._ipl_comp_key = comp["key"]
                    logger.info(f"Found IPL competition: {comp['name']} (key={self._ipl_comp_key})")
                    return

        # Log what we found for debugging
        for cat in data.get("categories", [])[:5]:
            for comp in cat.get("competitions", [])[:5]:
                logger.info(f"  Competition: {comp.get('name', '')} key={comp.get('key', '')}")

        logger.warning("IPL competition not found on Cloudbet")

    async def get_ipl_fixtures(self) -> list[dict]:
        """Fetch IPL fixtures with odds."""
        if not self._ready or not self._ipl_comp_key:
            return []

        # Fetch with cricket market types
        data = await self._api_get(
            f"/odds/competitions/{self._ipl_comp_key}",
            params={"markets": "cricket.match_odds"}
        )
        if not data:
            return []

        fixtures = []
        for event in data.get("events", []):
            parsed = self._parse_event(event)
            if parsed:
                fixtures.append(parsed)
                self._fixtures[parsed["fixture_id"]] = parsed

        if fixtures:
            logger.info(f"Found {len(fixtures)} IPL fixtures on Cloudbet")
        return fixtures

    def _parse_event(self, event: dict) -> dict | None:
        """Parse a Cloudbet event into our fixture format."""
        name = event.get("name", "")
        competitors = event.get("competitors", [])
        if len(competitors) < 2:
            # Try parsing from name: "Mumbai Indians v Kolkata Knight Riders"
            parts = name.split(" v ")
            if len(parts) < 2:
                parts = name.split(" vs ")
            if len(parts) < 2:
                return None
            team_a, team_b = parts[0].strip(), parts[1].strip()
        else:
            team_a = competitors[0].get("name", "")
            team_b = competitors[1].get("name", "")

        parsed_markets = []
        for market_key, market_data in event.get("markets", {}).items():
            market_type = _classify_market(market_key)
            selections = market_data.get("selections", {})

            outcomes = []
            for sel_key, sel_data in selections.items():
                odds = float(sel_data.get("price", 0))
                outcome_name = sel_data.get("name", sel_key)
                if odds > 1.0:
                    outcomes.append({
                        "id": sel_key,
                        "name": outcome_name,
                        "odds": odds,
                    })

            if len(outcomes) >= 2:
                parsed_markets.append({
                    "id": market_key,
                    "name": market_key,
                    "market_type": market_type,
                    "outcomes": outcomes,
                })

        if not parsed_markets:
            return None

        return {
            "fixture_id": f"cb_{event.get('id', '')}",
            "name": name,
            "slug": "",
            "team_a": team_a,
            "team_b": team_b,
            "start_time": event.get("cutoffTime", ""),
            "status": event.get("status", ""),
            "markets": parsed_markets,
            "source": "cloudbet",
        }

    def parse_fixture(self, fixture: dict) -> dict:
        return fixture

    def get_market_odds(self, market: dict) -> list[NormalizedOdds]:
        odds = []
        for outcome in market.get("outcomes", []):
            decimal_odds = float(outcome.get("odds", 0))
            if decimal_odds <= 1.0:
                continue
            odds.append(NormalizedOdds(
                platform="cloudbet",
                outcome=outcome["name"],
                implied_prob=stake_decimal_to_implied(decimal_odds),
                raw_price=decimal_odds,
                liquidity=0.0,
                timestamp=time.time(),
            ))
        return odds

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    def fixtures(self) -> dict[str, dict]:
        return self._fixtures
