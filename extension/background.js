// Background service worker — makes fetch to localhost (no CORS issues here)

const RELAY_BASE = "http://localhost:8899";

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "SEND_ODDS") {
    fetch(RELAY_BASE + "/odds", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(message.data),
    })
      .then((r) => r.json())
      .then((result) => sendResponse({ ok: true, result }))
      .catch((e) => sendResponse({ ok: false, error: e.message }));
    return true;
  }
});

// Poll for pending bet commands every 3 seconds
async function checkPending() {
  try {
    const resp = await fetch(RELAY_BASE + "/pending");
    const data = await resp.json();
    if (data.bets && data.bets.length > 0) {
      for (const bet of data.bets) {
        console.log("[ArbBot] BET COMMAND:", bet);
        // Forward to content script
        const tabs = await chrome.tabs.query({ url: "*://*.stake3017.com/*" });
        for (const tab of tabs) {
          chrome.tabs.sendMessage(tab.id, { type: "BET_COMMAND", bet });
        }
      }
    }
  } catch (e) {
    // relay not running, ignore
  }
}

setInterval(checkPending, 3000);
