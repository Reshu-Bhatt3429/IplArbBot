// IPL Arb Relay — Content Script v2
// Scrapes ALL sub-markets from Stake (match page + listing page)

const POLL_INTERVAL = 5000;
let tickCount = 0;

// Known IPL team names for detection
const IPL_TEAMS = [
  "Mumbai Indians", "Kolkata Knight Riders", "Chennai Super Kings",
  "Royal Challengers", "Sunrisers Hyderabad", "Delhi Capitals",
  "Punjab Kings", "Gujarat Titans", "Rajasthan Royals",
  "Lucknow Super Giants"
];

function isIPLTeam(text) {
  return IPL_TEAMS.some(t => text.includes(t));
}

function scrapeOdds() {
  const url = location.href;
  const isMatchPage = /\/sports\/cricket\/.*\/.*-\d+-/.test(url) ||
                      /\/sports\/cricket\/.*\/indian-premier-league\//.test(url);

  if (isMatchPage && url.includes("indian-premier-league/")) {
    return scrapeMatchPage();
  }
  return scrapeListingPage();
}

function scrapeListingPage() {
  // Scrape the IPL listing page — match winners only
  const fixtures = [];
  const text = document.body.innerText;
  return {
    fixtures: fixtures,
    raw_text: text.substring(0, 8000),
    url: location.href,
    page_type: "listing",
  };
}

function scrapeMatchPage() {
  // Scrape individual match page — ALL sub-markets
  const markets = [];
  const pageText = document.body.innerText;
  const lines = pageText.split("\n").map(l => l.trim()).filter(Boolean);

  // Find the match teams from the page title/header
  let team_a = "", team_b = "";
  for (const line of lines) {
    for (const team of IPL_TEAMS) {
      if (line.includes(team)) {
        if (!team_a) team_a = team;
        else if (team !== team_a && !team_b) team_b = team;
      }
    }
    if (team_a && team_b) break;
  }

  // Parse market groups from the page
  // Stake renders markets as: MarketName / Outcome1 / Odds1 / Outcome2 / Odds2
  const oddsPattern = /^\d+\.\d{2}$/;
  let currentMarket = "";
  let currentOutcomes = [];

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    // Detect market headers (e.g., "Winner (Incl. Super Over)", "Toss Winner", "Most Sixes")
    const isMarketHeader = (
      line.includes("Winner") || line.includes("Toss") ||
      line.includes("Sixes") || line.includes("Fours") ||
      line.includes("Over") || line.includes("Under") ||
      line.includes("Total") || line.includes("Runs") ||
      line.includes("Top") || line.includes("Batter") ||
      line.includes("Bowler") || line.includes("Wickets") ||
      line.includes("Highest") || line.includes("1st") ||
      line.includes("Innings") || line.includes("Handicap") ||
      line.includes("Player") || line.includes("Method")
    ) && !oddsPattern.test(line) && line.length > 3 && line.length < 80;

    if (isMarketHeader) {
      // Save previous market if it has outcomes
      if (currentMarket && currentOutcomes.length >= 2) {
        markets.push({
          name: currentMarket,
          outcomes: currentOutcomes.slice(),
        });
      }
      currentMarket = line;
      currentOutcomes = [];
      continue;
    }

    // Check for outcome + odds pairs: "Team Name" followed by "1.50"
    if (i + 1 < lines.length && oddsPattern.test(lines[i + 1])) {
      const odds = parseFloat(lines[i + 1]);
      if (odds > 1.0 && odds < 100.0 && !oddsPattern.test(line) && line.length > 1) {
        currentOutcomes.push({
          name: line,
          odds: odds,
        });
        i++; // skip the odds line
        continue;
      }
    }

    // Also check: line IS odds and previous line was outcome name
    if (oddsPattern.test(line) && i > 0) {
      const odds = parseFloat(line);
      const prevLine = lines[i - 1];
      if (odds > 1.0 && odds < 100.0 && !oddsPattern.test(prevLine) && prevLine.length > 1) {
        // Already handled above, skip
      }
    }
  }

  // Don't forget the last market
  if (currentMarket && currentOutcomes.length >= 2) {
    markets.push({
      name: currentMarket,
      outcomes: currentOutcomes.slice(),
    });
  }

  return {
    fixtures: [],
    markets: markets,
    teams: [team_a, team_b],
    raw_text: pageText.substring(0, 12000),
    url: location.href,
    page_type: "match",
  };
}

function dedup(fixtures) {
  const seen = new Set();
  return fixtures.filter(f => {
    const key = f.teams.slice().sort().join("|");
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function sendOdds() {
  const data = scrapeOdds();
  if (data.fixtures) data.fixtures = dedup(data.fixtures);
  data.timestamp = Date.now();
  data.count = ++tickCount;

  chrome.runtime.sendMessage({ type: "SEND_ODDS", data }, (response) => {
    if (chrome.runtime.lastError) {
      // Extension context invalidated, ignore
      return;
    }
    if (response && response.ok) {
      const n = (data.fixtures || []).length + (data.markets || []).length;
      console.log("[ArbBot] tick " + tickCount + ": " + n + " items (" + data.page_type + ")");
    } else if (tickCount % 12 === 1) {
      console.log("[ArbBot] relay not reachable");
    }
  });
}

// Listen for bet commands from background worker
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "BET_COMMAND") {
    const bet = message.bet;
    const action = bet.action || "alert";

    if (action === "place_bet") {
      // AUTO-EXECUTE: click the odds button, enter amount, place bet
      console.log("%c[ArbBot] AUTO-PLACING BET: $" + bet.amount.toFixed(2) + " on " + bet.outcome + " @ " + bet.odds,
        "color: #ff0; font-size: 18px; font-weight: bold;");
      placeBetOnStake(bet);
    } else {
      // ALERT ONLY: show notification
      console.log("%c[ArbBot] ALERT: Bet $" + bet.amount.toFixed(2) + " on " + bet.outcome + " @ " + bet.odds,
        "color: #0f0; font-size: 16px; font-weight: bold;");
    }

    // Always show on-page notification
    showNotification(bet, action);
  }
});

function showNotification(bet, action) {
  // Big red flashing popup
  const div = document.createElement("div");
  div.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:99999;" +
    "background:#d32f2f;color:#fff;padding:20px 24px;font-size:20px;" +
    "font-weight:bold;box-shadow:0 8px 24px rgba(0,0,0,0.7);" +
    "cursor:pointer;text-align:center;animation:arbFlash 0.5s ease infinite alternate;";
  div.innerHTML =
    "<div style='font-size:14px;opacity:0.9;'>⚠ ARB DETECTED — ACT NOW ⚠</div>" +
    "<div style='font-size:24px;margin:8px 0;'>BET $" + bet.amount.toFixed(2) + " on " + bet.outcome + "</div>" +
    "<div style='font-size:18px;'>Odds: " + bet.odds +
    (bet.margin ? " | Margin: " + (bet.margin * 100).toFixed(1) + "%" : "") + "</div>" +
    "<div style='font-size:13px;margin-top:6px;opacity:0.8;'>Click to dismiss | Poly leg auto-placed</div>";
  div.onclick = () => { div.remove(); stopBeep(); };
  document.body.appendChild(div);

  // Add flash animation
  if (!document.getElementById("arb-flash-style")) {
    const style = document.createElement("style");
    style.id = "arb-flash-style";
    style.textContent = "@keyframes arbFlash { from {background:#d32f2f;} to {background:#ff5722;} }";
    document.head.appendChild(style);
  }

  // Beep alarm for 10 seconds
  startBeep();
  setTimeout(() => { stopBeep(); }, 10000);

  // Auto-dismiss after 15 seconds
  setTimeout(() => { div.remove(); stopBeep(); }, 15000);
}

// ── Audio alarm ──
let beepInterval = null;
let audioCtx = null;

function startBeep() {
  stopBeep();
  audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  beepInterval = setInterval(() => {
    if (!audioCtx) return;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.frequency.value = 880; // A5 note — sharp and attention-grabbing
    gain.gain.value = 0.3;
    osc.start();
    osc.stop(audioCtx.currentTime + 0.15); // short beep
  }, 500); // beep every 500ms
}

function stopBeep() {
  if (beepInterval) { clearInterval(beepInterval); beepInterval = null; }
  if (audioCtx) { audioCtx.close().catch(() => {}); audioCtx = null; }
}

async function placeBetOnStake(bet) {
  try {
    // Human-like random delay before acting (1-3 seconds)
    await sleep(1000 + Math.random() * 2000);

    // Step 1: Find the odds button
    const btn = findOddsButton(bet.outcome, bet.odds);
    if (!btn) {
      console.log("[ArbBot] Could not find odds button for " + bet.outcome);
      reportResult(bet, false, "odds_button_not_found");
      return;
    }

    // Step 2: Simulate human mouse movement + click
    await humanClick(btn);

    // Step 3: Wait for bet slip (human-like delay 0.8-1.5s)
    await sleep(800 + Math.random() * 700);

    // Step 4: Find amount input and type slowly
    const input = findBetAmountInput();
    if (!input) {
      console.log("[ArbBot] Could not enter bet amount");
      reportResult(bet, false, "amount_input_not_found");
      return;
    }
    await humanType(input, bet.amount.toFixed(2));

    // Step 5: Brief pause before clicking place bet (0.5-1.2s)
    await sleep(500 + Math.random() * 700);

    // Step 6: Find and click Place Bet
    const placeBtn = findPlaceBetButton();
    if (!placeBtn) {
      console.log("[ArbBot] Could not find Place Bet button");
      reportResult(bet, false, "place_bet_not_found");
      return;
    }
    await humanClick(placeBtn);

    console.log("%c[ArbBot] BET PLACED: $" + bet.amount.toFixed(2) + " on " + bet.outcome,
      "color: #0f0; font-size: 20px; font-weight: bold;");
    reportResult(bet, true, "placed");

  } catch (e) {
    console.log("[ArbBot] Bet placement error: " + e.message);
    reportResult(bet, false, e.message);
  }
}

// ── Human-like interaction helpers ──

async function humanClick(element) {
  // Simulate mouse move to element, then click with realistic events
  const rect = element.getBoundingClientRect();
  const x = rect.left + rect.width * (0.3 + Math.random() * 0.4);
  const y = rect.top + rect.height * (0.3 + Math.random() * 0.4);

  // Mousemove (browsers track this)
  element.dispatchEvent(new MouseEvent("mouseover", {bubbles: true, clientX: x, clientY: y}));
  await sleep(50 + Math.random() * 100);
  element.dispatchEvent(new MouseEvent("mousemove", {bubbles: true, clientX: x, clientY: y}));
  await sleep(30 + Math.random() * 50);

  // Mousedown → mouseup → click (real browsers fire all three)
  element.dispatchEvent(new MouseEvent("mousedown", {bubbles: true, clientX: x, clientY: y}));
  await sleep(50 + Math.random() * 80);
  element.dispatchEvent(new MouseEvent("mouseup", {bubbles: true, clientX: x, clientY: y}));
  element.dispatchEvent(new MouseEvent("click", {bubbles: true, clientX: x, clientY: y}));
}

async function humanType(input, text) {
  // Click into the input first
  await humanClick(input);
  await sleep(200 + Math.random() * 200);

  // Clear existing value
  input.focus();
  input.select();
  document.execCommand("delete");
  await sleep(100);

  // Type character by character with variable delays (like a human)
  for (const char of text) {
    const keydown = new KeyboardEvent("keydown", {key: char, bubbles: true});
    const keypress = new KeyboardEvent("keypress", {key: char, bubbles: true});
    const keyup = new KeyboardEvent("keyup", {key: char, bubbles: true});

    input.dispatchEvent(keydown);
    input.dispatchEvent(keypress);

    // Update value via native setter (React compatibility)
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
    setter.call(input, input.value + char);
    input.dispatchEvent(new Event("input", {bubbles: true}));

    input.dispatchEvent(keyup);

    // Variable typing speed: 80-200ms per character
    await sleep(80 + Math.random() * 120);
  }

  input.dispatchEvent(new Event("change", {bubbles: true}));
}

function findOddsButton(outcomeName, targetOdds) {
  const allButtons = document.querySelectorAll("button, [role='button'], a");
  const oddsStr = targetOdds.toFixed(2);

  for (const btn of allButtons) {
    const text = btn.innerText || "";
    if (text.includes(oddsStr)) {
      const parent = btn.closest("a, div, tr, li, [class*='fixture'], [class*='outcome'], [class*='market']");
      const parentText = parent ? parent.innerText : "";
      if (parentText.toLowerCase().includes(outcomeName.toLowerCase()) ||
          outcomeName.toLowerCase().split(" ").every(w => parentText.toLowerCase().includes(w))) {
        return btn;
      }
    }
  }

  // Fallback: find element with exact odds text
  const allEls = document.querySelectorAll("*");
  for (const el of allEls) {
    if (el.children.length === 0 && el.innerText.trim() === oddsStr) {
      return el.closest("button, a, [role='button'], [class*='click'], [class*='odd']") || el;
    }
  }

  return null;
}

function findBetAmountInput() {
  const inputs = document.querySelectorAll("input[type='text'], input[type='number'], input:not([type])");
  for (const input of inputs) {
    const placeholder = (input.placeholder || "").toLowerCase();
    const nearby = (input.closest("div") || {}).innerText || "";
    if (placeholder.includes("amount") || placeholder.includes("stake") || placeholder.includes("bet") ||
        placeholder.includes("0.00") || nearby.toLowerCase().includes("total stake")) {
      return input;
    }
  }

  // Fallback: first input in bet slip area
  const betSlip = document.querySelector("[class*='betslip'], [class*='bet-slip'], [class*='slip']");
  if (betSlip) {
    return betSlip.querySelector("input");
  }
  return null;
}

function findPlaceBetButton() {
  const buttons = document.querySelectorAll("button");
  for (const btn of buttons) {
    const text = (btn.innerText || "").toLowerCase().trim();
    if (text === "place bet" || text === "place bets" || text.includes("place bet")) {
      return btn;
    }
  }
  return null;
}

function reportResult(bet, success, reason) {
  chrome.runtime.sendMessage({
    type: "SEND_ODDS",
    data: {
      bet_result: { outcome: bet.outcome, amount: bet.amount, success, reason },
      fixtures: [],
      url: location.href,
      timestamp: Date.now(),
    },
  });
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

console.log("[ArbBot] v2 loaded on " + location.href);
sendOdds();
setInterval(sendOdds, POLL_INTERVAL);
