"""
Stake.com client -- receives odds via a local relay from the user's browser.

Architecture:
  1. Bot runs a local HTTP server on RELAY_PORT (default 8899)
  2. User pastes a JS snippet into their Stake browser DevTools console
  3. The JS scrapes odds from the DOM and POSTs them to localhost:8899 every 5s
  4. This client receives and parses that data for the arb detector

This bypasses Cloudflare entirely since the user's browser is already authenticated.
"""

import asyncio
import json
import logging
import time
from aiohttp import web

from config import LOG_DIR
from models import NormalizedOdds, stake_decimal_to_implied

logger = logging.getLogger("stake")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/stake.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


RELAY_PORT = 8899


def _classify_stake_market(market_name: str) -> str:
    name = market_name.lower()
    if "coin toss" in name and "match" in name:
        return "toss_match_double"
    if "toss" in name or "coin toss" in name:
        return "toss_winner"
    if "most sixes" in name or "most 6" in name:
        return "most_sixes"
    if "top batter" in name or "top bat" in name:
        return "top_batter"
    if any(kw in name for kw in ("winner", "match result", "match betting", "money line", "to win")):
        return "match_winner"
    if any(kw in name for kw in ("over", "under", "total", "runs")):
        return "total_runs"
    if any(kw in name for kw in ("top", "most", "player", "batsman", "bowler")):
        return "player_prop"
    return "other"


# JS snippet the user pastes into their Stake browser console
BROWSER_SNIPPET = r"""
// === IPL Arb Bot - Stake Relay ===
// Paste this in DevTools console on the Stake IPL page.
// It scrapes odds every 5s and sends them to the bot.
(function() {
  const PORT = 8899;
  let count = 0;

  function scrape() {
    const fixtures = [];
    // Find all fixture/event containers on the page
    // Stake renders match cards with team names and odds buttons
    const rows = document.querySelectorAll('[class*="fixture"], [class*="event"], tr[class*="row"], [data-test*="fixture"], a[href*="/sports/cricket/"]');

    rows.forEach(row => {
      const text = row.innerText || '';
      const href = (row.getAttribute && row.getAttribute('href')) || '';

      // Extract odds (decimal numbers like 1.52, 2.45)
      const oddsEls = row.querySelectorAll('[class*="odd"], [class*="price"], button, [class*="outcome"]');
      const odds = [];
      oddsEls.forEach(el => {
        const t = el.innerText.trim();
        if (/^\d+\.\d{2}$/.test(t) && parseFloat(t) > 1.0) {
          odds.push(parseFloat(t));
        }
      });

      // Also try regex on full text
      if (odds.length === 0) {
        const matches = text.match(/\b\d\.\d{2}\b/g) || [];
        matches.forEach(m => {
          const v = parseFloat(m);
          if (v > 1.0 && v < 50.0) odds.push(v);
        });
      }

      if (odds.length < 2) return;

      // Extract team names (non-numeric lines)
      const lines = text.split('\n').map(l => l.trim()).filter(l => l && !/^\d/.test(l) && l.length > 2 && l.length < 40);
      const teams = lines.filter(l => !/^\d+\.\d+$/.test(l)).slice(0, 2);

      if (teams.length >= 2) {
        fixtures.push({
          teams: teams,
          odds: odds.slice(0, 2),
          href: href,
          raw: text.substring(0, 200),
        });
      }
    });

    // Fallback: scrape entire page for pattern "TeamA ... 1.52 ... TeamB ... 2.45"
    if (fixtures.length === 0) {
      const body = document.body.innerText;
      // Just send the raw page text and let the bot parse it
      return {fixtures: [], raw_text: body.substring(0, 5000), url: location.href};
    }

    return {fixtures, raw_text: '', url: location.href};
  }

  async function send() {
    try {
      const data = scrape();
      data.timestamp = Date.now();
      data.count = ++count;
      const resp = await fetch(`http://localhost:${PORT}/odds`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data),
      });
      if (resp.ok) {
        console.log(`[ArbBot] Sent ${data.fixtures.length} fixtures (tick ${count})`);
      }
    } catch(e) {
      console.log(`[ArbBot] Send failed: ${e.message} -- is the bot running?`);
    }
  }

  // Run immediately then every 5 seconds
  send();
  const iv = setInterval(send, 5000);
  console.log('[ArbBot] Stake relay started. Will send odds every 5s to localhost:' + PORT);
  console.log('[ArbBot] To stop: clearInterval(' + iv + ')');
  window._arbBotInterval = iv;
})();
"""


class StakeClient:
    """
    Receives IPL odds from the user's browser via a local HTTP relay.
    Runs an HTTP server on localhost:RELAY_PORT.
    """

    def __init__(self):
        self._fixtures: dict[str, dict] = {}
        self._last_data: dict = {}
        self._last_receive: float = 0.0
        self._ready = False
        self._server_task: asyncio.Task | None = None
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None

    async def start(self):
        """Start the local HTTP relay server (skip if already running externally)."""
        # Check if relay_server.py is already running on the port
        import aiohttp
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"http://localhost:{RELAY_PORT}/status", timeout=aiohttp.ClientTimeout(total=2)) as r:
                    if r.status == 200:
                        logger.info(f"External relay server already running on port {RELAY_PORT}")
                        self._ready = True
                        return
        except Exception:
            pass

        self._app = web.Application()
        self._app.router.add_post("/odds", self._handle_odds)
        self._app.router.add_get("/status", self._handle_status)
        self._app.router.add_get("/snippet", self._handle_snippet)

        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "localhost", RELAY_PORT)
        await site.start()

        logger.info(f"Stake relay server listening on http://localhost:{RELAY_PORT}")
        self._ready = True

    async def stop(self):
        if self._runner:
            await self._runner.cleanup()

    async def _handle_odds(self, request: web.Request) -> web.Response:
        """Receive odds data from the browser."""
        try:
            data = await request.json()
            self._last_data = data
            self._last_receive = time.time()

            fixtures = self._parse_browser_data(data)
            if fixtures:
                for f in fixtures:
                    fid = f.get("fixture_id", f.get("name", ""))
                    self._fixtures[fid] = f
                logger.info(f"Received {len(fixtures)} fixtures from browser (tick {data.get('count', '?')})")
            elif data.get("raw_text"):
                # Try to parse raw text
                raw_fixtures = self._parse_raw_text(data["raw_text"])
                if raw_fixtures:
                    for f in raw_fixtures:
                        fid = f.get("fixture_id", f.get("name", ""))
                        self._fixtures[fid] = f
                    logger.info(f"Parsed {len(raw_fixtures)} fixtures from raw page text")
                else:
                    logger.warning(f"Received data but couldn't parse fixtures. URL: {data.get('url', '?')}")

            return web.json_response({"ok": True, "parsed": len(self._fixtures)})
        except Exception as e:
            logger.error(f"Error handling odds: {e}")
            return web.json_response({"ok": False, "error": str(e)}, status=400)

    async def _handle_status(self, request: web.Request) -> web.Response:
        age = time.time() - self._last_receive if self._last_receive else -1
        return web.json_response({
            "fixtures": len(self._fixtures),
            "last_receive_age_sec": round(age, 1),
            "ready": self._ready and self._last_receive > 0,
        })

    async def _handle_snippet(self, request: web.Request) -> web.Response:
        return web.Response(text=BROWSER_SNIPPET, content_type="text/javascript")

    def _parse_browser_data(self, data: dict) -> list[dict]:
        """Parse structured fixture data from the browser JS."""
        fixtures = []
        for item in data.get("fixtures", []):
            teams = item.get("teams", [])
            odds = item.get("odds", [])
            if len(teams) < 2 or len(odds) < 2:
                continue

            fixture = {
                "fixture_id": item.get("href", f"{teams[0]}_vs_{teams[1]}"),
                "name": f"{teams[0]} vs {teams[1]}",
                "slug": item.get("href", ""),
                "team_a": teams[0],
                "team_b": teams[1],
                "start_time": "",
                "status": "open",
                "markets": [{
                    "id": f"mw_{teams[0]}_{teams[1]}",
                    "name": "Match Winner",
                    "market_type": "match_winner",
                    "outcomes": [
                        {"id": f"out_0", "name": teams[0], "odds": odds[0]},
                        {"id": f"out_1", "name": teams[1], "odds": odds[1]},
                    ],
                }],
            }
            fixtures.append(fixture)
        return fixtures

    def _parse_raw_text(self, text: str) -> list[dict]:
        """Parse odds from raw Stake page text.

        The Stake IPL page format is:
            Mumbai Indians
            Kolkata Knight Riders
            Winner (Incl. Super Over)
            Mumbai Indians
            1.50
            Kolkata Knight Riders
            2.55
            +50

        We look for the pattern: TeamA / odds_a / TeamB / odds_b
        where odds are decimal like 1.50, 2.55
        """
        import re
        from market_matcher import normalize_team
        fixtures = []
        lines = [l.strip() for l in text.split('\n') if l.strip()]
        odds_pat = re.compile(r'^\d+\.\d{2}$')

        i = 0
        while i < len(lines) - 3:
            line = lines[i]
            # Check if this line is a team name we recognize
            team_a = normalize_team(line)
            if not team_a:
                i += 1
                continue

            # Next line should be odds for team_a
            if not odds_pat.match(lines[i + 1]):
                i += 1
                continue
            odds_a = float(lines[i + 1])
            if odds_a <= 1.0 or odds_a >= 50.0:
                i += 1
                continue

            # Next line should be team_b
            team_b = normalize_team(lines[i + 2])
            if not team_b or team_b == team_a:
                i += 1
                continue

            # Next line should be odds for team_b
            if not odds_pat.match(lines[i + 3]):
                i += 1
                continue
            odds_b = float(lines[i + 3])
            if odds_b <= 1.0 or odds_b >= 50.0:
                i += 1
                continue

            name_a = lines[i]
            name_b = lines[i + 2]
            fixture = {
                "fixture_id": f"{team_a}_vs_{team_b}",
                "name": f"{name_a} vs {name_b}",
                "slug": "",
                "team_a": name_a,
                "team_b": name_b,
                "start_time": "",
                "status": "open",
                "markets": [{
                    "id": f"mw_{team_a}_{team_b}",
                    "name": "Match Winner",
                    "market_type": "match_winner",
                    "outcomes": [
                        {"id": "out_0", "name": name_a, "odds": odds_a},
                        {"id": "out_1", "name": name_b, "odds": odds_b},
                    ],
                }],
            }
            fixtures.append(fixture)
            logger.info(f"  Parsed: {name_a} {odds_a} | {name_b} {odds_b}")
            i += 4

        return fixtures

    # ── Interface methods (compatible with main.py) ──

    async def poll_relay(self):
        """Poll the external relay server for latest data."""
        import aiohttp
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(f"http://localhost:{RELAY_PORT}/latest",
                                timeout=aiohttp.ClientTimeout(total=3)) as r:
                    if r.status == 200:
                        data = await r.json()

                        # Parse listing page (raw text with match winner odds)
                        if data.get("raw_text"):
                            fixtures = self._parse_raw_text(data["raw_text"])
                            for f in fixtures:
                                fid = f.get("fixture_id", f.get("name", ""))
                                self._fixtures[fid] = f
                            if fixtures:
                                self._last_receive = time.time()

                        # Parse match page sub-markets
                        if data.get("markets"):
                            teams = data.get("teams", [])
                            match_markets = self._parse_match_markets(data["markets"], teams)
                            if match_markets and len(teams) >= 2:
                                fid = f"{teams[0]}_vs_{teams[1]}"
                                # Merge sub-markets into existing fixture
                                if fid not in self._fixtures:
                                    self._fixtures[fid] = {
                                        "fixture_id": fid,
                                        "name": f"{teams[0]} vs {teams[1]}",
                                        "team_a": teams[0],
                                        "team_b": teams[1],
                                        "status": "open",
                                        "markets": [],
                                    }
                                self._fixtures[fid]["markets"] = match_markets
                                self._last_receive = time.time()
                                logger.info(f"Parsed {len(match_markets)} sub-markets for {teams[0]} vs {teams[1]}")

                        # Handle match_markets from relay (multiple matches)
                        if data.get("match_markets"):
                            for team_key, markets in data["match_markets"].items():
                                teams = team_key.split("_")
                                parsed = self._parse_match_markets(markets, teams)
                                if parsed:
                                    fid = team_key
                                    if fid not in self._fixtures:
                                        self._fixtures[fid] = {
                                            "fixture_id": fid,
                                            "name": " vs ".join(teams),
                                            "team_a": teams[0] if teams else "",
                                            "team_b": teams[1] if len(teams) > 1 else "",
                                            "status": "open",
                                            "markets": [],
                                        }
                                    self._fixtures[fid]["markets"] = parsed
        except Exception as e:
            logger.debug(f"Poll relay error: {e}")

    def _parse_match_markets(self, raw_markets: list[dict], teams: list[str]) -> list[dict]:
        """Parse sub-markets from the match page relay data."""
        parsed = []
        for m in raw_markets:
            name = m.get("name", "")
            outcomes = m.get("outcomes", [])
            if not outcomes or len(outcomes) < 2:
                continue

            market_type = _classify_stake_market(name)

            valid_outcomes = []
            for o in outcomes:
                odds = float(o.get("odds", 0))
                if odds > 1.0 and odds < 100.0:
                    valid_outcomes.append({
                        "id": f"{name}_{o['name']}",
                        "name": o["name"],
                        "odds": odds,
                    })

            if len(valid_outcomes) >= 2:
                parsed.append({
                    "id": f"stake_{name}",
                    "name": name,
                    "market_type": market_type,
                    "outcomes": valid_outcomes,
                })

        return parsed

    async def get_ipl_fixtures(self) -> list[dict]:
        """Return cached fixtures from browser relay."""
        await self.poll_relay()
        return list(self._fixtures.values())

    def parse_fixture(self, fixture: dict) -> dict:
        return fixture

    def get_market_odds(self, stake_market: dict) -> list[NormalizedOdds]:
        odds = []
        for outcome in stake_market.get("outcomes", []):
            decimal_odds = float(outcome.get("odds", 0))
            if decimal_odds <= 1.0:
                continue
            odds.append(NormalizedOdds(
                platform="stake",
                outcome=outcome["name"],
                implied_prob=stake_decimal_to_implied(decimal_odds),
                raw_price=decimal_odds,
                liquidity=0.0,
                timestamp=time.time(),
            ))
        return odds

    @property
    def fixtures(self) -> dict[str, dict]:
        return self._fixtures

    @property
    def is_ready(self) -> bool:
        return self._ready

    @staticmethod
    def get_browser_snippet() -> str:
        return BROWSER_SNIPPET
