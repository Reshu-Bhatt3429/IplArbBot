"""
Polymarket client -- IPL market discovery via Gamma API + CLOB orderbook prices.
Phase 1: read-only (discovery + prices). Phase 2 adds execution.
"""

import asyncio
import json
import logging
import time
from collections import defaultdict

import aiohttp
import websockets

from config import (
    GAMMA_HOST, CLOB_HOST, CLOB_WS_URL, LIVE_TRADING, LOG_DIR,
    POLYMARKET_PRIVATE_KEY, POLYMARKET_API_KEY, POLYMARKET_API_SECRET,
    POLYMARKET_API_PASSPHRASE, POLYMARKET_FUNDER_ADDRESS,
    POLYMARKET_SIGNATURE_TYPE, CHAIN_ID, TICK_SIZE, MIN_ORDER_QTY,
)
from models import NormalizedOdds, poly_price_to_implied

logger = logging.getLogger("poly")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/poly.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


# ── Market type classification from question text ──

def classify_market(question: str, outcomes: list[str]) -> str:
    """Classify a Polymarket question into a market type."""
    q = question.lower()
    if "toss match double" in q or ("toss" in q and "match" in q):
        return "toss_match_double"
    if "toss" in q or "coin toss" in q:
        return "toss_winner"
    if "most sixes" in q or "most 6" in q:
        return "most_sixes"
    if "top batter" in q or "top bat" in q or "highest run" in q:
        return "top_batter"
    if any(kw in q for kw in ("over", "under", "total", "runs")):
        return "total_runs"
    if "completed" in q:
        return "other"
    if any(kw in q for kw in ("win", "winner", "beat", "defeat", "vs", "v ")):
        return "match_winner"
    # Check if outcomes are team names (not Yes/No)
    from market_matcher import normalize_team
    team_outcomes = [o for o in outcomes if normalize_team(o)]
    if len(team_outcomes) >= 2:
        return "match_winner"
    return "other"


class PolyClient:
    """
    Discovers IPL markets on Polymarket and tracks live prices.
    Uses Gamma API for discovery and CLOB REST/WS for prices.
    """

    def __init__(self):
        self._session: aiohttp.ClientSession | None = None
        self._markets: dict[str, dict] = {}  # condition_id -> market dict
        self._last_scan: float = 0.0
        # Orderbook state: token_id -> {price_str: size}
        self._bids: dict[str, dict[str, float]] = defaultdict(dict)
        self._asks: dict[str, dict[str, float]] = defaultdict(dict)
        self._ws_connected = False
        self._ws_task: asyncio.Task | None = None
        self._last_book_update: float = 0.0

    async def start(self):
        self._session = aiohttp.ClientSession()

    async def stop(self):
        if self._ws_task:
            self._ws_task.cancel()
        if self._session:
            await self._session.close()

    # ── Market Discovery via Gamma API ──

    async def scan_ipl_markets(self) -> list[dict]:
        """
        Discover all active IPL markets on Polymarket.
        Returns list of parsed market dicts.
        """
        now = time.time()
        self._last_scan = now

        markets = []
        # Fetch all cricket events from Gamma, then filter for IPL
        for query_params in [
            {"tag_slug": "cricket", "active": "true", "closed": "false", "limit": "100"},
        ]:
            found = await self._gamma_fetch_events(query_params)
            if found:
                # Filter for Indian Premier League matches only
                ipl_kw = {"indian premier league", "ipl"}
                for m in found:
                    title = (m.get("question", "") + " " + m.get("title", "")).lower()
                    if any(kw in title for kw in ipl_kw):
                        markets.append(m)

        # Deduplicate by condition_id
        seen = set()
        unique = []
        for m in markets:
            cid = m.get("condition_id", "")
            if cid and cid not in seen:
                seen.add(cid)
                unique.append(m)
                self._markets[cid] = m

        if unique:
            logger.info(f"Found {len(unique)} IPL markets on Polymarket")
        else:
            logger.warning("No IPL markets found on Polymarket")

        return unique

    async def _gamma_fetch_events(self, params: dict) -> list[dict]:
        """Fetch events from Gamma API and parse into market dicts."""
        if not self._session:
            return []
        try:
            async with self._session.get(
                f"{GAMMA_HOST}/events", params=params, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status != 200:
                    return []
                events = await resp.json()
        except Exception as e:
            logger.error(f"Gamma API error: {e}")
            return []

        markets = []
        for event in events:
            title = event.get("title", "")
            for mkt in event.get("markets", []):
                if mkt.get("closed"):
                    continue
                try:
                    token_ids = json.loads(mkt["clobTokenIds"]) if isinstance(mkt["clobTokenIds"], str) else mkt["clobTokenIds"]
                    outcomes = json.loads(mkt["outcomes"]) if isinstance(mkt["outcomes"], str) else mkt["outcomes"]
                except Exception:
                    continue

                if not token_ids or not outcomes:
                    continue

                tokens = [{"token_id": tid, "outcome": o} for tid, o in zip(token_ids, outcomes)]
                question = mkt.get("question", title)
                market_type = classify_market(question, outcomes)

                market = {
                    "slug": event.get("slug", ""),
                    "title": title,
                    "question": question,
                    "condition_id": mkt.get("conditionId") or mkt.get("condition_id", ""),
                    "tokens": tokens,
                    "outcomes": outcomes,
                    "market_type": market_type,
                    "neg_risk": mkt.get("negRisk", False),
                    "end_date": mkt.get("endDate") or mkt.get("end_date_iso", ""),
                }
                markets.append(market)

        return markets

    # ── Orderbook prices ──

    async def get_book(self, token_id: str) -> dict | None:
        """Fetch orderbook for a token via REST."""
        if not self._session:
            return None
        try:
            async with self._session.get(
                f"{CLOB_HOST}/book",
                params={"token_id": token_id},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status != 200:
                    return None
                book = await resp.json()

            bids = book.get("bids", [])
            asks = book.get("asks", [])
            best_bid = max((float(b["price"]) for b in bids), default=0.0)
            best_ask = min((float(a["price"]) for a in asks), default=1.0)
            bid_size = sum(float(b.get("size", 0)) for b in bids if float(b["price"]) == best_bid) if bids else 0.0
            ask_size = sum(float(a.get("size", 0)) for a in asks if float(a["price"]) == best_ask) if asks else 0.0
            return {
                "best_bid": best_bid,
                "best_ask": best_ask,
                "bid_size": bid_size,
                "ask_size": ask_size,
                "spread": best_ask - best_bid,
            }
        except Exception as e:
            logger.debug(f"Book fetch error ({token_id[:12]}): {e}")
            return None

    async def get_market_odds(self, market: dict) -> list[NormalizedOdds]:
        """Get normalized odds for all outcomes in a market."""
        odds = []
        for token in market.get("tokens", []):
            book = await self.get_book(token["token_id"])
            if not book or book["best_ask"] >= 1.0:
                continue
            price = book["best_ask"]
            odds.append(NormalizedOdds(
                platform="polymarket",
                outcome=token["outcome"],
                implied_prob=poly_price_to_implied(price),
                raw_price=price,
                liquidity=book["ask_size"] * price,
                timestamp=time.time(),
            ))
        return odds

    # ── WebSocket orderbook (continuous updates) ──

    async def start_ws(self, token_ids: list[str]):
        """Start WebSocket connection for live orderbook updates."""
        if self._ws_task:
            self._ws_task.cancel()
        self._ws_task = asyncio.create_task(self._ws_loop(token_ids))

    async def _ws_loop(self, token_ids: list[str]):
        while True:
            try:
                async with websockets.connect(
                    CLOB_WS_URL, ping_interval=20, ping_timeout=10,
                ) as ws:
                    self._ws_connected = True
                    logger.info("Poly CLOB WS connected")

                    # Subscribe
                    await ws.send(json.dumps({
                        "type": "subscribe",
                        "channel": "book",
                        "assets_ids": token_ids,
                        "custom_feature_enabled": True,
                    }))

                    async for raw in ws:
                        try:
                            data = json.loads(raw)
                            self._handle_ws_event(data)
                        except json.JSONDecodeError:
                            pass

            except (websockets.ConnectionClosed, OSError, asyncio.CancelledError) as e:
                if isinstance(e, asyncio.CancelledError):
                    return
                logger.warning(f"Poly WS disconnected: {e}")
                self._ws_connected = False
                await asyncio.sleep(5)

    def _handle_ws_event(self, data: dict):
        event_type = data.get("event_type") or data.get("type", "")
        if event_type == "book":
            self._handle_book_snapshot(data)
        elif event_type == "price_change":
            self._handle_price_change(data)

    def _handle_book_snapshot(self, data: dict):
        asset_id = data.get("asset_id", "")
        if not asset_id:
            for entry in data.get("data", []):
                self._handle_book_snapshot(entry)
            return
        self._bids[asset_id] = {}
        self._asks[asset_id] = {}
        for bid in data.get("bids", []):
            size = float(bid.get("size", 0))
            if size > 0:
                self._bids[asset_id][bid["price"]] = size
        for ask in data.get("asks", []):
            size = float(ask.get("size", 0))
            if size > 0:
                self._asks[asset_id][ask["price"]] = size
        self._last_book_update = time.time()

    def _handle_price_change(self, data: dict):
        changes = data.get("changes", [data])
        if not isinstance(changes, list):
            changes = [changes]
        for change in changes:
            asset_id = change.get("asset_id", "")
            if not asset_id:
                continue
            side = change.get("side", "").lower()
            price = change.get("price", "0")
            size = float(change.get("size", 0))
            if side in ("buy", "bid"):
                if size == 0:
                    self._bids[asset_id].pop(price, None)
                else:
                    self._bids[asset_id][price] = size
            elif side in ("sell", "ask"):
                if size == 0:
                    self._asks[asset_id].pop(price, None)
                else:
                    self._asks[asset_id][price] = size
        self._last_book_update = time.time()

    def ws_best_ask(self, token_id: str) -> float:
        asks = self._asks.get(token_id, {})
        if not asks:
            return 1.0
        return min(float(p) for p, s in asks.items() if s > 0)

    def ws_best_bid(self, token_id: str) -> float:
        bids = self._bids.get(token_id, {})
        if not bids:
            return 0.0
        return max(float(p) for p, s in bids.items() if s > 0)

    # ── Order Execution (Phase 2) ──

    def setup_clob(self) -> bool:
        """Initialize the CLOB client for order placement."""
        if not LIVE_TRADING:
            logger.info("DRY RUN -- no real orders")
            return True
        try:
            from py_clob_client.client import ClobClient
            from py_clob_client.clob_types import ApiCreds
            creds = ApiCreds(
                api_key=POLYMARKET_API_KEY,
                api_secret=POLYMARKET_API_SECRET,
                api_passphrase=POLYMARKET_API_PASSPHRASE,
            )
            self._clob = ClobClient(
                host=CLOB_HOST,
                chain_id=CHAIN_ID,
                key=POLYMARKET_PRIVATE_KEY,
                creds=creds,
                funder=POLYMARKET_FUNDER_ADDRESS or None,
                signature_type=POLYMARKET_SIGNATURE_TYPE,
            )
            logger.info(f"CLOB client initialized (sig_type={POLYMARKET_SIGNATURE_TYPE})")
            return True
        except Exception as e:
            logger.error(f"CLOB setup failed: {e}")
            return False

    async def buy_fok(self, token_id: str, size_usdc: float,
                      neg_risk: bool = False) -> dict | None:
        """Place a FOK (Fill-or-Kill) market buy. Returns fill info or None."""
        if not LIVE_TRADING:
            oid = f"DRY_FOK_{int(time.time()*1000)}"
            logger.info(f"[DRY] FOK BUY ${size_usdc:.2f} | {token_id[:16]}...")
            return {"order_id": oid, "filled_usdc": size_usdc}
        try:
            from py_clob_client.clob_types import (
                MarketOrderArgs, PartialCreateOrderOptions, OrderType
            )
            args = MarketOrderArgs(token_id=token_id, amount=size_usdc, side="BUY")
            opts = PartialCreateOrderOptions(tick_size=TICK_SIZE, neg_risk=neg_risk)
            signed = self._clob.create_market_order(args, options=opts)
            resp = self._clob.post_order(signed, orderType=OrderType.FOK)
            oid = self._extract_order_id(resp)
            if oid:
                logger.info(f"FOK BUY ${size_usdc:.2f} | ID: {oid[:20]}...")
            return {"order_id": oid, "filled_usdc": size_usdc} if oid else None
        except Exception as e:
            logger.error(f"FOK BUY failed: {e}")
            return None

    async def buy_gtc(self, token_id: str, size_usdc: float, price: float,
                      neg_risk: bool = False) -> dict | None:
        """Place a GTC limit buy. Returns order info or None."""
        if price <= 0 or price >= 1.0:
            return None
        price = round(price, 2)
        qty = round(size_usdc / price, 2)
        if qty < MIN_ORDER_QTY:
            qty = MIN_ORDER_QTY
        size_usdc = round(qty * price, 4)

        if not LIVE_TRADING:
            oid = f"DRY_GTC_{int(time.time()*1000)}"
            logger.info(f"[DRY] GTC BUY {qty:.1f}@${price:.2f} = ${size_usdc:.2f}")
            return {"order_id": oid, "filled_usdc": size_usdc, "filled_tokens": qty, "price": price}
        try:
            from py_clob_client.clob_types import (
                OrderArgs, PartialCreateOrderOptions, OrderType
            )
            args = OrderArgs(token_id=token_id, price=price, size=qty, side="BUY")
            opts = PartialCreateOrderOptions(tick_size=TICK_SIZE, neg_risk=neg_risk)
            signed = self._clob.create_order(args, options=opts)
            resp = self._clob.post_order(signed, orderType=OrderType.GTC)
            oid = self._extract_order_id(resp)
            if oid:
                logger.info(f"GTC BUY {qty:.1f}@${price:.2f} | ID: {oid[:20]}...")
            return {"order_id": oid, "filled_usdc": size_usdc, "filled_tokens": qty, "price": price} if oid else None
        except Exception as e:
            logger.error(f"GTC BUY failed: {e}")
            return None

    def get_balance(self) -> float:
        """Fetch USDC balance."""
        if not LIVE_TRADING or not hasattr(self, '_clob'):
            return 100.0
        try:
            from py_clob_client.clob_types import BalanceAllowanceParams, AssetType
            params = BalanceAllowanceParams(
                asset_type=AssetType.COLLATERAL,
                signature_type=POLYMARKET_SIGNATURE_TYPE,
            )
            result = self._clob.get_balance_allowance(params)
            raw = int(result.get("balance", 0))
            return raw / 1_000_000
        except Exception as e:
            logger.warning(f"Balance fetch failed: {e}")
            return 0.0

    @staticmethod
    def _extract_order_id(resp) -> str | None:
        if isinstance(resp, dict):
            return resp.get("orderID") or resp.get("id", "") or None
        if hasattr(resp, "orderID"):
            return resp.orderID
        return str(resp) if resp else None

    @property
    def markets(self) -> dict[str, dict]:
        return self._markets
