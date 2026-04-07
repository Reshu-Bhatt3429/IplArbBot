# IPL Arb Bot — Context for Claude

## What This Is
A cross-platform arbitrage bot that monitors IPL cricket odds on **Polymarket** (prediction market CLOB) and **Stake.com** (sportsbook), detects mispricing where combined implied probabilities across platforms fall below 100%, and can auto-execute both legs to lock in risk-free profit.

## The Edge
Stake.com uses an automated algo that reprices odds within 1-2 seconds after match events (toss, wickets, sixes). Polymarket is a human-traded orderbook where traders react in 10-60 seconds. This **latency gap** creates arbitrage windows during live IPL matches, typically lasting 15-60 seconds each, with margins of 2-15%.

## Architecture

```
Chrome Extension (on Stake page)
  ↓ scrapes odds every 5s
  ↓ POST to localhost:8899
Relay Server (relay_server.py)
  ↓ stores latest Stake odds
  ↓ serves /latest, /pending, /execute
Main Bot (main.py)
  ├── PolyClient: fetches Polymarket IPL odds via Gamma API + CLOB
  ├── StakeClient: polls relay server for Stake odds
  ├── MarketMatcher: matches same events across platforms (fuzzy team names)
  ├── ArbDetector: checks all cross-platform outcome combos for arb
  └── ArbExecutor: places Poly orders via CLOB, sends Stake bets to extension
```

## Why Chrome Extension (Not Direct API)
Stake.com uses Cloudflare bot protection. Direct HTTP/GraphQL calls get 403'd. The Chrome extension runs inside the user's authenticated browser session, bypassing Cloudflare entirely. The extension sends scraped odds to a local relay server that the bot reads from.

Chrome's Private Network Access policy blocks `fetch()` from web pages to `localhost`. The extension's **background service worker** makes the fetch instead (background workers bypass CORS/PNA restrictions).

## Wallet & Credentials

### Polymarket (from gabagoolBot)
- **Signature type 2** (Polymarket Gnosis Safe proxy wallet)
- **Signer EOA**: `0x19449c...` (private key in .env)
- **Proxy Safe wallet / Funder**: `0x9197262c5911cF0C197532c018D0F5152D49aFD7`
- CLOB host: `https://clob.polymarket.com`
- Gamma API: `https://gamma-api.polymarket.com`
- Chain: Polygon (137)
- Order types: FOK (market) and GTC (limit)
- Min order: 5 tokens, tick size 0.01

### Stake.com
- Domain: `stake3017.com` (Indian mirror)
- Auth: `session` cookie → `STAKE_ACCESS_TOKEN` in .env
- Currency: USDT
- GraphQL endpoint: `https://stake3017.com/_api/graphql` (but we don't call it directly — Cloudflare blocks it)
- Tokens expire periodically — re-extract from browser DevTools → Application → Cookies when you get 403s

## How Stake Odds Are Scraped
The extension (`extension/content.js`) runs on any `stake*.com` page. Two modes:

1. **Listing page** (`/sports/cricket`): Sends raw page text → `StakeClient._parse_raw_text()` extracts team names + odds using pattern: `TeamName \n OddsValue` with team validation via `normalize_team()`

2. **Match page** (`/sports/cricket/.../46371183-mumbai-indians-kolkata-knight-riders`): Parses market groups (Winner, Toss, Most Sixes, Over/Under) with outcome+odds pairs. Sends structured `markets` array.

The match page has 38+ sub-markets vs just match winner on the listing page. **Always be on the match page during live monitoring.**

## Polymarket IPL Markets
Discovered via Gamma API `GET /events?tag_slug=cricket&active=true&closed=false&limit=100`. Filter for "indian premier league" in title.

Per match, Polymarket has:
- **Match Winner** (e.g., Mumbai Indians 64c / Kolkata Knight Riders 36c) — 2 outcomes
- **Toss Winner** (50c / 50c) — 2 outcomes
- **Toss Match Double** (wins toss AND match) — Yes/No per team combo, 3 markets
- **Most Sixes** — per team, 3 markets
- **Team Top Batter** — per team, 3 markets
- **Completed Match** (usually 99c, not useful)

Prices come from `outcomePrices` field in Gamma response (no CLOB call needed for snapshot). For execution, use CLOB orderbook.

## Market Matching Logic (`market_matcher.py`)
IPL team names differ across platforms. `TEAM_ALIASES` maps all variations:
- "Mumbai Indians", "Mumbai", "MI" → canonical `"MI"`
- "Royal Challengers Bengaluru", "RCB", "Bangalore" → `"RCB"`

Matching: both teams must match + market_type must match (match_winner, toss_winner, most_sixes, etc.)

## Arb Detection (`arb_detector.py`)
For a 2-outcome market, checks 2 cross-platform combos:
- Team A on Poly + Team B on Stake
- Team B on Poly + Team A on Stake

Arb exists when: `implied_prob_A + implied_prob_B < 1.0`

Optimal stakes: `stake_A = budget × imp_A / (imp_A + imp_B)`

## Execution Flow
**Monitor mode** (`MONITOR_ONLY=true`): Bot logs arb, shows alert on Stake page via extension green popup. No orders placed.

**Live mode** (`MONITOR_ONLY=false`, `LIVE_TRADING=true`):
1. Bot detects arb
2. Sends `action: "place_bet"` to relay → extension picks it up
3. Extension clicks odds button on Stake page → enters amount → clicks "Place Bet"
4. Bot places Poly order via CLOB (FOK first, GTC fallback)

Extension bet placement: `clickOddsButton()` finds the button by odds value + outcome name proximity in DOM → `enterBetAmount()` sets the input via React's native setter → `clickPlaceBet()` finds the "Place Bet" button.

## Running the Bot

```bash
cd ~/iplArbBot
source venv/bin/activate

# Terminal 1: Relay server
python3 relay_server.py &

# Terminal 2: Bot
python3 main.py
```

Also: Chrome extension must be loaded (`chrome://extensions/` → Load unpacked → `~/iplArbBot/extension/`) and Stake IPL match page must be open.

## Config Parameters (`config.py`)
- `POLY_SCAN_INTERVAL_SEC = 30` — Gamma API scan frequency
- `STAKE_POLL_INTERVAL_SEC = 5` — relay poll frequency
- `ARB_CHECK_INTERVAL_SEC = 2` — arb detection frequency
- `MIN_ARB_MARGIN_MONITOR = 0.005` (0.5%) — log threshold
- `MIN_ARB_MARGIN_EXECUTE = 0.015` (1.5%) — execution threshold
- `MAX_STAKE_PER_ARB = 50.0` — max USD per arb
- `BET_SIZE_NOISE_PCT = 0.15` — ±15% noise on Stake bets (anti-detection)
- `MAX_DAILY_LOSS = 100.0`

## Files Overview
- `main.py` — Async main loop: scan → match → detect → execute/alert
- `poly_client.py` — Polymarket Gamma API discovery + CLOB execution (FOK/GTC)
- `stake_client.py` — Polls relay server, parses raw text + match page markets
- `market_matcher.py` — Team name normalization + cross-platform market pairing
- `arb_detector.py` — Cross-platform arb detection math
- `arb_executor.py` — Execution orchestrator (Poly CLOB + Stake via extension)
- `trade_log.py` — CSV logging of all detected arb opportunities
- `relay_server.py` — Local HTTP server bridging extension ↔ bot
- `models.py` — NormalizedOdds, MarketPair, ArbOpportunity dataclasses + odds converters
- `config.py` — All configuration from .env
- `extension/manifest.json` — Chrome extension manifest (MV3)
- `extension/background.js` — Service worker: relays fetch to localhost, polls /pending for bet commands
- `extension/content.js` — Content script: scrapes Stake DOM, receives bet commands, auto-places bets

## Logs
- `logs/arb_opportunities.csv` — Every detected arb with timestamps, margins, stakes
- `logs/scan_summary.csv` — Per-scan stats (markets found, pairs matched, arbs detected)
- `logs/main.log`, `logs/poly.log`, `logs/stake.log`, `logs/arb.log`, `logs/executor.log`

## Known Issues & Gotchas
1. **Stake session expires** — Re-extract `session` cookie from browser when you get 403 or no data. Update `STAKE_ACCESS_TOKEN` in `.env` and restart relay.
2. **Extension needs refresh after code changes** — Go to `chrome://extensions/` → click refresh icon on "IPL Arb Relay", then refresh the Stake page.
3. **Must be on match page** for sub-markets — The listing page (`/sports/cricket`) only shows match winner odds. Click into the specific match for toss, sixes, etc.
4. **Polymarket IPL markets are under `tag_slug=cricket`**, NOT `tag_slug=ipl`. The Gamma API `tag_slug=ipl` only returns the outright champion market.
5. **Poly prices from Gamma are snapshots** — For live execution, the CLOB orderbook price may differ. FOK orders handle this (fill at market or fail).
6. **Stake bet placement via extension is DOM-dependent** — If Stake redesigns their UI, `clickOddsButton()` / `enterBetAmount()` / `clickPlaceBet()` may need updating.
7. **One-legged risk** — If Poly fills but Stake fails (or vice versa), you have directional exposure. The executor logs this. Keep stakes small until validated.
8. **Anti-detection** — Stake flags consistent arb bettors. `BET_SIZE_NOISE_PCT` adds ±15% randomness. Don't bet round numbers. Vary timing.
9. **Capital lockup** — Bets settle after match ends. Polymarket settles on-chain (may take minutes). Budget for one match at a time with $100 capital.
10. **Port 8899 conflict** — If relay_server.py and main.py both try to bind port 8899, the bot detects the external relay and skips starting its own.

## Related Projects
- `~/polymarket5mBot/` — BTC 5-min binary market sniper/market-maker (reused executor.py, clob_ws.py patterns)
- `~/polymarketHedge/` — BTC/ETH both-sides hedge bot (reused multi-asset loop pattern)
- `~/gabagoolBot/` — Temporal arb bot (reused ArbEngine state machine, emergency handling, dynamic sizing)
- `~/stake/` — IPL domain models, async architecture, cricket live feed (reused pydantic models, orchestrator pattern)

## Capital Setup
- **$50 USDC** on Polymarket (Polygon wallet `0x9197262c5911cF0C197532c018D0F5152D49aFD7`)
- **$50 USDT** on Stake.com
- Total: $100. Each arb splits across both platforms proportional to implied probabilities.

## Performance Expectations
- Pre-match arbs: 1-3% margins, ~$1-2 profit per arb
- Live match arbs: 3-15% margins during momentum swings, ~$2-15 per arb
- 5-10 arb windows per match during live play
- Season estimate (60 matches, 30% capture rate): $500-700 profit on $100 capital
- Biggest arbs come at: toss result, wicket clusters, death overs, last-ball drama

---

## Platform Research (March 2026)

### Stake.com Cash-Out Feature

**Stake DOES offer cash-out on sports bets.** This is important for capital efficiency — you can potentially close the Stake leg early instead of waiting for match settlement.

- **Full cash-out**: Settle entire bet early at current offered value
- **Partial cash-out**: Lock in some profit, leave remainder active
- **Auto cash-out**: Set a target value; triggers automatically when reached
- **Available on**: Pre-match AND live/in-play bets
- **Cricket/IPL**: Available on main markets (match winner, over/under, handicap). May NOT be available on niche props (top batter, most sixes)
- **Cash-out margin**: ~3-8% implicit margin vs fair value (Stake takes a cut)
- **Can be suspended**: During rapid odds movement, reviews, or near settlement
- **Works both ways**: Available whether you're winning OR losing

**Implication for arb strategy**: After placing both arb legs, if Poly price moves in your favor, you could:
1. Sell Poly position at profit
2. Cash out Stake bet (recovering most of stake)
3. Net: small profit from price movement, capital freed for next arb
This turns ~4 hour capital lockup into ~minutes. The 3-8% cash-out margin eats into this, so only worth it if the arb margin was large enough.

### Stake.com Account Restrictions — CRITICAL

**Stake DOES limit winning/arb accounts.** Key risks:

| Risk | Severity | Timeline |
|------|----------|----------|
| **Max stake reduction** | High | Days to weeks for obvious arb patterns |
| **Bet acceptance delay** | Medium | Bets go to "pending" / manual review |
| **Account closure + fund confiscation** | Extreme | If bot/automation detected |
| **KYC enforcement** | Medium | Triggered at ~2 BTC cumulative withdrawal |

**Detection triggers (avoid these):**
- Round number betting ($50, $100 every time) — use `BET_SIZE_NOISE_PCT`
- Consistently beating closing line value (CLV)
- Betting immediately on stale/soft lines
- Zero casino play (sportsbook-only profile is a flag)
- Rapid bot-like bet placement timing
- Always maxing bets
- Depositing → winning → immediate withdrawal

**Anti-detection measures built into the bot:**
- `BET_SIZE_NOISE_PCT = 0.15` — ±15% random noise on Stake bets
- Variable timing between bets
- Small stakes ($20 max per arb) to stay under radar

**What Stake's ToS says about bots:**
> Stake reserves the right to void bets, confiscate funds, and close accounts if automated or bot activity is detected.

**IMPORTANT**: The Chrome extension auto-bet feature (clicking buttons on the page) could be detected if Stake monitors for automated DOM interactions. Safer approach: use the extension for ALERTS only, place Stake bets manually. The speed difference (2s manual vs 0.5s auto) still catches most arb windows since they last 15-60 seconds.

**Mitigation strategy:**
1. Mix in occasional recreational bets on Stake (small parlays, casino play)
2. Don't withdraw immediately after every win — let balance accumulate
3. Vary bet timing (don't always bet within seconds of odds moving)
4. Keep win rate plausible — pure arb with near-100% profit rate gets caught fastest
5. Budget for eventual account limiting — extract value over weeks, not months

### Polymarket Trading Mechanics

**Fees (CHANGING March 30, 2026 — tomorrow!):**

| Period | Sports Taker Fee | Peak Rate (at 50% prob) | Maker Rebate |
|--------|-----------------|------------------------|--------------|
| Before Mar 30 | 0.0175 | **0.44%** | 25% |
| **After Mar 30** | **0.03** | **0.75%** | 25% |

Fee formula: `fee = C × p × feeRate × (p × (1-p))^exponent`
- Fees peak at 50% probability (where IPL match winner markets sit pre-match)
- Fees decrease toward 0% and 100% (heavily favored outcomes = lower fees)
- Collected in shares on buys, USDC on sells
- **Maker rebate**: 25% of collected fees redistributed daily to limit order providers

**IMPACT ON ARB**: After March 30, any arb with margin below ~0.75% is NOT profitable after Poly fees. The bot's `MIN_ARB_MARGIN_EXECUTE` should be at least 2.0% to account for fees + slippage.

**Execution speed:**
- Matching engine runs on AWS eu-west-2 (London)
- FOK round-trip: 5-50ms from EU servers
- Average arb window duration: **2.7 seconds** (down from 12.3s in 2024)
- FOK is the right choice for arb execution (instant fill or cancel)

**IPL market liquidity:**
- Match winner markets: $50-500 resting at best bid/ask (adequate for $5-20 legs)
- Sub-markets (toss, sixes): $10-50 at best bid/ask (thinner)
- Typical spread: 2-5 cents pre-match, 5-10c during live play
- $20 max per arb leg fits within available liquidity

**Settlement after match:**
- Market resolves → 2-hour UMA Oracle challenge period → winning shares redeemable for $1.00 USDC
- **Total lockup: ~2-3 hours after match ends** (not minutes as previously noted)
- No fee on redemption. Gas for `redeemPositions`: ~$0.01-0.05 on Polygon
- Disputed markets: 4-6 days (rare for clean cricket match results)
- **Rain/DLS risk**: Abandoned or DLS-affected matches may cause ambiguous resolution

**Mid-match selling:**
- YES, can sell positions anytime before resolution
- No restrictions on sports markets
- Caveat: bid-side liquidity is thin during live matches — expect 1-5% slippage on urgent sells

**No account restrictions for frequent trading or arb patterns on Polymarket.** They actively court algorithmic traders (14 of top 20 profitable wallets are bots). Rate limit: 3,500 orders per 10-second burst.

**Polygon gas:** $0.01-0.10 per transaction. Negligible relative to arb margins.

### Cross-Platform Risk Summary

| Risk | Polymarket | Stake |
|------|-----------|-------|
| Account limiting | None (bot-friendly) | HIGH (arb bettors flagged in days-weeks) |
| Fund confiscation | None | If bot detected |
| Fees eating margin | 0.75% after Mar 30 | None (free bets, cash-out has margin) |
| Capital lockup | 2-3 hours post-match | Instant settlement (or use cash-out) |
| KYC | Minimal (crypto wallet) | At ~2 BTC withdrawal |
| Mid-match exit | Yes (sell shares) | Yes (cash-out, 3-8% margin) |

### Revised Minimum Margin Thresholds

Given the research, the bot should account for:
- Polymarket taker fee: ~0.75% (after Mar 30)
- Stake cash-out margin (if exiting early): ~3-8%
- Slippage on Poly fills: ~0.5%

**New recommended thresholds:**
- `MIN_ARB_MARGIN_MONITOR = 0.01` (1%) — log for analysis
- `MIN_ARB_MARGIN_EXECUTE = 0.025` (2.5%) — execute only when margin covers fees + slippage
