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

const SIDE_LABELS = {
  OPEN_LONG: { text: "开多", cls: "side-buy" },
  CLOSE_LONG: { text: "平多", cls: "side-sell" },
  PARTIAL_LONG: { text: "分批平多", cls: "side-sell" },
  OPEN_SHORT: { text: "开空", cls: "side-sell" },
  CLOSE_SHORT: { text: "平空", cls: "side-buy" },
  PARTIAL_SHORT: { text: "分批平空", cls: "side-buy" },
  BUY: { text: "买入", cls: "side-buy" },
  SELL: { text: "卖出", cls: "side-sell" },
};

const STRAT_SHORT_NAMES = {
  s1_donchian: "S1",
  s2a_squeeze_long: "2A",
  s2b_exhaustion_short: "2B",
  manual: "手动",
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

function fmtFunding(rate) {
  if (rate === null || rate === undefined || Number.isNaN(Number(rate))) return "--";
  return `${(Number(rate) * 100).toFixed(4)}%`;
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
  const modeBadge = $("mode-badge");
  if (modeBadge) {
    modeBadge.textContent = `模拟盘 ${cfg.leverage}x`;
    modeBadge.className = "badge badge-paper";
  }
  updateWsPill(data.ws_status);

  const pill = $("run-pill");
  const pillText = $("run-pill-text");
  if (pill && pillText) {
    if (data.risk_state?.system_halted) {
      pill.className = "status-pill disconnected";
      pillText.textContent = "熔断停机";
    } else if (data.running) {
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
function updateReadout(bar, total, visibleCount) {
  const ohlcvEl = $("kline-ohlcv");
  const emaEl = $("legend-ema200");
  const dcEl = $("legend-dc20");
  const adxEl = $("legend-adx");
  const hintEl = $("zoom-hint");

  if (!bar) {
    if (ohlcvEl) ohlcvEl.textContent = "等待 K 线加载";
    if (emaEl) emaEl.textContent = "--";
    if (dcEl) dcEl.textContent = "--";
    if (adxEl) adxEl.textContent = "--";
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
  if (emaEl) emaEl.textContent = fmtPrice(bar.ema200);
  if (dcEl) {
    dcEl.textContent =
      bar.dc20_high !== null && bar.dc20_high !== undefined
        ? `${fmtPrice(bar.dc20_low)} ~ ${fmtPrice(bar.dc20_high)}`
        : "--";
  }
  if (adxEl) {
    adxEl.textContent =
      bar.adx14 !== null && bar.adx14 !== undefined ? Number(bar.adx14).toFixed(1) : "--";
  }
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
  for (const row of container.querySelectorAll(".watchlist-row")) {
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

function renderStrategyBadges(cfg) {
  const el = $("strategy-badges");
  if (!el) return;
  const items = [
    { label: "S1 唐奇安", on: !!cfg.enable_s1_donchian },
    { label: "2A 轧空多", on: !!cfg.enable_s2a_squeeze_long },
    { label: "2B 撤退空", on: !!cfg.enable_s2b_exhaustion_short },
  ];
  el.innerHTML = items
    .map((x) => `<span class="strat-pill ${x.on ? "on" : ""}">${x.label}</span>`)
    .join("");
}

function renderPositions(positions, maxCount) {
  const countEl = $("positions-count");
  const listEl = $("positions-list");
  if (!listEl) return;
  const list = Array.isArray(positions) ? positions : [];
  if (countEl) countEl.textContent = `${list.length}/${maxCount || 3}`;
  if (!list.length) {
    listEl.innerHTML = '<div class="empty-cell empty-cell-sm">当前空仓</div>';
    return;
  }
  listEl.innerHTML = list
    .map((p) => {
      const upnl = Number(p.unrealized_pnl || 0);
      const upnlPct = Number(p.unrealized_pnl_pct || 0);
      const isLong = p.side === "LONG";
      const strat = STRAT_SHORT_NAMES[p.strategy] || p.strategy || "";
      return `
        <div class="pos-card">
          <div class="pos-head">
            <div class="wl-symbol-line">
              <span class="pos-symbol">${escapeHtml(p.symbol)}</span>
              <span class="pos-side ${isLong ? "pos-side-long" : "pos-side-short"}">${isLong ? "多" : "空"} ${p.leverage || 3}x</span>
              <span class="pos-strat">${escapeHtml(strat)}</span>
            </div>
            <button class="pos-close-btn" type="button" data-close-symbol="${escapeHtml(p.symbol)}">平仓</button>
          </div>
          <div class="pos-meta num">
            <span class="kv-sub">均价 ${fmtPrice(p.entry_price)} · 止损 ${fmtPrice(p.stop_loss)}</span>
            <strong class="${upnl >= 0 ? "up" : "down"}">${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)}U (${upnlPct >= 0 ? "+" : ""}${upnlPct.toFixed(1)}%)</strong>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderTradePage(data) {
  const cfg = data.config;
  const acc = data.account || {};
  const risk = data.risk_state || {};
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
  $("header-funding").textContent = data.active_funding ? fmtFunding(data.active_funding.funding_rate) : "--";

  document.querySelectorAll(".tf-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tf === cfg.timeframe);
  });

  $("last-tick").textContent = data.last_tick_at ? data.last_tick_at.slice(11) : "--";

  const haltBanner = $("halt-banner");
  if (risk.system_halted) {
    haltBanner.classList.remove("hidden");
    $("halt-reason").textContent = risk.halt_reason || "触发峰值最大回撤熔断停机";
  } else {
    haltBanner.classList.add("hidden");
  }

  const toggleBtn = $("btn-toggle-bot");
  if (data.running) {
    toggleBtn.textContent = "停止运行";
    toggleBtn.className = "btn btn-danger btn-full";
  } else {
    toggleBtn.textContent = "启动自动交易";
    toggleBtn.className = "btn btn-primary btn-full";
  }

  updateErrorBanner(data.last_error);
  renderStrategyBadges(cfg);
  const scan = data.scan_summary || {};
  $("scan-meta").textContent = scan.last_scan_at
    ? `${scan.last_scan_at.slice(11, 19)} · ${scan.note || ""}`
    : `S1候选 ${scan.s1_pool_count || 0} 币 · ${scan.note || "待扫描"}`;

  $("m-equity").textContent = `${fmtNum(acc.total_equity, 2)} USDT`;
  $("m-usdt").textContent = `${fmtNum(acc.available_margin, 2)}`;
  const dLoss = Number(risk.daily_loss_pct || 0);
  const dd = Number(risk.drawdown_pct || 0);
  const ddEl = $("m-drawdown");
  ddEl.textContent = `-${dLoss.toFixed(2)}% / -${dd.toFixed(2)}%`;
  ddEl.className = `kv-val num ${dd >= cfg.max_drawdown_pct * 0.7 ? "down" : ""}`;

  const breakerEl = $("m-breaker");
  if (risk.system_halted) {
    breakerEl.textContent = "Kill Switch";
    breakerEl.className = "rail-meta down";
  } else if (risk.daily_breaker_active) {
    breakerEl.textContent = "单日熔断";
    breakerEl.className = "rail-meta down";
  } else {
    breakerEl.textContent = `风控 ${cfg.risk_per_trade_pct}%/笔`;
    breakerEl.className = "rail-meta";
  }

  renderWatchlist(data.watchlist || []);
  renderPositions(acc.positions || [], cfg.max_concurrent_positions);

  const activeRaw = String(cfg.symbol || "").replace("/", "").toUpperCase();
  const activePos = (acc.positions || []).find((p) => p.symbol === activeRaw) || null;
  if (state.klineChart) {
    state.klineChart.setData({
      candles: data.candles || [],
      ticker,
      orders: data.orders || [],
      activeOrderSymbol: data.active_order_symbol || cfg.symbol,
      activePosition: activePos,
      config: cfg,
    });
  }
}

/* 回测页 */
function syncBacktestControls() {
  const stratEl = $("bt-strategy");
  if (!stratEl) return;
  const isS1 = stratEl.value === "s1_donchian";
  $("bt-s1-controls").classList.toggle("hidden", !isS1);
  $("bt-s2-controls").classList.toggle("hidden", isS1);
  if (!isS1) $("bt-market").value = "futures";
}

function initBacktestDefaults(data) {
  if (state.backtestInited) return;
  const cfg = data.config;
  $("bt-symbol").value = cfg.market === "futures" ? data.active_display_symbol : "ETHUSDT";
  $("bt-market").value = "futures";
  $("bt-initial").value = cfg.paper_initial_usdt;
  $("bt-enable-short").checked = !!cfg.s1_enable_short;
  syncBacktestControls();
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
  $("bt-pf").textContent = Number(s.profit_factor || 0).toFixed(2);
  $("bt-consec-loss").textContent = `${s.max_consecutive_losses || 0} 次`;
  $("bt-trades-count").textContent = `${s.trade_count} (${s.win_trades}胜/${s.loss_trades}负)`;
  const fPnl = Number(s.funding_pnl || 0);
  $("bt-fees").textContent = `${Number(s.total_fees || 0).toFixed(2)} / ${fPnl >= 0 ? "+" : ""}${fPnl.toFixed(2)}U`;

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
      const sideInfo = SIDE_LABELS[t.side] || { text: t.side, cls: "" };
      const pnlHtml =
        t.pnl === null || t.pnl === undefined
          ? "--"
          : `<span class="${t.pnl >= 0 ? "up" : "down"}">${t.pnl >= 0 ? "+" : ""}${Number(t.pnl).toFixed(2)}</span>`;
      return `
        <tr>
          <td class="num">${escapeHtml(t.time)}</td>
          <td class="${sideInfo.cls}">${escapeHtml(sideInfo.text)}</td>
          <td class="num">${fmtPrice(t.price)}</td>
          <td class="num">${Number(t.amount).toFixed(5)}</td>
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
    tbody.innerHTML = '<tr><td colspan="9" class="empty-cell">暂无成交记录</td></tr>';
    return;
  }
  tbody.innerHTML = orders
    .map((o) => {
      const sideInfo = SIDE_LABELS[o.side] || { text: o.side, cls: "" };
      const pnlText =
        o.pnl === null || o.pnl === undefined
          ? "--"
          : `<span class="${o.pnl >= 0 ? "up" : "down"}">${o.pnl >= 0 ? "+" : ""}${Number(o.pnl).toFixed(2)}</span>`;
      return `
        <tr>
          <td class="num">${escapeHtml(o.created_at)}</td>
          <td class="${sideInfo.cls}">${escapeHtml(sideInfo.text)}</td>
          <td>${escapeHtml(o.symbol)}</td>
          <td class="num">${fmtPrice(o.price)}</td>
          <td class="num">${Number(o.amount).toFixed(5)}</td>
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

function syncConfigForm(cfg, force = false) {
  if (!$("config-form") || (state.formDirty && !force)) return;
  $("cfg-enable-s1").checked = !!cfg.enable_s1_donchian;
  $("cfg-s1-short").checked = !!cfg.s1_enable_short;
  $("cfg-enable-s2a").checked = !!cfg.enable_s2a_squeeze_long;
  $("cfg-enable-s2b").checked = !!cfg.enable_s2b_exhaustion_short;
  $("cfg-include-wl").checked = !!cfg.include_watchlist_in_scan;
  $("cfg-s1-min-vol").value = cfg.s1_min_quote_volume;
  $("cfg-s2-min-vol").value = cfg.s2_min_quote_volume;
  $("cfg-s1-pool").value = Array.isArray(cfg.s1_pool) ? cfg.s1_pool.join(", ") : "";

  $("cfg-paper-init").value = cfg.paper_initial_usdt;
  $("cfg-leverage").value = cfg.leverage;
  $("cfg-max-positions").value = cfg.max_concurrent_positions;
  $("cfg-risk-pct").value = cfg.risk_per_trade_pct;
  $("cfg-max-notional-ratio").value = cfg.max_notional_equity_ratio;
  $("cfg-poll").value = cfg.poll_interval_sec;
  $("cfg-daily-loss-pct").value = cfg.daily_max_loss_pct;
  $("cfg-max-dd-pct").value = cfg.max_drawdown_pct;
  $("cfg-fee").value = cfg.fee_rate;
  $("cfg-slippage").value = cfg.slippage_rate;

  $("cfg-market").value = cfg.market || "spot";
  $("cfg-symbol").value = cfg.symbol;
  $("cfg-timeframe").value = cfg.timeframe;
  setFormDirty(false);
}

function renderSettingsPage(data) {
  updateErrorBanner(data.last_error);
  const resetHaltBtn = $("btn-reset-halt");
  if (resetHaltBtn) {
    resetHaltBtn.disabled = !data.risk_state?.system_halted;
  }
  syncConfigForm(data.config, false);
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
      if (state.klineChart) {
        state.klineChart.updateLiveCandle(payload.candle || null, state.data.ticker);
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
        state.klineChart.updateLiveCandle(null, state.data.ticker);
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
        state.klineChart.updateLiveCandle(payload.candle, state.data.ticker);
      }
      if (payload.last_tick_at) {
        state.data.last_tick_at = payload.last_tick_at;
        $("last-tick").textContent = payload.last_tick_at.slice(11);
      }
    } catch (_) {
      // 忽略单帧解析异常
    }
  });

  es.addEventListener("mark", (evt) => {
    if (PAGE !== "trade") return;
    try {
      const payload = JSON.parse(evt.data);
      if (!state.data) return;
      if (payload.active_funding) {
        state.data.active_funding = payload.active_funding;
        $("header-funding").textContent = fmtFunding(payload.active_funding.funding_rate);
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

  $("positions-list").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-close-symbol]");
    if (!btn) return;
    const sym = btn.dataset.closeSymbol;
    try {
      await apiRequest("/api/trade/close", {
        method: "POST",
        body: JSON.stringify({ symbol: sym }),
      });
      await syncAfterMutation();
      showToast(`已平仓 ${sym}`);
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
        showToast("已启动双策略引擎");
      }
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-step").addEventListener("click", async () => {
    const btn = $("btn-step");
    btn.disabled = true;
    btn.textContent = "扫描中...";
    try {
      const res = await apiRequest("/api/bot/step", { method: "POST" });
      showToast(`扫描完成: ${res.summary?.note || ""}`);
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
      await fetchState(false);
    } finally {
      btn.disabled = false;
      btn.textContent = "立即扫描一轮";
    }
  });

  $("btn-reset-halt").addEventListener("click", async () => {
    try {
      await apiRequest("/api/risk/reset-halt", { method: "POST" });
      showToast("已解除 Kill Switch 熔断");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-manual-buy").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/open", {
        method: "POST",
        body: JSON.stringify({ side: "LONG" }),
      });
      showToast("模拟开多成功");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-manual-sell").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/open", {
        method: "POST",
        body: JSON.stringify({ side: "SHORT" }),
      });
      showToast("模拟开空成功");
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
  $("bt-strategy").addEventListener("change", syncBacktestControls);

  $("btn-run-backtest").addEventListener("click", async () => {
    const btn = $("btn-run-backtest");
    btn.disabled = true;
    btn.textContent = "回测计算中...";
    try {
      const strat = $("bt-strategy").value;
      const res = await apiRequest("/api/backtest", {
        method: "POST",
        body: JSON.stringify({
          strategy: strat,
          symbol: $("bt-symbol").value.trim() || "ETHUSDT",
          market: $("bt-market").value || "futures",
          initial_usdt: Number($("bt-initial").value),
          timeframe: $("bt-timeframe").value || "1h",
          limit: Number($("bt-limit").value),
          enable_short: $("bt-enable-short").checked,
          days: Number($("bt-days").value),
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
  form.querySelectorAll("input, select, textarea").forEach((el) => {
    el.addEventListener("input", () => setFormDirty(true));
    el.addEventListener("change", () => setFormDirty(true));
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      enable_s1_donchian: $("cfg-enable-s1").checked,
      s1_enable_short: $("cfg-s1-short").checked,
      enable_s2a_squeeze_long: $("cfg-enable-s2a").checked,
      enable_s2b_exhaustion_short: $("cfg-enable-s2b").checked,
      include_watchlist_in_scan: $("cfg-include-wl").checked,
      s1_min_quote_volume: Number($("cfg-s1-min-vol").value),
      s2_min_quote_volume: Number($("cfg-s2-min-vol").value),
      s1_pool: $("cfg-s1-pool").value,

      paper_initial_usdt: Number($("cfg-paper-init").value),
      leverage: Number($("cfg-leverage").value),
      max_concurrent_positions: Number($("cfg-max-positions").value),
      risk_per_trade_pct: Number($("cfg-risk-pct").value),
      max_notional_equity_ratio: Number($("cfg-max-notional-ratio").value),
      poll_interval_sec: Number($("cfg-poll").value),
      daily_max_loss_pct: Number($("cfg-daily-loss-pct").value),
      max_drawdown_pct: Number($("cfg-max-dd-pct").value),
      fee_rate: Number($("cfg-fee").value),
      slippage_rate: Number($("cfg-slippage").value),

      market: $("cfg-market").value,
      symbol: $("cfg-symbol").value,
      timeframe: $("cfg-timeframe").value,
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

  $("btn-reset-halt").addEventListener("click", async () => {
    try {
      await apiRequest("/api/risk/reset-halt", { method: "POST" });
      showToast("已解除 Kill Switch 熔断");
      await syncAfterMutation();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-reset-paper").addEventListener("click", async () => {
    try {
      await apiRequest("/api/paper/reset", { method: "POST" });
      showToast("模拟盘资金、持仓与熔断状态已重置");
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
