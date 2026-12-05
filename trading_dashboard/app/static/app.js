/* Trading dashboard UI. No inline script (CSP); all dynamic text is set via textContent. */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const COLORS = { buy: "#16a34a", sell: "#dc2626" };
  // Marker shape identifies the exchange, colour identifies the side.
  const SHAPES = ["circle", "square"];

  const state = { gran: 3600, trades: [], allTrades: [], candles: [], currentPrice: null, exLabels: {}, shapeByEx: {}, seriesMarkers: null, byBucket: new Map(), documents: [], selectedDocTradeIds: new Set() };

  // ---------------- chart ----------------
  const L = window.LightweightCharts;
  const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const chart = L.createChart($("chart"), {
    autoSize: true,
    layout: { background: { type: "solid", color: dark ? "#111418" : "#ffffff" }, textColor: dark ? "#c9d1d9" : "#1f2328" },
    grid: { vertLines: { color: dark ? "#1c222a" : "#f0f1f3" }, horzLines: { color: dark ? "#1c222a" : "#f0f1f3" } },
    timeScale: { timeVisible: true, secondsVisible: false },
    crosshair: { mode: L.CrosshairMode.Normal },
    localization: { locale: "pl-PL" },
  });
  const candleSeries = chart.addSeries(L.CandlestickSeries, {
    upColor: "#26a69a", downColor: "#ef5350", wickUpColor: "#26a69a", wickDownColor: "#ef5350", borderVisible: false,
  });
  state.seriesMarkers = L.createSeriesMarkers(candleSeries, [], { autoScale: true });

  // ---------------- helpers ----------------
  const fmt = (n, d) => (n == null ? "-" : Number(n).toLocaleString("pl-PL", { maximumFractionDigits: d == null ? 2 : d }));
  const fmtTime = (ms) => new Date(ms).toLocaleString("pl-PL", { hour12: false });
  const bucket = (tsMs) => { const s = Math.floor(tsMs / 1000); return s - (s % state.gran); };
  const exLabel = (k) => state.exLabels[k] || k;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  async function api(path, opts) {
    const r = await fetch(path, opts);
    let body = null;
    try { body = await r.json(); } catch (_) { /* ignore */ }
    if (!r.ok) throw new Error((body && body.error) || ("HTTP " + r.status));
    return body;
  }

  function showMsg(text) {
    const m = $("chart-msg");
    if (!text) { m.classList.add("hidden"); return; }
    m.textContent = text; m.classList.remove("hidden");
  }

  // ---------------- filters ----------------
  function filtered() {
    const ex = $("f-exchange").value, sym = $("f-symbol").value, side = $("f-side").value;
    return state.trades.filter((t) =>
      (!ex || t.exchange === ex) && (!sym || t.symbol === sym) && (!side || t.side === side));
  }

  function fillSelect(sel, values, labelFn) {
    const cur = sel.value;
    while (sel.options.length > 1) sel.remove(1);
    values.forEach((v) => { const o = el("option", null, labelFn ? labelFn(v) : v); o.value = v; sel.appendChild(o); });
    if (values.indexOf(cur) >= 0) sel.value = cur;
  }

  // ---------------- render ----------------
  function render() {
    const list = filtered();

    // markers: green = BUY, red = SELL, positioned at the USD-equivalent execution price
    const markers = [];
    let skipped = 0;
    state.byBucket = new Map();
    list.forEach((t) => {
      if (t.price_usd == null) { skipped++; return; }
      const b = bucket(t.ts_ms);
      if (!state.byBucket.has(b)) state.byBucket.set(b, []);
      state.byBucket.get(b).push(t);
      markers.push({
        time: b, position: "atPriceMiddle", price: t.price_usd,
        color: COLORS[t.side], shape: state.shapeByEx[t.exchange] || "circle", size: 1.4,
        id: String(t.id),
      });
    });
    markers.sort((a, b) => a.time - b.time);
    state.seriesMarkers.setMarkers(markers);
    showMsg(skipped ? skipped + " transakcji bez kursu FX - pominięte na wykresie" : "");

    renderSummary(list);
    renderTable(list);
  }

  function renderSummary(list) {
    const box = $("summary");
    box.textContent = "";
    const buys = list.filter((t) => t.side === "buy"), sells = list.filter((t) => t.side === "sell");
    const usd = (arr) => arr.reduce((s, t) => s + (t.price_usd != null ? t.price_usd * t.qty : 0), 0);
    const qty = (arr) => arr.reduce((s, t) => s + t.qty, 0);
    const card = (k, v, cls) => { const c = el("div", "card"); c.appendChild(el("div", "k", k)); c.appendChild(el("div", "v " + (cls || ""), v)); box.appendChild(c); };
    card("Transakcje", String(list.length));
    card("BUY", buys.length + " | " + fmt(qty(buys), 6) + " BTC | " + fmt(usd(buys)) + " USD", "buy");
    card("SELL", sells.length + " | " + fmt(qty(sells), 6) + " BTC | " + fmt(usd(sells)) + " USD", "sell");
    const net = qty(buys) - qty(sells);
    card("Netto BTC", fmt(net, 6));
    // Portfolio-wide weighted average of all BUY fills, independent of chart filters/range.
    const allBuys = state.allTrades.filter((t) => t.side === "buy" && t.price_usd != null && t.qty > 0);
    const boughtQty = qty(allBuys);
    const avgBuyUsd = boughtQty > 0 ? usd(allBuys) / boughtQty : null;
    card("Śr. cena zakupu BTC", avgBuyUsd != null ? fmt(avgBuyUsd, 2) + " USD" : "-");
    card("Aktualna cena BTC", state.currentPrice != null ? fmt(state.currentPrice, 2) + " USD" : "brak danych");
    const pnlPct = avgBuyUsd > 0 && state.currentPrice != null ? (state.currentPrice / avgBuyUsd - 1) * 100 : null;
    card("Zysk / strata vs średnia", pnlPct != null ? (pnlPct > 0 ? "+" : "") + fmt(pnlPct, 2) + "%" : "-", pnlPct == null ? "" : (pnlPct >= 0 ? "buy" : "sell"));
    // legend
    Object.keys(state.shapeByEx).forEach((k) => {
      const sh = state.shapeByEx[k] === "square" ? "■" : "●";
      card("Giełda", sh + " " + exLabel(k));
    });
  }

  function renderTable(list) {
    const tb = $("trades").tBodies[0];
    tb.textContent = "";
    const frag = document.createDocumentFragment();
    list.slice().reverse().slice(0, 500).forEach((t) => {
      const tr = el("tr");
      tr.appendChild(el("td", null, fmtTime(t.ts_ms)));
      tr.appendChild(el("td", null, exLabel(t.exchange)));
      tr.appendChild(el("td", null, t.base + "/" + t.quote));
      tr.appendChild(el("td", t.side, t.side.toUpperCase()));
      tr.appendChild(el("td", "num", fmt(t.price, 2) + " " + t.quote));
      tr.appendChild(el("td", "num", fmt(t.qty, 8)));
      tr.appendChild(el("td", "num", fmt(t.quote_amount, 2) + " " + t.quote));
      tr.appendChild(el("td", "num", t.fee != null ? fmt(t.fee, 8) + " " + (t.fee_currency || "") : "-"));
      const docsCell = el("td");
      const linkedDocs = state.documents.filter((doc) => (doc.trade_ids || []).includes(t.id));
      if (!linkedDocs.length) docsCell.textContent = "-";
      linkedDocs.forEach((doc, i) => {
        if (i) docsCell.appendChild(document.createTextNode(", "));
        const a = el("a", null, "📎 " + doc.original_name);
        a.href = "api/documents/" + doc.id + "/file";
        a.setAttribute("download", doc.original_name);
        a.addEventListener("click", (event) => event.stopPropagation());
        docsCell.appendChild(a);
      });
      tr.appendChild(docsCell);
      tr.addEventListener("click", () => { chart.timeScale().scrollToPosition(0, false); focusTrade(t); });
      frag.appendChild(tr);
    });
    tb.appendChild(frag);
  }

  // ---------------- manual document archive ----------------
  function tradeOptionLabel(t) {
    return fmtTime(t.ts_ms) + " | " + exLabel(t.exchange) + " | " + t.side.toUpperCase() +
      " | " + t.base + "/" + t.quote + " | " + fmt(t.qty, 8) + " BTC | ID " + t.id;
  }

  function fillDocumentTradeOptions() {
    const sel = $("document-trades");
    const query = ($("document-trade-search").value || "").trim().toLowerCase();
    const matches = state.allTrades.slice().reverse().filter((t) => {
      const haystack = [t.id, t.trade_id, t.exchange, t.symbol, t.side, fmtTime(t.ts_ms), t.qty].join(" ").toLowerCase();
      return !query || haystack.includes(query);
    });
    const visible = query ? matches.slice(0, 500) : matches.slice(0, 100);
    sel.textContent = "";
    visible.forEach((t) => {
      const o = el("option", null, tradeOptionLabel(t));
      o.value = String(t.id);
      o.selected = state.selectedDocTradeIds.has(t.id);
      sel.appendChild(o);
    });
  }


  async function loadDocuments() {
    try {
      const result = await api("api/documents");
      state.documents = result.documents || [];
      renderDocuments();
    } catch (e) {
      $("document-list").textContent = "Nie udało się pobrać archiwum: " + e.message;
    }
  }

  function renderDocuments() {
    const box = $("document-list");
    box.textContent = "";
    renderTable(filtered());
    if (!state.documents.length) {
      box.appendChild(el("div", "muted", "Archiwum jest puste. Dodaj pierwsze potwierdzenie powyżej."));
      return;
    }
    state.documents.forEach((doc) => {
      const item = el("div", "document-item");
      const link = el("a", null, doc.original_name);
      link.href = "api/documents/" + doc.id + "/file";
      link.setAttribute("download", doc.original_name);
      item.appendChild(link);
      item.appendChild(el("span", "document-meta", (doc.size_bytes / 1024).toFixed(1) + " KB"));
      item.appendChild(el("span", "document-meta", "Dodano: " + fmtTime(doc.added_at_ms)));
      const linked = (doc.trade_ids || []).map((id) => state.allTrades.find((t) => t.id === id)).filter(Boolean);
      item.appendChild(el("span", "document-meta", "Transakcje: " + linked.map((t) =>
        exLabel(t.exchange) + " " + t.side.toUpperCase() + " #" + t.id).join(", ")));
      box.appendChild(item);
    });
  }

  async function uploadDocument(event) {
    event.preventDefault();
    const file = $("document-file").files[0];
    const tradeIds = Array.from(state.selectedDocTradeIds);
    const msg = $("document-msg");
    const button = $("btn-document-upload");
    if (!file || !tradeIds.length) { msg.textContent = "Wybierz plik i co najmniej jedną transakcję."; return; }
    if (file.size > 15 * 1024 * 1024) { msg.textContent = "Maksymalny rozmiar pliku to 15 MB."; return; }
    const body = new FormData();
    body.append("file", file);
    body.append("trade_ids", JSON.stringify(tradeIds));
    button.disabled = true;
    msg.textContent = "Zapisywanie dokumentu…";
    try {
      await api("api/documents", { method: "POST", body });
      $("document-form").reset();
      state.selectedDocTradeIds.clear();
      fillDocumentTradeOptions();
      msg.textContent = "Dokument zapisany i przypisany do transakcji.";
      await loadDocuments();
    } catch (e) {
      msg.textContent = "Błąd: " + e.message;
    } finally {
      button.disabled = false;
    }
  }

  function focusTrade(t) {
    const b = bucket(t.ts_ms), span = state.gran * 80;
    chart.timeScale().setVisibleRange({ from: b - span, to: b + span });
  }

  // ---------------- tooltip on marker hover ----------------
  const tip = $("tooltip");
  function tooltipItem(t) {
    const d = el("div", "tt-item");
    d.appendChild(el("div", "tt-head " + t.side, t.side.toUpperCase() + " " + t.base + "/" + t.quote + " @ " + exLabel(t.exchange)));
    const row = (k, v) => { const r = el("div", "row"); r.appendChild(el("span", null, k)); r.appendChild(el("span", null, v)); d.appendChild(r); };
    row("Czas", fmtTime(t.ts_ms));
    row("Cena", fmt(t.price, 2) + " " + t.quote);
    if (t.quote !== "USD" && t.price_usd != null) row("Cena ≈ USD", fmt(t.price_usd, 2) + (t.fx_to_usd !== 1 ? " (kurs " + fmt(t.fx_to_usd, 4) + ")" : ""));
    row("Ilość", fmt(t.qty, 8) + " " + t.base);
    row("Wartość", fmt(t.quote_amount, 2) + " " + t.quote);
    if (t.fee != null) row("Opłata", fmt(t.fee, 8) + " " + (t.fee_currency || ""));
    if (t.is_maker != null) row("Zlecenie", t.is_maker ? "maker" : "taker");
    if (t.market) row("Rynek", t.market);
    row("ID", String(t.trade_id).slice(0, 18));
    return d;
  }

  chart.subscribeCrosshairMove((p) => {
    if (!p.point || p.time == null) { tip.classList.add("hidden"); return; }
    const cand = state.byBucket.get(p.time);
    if (!cand) { tip.classList.add("hidden"); return; }
    // only trigger when the pointer is actually near a marker (not anywhere in the candle column)
    const near = cand.filter((t) => {
      const y = candleSeries.priceToCoordinate(t.price_usd);
      return y != null && Math.abs(y - p.point.y) <= 14;
    });
    if (!near.length) { tip.classList.add("hidden"); return; }
    tip.textContent = "";
    near.slice(0, 5).forEach((t) => tip.appendChild(tooltipItem(t)));
    if (near.length > 5) tip.appendChild(el("div", "muted", "+" + (near.length - 5) + " więcej"));
    tip.classList.remove("hidden");
    const box = $("chart").getBoundingClientRect();
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let x = p.point.x + 16, y = p.point.y + 16;
    if (x + w > box.width) x = p.point.x - w - 16;
    if (y + h > box.height) y = Math.max(4, box.height - h - 4);
    tip.style.left = Math.max(4, x) + "px";
    tip.style.top = y + "px";
  });

  // ---------------- data loading ----------------
  async function load() {
    state.gran = parseInt($("gran").value, 10);
    const rangeVal = $("range").value;
    const now = Math.floor(Date.now() / 1000);
    let from;
    if (rangeVal === "all") {
      const first = state.cfg && state.cfg.stats.first_trade_ms;
      from = first ? Math.floor(first / 1000) - 86400 : now - 30 * 86400;
    } else {
      from = now - parseInt(rangeVal, 10) * 86400;
    }
    showMsg("Ładowanie danych...");
    try {
      const [c, t, all, price] = await Promise.all([
        api("api/candles?gran=" + state.gran + "&from=" + from + "&to=" + now),
        api("api/trades?from_ms=" + (from * 1000)),
        rangeVal === "all" ? Promise.resolve(null) : api("api/trades?from_ms=0"),
        api("api/price").catch(() => null),
      ]);
      state.candles = c.candles;
      state.trades = t.trades;
      state.allTrades = (all || t).trades;
      if (price && Number.isFinite(Number(price.price))) state.currentPrice = Number(price.price);
      fillDocumentTradeOptions();
      state.exLabels = t.exchange_labels;
      let i = 0;
      Object.keys(state.exLabels).forEach((k) => { if (!(k in state.shapeByEx)) state.shapeByEx[k] = SHAPES[i++ % SHAPES.length]; });
      candleSeries.setData(c.candles);
      fillSelect($("f-exchange"), Object.keys(state.exLabels), exLabel);
      fillSelect($("f-symbol"), Array.from(new Set(state.trades.map((x) => x.symbol))).sort());
      render();
      await loadDocuments();
      chart.timeScale().fitContent();
      showMsg("");
    } catch (e) {
      showMsg("Błąd: " + e.message);
    }
    loadStatus();
  }

  async function loadPrice() {
    try {
      const p = await api("api/price");
      if (Number.isFinite(Number(p.price))) {
        state.currentPrice = Number(p.price);
        renderSummary(filtered());
      }
    } catch (_) { /* keep last known price */ }
  }

  async function loadStatus() {
    try {
      const s = await api("api/status");
      const box = $("status");
      box.textContent = "";
      const last = s.last_cycle_ms ? fmtTime(s.last_cycle_ms) : "jeszcze nie";
      box.appendChild(document.createTextNode(
        "Zapisane transakcje: " + s.stats.trade_count + " | ostatnia synchronizacja: " + last +
        " | co " + s.interval_minutes + " min" + (s.running ? " | trwa synchronizacja..." : "")));
      s.scopes.forEach((sc) => {
        if (sc.last_error) {
          const e = el("div", "err", sc.exchange + "/" + sc.scope + ": " + sc.last_error);
          box.appendChild(e);
        }
      });
      if (!s.exchanges.length) box.appendChild(el("div", "err", "Brak skonfigurowanych giełd - uzupełnij klucze API w konfiguracji add-onu."));
    } catch (_) { /* ignore */ }
  }

  async function init() {
    try { state.cfg = await api("api/config"); } catch (e) { showMsg("Błąd: " + e.message); return; }
    $("title").textContent = state.cfg.base_asset + "/USD";
    ["gran", "range"].forEach((id) => $(id).addEventListener("change", load));
    ["f-exchange", "f-symbol", "f-side"].forEach((id) => $(id).addEventListener("change", render));
    $("document-form").addEventListener("submit", uploadDocument);
    $("document-trades").addEventListener("change", () => {
      Array.from($("document-trades").options).forEach((o) => {
        const id = Number(o.value);
        if (o.selected) state.selectedDocTradeIds.add(id);
        else state.selectedDocTradeIds.delete(id);
      });
    });
    $("document-trade-search").addEventListener("input", fillDocumentTradeOptions);
    $("btn-doc-refresh").addEventListener("click", loadDocuments);
    $("btn-sync").addEventListener("click", async () => {
      const b = $("btn-sync");
      b.disabled = true;
      try {
        await api("api/sync", { method: "POST" });
        setTimeout(async () => { await load(); b.disabled = false; }, 4000);
      } catch (e) { showMsg("Błąd: " + e.message); b.disabled = false; }
    });
    await load();
    setInterval(loadStatus, 30000);
    setInterval(loadPrice, 60000);
    setInterval(load, 5 * 60 * 1000);
  }
  init();
})();
