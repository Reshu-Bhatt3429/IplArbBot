"""
IPL Arb Bot -- Configuration
Cross-platform arbitrage: Polymarket CLOB vs Stake.com sportsbook
"""

import os
from dotenv import load_dotenv
load_dotenv()

# ===================================================================
#  POLYMARKET API
# ===================================================================

POLYMARKET_PRIVATE_KEY      = os.environ.get("POLYMARKET_PRIVATE_KEY", "").strip()
POLYMARKET_API_KEY          = os.environ.get("POLYMARKET_API_KEY", "").strip()
POLYMARKET_API_SECRET       = os.environ.get("POLYMARKET_API_SECRET", "").strip()
POLYMARKET_API_PASSPHRASE   = os.environ.get("POLYMARKET_API_PASSPHRASE", "").strip()
POLYMARKET_FUNDER_ADDRESS   = os.environ.get("POLYMARKET_FUNDER_ADDRESS", "").strip()
POLYMARKET_SIGNATURE_TYPE   = int(os.environ.get("POLYMARKET_SIGNATURE_TYPE", "2"))

CHAIN_ID   = int(os.environ.get("CHAIN_ID", "137"))
CLOB_HOST  = "https://clob.polymarket.com"
GAMMA_HOST = "https://gamma-api.polymarket.com"
CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

# ===================================================================
#  STAKE.COM API
# ===================================================================

STAKE_GRAPHQL_URL    = os.environ.get("STAKE_GRAPHQL_URL", "https://stake3017.com/_api/graphql")
STAKE_ACCESS_TOKEN   = os.environ.get("STAKE_ACCESS_TOKEN", "").strip()
STAKE_LOCKDOWN_TOKEN = os.environ.get("STAKE_LOCKDOWN_TOKEN", "").strip()
STAKE_CURRENCY       = os.environ.get("STAKE_CURRENCY", "usdt")

# ===================================================================
#  POLLING INTERVALS
# ===================================================================

POLY_SCAN_INTERVAL_SEC   = 30     # Gamma API market discovery
STAKE_POLL_INTERVAL_SEC  = 5      # GraphQL odds poll
ARB_CHECK_INTERVAL_SEC   = 2      # Check for arb on cached data
MAIN_LOOP_INTERVAL       = 1.0    # Main loop tick (seconds)

# ===================================================================
#  ARB THRESHOLDS
# ===================================================================

MIN_ARB_MARGIN_MONITOR   = 0.01   # 1.0% -- log but don't execute
MIN_ARB_MARGIN_EXECUTE   = 0.025  # 2.5% -- execute threshold (covers Poly fees + slippage)
MAX_STAKE_PER_ARB        = 20.0   # USD total budget per arb (small to allow multiple arbs)
MIN_STAKE_PER_LEG        = 5.0    # USD minimum per leg

# ===================================================================
#  RISK CONTROLS
# ===================================================================

MAX_DAILY_LOSS           = 100.0
MAX_CONCURRENT_ARBS      = 5
MAX_PLATFORM_EXPOSURE    = 200.0  # Max USD on either platform
STAKE_DAILY_BET_LIMIT    = 500.0  # Avoid Stake flagging
BET_SIZE_NOISE_PCT       = 0.20   # +/- 20% noise on Stake bets (anti-detection)
MAX_ARBS_PER_MATCH       = 3     # Don't hit more than 3 arbs per match (looks recreational)
STAKE_MIN_DELAY_SEC      = 5     # Minimum seconds between Stake bets

# ===================================================================
#  EXECUTION (Phase 2)
# ===================================================================

TICK_SIZE            = "0.01"
POLY_API_RATE_LIMIT  = 10        # requests/sec
STAKE_API_RATE_LIMIT_MS = 2000   # ms between Stake API calls
MIN_ORDER_QTY        = 5.0       # Polymarket minimum

# ===================================================================
#  MODES
# ===================================================================

LIVE_TRADING = os.environ.get("LIVE_TRADING", "false").lower() in ("true", "1", "yes")
MONITOR_ONLY = os.environ.get("MONITOR_ONLY", "true").lower() in ("true", "1", "yes")

# Stake execution mode: "alert" = green popup only, "auto" = extension clicks for you
STAKE_EXEC_MODE = os.environ.get("STAKE_EXEC_MODE", "alert")  # "alert" or "auto"

# ===================================================================
#  LOGGING
# ===================================================================

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(LOG_DIR, exist_ok=True)
