"""
Cross-platform market matcher -- pairs the SAME real-world event
across Polymarket and Stake despite different naming conventions.
"""

import logging
from datetime import datetime

from config import LOG_DIR
from models import MarketPair

logger = logging.getLogger("matcher")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(f"{LOG_DIR}/matcher.log")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s | %(message)s"))
    logger.addHandler(sh)


# ── IPL team name normalization ──

TEAM_ALIASES: dict[str, list[str]] = {
    "MI":   ["mumbai indians", "mumbai", "mi"],
    "KKR":  ["kolkata knight riders", "kolkata", "kkr"],
    "CSK":  ["chennai super kings", "chennai", "csk"],
    "RCB":  ["royal challengers bengaluru", "royal challengers bangalore", "rcb", "bangalore", "bengaluru"],
    "SRH":  ["sunrisers hyderabad", "hyderabad", "srh"],
    "DC":   ["delhi capitals", "delhi", "dc"],
    "PBKS": ["punjab kings", "punjab", "pbks", "kxip"],
    "RR":   ["rajasthan royals", "rajasthan", "rr"],
    "GT":   ["gujarat titans", "gujarat", "gt"],
    "LSG":  ["lucknow super giants", "lucknow", "lsg"],
}

# Build reverse lookup: alias -> canonical
_ALIAS_MAP: dict[str, str] = {}
for canonical, aliases in TEAM_ALIASES.items():
    _ALIAS_MAP[canonical.lower()] = canonical
    for alias in aliases:
        _ALIAS_MAP[alias.lower()] = canonical


def normalize_team(name: str) -> str | None:
    """Normalize a team name to its canonical abbreviation (MI, KKR, etc.)."""
    name_lower = name.lower().strip()
    if name_lower in _ALIAS_MAP:
        return _ALIAS_MAP[name_lower]
    # Partial match: check if any alias is contained in the name
    for alias, canonical in _ALIAS_MAP.items():
        if len(alias) > 2 and alias in name_lower:
            return canonical
    return None


def extract_teams_from_text(text: str) -> tuple[str | None, str | None]:
    """Extract two team abbreviations from a text string (e.g., question or fixture name)."""
    text_lower = text.lower()
    found = []
    # Sort aliases by length descending to match longest first
    sorted_aliases = sorted(_ALIAS_MAP.items(), key=lambda x: len(x[0]), reverse=True)
    used_canonicals = set()
    for alias, canonical in sorted_aliases:
        if canonical not in used_canonicals and alias in text_lower:
            found.append(canonical)
            used_canonicals.add(canonical)
            if len(found) == 2:
                break
    if len(found) == 2:
        return found[0], found[1]
    if len(found) == 1:
        return found[0], None
    return None, None


def match_outcome_to_team(outcome_name: str) -> str | None:
    """Map a Polymarket/Stake outcome name to a canonical team abbreviation."""
    # Direct match first
    team = normalize_team(outcome_name)
    if team:
        return team
    # Try "Yes"/"No" stripping
    stripped = outcome_name.replace("Yes", "").replace("No", "").replace("yes", "").replace("no", "").strip()
    if stripped:
        return normalize_team(stripped)
    return None


class MarketMatcher:
    """
    Matches markets across Polymarket and Stake.com for the same IPL event.
    """

    def match_events(
        self,
        poly_markets: list[dict],
        stake_fixtures: list[dict],
    ) -> list[MarketPair]:
        """
        Match Polymarket markets with Stake fixtures.
        Returns list of MarketPair for markets that exist on both platforms.
        """
        pairs = []

        for stake_fix in stake_fixtures:
            s_team_a = normalize_team(stake_fix.get("team_a", ""))
            s_team_b = normalize_team(stake_fix.get("team_b", ""))
            if not s_team_a or not s_team_b:
                continue
            s_teams = {s_team_a, s_team_b}
            s_date = self._parse_date(stake_fix.get("start_time", ""))

            for poly_mkt in poly_markets:
                p_team_a, p_team_b = extract_teams_from_text(
                    poly_mkt.get("question", "") + " " + poly_mkt.get("title", "")
                )
                if not p_team_a or not p_team_b:
                    continue
                p_teams = {p_team_a, p_team_b}

                # Teams must match
                if s_teams != p_teams:
                    continue

                p_type = poly_mkt.get("market_type", "other")

                # Match sub-markets by type within this event
                for s_mkt in stake_fix.get("markets", []):
                    s_type = s_mkt.get("market_type", "other")
                    if s_type == "other" and p_type == "other":
                        continue
                    # Allow matching if types are the same, or both are toss-related
                    if s_type != p_type:
                        continue

                    # Align outcomes across platforms
                    aligned = self._align_outcomes(poly_mkt, s_mkt)
                    if not aligned:
                        continue

                    match_name = f"{sorted(s_teams)[0]} vs {sorted(s_teams)[1]}"
                    pair = MarketPair(
                        match_name=match_name,
                        match_date=s_date or "",
                        market_type=s_type,
                        poly_market=poly_mkt,
                        stake_market=s_mkt,
                        outcomes=aligned,
                    )
                    pairs.append(pair)
                    logger.info(
                        f"Matched: {match_name} [{s_type}] -- "
                        f"Poly '{poly_mkt.get('question', '')[:40]}' <-> "
                        f"Stake '{s_mkt.get('name', '')[:40]}'"
                    )

        logger.info(f"Total matched market pairs: {len(pairs)}")
        return pairs

    def _align_outcomes(self, poly_mkt: dict, stake_mkt: dict) -> list[str] | None:
        """
        Align outcomes across platforms.
        Returns list of canonical team abbreviations if alignment succeeds.
        """
        # Map Poly outcomes to teams
        poly_outcomes = poly_mkt.get("outcomes", [])
        poly_teams = {}
        for outcome in poly_outcomes:
            team = match_outcome_to_team(outcome)
            if team:
                poly_teams[team] = outcome

        # Map Stake outcomes to teams
        stake_outcomes = stake_mkt.get("outcomes", [])
        stake_teams = {}
        for outcome in stake_outcomes:
            team = match_outcome_to_team(outcome.get("name", ""))
            if team:
                stake_teams[team] = outcome

        # Find common teams
        common = set(poly_teams.keys()) & set(stake_teams.keys())
        if len(common) < 2:
            return None

        return sorted(common)

    def _parse_date(self, date_str: str) -> str | None:
        """Parse a date string to YYYY-MM-DD format."""
        if not date_str:
            return None
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d")
        except Exception:
            return None
