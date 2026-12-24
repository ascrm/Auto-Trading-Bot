const PAGE = document.body.dataset.page || "trade";

const state = {
  data: null,
  formDirty: false,
  backtestInited: false,
  lastBacktest: null,
  backtestAnimId: null,
  backtestPlaying: false,
  backtestDrawArgs: null,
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
  const s1On = !!cfg.enable_s1_donchian;
  const s2aOn = !!cfg.enable_s2a_squeeze_long;
  const s2bOn = !!cfg.enable_s2b_exhaustion_short;
  const s2On = s2aOn || s2bOn;
  el.innerHTML = `
    <div class="strat-row">
      <button class="strat-toggle ${s1On ? "on" : ""}" type="button" data-strat-toggle="s1" title="基于前20根1h高低点通道突破 + EMA200 + ADX14">
        <span class="strat-dot"></span>
        <span>策略一 · 唐奇安通道突破 (1h)</span>
        <span class="strat-state">${s1On ? "开" : "关"}</span>
      </button>
    </div>
    <div class="strat-row strat-row-split">
      <button class="strat-toggle ${s2On ? "on" : ""}" type="button" data-strat-toggle="s2" title="点击一键开启或关闭 2A/2B 子策略">
        <span class="strat-dot"></span>
        <span>策略二 · OI+资金费率 (15m)</span>
      </button>
      <div class="strat-sub-group">
        <button class="strat-sub-btn ${s2aOn ? "on" : ""}" type="button" data-strat-toggle="s2a" title="2A 主力建仓轧空做多">2A多</button>
        <button class="strat-sub-btn ${s2bOn ? "on" : ""}" type="button" data-strat-toggle="s2b" title="2B 暴涨滞涨撤退做空">2B空</button>
      </div>
    </div>
  `;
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
            <strong data-pos-pnl="${escapeHtml(p.symbol)}" class="${upnl >= 0 ? "up" : "down"}">${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)}U (${upnlPct >= 0 ? "+" : ""}${upnlPct.toFixed(1)}%)</strong>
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
  const marketEl = $("bt-market");
  if (!isS1) {
    marketEl.value = "futures";
  } else {
    const sel = $("bt-symbol-select");
    const opt = sel && sel.selectedOptions ? sel.selectedOptions[0] : null;
    if (opt && opt.value !== "__custom__" && opt.dataset.market) {
      marketEl.value = opt.dataset.market;
    }
  }
  marketEl.disabled = !isS1;
}

function syncBacktestWatchlist(watchlist, activeSymbol, activeMarket, isInitial) {
  const sel = $("bt-symbol-select");
  const input = $("bt-symbol");
  if (!sel || !input) return;

  const items = Array.isArray(watchlist) ? watchlist : [];
  const prevValue = sel.value;

  const optsHtml = items
    .map((item) => {
      const mkt = item.market || "spot";
      const display = item.display_symbol || item.symbol;
      const note = item.label ? ` · ${escapeHtml(item.label)}` : "";
      return (
        `<option value="${escapeHtml(item.key)}" data-symbol="${escapeHtml(display)}" ` +
        `data-market="${escapeHtml(mkt)}">${escapeHtml(display)} (${marketTagText(mkt)}${note})</option>`
      );
    })
    .join("");

  sel.innerHTML =
    (optsHtml ? `<optgroup label="自选币种">${optsHtml}</optgroup>` : "") +
    '<option value="__custom__">自定义输入...</option>';

  const hasOption = (val) => Array.from(sel.options).some((opt) => opt.value === val);
  if (isInitial) {
    const matched = items.find((item) => item.symbol === activeSymbol && item.market === activeMarket);
    if (matched) {
      sel.value = matched.key;
    } else if (items.length) {
      sel.value = items[0].key;
    } else {
      sel.value = "__custom__";
    }
  } else if (prevValue && hasOption(prevValue)) {
    sel.value = prevValue;
  } else if (items.length) {
    sel.value = items[0].key;
  } else {
    sel.value = "__custom__";
  }

  const isCustom = sel.value === "__custom__";
  input.classList.toggle("hidden", !isCustom);
  if (!isCustom) {
    const opt = sel.selectedOptions[0];
    if (opt && opt.dataset.symbol) {
      input.value = opt.dataset.symbol;
    }
    if (isInitial && $("bt-strategy").value === "s1_donchian" && opt && opt.dataset.market) {
      $("bt-market").value = opt.dataset.market;
    }
  }
}

function getSelectedBacktestSymbol() {
  const sel = $("bt-symbol-select");
  const input = $("bt-symbol");
  if (sel && sel.value !== "__custom__") {
    const opt = sel.selectedOptions[0];
    if (opt && opt.dataset.symbol) return opt.dataset.symbol;
  }
  return input ? input.value.trim() : "";
}

function initBacktestDefaults(data) {
  if (state.backtestInited) return;
  const cfg = data.config;
  $("bt-initial").value = cfg.paper_initial_usdt;
  $("bt-enable-short").checked = !!cfg.s1_enable_short;
  const hasAnyS2 = !!cfg.enable_s2a_squeeze_long || !!cfg.enable_s2b_exhaustion_short;
  $("bt-s2a").checked = hasAnyS2 ? !!cfg.enable_s2a_squeeze_long : true;
  $("bt-s2b").checked = hasAnyS2 ? !!cfg.enable_s2b_exhaustion_short : true;
  syncBacktestControls();
  syncBacktestWatchlist(data.watchlist || [], cfg.symbol, cfg.market, true);
  state.backtestInited = true;
}

function openStrategyModal() {
  const modal = $("strategy-modal");
  const titleEl = $("strategy-modal-title");
  const bodyEl = $("strategy-modal-body");
  if (!modal || !titleEl || !bodyEl) return;

  const strat = $("bt-strategy").value;
  const cfg = state.data?.config || {};
  const lev = cfg.leverage ?? 3;
  const riskPct = cfg.risk_per_trade_pct ?? 2;
  const notionalRatio = cfg.max_notional_equity_ratio ?? 0.8;
  const maxPos = cfg.max_concurrent_positions ?? 3;
  const dailyLoss = cfg.daily_max_loss_pct ?? 6;
  const maxDd = cfg.max_drawdown_pct ?? 20;
  const feePct = ((cfg.fee_rate ?? 0.0005) * 100).toFixed(3);
  const slipPct = ((cfg.slippage_rate ?? 0.0008) * 100).toFixed(3);

  let coreHtml = "";
  if (strat === "s1_donchian") {
    titleEl.textContent = "策略一 · 唐奇安通道突破 (1h)";
    coreHtml = `
      <div class="strat-doc-block">
        <div class="strat-doc-title">一句话看懂策略</div>
        <p><strong>顺大势、做突破：</strong>先确认整体是上涨还是下跌趋势，等价格有力地冲破近期新高（或跌破近期新低）时顺势上车；用小止损控制亏钱，靠拿住大行情把利润拉开。平时横盘震荡时容易小亏，但遇到单边大涨/大跌能赚回几倍。</p>
      </div>
      <div class="strat-doc-block">
        <div class="strat-doc-title">回测表单各项参数有什么作用</div>
        <ul class="strat-doc-list">
          <li><span class="strat-param-tag">策略</span><strong>当前选的策略：</strong>决定用哪套买卖逻辑和风控规则去回放历史行情。</li>
          <li><span class="strat-param-tag">市场</span><strong>现货 / 永续：</strong>决定拉取哪类币安 K 线数据。本策略只看价格和成交量，两边行情都能测；永续支持做多和做空，且实盘运行在 U 本位永续合约。</li>
          <li><span class="strat-param-tag">交易对</span><strong>要测哪只币：</strong>比如 <code>ETHUSDT</code>、<code>ANTUSDT</code>。策略一更适合成交量大、趋势流畅的主流币；冷门小币插针多，容易反复打止损。</li>
          <li><span class="strat-param-tag">初始资金</span><strong>回测本金 (USDT)：</strong>决定起跑线金额。系统会按本金比例动态算仓位（例如本金越多，单笔允许亏的金额按比例越大），而不是固定买多少钱。</li>
          <li><span class="strat-param-tag">周期</span><strong>每根 K 线代表多久：</strong><code>1h</code> 是默认推荐（过滤掉大量杂波）；切到 <code>15m</code> 会更敏感、信号更多但假突破和手续费也更多；切到 <code>4h</code> 更稳但反应更慢、交易次数少。</li>
          <li><span class="strat-param-tag">K线根数</span><strong>拉取多少段历史行情：</strong>决定回测跨度（比如 <code>1h × 720 根 ≈ 30 天</code>）。<strong>注意：</strong>前 <code>200</code> 根用来计算长期均线（预热），不参与交易，真正开始回测的是后面的 K 线（例如选 720 根，实际评估约 519 根）。</li>
          <li><span class="strat-param-tag">允许做空</span><strong>下跌时要不要顺势买跌：</strong>勾选后在跌破支撑时也会开空赚钱；取消勾选则只做多（只吃上涨趋势）。</li>
        </ul>
      </div>
      <div class="strat-doc-block">
        <div class="strat-doc-title">核心买卖规则与名词白话解释</div>
        <ul class="strat-doc-list">
          <li><strong>已闭合 K 线</strong><span class="term-note">（这根 K 线时间彻底走完、价格定型后再做判断，防止盘中上蹿下跳诱发假信号）</span>：只在每根 K 线收盘时评估。</li>
          <li><strong>EMA200</strong><span class="term-note">（最近 200 根 K 线的加权平均价，代表长期牛熊分界线，价格在它上面说明大趋势偏强）</span>：做多须 <code>Close &gt; EMA200</code>，做空须 <code>Close &lt; EMA200</code>。</li>
          <li><strong>DC20</strong><span class="term-note">（唐奇安 20 周期通道：不含当前这根，取前面 20 根里的最高价和最低价组成的区间）</span>：做多须收盘突破前 20 根最高价，做空须跌破前 20 根最低价。</li>
          <li><strong>VOL_MA20</strong><span class="term-note">（前面 20 根 K 线的平均成交量，判断这次突破是不是真有资金进场）</span>：成交量须 <code>&gt; 1.2 × VOL_MA20</code>，避免没量的虚突破。</li>
          <li><strong>ADX14</strong><span class="term-note">（趋势强度打分，0~100 分，不看涨跌方向只看走势干不干脆；低于 20 通常是磨人的横盘）</span>：须 <code>ADX14 &gt; 20</code> 才出手。</li>
          <li><strong>ATR14</strong><span class="term-note">（最近 14 根 K 线平均每根上下晃动的幅度，相当于这只币最近的“正常脾气/波动大小”）</span>：价格离 <code>EMA200</code> 不能超过 <code>8 × ATR14</code>，防止涨太猛了去追高。</li>
          <li><strong>初始硬止损</strong><span class="term-note">（开仓时就定好的最坏退出价，跌破它立刻认赔出场）</span>：距离按 <code>2 × ATR14</code> 算，并限制在 <code>1.5% ~ 5.0%</code> 之间；如果波动太大超过 5%，直接放弃这笔交易。</li>
          <li><strong>1.5R 与保本移损</strong><span class="term-note">（R = 刚开仓时你愿意承担的亏损距离；赚到 1.5 倍风险距离时，就把止损挪到开仓价加一点手续费的位置，确保最差也不亏钱）</span>。</li>
          <li><strong>DC10 与双追踪止盈</strong><span class="term-note">（DC10 = 前 10 根 K 线的高低点；随着盈利扩大，止损线会跟着价格一路往前推，从“前 10 根低点”和“最高点回落 2.5×ATR14”里挑更安全的那个，且只往赚钱方向挪、变动 &gt;0.2% 才调整）</span>。</li>
          <li><strong>冷却期</strong><span class="term-note">（刚在同一只币上止损亏钱后，强行歇一会，避免被同一段行情连续打脸）</span>：止损后同方向冷却 4 小时。</li>
        </ul>
      </div>
    `;
  } else {
    titleEl.textContent = "策略二 · OI+资金费率异动 (15m)";
    coreHtml = `
      <div class="strat-doc-block">
        <div class="strat-doc-title">一句话看懂策略</div>
        <p><strong>盯主力资金异动：</strong>不只看价格涨跌，还同时看“有多少真金白银正在合约里加仓/撤退”、“主动买盘还是卖盘更猛”，专门捕捉短期剧烈启动的<strong>轧空暴拉（2A 做多）</strong>和暴涨后<strong>主力撤退的下跌（2B 做空）</strong>。平时温和行情的币种很少触发信号。</p>
      </div>
      <div class="strat-doc-block">
        <div class="strat-doc-title">回测表单各项参数有什么作用</div>
        <ul class="strat-doc-list">
          <li><span class="strat-param-tag">策略</span><strong>当前选的策略：</strong>决定用哪套买卖逻辑和风控规则去回放历史行情。</li>
          <li><span class="strat-param-tag">市场</span><strong>锁定永续合约：</strong>因为只有永续合约市场才有 <code>OI</code>（未平仓合约量）、主动买卖比和资金费率这三类衍生品数据，现货市场没有，所以不可切换。</li>
          <li><span class="strat-param-tag">交易对</span><strong>要测哪只币：</strong>策略二专注高波动异动币（2B 甚至要求 24h 暴涨 ≥25%）。像 <code>ETHUSDT</code>、<code>ANTUSDT</code> 这类相对温和的币种可能长期 0 成交，建议换成近期大幅波动的永续合约测试。</li>
          <li><span class="strat-param-tag">初始资金</span><strong>回测本金 (USDT)：</strong>决定起跑线金额，仓位和每笔亏损上限都会随净值按比例动态计算。</li>
          <li><span class="strat-param-tag">回测天数</span><strong>回放最近几天：</strong>范围 <code>3 ~ 28 天</code>（币安官方只保留最近 30 天的 5m 衍生品历史数据）。内部固定用 <code>15m</code> 周期，系统会自动额外往前多拉 24h K 线和 2h OI 数据做预热，不吃掉你选的天数。</li>
          <li><span class="strat-param-tag">2A / 2B 勾选框</span><strong>子策略开关：</strong>可单独回测 <code>2A</code>（抓启动暴拉做多）、单独测 <code>2B</code>（抓暴涨见顶撤退做空），或两个都勾选联合测试。</li>
        </ul>
      </div>
      <div class="strat-doc-block">
        <div class="strat-doc-title">子策略 2A · 轧空做多（指标白话解释）</div>
        <ul class="strat-doc-list">
          <li><strong>OI</strong><span class="term-note">（Open Interest 未平仓合约量：市场上现在还有多少钱压在合约里没平仓，飙升说明大量新资金进场押注）</span>：15 分钟增幅 <code>≥ +5%</code>，或 1 小时增幅 <code>≥ +10%</code>。</li>
          <li><strong>有效启动（防追高）</strong><span class="term-note">（既要真突破，又不能一下涨过头接盘）</span>：当前这根 <code>15m</code> K 线涨幅在 <code>+1.5% ~ +5.0%</code> 之间，且收盘价创近 12 根（3 小时）新高。</li>
          <li><strong>5m 主动买卖比</strong><span class="term-note">（每 5 分钟里“主动扫货买入成交额 ÷ 主动砸盘卖出成交额”，大于 1 代表买方更急切）</span>：近 3 根均值 <code>&gt; 1.30</code>。</li>
          <li><strong>资金费率与轧空</strong><span class="term-note">（资金费率是多空双方定期互付的“持仓利息”：为负或很低说明做空的人很拥挤，此时拉盘容易逼得空头被迫平仓买回、把价格顶得更高，叫“轧空/逼空”）</span>：要求费率 <code>≤ +0.01%</code>，避免多头太拥挤时接最后一棒。</li>
          <li><strong>出场规则</strong><span class="term-note">（ATR14 = 近 14 根 15m 平均波动幅度；追踪止盈 = 涨上去后从最高点回撤一定比例就落袋；时间止损 = 拿太久还不涨就说明动能熄火，干脆先走）</span>：初始止损取 <code>min(当根低点×0.998, 入场-1.5×ATR14)</code>（限制在 <code>1.2%~3.5%</code>）；涨 <code>3%</code> 激活 <code>1.8%</code> 回撤追踪止盈；盈利 <code>≥1%</code> 且 OI 从持仓峰值回落 <code>≥4%</code> 主动止盈；满 4h 浮盈 <code>&lt;0.5%</code> 时间止损。</li>
        </ul>
      </div>
      <div class="strat-doc-block">
        <div class="strat-doc-title">子策略 2B · 暴涨滞涨撤退做空（指标白话解释）</div>
        <ul class="strat-doc-list">
          <li><strong>监控门槛</strong><span class="term-note">（只盯已经狂拉过的热门币，绝不在刚启动时猜顶）</span>：过去 24h 涨幅 <code>≥ +25%</code> 且成交额达标。</li>
          <li><strong>H_max 与滞涨破位</strong><span class="term-note">（H_max = 近 24 小时最高价；涨不动、且跌破最近几根小低点，说明多头开始顶不住了）</span>：连续 ≥2 根 15m 未创新高，收盘跌破前 4 根低点，且较 <code>H_max</code> 回落 <code>3% ~ 8%</code>。</li>
          <li><strong>主力撤退与资金费率保护</strong><span class="term-note">（OI 往下掉 = 拉盘的资金在跑路；资金费率为大负数时做空要倒贴高额利息，容易被“抽血”）</span>：最新 OI 较近 2h 峰值下降 <code>≥ 3%</code>，近 3 根主动买卖比均值 <code>&lt; 0.80</code>，且资金费率 <code>&gt; -0.10%</code>。</li>
          <li><strong>出场规则</strong><span class="term-note">（2R = 初始亏损距离的 2 倍；先平一半锁定利润、剩下半仓把止损移到保本位，进可攻退可守）</span>：初始止损取 <code>min(H_max×1.005, 入场+2.0×ATR14)</code>（超过 4% 放弃）；浮盈 <code>2R</code> 先平 50% 并移保本，剩余仓位跌达 6% 激活 <code>2.5%</code> 回撤追踪止盈；满 12h 浮盈 <code>&lt;1%</code> 时间止损；止损后冷却 12 小时。</li>
        </ul>
      </div>
    `;
  }

  const riskHtml = `
    <div class="strat-doc-block">
      <div class="strat-doc-title">当前生效的共享风控与成本（两个策略共用）</div>
      <ul class="strat-doc-list">
        <li><strong>以损定仓</strong><span class="term-note">（先定“这笔最多只许亏多少钱”，再反推该买多少——止损越远买得越少，防止一把大亏）</span>：单笔最大风险 <code>${escapeHtml(riskPct)}%</code> 净值，最多同时持仓 <code>${escapeHtml(maxPos)}</code> 个币。</li>
        <li><strong>逐仓杠杆与单仓上限</strong><span class="term-note">（逐仓 = 每笔仓位押金单独计算，最坏只亏那一单的押金不连累总账户；名义上限 = 防止单笔下注过重）</span>：<code>${escapeHtml(lev)}x</code> 逐仓，单仓名义额不超过净值的 <code>${escapeHtml(notionalRatio)}x</code>。</li>
        <li><strong>两级回撤熔断</strong><span class="term-note">（自动保护开关：亏到红线就强行刹车，防止情绪化或极端行情爆仓）</span>：单日亏 <code>${escapeHtml(dailyLoss)}%</code> 暂停开新仓；总净值从历史最高点回落 <code>${escapeHtml(maxDd)}%</code> 时触发 Kill Switch，全平所有持仓并锁死。</li>
        <li><strong>手续费、滑点与资费</strong><span class="term-note">（手续费 = 交易所收的买卖佣金；滑点 = 下单瞬间成交价比预期差的一小截，回测故意算进来避免纸面虚高）</span>：单边手续费 <code>${feePct}%</code>，单边滑点 <code>${slipPct}%</code>；策略二另按真实历史资金费率扣除/收入利息。</li>
      </ul>
    </div>
  `;

  bodyEl.innerHTML = coreHtml + riskHtml;
  modal.classList.remove("hidden");
}

function closeStrategyModal() {
  const modal = $("strategy-modal");
  if (modal) modal.classList.add("hidden");
}

function renderBacktestTrades(trades, emptyText) {
  const tbody = $("bt-trades-body");
  if (!tbody) return;
  if (!trades || !trades.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">${escapeHtml(emptyText || "回测区间内未触发任何买卖信号")}</td></tr>`;
    return;
  }
  tbody.innerHTML = trades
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

function stopBacktestAnimation(finalize = false) {
  if (state.backtestAnimId !== null) {
    cancelAnimationFrame(state.backtestAnimId);
    state.backtestAnimId = null;
  }
  const wasPlaying = state.backtestPlaying;
  state.backtestPlaying = false;
  const btn = $("btn-run-backtest");
  if (btn) {
    btn.disabled = false;
    btn.textContent = "开始回测";
  }
  if (finalize && wasPlaying && state.lastBacktest) {
    renderBacktestFinal(state.lastBacktest, true);
  }
}

function renderBacktestFinal(res, showFinishToast = false) {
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

  const noteEl = $("bt-note");
  if (noteEl) {
    if (s.note) {
      noteEl.textContent = s.note;
      noteEl.classList.remove("hidden");
    } else {
      noteEl.classList.add("hidden");
    }
  }

  const fullPoints = (res.equity_curve || []).map((pt) => ({
    time: pt.time,
    value: Number(pt.equity),
  }));
  const allTimes = fullPoints.map((pt) => pt.time);
  const drawOpts = { totalCount: fullPoints.length, allTimes, yUnit: "净值 (USDT)" };
  state.backtestDrawArgs = { points: fullPoints, options: drawOpts };
  window.BotCharts.drawLineChart("bt-canvas", "bt-empty", fullPoints, "#4c8df6", drawOpts);

  renderBacktestTrades(res.trades || [], s.note || "回测区间内未触发任何买卖信号");

  if (showFinishToast) {
    const cnt = Number(s.trade_count || 0);
    showToast(cnt > 0 ? `回测完成：共 ${cnt} 笔成交` : "回测完成：区间内未触发信号（详见下方原因）");
  }
}

function playBacktestResult(res) {
  stopBacktestAnimation(false);
  state.lastBacktest = res;

  const s = res.summary || {};
  const fullPoints = (res.equity_curve || []).map((pt) => ({
    time: pt.time,
    value: Number(pt.equity),
  }));
  const reduceMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (fullPoints.length < 2 || reduceMotion) {
    renderBacktestFinal(res, true);
    return;
  }

  let minV = Infinity;
  let maxV = -Infinity;
  for (const pt of fullPoints) {
    if (pt.value < minV) minV = pt.value;
    if (pt.value > maxV) maxV = pt.value;
  }
  const span = maxV - minV;
  const yMin = span > 0 ? minV - span * 0.08 : minV - 1;
  const yMax = span > 0 ? maxV + span * 0.08 : maxV + 1;
  const totalCount = fullPoints.length;
  const allTimes = fullPoints.map((pt) => pt.time);
  const endLabel = fullPoints[totalCount - 1].time;
  const initialUsdt = Number(s.initial_usdt) > 0 ? Number(s.initial_usdt) : fullPoints[0].value;

  const chronoTrades = [...(res.trades || [])].reverse();
  const durationMs = chronoTrades.length > 0
    ? Math.max(1600, Math.min(3200, totalCount * 5))
    : 900;

  // 先重置 KPI，随曲线推进实时更新
  $("bt-bh").textContent = "--";
  $("bt-bh").className = "num";
  $("bt-winrate").textContent = "--";
  $("bt-pf").textContent = "--";
  $("bt-consec-loss").textContent = "--";
  $("bt-fees").textContent = "--";
  $("bt-trades-count").textContent = "0 笔";
  renderBacktestTrades([], "回测推演中...");

  const noteEl = $("bt-note");
  if (noteEl) noteEl.classList.remove("hidden");

  const btn = $("btn-run-backtest");
  if (btn) {
    btn.disabled = false;
    btn.textContent = "跳过动画";
  }

  state.backtestPlaying = true;
  const startTime = performance.now();
  let lastIdx = -1;
  let tradeCursor = 0;
  let lastTradeCount = -1;
  let runningPeak = fullPoints[0].value;
  let runningMaxDd = 0;

  const step = (now) => {
    if (!state.backtestPlaying) return;
    const progress = Math.min(1, (now - startTime) / durationMs);
    if (progress >= 1) {
      stopBacktestAnimation(false);
      renderBacktestFinal(res, true);
      return;
    }

    const targetIdx = Math.max(1, Math.min(totalCount - 1, Math.floor(progress * (totalCount - 1))));
    if (targetIdx > lastIdx) {
      for (let k = lastIdx + 1; k <= targetIdx; k++) {
        const val = fullPoints[k].value;
        if (val > runningPeak) runningPeak = val;
        if (runningPeak > 0) {
          const dd = ((runningPeak - val) / runningPeak) * 100;
          if (dd > runningMaxDd) runningMaxDd = dd;
        }
      }
      lastIdx = targetIdx;

      const curPt = fullPoints[targetIdx];
      const curRet = initialUsdt > 0 ? ((curPt.value - initialUsdt) / initialUsdt) * 100 : 0;
      const retEl = $("bt-ret");
      retEl.textContent = `${curRet >= 0 ? "+" : ""}${curRet.toFixed(2)}%`;
      retEl.className = `num ${curRet >= 0 ? "up" : "down"}`;
      $("bt-dd").textContent = `-${runningMaxDd.toFixed(2)}%`;

      while (tradeCursor < chronoTrades.length && chronoTrades[tradeCursor].time <= curPt.time) {
        tradeCursor += 1;
      }
      if (tradeCursor !== lastTradeCount) {
        lastTradeCount = tradeCursor;
        $("bt-trades-count").textContent = `${tradeCursor} 笔`;
        if (tradeCursor > 0) {
          renderBacktestTrades(chronoTrades.slice(0, tradeCursor).reverse(), "");
        }
      }

      if (noteEl) {
        noteEl.textContent = `回测推演中 · ${curPt.time} (${Math.round(progress * 100)}%)`;
      }

      const slice = fullPoints.slice(0, targetIdx + 1);
      const drawOpts = { totalCount, allTimes, yMin, yMax, endLabel, yUnit: "净值 (USDT)", showHeadDot: true };
      state.backtestDrawArgs = { points: slice, options: drawOpts };
      window.BotCharts.drawLineChart("bt-canvas", "bt-empty", slice, "#4c8df6", drawOpts);
    }

    state.backtestAnimId = requestAnimationFrame(step);
  };

  state.backtestAnimId = requestAnimationFrame(step);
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
  else if (PAGE === "backtest") {
    if (!state.backtestInited) initBacktestDefaults(data);
    else syncBacktestWatchlist(data.watchlist || [], data.config.symbol, data.config.market, false);
  }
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
      const cfg = state.data.config || {};
      if (
        payload.active_symbol === cfg.symbol &&
        payload.active_market === cfg.market
      ) {
        if (payload.active_funding) {
          state.data.active_funding = payload.active_funding;
          $("header-funding").textContent = fmtFunding(payload.active_funding.funding_rate);
        } else {
          state.data.active_funding = null;
          $("header-funding").textContent = "--";
        }
      }
      if (payload.account) {
        const eqEl = $("m-equity");
        const availEl = $("m-usdt");
        if (eqEl) eqEl.textContent = `${fmtNum(payload.account.total_equity, 2)} USDT`;
        if (availEl) availEl.textContent = `${fmtNum(payload.account.available_margin, 2)}`;
        if (Array.isArray(payload.account.positions)) {
          for (const pos of payload.account.positions) {
            const pnlEl = document.querySelector(`[data-pos-pnl="${CSS.escape(pos.symbol)}"]`);
            if (!pnlEl) continue;
            const upnl = Number(pos.unrealized_pnl || 0);
            const upnlPct = Number(pos.unrealized_pnl_pct || 0);
            pnlEl.textContent = `${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)}U (${upnlPct >= 0 ? "+" : ""}${upnlPct.toFixed(1)}%)`;
            pnlEl.className = upnl >= 0 ? "up" : "down";
          }
        }
      }
      if (payload.risk_preview) {
        const ddEl = $("m-drawdown");
        if (ddEl) {
          const dLoss = Number(payload.risk_preview.daily_loss_pct || 0);
          const dd = Number(payload.risk_preview.drawdown_pct || 0);
          ddEl.textContent = `-${dLoss.toFixed(2)}% / -${dd.toFixed(2)}%`;
          ddEl.className = `kv-val num ${dd >= (cfg.max_drawdown_pct || 20) * 0.7 ? "down" : ""}`;
        }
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

  $("strategy-badges").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-strat-toggle]");
    if (!btn || !state.data) return;
    const cfg = state.data.config || {};
    const target = btn.dataset.stratToggle;
    let payload = null;
    let label = "";
    if (target === "s1") {
      const next = !cfg.enable_s1_donchian;
      payload = { enable_s1_donchian: next };
      label = `策略一已${next ? "开启" : "关闭"}`;
    } else if (target === "s2") {
      const next = !(cfg.enable_s2a_squeeze_long || cfg.enable_s2b_exhaustion_short);
      payload = { enable_s2a_squeeze_long: next, enable_s2b_exhaustion_short: next };
      label = `策略二 (2A+2B) 已${next ? "开启" : "关闭"}`;
    } else if (target === "s2a") {
      const next = !cfg.enable_s2a_squeeze_long;
      payload = { enable_s2a_squeeze_long: next };
      label = `策略二 2A 已${next ? "开启" : "关闭"}`;
    } else if (target === "s2b") {
      const next = !cfg.enable_s2b_exhaustion_short;
      payload = { enable_s2b_exhaustion_short: next };
      label = `策略二 2B 已${next ? "开启" : "关闭"}`;
    }
    if (!payload) return;

    const buttons = $("strategy-badges").querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    try {
      const res = await apiRequest("/api/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.data.config = res.config;
      renderStrategyBadges(res.config);
      await syncAfterMutation();
      showToast(label);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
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
  $("bt-strategy").addEventListener("change", () => {
    stopBacktestAnimation(false);
    syncBacktestControls();
  });

  $("bt-symbol-select").addEventListener("change", () => {
    const sel = $("bt-symbol-select");
    const input = $("bt-symbol");
    const isCustom = sel.value === "__custom__";
    input.classList.toggle("hidden", !isCustom);
    if (isCustom) {
      input.focus();
      input.select();
    } else {
      const opt = sel.selectedOptions[0];
      if (opt && opt.dataset.symbol) {
        input.value = opt.dataset.symbol;
      }
      if ($("bt-strategy").value === "s1_donchian" && opt && opt.dataset.market) {
        $("bt-market").value = opt.dataset.market;
      }
    }
  });

  $("btn-strategy-info").addEventListener("click", openStrategyModal);
  $("btn-close-strategy-modal").addEventListener("click", closeStrategyModal);
  $("strategy-modal").addEventListener("click", (e) => {
    if (e.target === $("strategy-modal")) closeStrategyModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeStrategyModal();
  });

  $("btn-run-backtest").addEventListener("click", async () => {
    if (state.backtestPlaying) {
      stopBacktestAnimation(true);
      return;
    }

    const strat = $("bt-strategy").value;
    const symbol = getSelectedBacktestSymbol();
    if (!symbol) {
      showToast("请选择或输入交易对", true);
      return;
    }
    const enable2a = $("bt-s2a").checked;
    const enable2b = $("bt-s2b").checked;
    if (strat === "s2_oi_funding" && !enable2a && !enable2b) {
      showToast("请至少勾选 2A 或 2B 中的一个子策略", true);
      return;
    }

    const btn = $("btn-run-backtest");
    btn.disabled = true;
    btn.textContent = "拉取数据...";
    window.BotCharts.clearLineChart("bt-canvas", "bt-empty", "正在拉取历史行情并计算回测...");
    const noteEl = $("bt-note");
    if (noteEl) noteEl.classList.add("hidden");

    try {
      const res = await apiRequest("/api/backtest", {
        method: "POST",
        body: JSON.stringify({
          strategy: strat,
          symbol,
          market: $("bt-market").value || "futures",
          initial_usdt: Number($("bt-initial").value),
          timeframe: $("bt-timeframe").value || "1h",
          limit: Number($("bt-limit").value),
          enable_short: $("bt-enable-short").checked,
          days: Number($("bt-days").value),
          enable_2a: enable2a,
          enable_2b: enable2b,
        }),
      });
      playBacktestResult(res);
    } catch (err) {
      window.BotCharts.clearLineChart(
        "bt-canvas",
        "bt-empty",
        "选择策略与参数后点击「开始回测」，生成净值曲线与成交明细"
      );
      showToast(err.message, true);
      btn.disabled = false;
      btn.textContent = "开始回测";
    }
  });

  window.addEventListener("resize", () => {
    if (state.backtestDrawArgs) {
      window.BotCharts.drawLineChart(
        "bt-canvas",
        "bt-empty",
        state.backtestDrawArgs.points,
        "#4c8df6",
        state.backtestDrawArgs.options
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

function handlePageLeave() {
  closeEventStream();
  stopBacktestAnimation(false);
}

window.addEventListener("pagehide", handlePageLeave);
window.addEventListener("beforeunload", handlePageLeave);
