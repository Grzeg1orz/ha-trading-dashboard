"""E2E hover test: drives headless Chrome over CDP, hovers a marker, checks the tooltip, saves a screenshot.

Needs the dev stack running (dev/run_dev.sh) and Google Chrome. Usage:
    python dev/hover_test.py [x y]      # pixel of a marker in a 1400x1000 window (default: scan)
"""
import asyncio
import base64
import json
import subprocess
import sys
import time
import urllib.request

import aiohttp

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
URL = "http://127.0.0.1:8099/"
OUT = "docs/tooltip.png"


async def main():
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--window-size=1400,1000",
                             "--remote-debugging-port=9333", "--user-data-dir=/tmp/cdp-profile", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            try:
                tabs = json.load(urllib.request.urlopen("http://127.0.0.1:9333/json"))
                ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
                break
            except Exception:
                time.sleep(0.25)
        async with aiohttp.ClientSession() as s, s.ws_connect(ws_url, max_msg_size=0) as ws:
            n = 0

            async def call(method, **params):
                nonlocal n
                n += 1
                await ws.send_json({"id": n, "method": method, "params": params})
                while True:
                    m = await ws.receive_json()
                    if m.get("id") == n:
                        return m.get("result", {})

            await call("Emulation.setDeviceMetricsOverride", width=1400, height=1000, deviceScaleFactor=1, mobile=False)
            await call("Page.navigate", url=URL)
            await asyncio.sleep(6)

            async def tip():
                r = await call("Runtime.evaluate", returnByValue=True, expression=
                               "(()=>{const t=document.getElementById('tooltip');return t.classList.contains('hidden')?null:t.innerText})()")
                return r["result"].get("value")

            points = [(int(sys.argv[1]), int(sys.argv[2]))] if len(sys.argv) == 3 else \
                [(x, y) for y in range(150, 620, 4) for x in range(20, 1300, 3)]
            found = None
            for x, y in points:
                await call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
                v = await tip()
                if v:
                    found = (x, y, v)
                    break
            if not found:
                print("FAIL: tooltip never appeared")
                return 1
            print("OK tooltip at", found[:2]); print(found[2])
            shot = await call("Page.captureScreenshot", format="png")
            with open(OUT, "wb") as fh:
                fh.write(base64.b64decode(shot["data"]))
            # tooltip must disappear away from markers
            await call("Input.dispatchMouseEvent", type="mouseMoved", x=700, y=640)
            assert await tip() is None, "tooltip stuck"
            print("OK tooltip hides")
            return 0
    finally:
        proc.terminate()


sys.exit(asyncio.get_event_loop().run_until_complete(main()))
