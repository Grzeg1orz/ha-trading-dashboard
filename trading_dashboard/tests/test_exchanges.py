import base64
import hashlib
import hmac
import time

import pytest
from aiohttp import ClientSession, web
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.exchanges.base import ExchangeError, split_symbol
from app.exchanges.bybit import Bybit
from app.exchanges.revolut import RevolutX



def test_split_symbol():
    assert split_symbol("BTCUSDT") == ("BTC", "USDT")
    assert split_symbol("BTCUSDC") == ("BTC", "USDC")
    assert split_symbol("BTCEUR") == ("BTC", "EUR")
    assert split_symbol("BTC-USD") == ("BTC", "USD")
    assert split_symbol("BTCPERP") == ("BTC", "USDC")


async def _serve(app):
    from aiohttp.test_utils import TestServer
    srv = TestServer(app)
    await srv.start_server()
    return srv


async def test_bybit_signature_pagination_and_parse(cfg):
    seen = []

    async def handler(request):
        seen.append(request)
        q = request.query
        ts, sign = request.headers["X-BAPI-TIMESTAMP"], request.headers["X-BAPI-SIGN"]
        payload = ts + "key" + "10000" + request.query_string
        assert sign == hmac.new(b"secret", payload.encode(), hashlib.sha256).hexdigest()
        if "cursor" not in q:
            return web.json_response({"retCode": 0, "result": {"nextPageCursor": "c2", "list": [
                {"execId": "e1", "symbol": "BTCUSDT", "side": "Buy", "execPrice": "50000", "execQty": "0.1",
                 "execTime": "1700000000000", "execType": "Trade", "execFee": "0.5", "feeCurrency": "BTC",
                 "orderId": "o1", "isMaker": False},
                {"execId": "e2", "symbol": "BTCUSDT", "side": "Sell", "execPrice": "1", "execQty": "1",
                 "execTime": "1700000000001", "execType": "Funding"},
            ]}})
        assert q["cursor"] == "c2"
        return web.json_response({"retCode": 0, "result": {"nextPageCursor": "", "list": [
            {"execId": "e3", "symbol": "BTCEUR", "side": "Sell", "execPrice": "45000", "execQty": "0.2",
             "execTime": "1700000001000", "execType": "Trade", "execFee": "", "feeCurrency": ""}]}})

    app = web.Application()
    app.router.add_get("/v5/execution/list", handler)
    srv = await _serve(app)
    try:
        cfg.bybit_base_url = "http://127.0.0.1:%d" % srv.port
        ex = Bybit(cfg)
        async with ClientSession() as s:
            trades = await ex.fetch_window(s, "spot", 1, 2)
        assert [t.trade_id for t in trades] == ["e1", "e3"]  # Funding row skipped
        assert trades[0].side == "buy" and trades[0].quote == "USDT" and trades[0].fee == 0.5
        assert trades[1].side == "sell" and trades[1].quote == "EUR" and trades[1].fee is None
        assert len(seen) == 2
    finally:
        await srv.close()


async def test_bybit_api_error_is_safe(cfg):
    async def handler(request):
        return web.json_response({"retCode": 10003, "retMsg": "API key is invalid."})
    app = web.Application()
    app.router.add_get("/v5/execution/list", handler)
    srv = await _serve(app)
    try:
        cfg.bybit_base_url = "http://127.0.0.1:%d" % srv.port
        async with ClientSession() as s:
            with pytest.raises(ExchangeError) as e:
                await Bybit(cfg).fetch_window(s, "spot", 1, 2)
        assert "secret" not in str(e.value) and "10003" in str(e.value)
    finally:
        await srv.close()


async def test_revolut_ed25519_signature_and_parse(cfg, tmp_path):
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    (tmp_path / "revolut_private.pem").write_bytes(pem)
    pub = priv.public_key()
    calls = []

    async def handler(request):
        calls.append(request.rel_url.query_string)
        ts = request.headers["X-Revx-Timestamp"]
        sig = base64.b64decode(request.headers["X-Revx-Signature"])
        assert request.headers["X-Revx-API-Key"] == "rkey"
        message = (ts + "GET" + request.path + request.rel_url.raw_query_string).encode()
        pub.verify(sig, message)  # raises InvalidSignature if wrong
        if "cursor" not in request.query:
            return web.json_response({"data": [
                {"tdt": 1700000000000, "aid": "BTC", "anm": "Bitcoin", "p": "42000.5", "pc": "EUR", "q": "0.003",
                 "qc": "BTC", "ve": "REVX", "tid": "t1", "s": "buy"}],
                "metadata": {"next_cursor": "abc+/=="}})
        assert request.query["cursor"] == "abc+/=="  # cursor round-trips URL-encoded
        return web.json_response({"data": [
            {"tdt": 1700000005000, "aid": "BTC", "p": "43000", "pc": "USDC", "q": "0.001", "tid": "t2", "s": "sell"}],
            "metadata": {}})

    app = web.Application()
    app.router.add_get("/api/1.0/trades/private/{symbol}", handler)
    srv = await _serve(app)
    try:
        cfg.revolut_base_url = "http://127.0.0.1:%d" % srv.port
        ex = RevolutX(cfg)
        async with ClientSession() as s:
            trades = await ex.fetch_window(s, "BTC-EUR", 1700000000000, 1700000009000)
        assert [t.trade_id for t in trades] == ["t1", "t2"]
        assert trades[0].symbol == "BTC-EUR" and trades[0].side == "buy" and trades[0].price == 42000.5
        assert trades[1].quote == "USDC" and trades[1].side == "sell"
        assert len(calls) == 2
    finally:
        await srv.close()


async def test_revolut_missing_key_is_clean_error(cfg):
    cfg.revolut_private_key_file = "does_not_exist.pem"
    async with ClientSession() as s:
        with pytest.raises(ExchangeError):
            await RevolutX(cfg).fetch_window(s, "BTC-USD", 1, 2)



def test_bybit_parses_btc_pln_spot_fill():
    row = {
        "execId": "pln-fill-1", "symbol": "BTCPLN", "side": "Buy",
        "execPrice": "350000", "execQty": "0.01", "execTime": "1764950400000",
        "execType": "Trade", "execFee": "3.50", "feeCurrency": "PLN",
    }
    trade = Bybit._parse(row, "spot", "BTC")
    assert trade is not None
    assert trade.symbol == "BTC-PLN" and trade.quote == "PLN"
    assert trade.price == 350000 and trade.qty == 0.01
    assert trade.fee == 3.50 and trade.fee_currency == "PLN"
