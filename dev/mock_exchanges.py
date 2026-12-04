"""Local dev helper: fake Bybit + Revolut X servers with random demo fills around the real BTC price.

    python dev/mock_exchanges.py            # serves on 127.0.0.1:9101
Then run the add-on with dev/run_dev.sh
"""
import base64
import random
import time

from aiohttp import web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

random.seed(7)
NOW = int(time.time() * 1000)
DAY = 86400000
EURUSD = 1.09


def base_price(ts):  # smooth fake price curve; real chart price is used by the UI, markers just need to be nearby
    return None


def gen(n, quote_choices):
    rows = []
    for i in range(n):
        ts = NOW - random.randint(60_000, 29 * DAY)
        rows.append((ts, random.choice(["buy", "sell"]), random.choice(quote_choices)))
    return sorted(rows)


async def price_at(session, ts_ms):
    return None


BYBIT = gen(25, ["USDT", "USDC", "EUR"])
REVOLUT = gen(30, ["USD", "EUR", "USDC"])
_ref = {}


async def ref_price(ts_ms):
    """Look up the real BTC/USD price from Coinbase hourly candles (cached)."""
    import aiohttp, datetime as dt
    hour = ts_ms // 3600000 * 3600
    if not _ref:
        async with aiohttp.ClientSession() as s:
            for k in range(0, 30 * 24, 280):
                st = dt.datetime.fromtimestamp(NOW / 1000 - (k + 280) * 3600, dt.timezone.utc)
                en = dt.datetime.fromtimestamp(NOW / 1000 - k * 3600, dt.timezone.utc)
                u = "https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600&start=%s&end=%s" % (
                    st.strftime("%Y-%m-%dT%H:%M:%SZ"), en.strftime("%Y-%m-%dT%H:%M:%SZ"))
                async with s.get(u, headers={"User-Agent": "dev"}) as r:
                    for c in await r.json():
                        _ref[c[0]] = (c[1] + c[2]) / 2
    keys = sorted(_ref)
    best = min(keys, key=lambda x: abs(x - hour))
    return _ref[best]


def fx(q):
    return {"USD": 1.0, "USDC": 1.0, "USDT": 1.0, "EUR": EURUSD}[q]


async def bybit_exec(request):
    cat = request.query["category"]
    st, en = int(request.query["startTime"]), int(request.query["endTime"])
    out = []
    for i, (ts, side, q) in enumerate(BYBIT):
        if st <= ts <= en and (cat == "spot"):
            p = await ref_price(ts) / fx(q) * (1 + random.uniform(-0.002, 0.002))
            out.append({"execId": "bb%d" % i, "symbol": "BTC" + q, "side": side.capitalize(), "execPrice": "%.2f" % p,
                        "execQty": "%.5f" % random.uniform(0.001, 0.02), "execTime": str(ts), "execType": "Trade",
                        "execFee": "0.00001", "feeCurrency": "BTC", "orderId": "ord%d" % i, "isMaker": i % 2 == 0})
    return web.json_response({"retCode": 0, "retMsg": "OK", "result": {"category": cat, "nextPageCursor": "", "list": out}})


PRIV = Ed25519PrivateKey.generate()


async def revx_trades(request):
    pub = PRIV.public_key()
    msg = (request.headers["X-Revx-Timestamp"] + "GET" + request.path + request.rel_url.raw_query_string).encode()
    pub.verify(base64.b64decode(request.headers["X-Revx-Signature"]), msg)
    sym = request.match_info["symbol"]
    quote = sym.split("-")[1]
    st, en = int(request.query["start_date"]), int(request.query["end_date"])
    out = []
    for i, (ts, side, q) in enumerate(REVOLUT):
        if q == quote and st <= ts <= en:
            p = await ref_price(ts) / fx(q) * (1 + random.uniform(-0.002, 0.002))
            out.append({"tdt": ts, "aid": "BTC", "anm": "Bitcoin", "p": "%.2f" % p, "pc": q,
                        "q": "%.5f" % random.uniform(0.001, 0.02), "qc": "BTC", "ve": "REVX", "tid": "rx%d" % i, "s": side})
    return web.json_response({"data": out, "metadata": {"timestamp": NOW}})


def main():
    with open("dev/config/revolut_private.pem", "wb") as fh:
        fh.write(PRIV.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    app = web.Application()
    app.router.add_get("/v5/execution/list", bybit_exec)
    app.router.add_get("/api/1.0/trades/private/{symbol}", revx_trades)
    web.run_app(app, host="127.0.0.1", port=9101, print=None)


if __name__ == "__main__":
    main()
