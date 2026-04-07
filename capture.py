import asyncio, json
from aiohttp import web

result = {}

async def handle(req):
    global result
    result = await req.json()
    return web.json_response({"ok": True})

async def cors(req):
    return web.Response(status=204, headers={"Access-Control-Allow-Origin":"*","Access-Control-Allow-Methods":"POST","Access-Control-Allow-Headers":"Content-Type"})

app = web.Application()
app.router.add_post("/odds", handle)
app.router.add_options("/odds", cors)
app.router.add_get("/status", lambda r: web.json_response({"up":True}))

async def go():
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "localhost", 8899).start()
    print("Waiting for extension data...", flush=True)
    for i in range(25):
        await asyncio.sleep(1)
        if result:
            break
    await runner.cleanup()
    if result:
        n = len(result.get("fixtures",[]))
        raw = len(result.get("raw_text",""))
        print(f"Fixtures: {n}, Raw text: {raw} chars", flush=True)
        if result.get("raw_text"):
            print(result["raw_text"][:2000], flush=True)
        for f in result.get("fixtures",[]):
            print(f"  {f['teams']} -> {f['odds']}", flush=True)
    else:
        print("NO DATA", flush=True)

asyncio.run(go())
