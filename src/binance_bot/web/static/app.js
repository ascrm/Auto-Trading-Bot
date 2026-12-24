const PAGE = document.body.dataset.page || "trade";

const state = {
  data: null,
  formDirty: false,
  backtestInited: false,
  lastBacktest: null,
  activeLedgerTab: "orders",
  eventSource: null,
  closingStream: false,
  klineChart: null,
  lastPrices: {},
  flashTimers: {},
};

const MODE_LABELS = {
  paper: { text: "模拟盘", cls: "badge-paper" },
  demo: { text: "Demo", cls: "badge-demo" },
  live: { text: "实盘", cls: "badge-live" },
};

function $(id) {
  return document.getElementById(id);
}

function fmtNum(val, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return Number(val).toFixed(digits);
}

function fmtPrice(val) {
  return window.BotCharts ? window.BotCharts.fmtPrice(val) : "--";
}

function fmtVol(val) {
  return window.BotCharts ? window.BotCharts.fmtVol(val) : "--";
}

function fmtTimeMs(ms) {
  return window.BotCharts ? window.BotCharts.fmtTimeLabel(ms, true) : "--";
}

function marketTagText(market) {
  return market === "futures" ? "永续" : "现货";
}

function formatChange(chg) {
  if (chg === undefined || chg === null || Number.isNaN(Number(chg))) {
    return { text: "--", cls: "" };
  }
  const num = Number(chg);
  return {
    text: `${num >= 0 ? "+" : ""}${num.toFixed(2)}%`,
    cls: num >= 0 ? "up" : "down",
  };
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let toastTimer = null;
function showToast(msg, isError = false) {
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = isError ? "toast error" : "toast";
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.className = "toast hidden";
  }, 3200);
}

async function apiRequest(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const json = await resp.json();
  if (!resp.ok || !json.ok) {
    throw new Error(json.error || `请求失败 (${resp.status})`);
  }
  return json;
}

function updateWsPill(status) {
  const pill = $("ws-pill");
  const text = $("ws-pill-text");
  if (!pill || !text) return;
  if (!status) {
    pill.className = "status-pill connecting";
    text.textContent = "连接中";
    return;
  }
  if (status.all_connected) {
    pill.className = "status-pill connected";
    text.textContent = "WS 实时";
  } else if (status.connected) {
    pill.className = "status-pill connecting";
    text.textContent = "WS 部分连接";
  } else if (status.spot === "disconnected" || status.futures === "disconnected") {
    pill.className = "status-pill disconnected";
    text.textContent = "WS 重连中";
  } else {
    pill.className = "status-pill connecting";
    text.textContent = "连接中";
  }
  pill.title = status.error || `spot: ${status.spot || "idle"} / futures: ${status.futures || "idle"}`;
}

function updateTopbar(data) {
  const cfg = data.config;
  const modeInfo = MODE_LABELS[cfg.mode] || MODE_LABELS.paper;
  const modeBadge = $("mode-badge");
  if (modeBadge) {
    modeBadge.textContent = modeInfo.text;
    modeBadge.className = `badge ${modeInfo.cls}`;
  }

  updateWsPill(data.ws_status);

  const pill = $("run-pill");
  const pillText = $("run-pill-text");
  if (pill && pillText) {
    if (data.running) {
      pill.className = "status-pill running";
      pillText.textContent = "运行中";
    } else {
      pill.className = "status-pill stopped";
      pillText.textContent = "已停止";
    }
  }
}

function updateErrorBanner(errText) {
  const banner = $("error-banner");
  if (!banner) return;
  if (errText) {
    banner.textContent = errText;
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }
}

/* 盘面页 */
function updateAccountMetrics(acc) {
  if ($("m-equity")) $("m-equity").textContent = `${fmtNum(acc.total_equity, 2)} USDT`;
  if ($("m-usdt")) $("m-usdt").textContent = `${fmtNum(acc.usdt_free, 2)}`;

  const baseAmt = Number(acc.base_free || 0);
  const posVal = Number(acc.position_value || 0);
  if ($("m-pos")) $("m-pos").textContent = `${baseAmt.toFixed(6)} ${acc.base || ""}`;

  const upnl = Number(acc.unrealized_pnl || 0);
  const upnlPct = Number(acc.unrealized_pnl_pct || 0);
  const upnlEl = $("m-upnl");
  if (upnlEl) {
    if (posVal >= 1) {
      upnlEl.textContent = `浮盈 ${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)} (${upnlPct >= 0 ? "+" : ""}${upnlPct.toFixed(2)}%)`;
      upnlEl.className = `kv-sub num ${upnl >= 0 ? "up" : "down"}`;
    } else {
      upnlEl.textContent = "空仓";
      upnlEl.className = "kv-sub num";
    }
  }
}

function updateSignalMetric(sig, cfg) {
  const sigEl = $("m-signal");
  const reasonEl = $("m-signal-reason");
  const metaEl = $("m-strategy-meta");
  if (sigEl && reasonEl) {
    if (sig) {
      sigEl.textContent = `${sig.trend} · ${sig.action}`;
      sigEl.className = `signal-state ${sig.action === "BUY" ? "up" : sig.action === "SELL" ? "down" : ""}`;
      reasonEl.textContent = sig.reason;
    } else {
      sigEl.textContent = "--";
      sigEl.className = "signal-state";
      reasonEl.textContent = "等待行情加载";
    }
  }
  if (metaEl && cfg) {
    metaEl.textContent = `EMA ${cfg.fast_period}/${cfg.slow_period} · 止损 ${cfg.stop_loss_pct}% · 止盈 ${cfg.take_profit_pct}%`;
  }
}

function updateReadout(bar, total, visibleCount) {
  const ohlcvEl = $("kline-ohlcv");
  const fastValEl = $("legend-fast-val");
  const slowValEl = $("legend-slow-val");
  const hintEl = $("zoom-hint");

  if (!bar) {
    if (ohlcvEl) ohlcvEl.textContent = "等待 K 线加载";
    if (fastValEl) fastValEl.textContent = "--";
    if (slowValEl) slowValEl.textContent = "--";
    if (hintEl) hintEl.textContent = "--";
    return;
  }
  const dirCls = bar.close >= bar.open ? "up" : "down";
  if (ohlcvEl) {
    ohlcvEl.innerHTML =
      `${fmtTimeMs(bar.ts)}  开 <span class="${dirCls}">${fmtPrice(bar.open)}</span>  ` +
      `高 <span class="${dirCls}">${fmtPrice(bar.high)}</span>  ` +
      `低 <span class="${dirCls}">${fmtPrice(bar.low)}</span>  ` +
      `收 <span class="${dirCls}">${fmtPrice(bar.close)}</span>  ` +
      `量 ${fmtVol(bar.volume)}`;
  }
  if (fastValEl) fastValEl.textContent = fmtPrice(bar.fast_ema);
  if (slowValEl) slowValEl.textContent = fmtPrice(bar.slow_ema);
  if (hintEl) hintEl.textContent = `${visibleCount}/${total} 根`;
}

function flashPriceElement(el, key, newPrice) {
  const num = Number(newPrice);
  if (!el || Number.isNaN(num) || num <= 0) return;
  const prev = state.lastPrices[key];
  state.lastPrices[key] = num;
  if (prev === undefined || prev === num) return;

  const cls = num > prev ? "flash-up" : "flash-down";
  el.classList.remove("flash-up", "flash-down");
  el.classList.add(cls);
  if (state.flashTimers[key]) clearTimeout(state.flashTimers[key]);
  state.flashTimers[key] = setTimeout(() => {
    el.classList.remove("flash-up", "flash-down");
  }, 240);
}

function findWatchlistRow(key) {
  const container = $("watchlist-body");
  if (!container) return null;
  const rows = container.querySelectorAll(".watchlist-row");
  for (const row of rows) {
    if (row.dataset.key === key) return row;
  }
  return null;
}

function updateWatchlistQuote(payload) {
  if (!state.data || !Array.isArray(state.data.watchlist)) return;
  const item = state.data.watchlist.find((w) => w.key === payload.key);
  if (item) {
    if (payload.price !== undefined && payload.price !== null) item.price = payload.price;
    if (payload.change_pct !== undefined && payload.change_pct !== null) item.change_pct = payload.change_pct;
  }

  const row = findWatchlistRow(payload.key);
  if (!row) return;
  if (payload.price !== undefined && payload.price !== null) {
    const priceEl = row.querySelector('[data-role="price"]');
    if (priceEl) {
      priceEl.textContent = fmtPrice(payload.price);
      flashPriceElement(priceEl, payload.key, payload.price);
    }
  }
  if (payload.change_pct !== undefined) {
    const chgEl = row.querySelector('[data-role="change"]');
    if (chgEl) {
      const chg = formatChange(payload.change_pct);
      chgEl.textContent = chg.text;
      chgEl.className = `wl-change num ${chg.cls}`;
    }
  }
}

function renderWatchlist(items) {
  const container = $("watchlist-body");
  const countEl = $("watchlist-count");
  if (!container) return;
  if (countEl) countEl.textContent = String((items || []).length);
  if (!items || !items.length) {
    container.innerHTML = '<div class="empty-cell">暂无关注标的</div>';
    return;
  }

  const disableDelete = items.length <= 1;
  container.innerHTML = items
    .map((item) => {
      const mkt = item.market || "spot";
      const chg = formatChange(item.change_pct);
      const activeCls = item.active ? "active" : "";
      const labelHtml = item.label ? `<span class="wl-label">${escapeHtml(item.label)}</span>` : "";
      const removeDisabled = disableDelete || item.active ? "disabled" : "";
      const removeTitle = item.active ? "当前活跃标的不可删除" : "移除";
      if (item.price !== undefined && item.price !== null && Number(item.price) > 0) {
        state.lastPrices[item.key] = Number(item.price);
      }
      return `
        <div class="watchlist-row ${activeCls}" data-key="${escapeHtml(item.key)}" data-symbol="${escapeHtml(item.symbol)}" data-market="${escapeHtml(mkt)}">
          <div class="wl-main">
            <div class="wl-symbol-line">
              <span class="wl-symbol">${escapeHtml(item.display_symbol || item.symbol)}</span>
              <span class="market-tag market-${escapeHtml(mkt)}">${marketTagText(mkt)}</span>
            </div>
            ${labelHtml}
          </div>
          <div class="wl-quote">
            <span class="wl-price num" data-role="price">${fmtPrice(item.price)}</span>
            <span class="wl-change num ${chg.cls}" data-role="change">${chg.text}</span>
          </div>
          <button class="wl-remove-btn" type="button" title="${removeTitle}" data-role="remove" ${removeDisabled}>×</button>
        </div>
      `;
    })
    .join("");
}

function renderTradePage(data) {
  const cfg = data.config;
  const acc = data.account || {};
  const ticker = data.ticker || {};
  const mkt = cfg.market || "spot";

  $("header-symbol").textContent = data.active_display_symbol || cfg.symbol;
  const mktBadge = $("header-market-badge");
  mktBadge.textContent = marketTagText(mkt);
  mktBadge.className = `market-tag market-${mkt}`;
  $("header-price").textContent = fmtPrice(ticker.last);
  const chg = formatChange(ticker.change_pct);
  const chgEl = $("header-change");
  chgEl.textContent = chg.text;
  chgEl.className = `ticker-change num ${chg.cls}`;
  $("header-high").textContent = fmtPrice(ticker.high);
  $("header-low").textContent = fmtPrice(ticker.low);

  document.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tf === cfg.timeframe);
  });

  $("legend-fast").textContent = `EMA${cfg.fast_period}`;
  $("legend-slow").textContent = `EMA${cfg.slow_period}`;
  $("last-tick").textContent = data.last_tick_at ? data.last_tick_at.slice(11) : "--";

  const toggleBtn = $("btn-toggle-bot");
  if (data.running) {
    toggleBtn.textContent = "停止运行";
    toggleBtn.className = "btn btn-danger btn-full";
  } else {
    toggleBtn.textContent = "启动自动交易";
    toggleBtn.className = "btn btn-primary btn-full";
  }

  updateErrorBanner(data.last_error);
  updateSignalMetric(data.last_signal, cfg);
  updateAccountMetrics(acc);

  const todayPnl = Number(data.today_pnl || 0);
  const todayEl = $("m-today-pnl");
  todayEl.textContent = `${todayPnl >= 0 ? "+" : ""}${todayPnl.toFixed(2)} USDT`;
  todayEl.className = `kv-val num ${todayPnl >= 0 ? "up" : "down"}`;

  const breakerEl = $("m-breaker");
  if (data.circuit_breaker_active) {
    breakerEl.textContent = "已触发熔断";
    breakerEl.className = "rail-meta down";
  } else {
    breakerEl.textContent = `熔断 -${fmtNum(cfg.daily_max_loss_usdt, 0)}U`;
    breakerEl.className = "rail-meta";
  }

  renderWatchlist(data.watchlist || []);

  if (state.klineChart) {
    state.klineChart.setData({
      candles: data.candles || [],
      ticker,
      orders: data.orders || [],
      activeOrderSymbol: data.active_order_symbol || cfg.symbol,
      account: acc,
      config: cfg,
    });
  }
}

/* 回测页 */
function initBacktestDefaults(data) {
  if (state.backtestInited) return;
  const cfg = data.config;
  $("bt-market").value = cfg.market || "spot";
  $("bt-symbol").value = data.active_display_symbol || cfg.symbol;
  $("bt-timeframe").value = cfg.timeframe;
  $("bt-initial").value = cfg.paper_initial_usdt;
  $("bt-fast").value = cfg.fast_period;
  $("bt-slow").value = cfg.slow_period;
  state.backtestInited = true;
}

function renderBacktest(res) {
  state.lastBacktest = res;
  const s = res.summary;
  const retEl = $("bt-ret");
  retEl.textContent = `${s.total_return_pct >= 0 ? "+" : ""}${s.total_return_pct.toFixed(2)}%`;
  retEl.className = `num ${s.total_return_pct >= 0 ? "up" : "down"}`;

  const bhEl = $("bt-bh");
  bhEl.textContent = `${s.buy_and_hold_pct >= 0 ? "+" : ""}${s.buy_and_hold_pct.toFixed(2)}%`;
  bhEl.className = `num ${s.buy_and_hold_pct >= 0 ? "up" : "down"}`;

  $("bt-dd").textContent = `-${s.max_drawdown_pct.toFixed(2)}%`;
  $("bt-winrate").textContent = `${s.win_rate_pct.toFixed(1)}%`;
  $("bt-trades-count").textContent = `${s.trade_count} 笔 (${s.win_trades}胜/${s.loss_trades}负)`;
  $("bt-fees").textContent = `${s.total_fees.toFixed(2)} USDT`;

  window.BotCharts.drawLineChart(
    "bt-canvas",
    "bt-empty",
    (res.equity_curve || []).map((pt) => ({ time: pt.time, value: Number(pt.equity) })),
    "#4c8df6"
  );

  const tbody = $("bt-trades-body");
  if (!res.trades || !res.trades.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">回测区间内未触发任何买卖信号</td></tr>';
    return;
  }
  tbody.innerHTML = res.trades
    .map((t) => {
      const sideCls = t.side === "BUY" ? "side-buy" : "side-sell";
      const sideText = t.side === "BUY" ? "买入" : "卖出";
      const pnlHtml =
        t.pnl === null || t.pnl === undefined
          ? "--"
          : `<span class="${t.pnl >= 0 ? "up" : "down"}">${t.pnl >= 0 ? "+" : ""}${Number(t.pnl).toFixed(2)}</span>`;
      return `
        <tr>
          <td class="num">${escapeHtml(t.time)}</td>
          <td class="${sideCls}">${sideText}</td>
          <td class="num">${fmtPrice(t.price)}</td>
          <td class="num">${Number(t.amount).toFixed(6)}</td>
          <td class="num">${Number(t.cost).toFixed(2)}</td>
          <td class="num">${pnlHtml}</td>
          <td>${escapeHtml(t.reason)}</td>
        </tr>
      `;
    })
    .join("");
}

/* 账本页 */
function renderOrders(orders) {
  const tbody = $("orders-body");
  if (!tbody) return;
  if (!orders.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="empty-cell">当前模式下暂无成交记录</td></tr>';
    return;
  }
  tbody.innerHTML = orders
    .map((o) => {
      const sideCls = o.side === "BUY" ? "side-buy" : "side-sell";
      const sideText = o.side === "BUY" ? "买入" : "卖出";
      const pnlText =
        o.pnl === null || o.pnl === undefined
          ? "--"
          : `<span class="${o.pnl >= 0 ? "up" : "down"}">${o.pnl >= 0 ? "+" : ""}${Number(o.pnl).toFixed(2)}</span>`;
      return `
        <tr>
          <td class="num">${escapeHtml(o.created_at)}</td>
          <td class="${sideCls}">${sideText}</td>
          <td>${escapeHtml(o.symbol)}</td>
          <td class="num">${fmtPrice(o.price)}</td>
          <td class="num">${Number(o.amount).toFixed(6)}</td>
          <td class="num">${Number(o.cost).toFixed(2)}</td>
          <td class="num">${Number(o.fee).toFixed(4)}</td>
          <td class="num">${pnlText}</td>
          <td>${escapeHtml(o.reason)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderLogs(logs) {
  const list = $("logs-list");
  if (!list) return;
  if (!logs.length) {
    list.innerHTML = '<div class="empty-cell">暂无运行日志</div>';
    return;
  }
  list.innerHTML = logs
    .map(
      (l) => `
      <div class="log-row">
        <span class="log-time">${escapeHtml(l.created_at)}</span>
        <span class="log-lvl lvl-${escapeHtml(l.level)}">${escapeHtml(l.level)}</span>
        <span>${escapeHtml(l.message)}</span>
      </div>
    `
    )
    .join("");
}

function renderRecordsPage(data) {
  renderOrders(data.orders || []);
  renderLogs(data.logs || []);
  if (state.activeLedgerTab === "equity") {
    window.BotCharts.drawLineChart(
      "equity-canvas",
      "equity-empty",
      (data.equity_snapshots || []).map((s) => ({
        time: s.created_at.slice(5, 16),
        value: Number(s.total_equity),
      })),
      "#22ab94"
    );
  }
}

/* 设置页 */
function setFormDirty(dirty) {
  state.formDirty = dirty;
  const tag = $("dirty-indicator");
  if (tag) tag.classList.toggle("hidden", !dirty);
}

function updateLiveWarningVisibility() {
  const box = $("live-confirm-box");
  if (box && $("cfg-mode")) {
    box.classList.toggle("hidden", $("cfg-mode").value !== "live");
  }
}

function updateFuturesWarningVisibility() {
  const box = $("futures-warning");
  if (box && $("cfg-market") && $("cfg-mode")) {
    const show = $("cfg-market").value === "futures" && $("cfg-mode").value !== "paper";
    box.classList.toggle("hidden", !show);
  }
}

function syncConfigForm(cfg, force = false) {
  if (!$("config-form") || (state.formDirty && !force)) return;
  $("cfg-mode").value = cfg.mode;
  $("cfg-market").value = cfg.market || "spot";
  $("cfg-symbol").value = cfg.symbol;
  $("cfg-timeframe").value = cfg.timeframe;
  $("cfg-fast").value = cfg.fast_period;
  $("cfg-slow").value = cfg.slow_period;
  $("cfg-order-usdt").value = cfg.order_usdt;
  $("cfg-max-order").value = cfg.max_order_usdt;
  $("cfg-sl").value = cfg.stop_loss_pct;
  $("cfg-tp").value = cfg.take_profit_pct;
  $("cfg-daily-loss").value = cfg.daily_max_loss_usdt;
  $("cfg-poll").value = cfg.poll_interval_sec;
  $("cfg-fee").value = cfg.fee_rate;
  $("cfg-paper-init").value = cfg.paper_initial_usdt;
  $("cfg-confirm-live").checked = false;
  updateLiveWarningVisibility();
  updateFuturesWarningVisibility();
  setFormDirty(false);
}

function renderSettingsPage(data) {
  const cfg = data.config;
  const apiBadge = $("api-badge");
  if (apiBadge) {
    if (cfg.mode === "paper") {
      apiBadge.textContent = "本地记账 · 免 API 密钥";
    } else {
      apiBadge.textContent = data.api_configured ? "API 已配置" : "未配置 API 密钥";
    }
  }
  const resetBtn = $("btn-reset-paper");
  if (resetBtn) resetBtn.disabled = cfg.mode !== "paper";
  updateErrorBanner(data.last_error);
  syncConfigForm(cfg, false);
}

/* 状态同步与 SSE */
function renderByPage(data) {
  state.data = data;
  updateTopbar(data);
  if (PAGE === "trade") renderTradePage(data);
  else if (PAGE === "backtest") initBacktestDefaults(data);
  else if (PAGE === "records") renderRecordsPage(data);
  else if (PAGE === "settings") renderSettingsPage(data);
}

async function fetchState(refresh = false) {
  try {
    const url = refresh ? "/api/state?refresh=1" : "/api/state";
    const data = await apiRequest(url);
    renderByPage(data);
  } catch (err) {
    showToast(err.message, true);
  }
}

function syncAfterMutation() {
  if (!state.eventSource || state.eventSource.readyState !== EventSource.OPEN) {
    return fetchState(false);
  }
  return Promise.resolve();
}

function closeEventStream() {
  state.closingStream = true;
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
}

function connectEventStream() {
  if (state.eventSource) state.eventSource.close();
  state.closingStream = false;
  const es = new EventSource("/api/stream");
  state.eventSource = es;

  es.addEventListener("state", (evt) => {
    try {
      renderByPage(JSON.parse(evt.data));
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("tick", (evt) => {
    if (PAGE !== "trade") return;
    try {
      const payload = JSON.parse(evt.data);
      updateWatchlistQuote(payload);
      if (!state.data || !payload.is_active) return;

      if (!state.data.ticker) state.data.ticker = {};
      state.data.ticker.last = payload.price;
      $("header-price").textContent = fmtPrice(payload.price);
      if (payload.last_tick_at) {
        state.data.last_tick_at = payload.last_tick_at;
        $("last-tick").textContent = payload.last_tick_at.slice(11);
      }
      if (payload.account) {
        state.data.account = payload.account;
        updateAccountMetrics(payload.account);
      }
      if (state.klineChart) {
        state.klineChart.updateLiveCandle(payload.candle || null, state.data.ticker, state.data.account);
      }
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("quote", (evt) => {
    if (PAGE !== "trade") return;
    try {
      const payload = JSON.parse(evt.data);
      updateWatchlistQuote(payload);
      if (!state.data || !payload.is_active) return;
      if (payload.price !== undefined && payload.price !== null && Number(payload.price) > 0) {
        if (!state.data.ticker) state.data.ticker = {};
        state.data.ticker.last = payload.price;
        $("header-price").textContent = fmtPrice(payload.price);
      }
      if (payload.change_pct !== undefined) {
        const chg = formatChange(payload.change_pct);
        const chgEl = $("header-change");
        chgEl.textContent = chg.text;
        chgEl.className = `ticker-change num ${chg.cls}`;
      }
      if (payload.high !== undefined) $("header-high").textContent = fmtPrice(payload.high);
      if (payload.low !== undefined) $("header-low").textContent = fmtPrice(payload.low);
      if (state.klineChart) {
        state.klineChart.updateLiveCandle(null, state.data.ticker, state.data.account);
      }
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("kline", (evt) => {
    if (PAGE !== "trade") return;
    try {
      const payload = JSON.parse(evt.data);
      if (!state.data) return;
      if (
        payload.symbol !== state.data.config.symbol ||
        payload.market !== state.data.config.market ||
        payload.timeframe !== state.data.config.timeframe
      ) {
        return;
      }
      if (state.klineChart && payload.candle) {
        state.klineChart.updateLiveCandle(payload.candle, state.data.ticker, state.data.account);
      }
      if (payload.last_signal) {
        state.data.last_signal = payload.last_signal;
        updateSignalMetric(payload.last_signal, state.data.config);
      }
      if (payload.last_tick_at) {
        state.data.last_tick_at = payload.last_tick_at;
        $("last-tick").textContent = payload.last_tick_at.slice(11);
      }
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("watchlist", (evt) => {
    if (PAGE !== "trade") return;
    try {
      const payload = JSON.parse(evt.data);
      if (state.data && Array.isArray(payload.watchlist)) {
        state.data.watchlist = payload.watchlist;
        renderWatchlist(payload.watchlist);
      }
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("ws_status", (evt) => {
    try {
      const status = JSON.parse(evt.data);
      if (state.data) state.data.ws_status = status;
      updateWsPill(status);
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.onerror = () => {
    if (state.closingStream) return;
    updateWsPill({ spot: "disconnected", futures: "disconnected", connected: false, all_connected: false });
  };
}

/* 页面事件绑定 */
function initTradePage() {
  state.klineChart = new window.BotCharts.KlineChart($("kline-canvas"), $("kline-empty"), {
    onReadout: updateReadout,
  });

  document.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tf = btn.dataset.tf;
      if (!state.data || tf === state.data.config.timeframe) return;
      try {
        await apiRequest("/api/config", {
          method: "POST",
          body: JSON.stringify({ timeframe: tf }),
        });
        await syncAfterMutation();
        showToast(`已切换周期至 ${tf}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  $("btn-zoom-in").addEventListener("click", () => state.klineChart.zoomIn());
  $("btn-zoom-out").addEventListener("click", () => state.klineChart.zoomOut());
  $("btn-zoom-reset").addEventListener("click", () => state.klineChart.resetView());
  $("btn-refresh").addEventListener("click", async () => {
    await fetchState(true);
    showToast("行情已刷新");
  });

  $("btn-toggle-wl-add").addEventListener("click", () => {
    const form = $("watchlist-add-form");
    const isHidden = form.classList.toggle("hidden");
    if (!isHidden) $("wl-symbol").focus();
  });

  $("watchlist-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("btn-wl-add");
    const symbol = $("wl-symbol").value.trim();
    const market = $("wl-market").value;
    if (!symbol) return;
    btn.disabled = true;
    btn.textContent = "校验中";
    try {
      const res = await apiRequest("/api/watchlist/add", {
        method: "POST",
        body: JSON.stringify({ symbol, market }),
      });
      if (state.data) state.data.watchlist = res.watchlist;
      renderWatchlist(res.watchlist);
      $("wl-symbol").value = "";
      $("watchlist-add-form").classList.add("hidden");
      showToast(`已添加 ${symbol.toUpperCase()} (${marketTagText(market)})`);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "添加";
    }
  });

  $("watchlist-body").addEventListener("click", async (e) => {
    const removeBtn = e.target.closest('[data-role="remove"]');
    const row = e.target.closest(".watchlist-row");
    if (!row) return;
    const symbol = row.dataset.symbol;
    const market = row.dataset.market || "spot";

    if (removeBtn) {
      e.stopPropagation();
      if (removeBtn.disabled) return;
      try {
        const res = await apiRequest("/api/watchlist/remove", {
          method: "POST",
          body: JSON.stringify({ symbol, market }),
        });
        if (state.data) state.data.watchlist = res.watchlist;
        renderWatchlist(res.watchlist);
        showToast(`已移除 ${symbol}`);
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    if (row.classList.contains("active")) return;
    try {
      await apiRequest("/api/watchlist/select", {
        method: "POST",
        body: JSON.stringify({ symbol, market }),
      });
      await syncAfterMutation();
      showToast(`已切换至 ${symbol} (${marketTagText(market)})`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-toggle-bot").addEventListener("click", async () => {
    try {
      if (state.data?.running) {
        await apiRequest("/api/bot/stop", { method: "POST" });
        showToast("已停止自动交易");
      } else {
        await apiRequest("/api/bot/start", { method: "POST" });
        showToast("已启动自动交易");
      }
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-step").addEventListener("click", async () => {
    try {
      const res = await apiRequest("/api/bot/step", { method: "POST" });
      if (res.order) {
        showToast(`已触发自动${res.order.side === "BUY" ? "买入" : "卖出"}`);
      } else {
        showToast(`检查完成: ${res.signal?.reason || "继续观望"}`);
      }
      await fetchState(false);
    } catch (err) {
      showToast(err.message, true);
      await fetchState(false);
    }
  });

  $("btn-manual-buy").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/buy", { method: "POST", body: JSON.stringify({}) });
      showToast("手动买入成功");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-manual-sell").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/sell", { method: "POST", body: JSON.stringify({}) });
      showToast("手动卖出成功");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  window.addEventListener("resize", () => {
    if (state.klineChart) state.klineChart.scheduleDraw();
  });
}

function initBacktestPage() {
  $("btn-run-backtest").addEventListener("click", async () => {
    const btn = $("btn-run-backtest");
    btn.disabled = true;
    btn.textContent = "回测计算中...";
    try {
      const cfg = state.data?.config || {};
      const res = await apiRequest("/api/backtest", {
        method: "POST",
        body: JSON.stringify({
          symbol: $("bt-symbol").value.trim() || cfg.symbol,
          market: $("bt-market").value || cfg.market || "spot",
          timeframe: $("bt-timeframe").value || cfg.timeframe,
          limit: Number($("bt-limit").value),
          initial_usdt: Number($("bt-initial").value),
          fast_period: Number($("bt-fast").value),
          slow_period: Number($("bt-slow").value),
          order_usdt: Number(cfg.order_usdt || 100),
          stop_loss_pct: Number(cfg.stop_loss_pct ?? 2),
          take_profit_pct: Number(cfg.take_profit_pct ?? 4),
          fee_rate: Number(cfg.fee_rate ?? 0.001),
        }),
      });
      renderBacktest(res);
      showToast("回测完成");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "开始回测";
    }
  });

  window.addEventListener("resize", () => {
    if (state.lastBacktest) {
      window.BotCharts.drawLineChart(
        "bt-canvas",
        "bt-empty",
        state.lastBacktest.equity_curve.map((pt) => ({ time: pt.time, value: Number(pt.equity) })),
        "#4c8df6"
      );
    }
  });
}

function initRecordsPage() {
  document.querySelectorAll("[data-ledger-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.ledgerTab;
      state.activeLedgerTab = tab;
      document.querySelectorAll("[data-ledger-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("ledger-orders").classList.toggle("active", tab === "orders");
      $("ledger-equity").classList.toggle("active", tab === "equity");
      $("ledger-logs").classList.toggle("active", tab === "logs");
      if (tab === "equity" && state.data) {
        window.BotCharts.drawLineChart(
          "equity-canvas",
          "equity-empty",
          (state.data.equity_snapshots || []).map((s) => ({
            time: s.created_at.slice(5, 16),
            value: Number(s.total_equity),
          })),
          "#22ab94"
        );
      }
    });
  });

  $("btn-refresh").addEventListener("click", async () => {
    await fetchState(true);
    showToast("账本已刷新");
  });

  window.addEventListener("resize", () => {
    if (state.activeLedgerTab === "equity" && state.data) {
      window.BotCharts.drawLineChart(
        "equity-canvas",
        "equity-empty",
        (state.data.equity_snapshots || []).map((s) => ({
          time: s.created_at.slice(5, 16),
          value: Number(s.total_equity),
        })),
        "#22ab94"
      );
    }
  });
}

function initSettingsPage() {
  const form = $("config-form");
  form.querySelectorAll("input, select").forEach((el) => {
    el.addEventListener("input", () => setFormDirty(true));
    el.addEventListener("change", () => {
      setFormDirty(true);
      updateLiveWarningVisibility();
      updateFuturesWarningVisibility();
    });
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      mode: $("cfg-mode").value,
      market: $("cfg-market").value,
      symbol: $("cfg-symbol").value,
      timeframe: $("cfg-timeframe").value,
      fast_period: Number($("cfg-fast").value),
      slow_period: Number($("cfg-slow").value),
      order_usdt: Number($("cfg-order-usdt").value),
      max_order_usdt: Number($("cfg-max-order").value),
      stop_loss_pct: Number($("cfg-sl").value),
      take_profit_pct: Number($("cfg-tp").value),
      daily_max_loss_usdt: Number($("cfg-daily-loss").value),
      poll_interval_sec: Number($("cfg-poll").value),
      fee_rate: Number($("cfg-fee").value),
      paper_initial_usdt: Number($("cfg-paper-init").value),
      confirm_live: $("cfg-confirm-live").checked,
    };
    try {
      const res = await apiRequest("/api/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      syncConfigForm(res.config, true);
      showToast("配置已保存");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-reset-paper").addEventListener("click", async () => {
    try {
      await apiRequest("/api/paper/reset", { method: "POST" });
      showToast("模拟资金与记录已重置");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  if (PAGE === "trade") initTradePage();
  else if (PAGE === "backtest") initBacktestPage();
  else if (PAGE === "records") initRecordsPage();
  else if (PAGE === "settings") initSettingsPage();

  connectEventStream();
});

window.addEventListener("pagehide", closeEventStream);
window.addEventListener("beforeunload", closeEventStream);
