"""Standalone relay server with Private Network Access CORS headers."""
import asyncio, json, time
from aiohttp import web

received_data = {"fixtures": {}, "last_receive": 0, "count": 0, "last_raw": {}, "pending_bets": []}

async def handle_odds(request):
    data = await request.json()
    received_data["last_receive"] = time.time()
    received_data["count"] += 1

    page_type = data.get("page_type", "unknown")

    for f in data.get("fixtures", []):
        teams = f.get("teams", [])
        odds = f.get("odds", [])
        if len(teams) >= 2 and len(odds) >= 2:
            key = f"{teams[0]}_vs_{teams[1]}"
            received_data["fixtures"][key] = f
            print(f"  {teams[0]} {odds[0]} | {teams[1]} {odds[1]}")

    # Handle match page sub-markets
    if data.get("markets"):
        teams = data.get("teams", [])
        team_key = "_".join(teams) if teams else "unknown"
        received_data["match_markets"] = received_data.get("match_markets", {})
        received_data["match_markets"][team_key] = data["markets"]
        for m in data["markets"]:
            outs = " | ".join(f"{o['name']}:{o['odds']}" for o in m.get("outcomes", []))
            print(f"  [{m['name'][:40]}] {outs}")

    if data.get("raw_text") and not data.get("fixtures") and not data.get("markets"):
        print(f"  [{page_type}] Raw text ({len(data['raw_text'])} chars)")

    # Store the raw incoming data for the bot to poll
    received_data["last_raw"] = data

    n = len(data.get("fixtures", []))
    print(f"[tick {received_data['count']}] {n} fixtures, {len(data.get('raw_text',''))} raw chars")

    return web.json_response(
        {"ok": True},
        headers={
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
            "Access-Control-Allow-Private-Network": "true",
        },
    )

async def handle_preflight(request):
    """Handle CORS preflight with Private Network Access support."""
    return web.Response(
        status=204,
        headers={
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Allow-Private-Network": "true",
            "Access-Control-Max-Age": "3600",
        },
    )

async def handle_snippet(request):
    with open("relay.js") as f:
        js = f.read()
    return web.Response(
        text=js,
        content_type="application/javascript",
        headers={
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
            "Access-Control-Allow-Private-Network": "true",
        },
    )

async def handle_snippet_preflight(request):
    return web.Response(
        status=204,
        headers={
            "Access-Control-Allow-Origin": request.headers.get("Origin", "*"),
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Allow-Private-Network": "true",
            "Access-Control-Max-Age": "3600",
        },
    )

async def handle_status(request):
    return web.json_response({
        "fixtures": len(received_data["fixtures"]),
        "count": received_data["count"],
        "last": received_data["last_receive"],
    })

async def handle_execute(request):
    """Receive bet command from the bot for the extension to pick up."""
    data = await request.json()
    received_data["pending_bets"].append(data)
    action = data.get("action", "?")
    outcome = data.get("outcome", "?")
    amount = data.get("amount", 0)
    odds = data.get("odds", 0)
    print(f"\n  >>> BET COMMAND: {action} {outcome} ${amount:.2f} @ {odds}")
    return web.json_response({"ok": True})

async def handle_pending(request):
    """Extension polls this to get pending bet commands."""
    bets = received_data["pending_bets"]
    received_data["pending_bets"] = []
    return web.json_response({"bets": bets})

async def handle_latest(request):
    """Return the last raw data received + any match markets."""
    result = dict(received_data.get("last_raw", {}))
    if received_data.get("match_markets"):
        result["match_markets"] = received_data["match_markets"]
    return web.json_response(result)

app = web.Application()
app.router.add_post("/odds", handle_odds)
app.router.add_options("/odds", handle_preflight)
app.router.add_get("/snippet", handle_snippet)
app.router.add_options("/snippet", handle_snippet_preflight)
app.router.add_get("/status", handle_status)
app.router.add_get("/latest", handle_latest)
app.router.add_post("/execute", handle_execute)
app.router.add_get("/pending", handle_pending)

if __name__ == "__main__":
    print("Relay server on http://localhost:8899")
    print('In Stake console type:')
    print('  fetch("http://localhost:8899/snippet").then(r=>r.text()).then(t=>eval(t))')
    web.run_app(app, host="localhost", port=8899, print=None)
