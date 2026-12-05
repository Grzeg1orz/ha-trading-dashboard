import hashlib
import os
import time

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from app.exchanges.base import Exchange
from app.market import MarketData
from app.models import Trade
from app.sync import SyncService
from app.web import build_app


class EmptyExchange(Exchange):
    name = "empty"
    label = "Empty"

    def configured(self):
        return True

    def scopes(self):
        return []

    async def fetch_window(self, session, scope, start_ms, end_ms):
        return []


def test_document_db_linking(db):
    now = int(time.time() * 1000)
    db.insert_trades([
        Trade(exchange="bybit", trade_id="one", symbol="BTC-USD", base="BTC", quote="USD",
              side="buy", price=50000, qty=0.01, ts_ms=now),
        Trade(exchange="bybit", trade_id="two", symbol="BTC-USD", base="BTC", quote="USD",
              side="buy", price=51000, qty=0.01, ts_ms=now + 1),
    ])
    ids = [r["id"] for r in db.list_trades()]
    doc_id = db.add_document("test.pdf", "potwierdzenie.pdf", "application/pdf",
                             5, hashlib.sha256(b"%PDF!").hexdigest(), ids)
    assert db.get_document(doc_id)["original_name"] == "potwierdzenie.pdf"
    assert db.list_documents(ids[0])[0]["trade_ids"] == ids
    assert len(db.list_documents(ids[1])) == 1


async def test_manual_document_upload_download_and_validation(cfg, db):
    now = int(time.time() * 1000)
    db.insert_trades([Trade(exchange="bybit", trade_id="one", symbol="BTC-USD", base="BTC", quote="USD",
                            side="buy", price=50000, qty=0.01, ts_ms=now)])
    trade_id = db.list_trades()[0]["id"]
    ex = EmptyExchange()
    market = MarketData(cfg, db)
    app = build_app(cfg, db, [ex], market, SyncService(cfg, db, [ex], market))
    async with TestClient(TestServer(app)) as client:
        form = FormData()
        form.add_field("file", b"sample evidence", filename="confirm.eml", content_type="message/rfc822")
        form.add_field("trade_ids", "[" + str(trade_id) + "]")
        response = await client.post("/api/documents", data=form)
        assert response.status == 201
        created = await response.json()
        docs = await (await client.get("/api/documents?trade_id=" + str(trade_id))).json()
        assert len(docs["documents"]) == 1
        assert docs["documents"][0]["id"] == created["id"]
        download = await client.get("/api/documents/" + str(created["id"]) + "/file")
        assert download.status == 200
        assert download.headers["Content-Disposition"].startswith("attachment;")
        assert await download.read() == b"sample evidence"
        bad = FormData()
        bad.add_field("file", b"nope", filename="run.exe", content_type="application/octet-stream")
        bad.add_field("trade_ids", "[" + str(trade_id) + "]")
        assert (await client.post("/api/documents", data=bad)).status == 400
        assert (await client.get("/api/documents/999999/file")).status == 404
    assert os.listdir(os.path.join(cfg.data_dir, "documents"))
