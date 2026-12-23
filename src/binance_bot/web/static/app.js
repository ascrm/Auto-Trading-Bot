const state = {
  data: null,
  formDirty: false,
  hoverIndex: null,
  lastBacktest: null,
  activeMainTab: "live",
  activeLedgerTab: "orders",
};

const MODE_LABELS = {
  paper: { text: "本地模拟盘", cls: "badge-paper" },
  demo: { text: "币安 Demo", cls: "badge-demo" },
  live: { text: "实盘交易", cls: "badge-live" },
};

function $(id) {
  return document.getElementById(id);
}

function fmtNum(val, digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return Number(val).toFixed(digits);
}

function fmtPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val)) || Number(val) === 0) return "--";
  const num = Number(val);
  if (num >= 1000) return num.toFixed(2);
  if (num >= 1) return num.toFixed(4);
  return num.toFixed(6);
}

function fmtTimeMs(ms) {
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

let toastTimer = null;
function showToast(msg, isError = false) {
  const el = $("toast");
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

function syncConfigForm(cfg, force = false) {
  if (state.formDirty && !force) return;
  $("cfg-mode").value = cfg.mode;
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

  // 同步回测快捷默认值（仅当未运行过回测时）
  if (!state.lastBacktest) {
    $("bt-fast").value = cfg.fast_period;
    $("bt-slow").value = cfg.slow_period;
    $("bt-initial").value = cfg.paper_initial_usdt;
  }
  setFormDirty(false);
}

function setFormDirty(dirty) {
  state.formDirty = dirty;
  $("dirty-indicator").classList.toggle("hidden", !dirty);
}

function updateLiveWarningVisibility() {
  const isLive = $("cfg-mode").value === "live";
  $("live-confirm-box").classList.toggle("hidden", !isLive);
}

function renderDashboard(data) {
  state.data = data;
  const cfg = data.config;
  const acc = data.account || {};
  const ticker = data.ticker || {};
  const sig = data.last_signal;

  // 顶部状态栏
  const modeInfo = MODE_LABELS[cfg.mode] || MODE_LABELS.paper;
  const modeBadge = $("mode-badge");
  modeBadge.textContent = modeInfo.text;
  modeBadge.className = `badge ${modeInfo.cls}`;

  const apiBadge = $("api-badge");
  if (cfg.mode === "paper") {
    apiBadge.textContent = "本地记账 · 实时行情";
  } else {
    apiBadge.textContent = data.api_configured ? "API 已配置" : "未配置 API 密钥";
  }

  $("header-symbol").textContent = cfg.symbol;
  $("header-price").textContent = fmtPrice(ticker.last);
  const chg = ticker.change_pct;
  const chgEl = $("header-change");
  if (chg !== undefined && chg !== null && !Number.isNaN(Number(chg))) {
    const num = Number(chg);
    chgEl.textContent = `${num >= 0 ? "+" : ""}${num.toFixed(2)}%`;
    chgEl.className = `ticker-change num ${num >= 0 ? "up" : "down"}`;
  } else {
    chgEl.textContent = "--";
    chgEl.className = "ticker-change num";
  }

  const pill = $("run-pill");
  const pillText = $("run-pill-text");
  const toggleBtn = $("btn-toggle-bot");
  if (data.running) {
    pill.className = "run-pill running";
    pillText.textContent = "运行中";
    toggleBtn.textContent = "停止运行";
    toggleBtn.className = "btn btn-danger btn-full";
  } else {
    pill.className = "run-pill stopped";
    pillText.textContent = "已停止";
    toggleBtn.textContent = "启动自动交易";
    toggleBtn.className = "btn btn-primary btn-full";
  }

  // 关键指标条
  $("m-equity").textContent = `${fmtNum(acc.total_equity, 2)} USDT`;
  $("m-equity-sub").textContent = `${cfg.symbol} · ${cfg.timeframe}`;
  $("m-usdt").textContent = `${fmtNum(acc.usdt_free, 2)}`;

  const baseAmt = Number(acc.base_free || 0);
  const posVal = Number(acc.position_value || 0);
  $("m-pos").textContent = `${baseAmt.toFixed(6)} ${acc.base || ""}`;
  const upnl = Number(acc.unrealized_pnl || 0);
  const upnlPct = Number(acc.unrealized_pnl_pct || 0);
  const upnlEl = $("m-upnl");
  if (posVal >= 1) {
    upnlEl.textContent = `市值 ${posVal.toFixed(2)} · 浮盈 ${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)} (${upnlPct >= 0 ? "+" : ""}${upnlPct.toFixed(2)}%)`;
    upnlEl.className = `metric-sub num ${upnl >= 0 ? "up" : "down"}`;
  } else {
    upnlEl.textContent = "空仓";
    upnlEl.className = "metric-sub num";
  }

  const todayPnl = Number(data.today_pnl || 0);
  const todayEl = $("m-today-pnl");
  todayEl.textContent = `${todayPnl >= 0 ? "+" : ""}${todayPnl.toFixed(2)} USDT`;
  todayEl.className = `metric-value num ${todayPnl >= 0 ? "up" : "down"}`;
  const breakerEl = $("m-breaker");
  if (data.circuit_breaker_active) {
    breakerEl.textContent = "已触发亏损熔断";
    breakerEl.className = "metric-sub down";
  } else {
    breakerEl.textContent = `熔断阈值 -${fmtNum(cfg.daily_max_loss_usdt, 0)} USDT`;
    breakerEl.className = "metric-sub";
  }

  if (sig) {
    const sigEl = $("m-signal");
    sigEl.textContent = `${sig.trend} · ${sig.action}`;
    sigEl.className = `metric-value ${sig.action === "BUY" ? "up" : sig.action === "SELL" ? "down" : ""}`;
    $("m-signal-reason").textContent = sig.reason;
  }

  $("legend-fast").textContent = `EMA${cfg.fast_period}`;
  $("legend-slow").textContent = `EMA${cfg.slow_period}`;
  $("last-tick").textContent = data.last_tick_at || "--";

  const errBanner = $("error-banner");
  if (data.last_error) {
    errBanner.textContent = data.last_error;
    errBanner.classList.remove("hidden");
  } else {
    errBanner.classList.add("hidden");
  }

  $("btn-reset-paper").disabled = cfg.mode !== "paper";
  syncConfigForm(cfg, false);

  renderOrders(data.orders || []);
  renderLogs(data.logs || []);
  if (state.activeMainTab === "live") {
    drawKlineChart();
  }
  if (state.activeLedgerTab === "equity") {
    drawLineChart("equity-canvas", "equity-empty", (data.equity_snapshots || []).map((s) => ({
      time: s.created_at.slice(5, 16),
      value: Number(s.total_equity),
    })), "#138a5b");
  }
}

function renderOrders(orders) {
  const tbody = $("orders-body");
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
          <td class="num">${o.created_at}</td>
          <td class="${sideCls}">${sideText}</td>
          <td>${o.symbol}</td>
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
  if (!logs.length) {
    list.innerHTML = '<div class="empty-cell">暂无运行日志</div>';
    return;
  }
  list.innerHTML = logs
    .map(
      (l) => `
      <div class="log-row">
        <span class="log-time">${l.created_at}</span>
        <span class="log-lvl lvl-${escapeHtml(l.level)}">${escapeHtml(l.level)}</span>
        <span>${escapeHtml(l.message)}</span>
      </div>
    `
    )
    .join("");
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setupCanvas(canvas) {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(300, Math.floor(rect.width - 20));
  const height = Math.max(160, Math.floor(rect.height - 16));
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, width, height };
}

function drawKlineChart() {
  const canvas = $("kline-canvas");
  const empty = $("kline-empty");
  const candles = state.data?.candles || [];
  if (!candles.length) {
    empty.classList.remove("hidden");
    const { ctx, width, height } = setupCanvas(canvas);
    ctx.clearRect(0, 0, width, height);
    return;
  }
  empty.classList.add("hidden");

  const { ctx, width, height } = setupCanvas(canvas);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 14, right: 68, bottom: 26, left: 10 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  let minP = Infinity;
  let maxP = -Infinity;
  for (const c of candles) {
    if (c.low < minP) minP = c.low;
    if (c.high > maxP) maxP = c.high;
    if (c.fast_ema !== null && c.fast_ema < minP) minP = c.fast_ema;
    if (c.fast_ema !== null && c.fast_ema > maxP) maxP = c.fast_ema;
    if (c.slow_ema !== null && c.slow_ema < minP) minP = c.slow_ema;
    if (c.slow_ema !== null && c.slow_ema > maxP) maxP = c.slow_ema;
  }
  const span = maxP - minP || 1;
  minP -= span * 0.06;
  maxP += span * 0.06;

  const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * plotH;
  const stepX = plotW / candles.length;
  const xOf = (i) => pad.left + (i + 0.5) * stepX;

  // 水平网格与右侧价格刻度
  ctx.strokeStyle = "#eef1f5";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#5e6a7d";
  ctx.font = "11px Consolas, monospace";
  const gridRows = 4;
  for (let r = 0; r <= gridRows; r++) {
    const val = minP + ((maxP - minP) * r) / gridRows;
    const y = yOf(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(fmtPrice(val), width - pad.right + 6, y + 4);
  }

  // 底部时间标签
  const labelIndexes = [0, Math.floor(candles.length / 2), candles.length - 1];
  for (const idx of labelIndexes) {
    if (candles[idx]) {
      const x = xOf(idx);
      const text = fmtTimeMs(candles[idx].ts);
      ctx.fillText(text, Math.max(pad.left, Math.min(width - pad.right - 72, x - 34)), height - 6);
    }
  }

  // 蜡烛图
  const bodyW = Math.max(2, Math.min(9, stepX * 0.65));
  for (let i = 0; i < candles.length; i++) {
    const c = candles[i];
    const x = xOf(i);
    const isUp = c.close >= c.open;
    const color = isUp ? "#138a5b" : "#c93b43";
    ctx.strokeStyle = color;
    ctx.fillStyle = color;

    ctx.beginPath();
    ctx.moveTo(x, yOf(c.high));
    ctx.lineTo(x, yOf(c.low));
    ctx.stroke();

    const yOpen = yOf(c.open);
    const yClose = yOf(c.close);
    const top = Math.min(yOpen, yClose);
    const barH = Math.max(1.5, Math.abs(yClose - yOpen));
    ctx.fillRect(x - bodyW / 2, top, bodyW, barH);
  }

  // 均线叠加
  const drawEma = (key, color) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < candles.length; i++) {
      const v = candles[i][key];
      if (v === null || v === undefined) continue;
      const x = xOf(i);
      const y = yOf(v);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    }
    ctx.stroke();
  };
  drawEma("fast_ema", "#d98a16");
  drawEma("slow_ema", "#2e66b8");

  // 成交买卖标记
  const orders = state.data?.orders || [];
  const firstTs = candles[0].ts;
  const lastTs = candles[candles.length - 1].ts;
  for (const o of orders) {
    const oms = new Date(o.created_at.replace(" ", "T")).getTime();
    if (Number.isNaN(oms) || oms < firstTs || oms > lastTs + 3600 * 1000) continue;
    let nearest = 0;
    let bestDiff = Infinity;
    for (let i = 0; i < candles.length; i++) {
      const diff = Math.abs(candles[i].ts - oms);
      if (diff < bestDiff) {
        bestDiff = diff;
        nearest = i;
      }
    }
    const cx = xOf(nearest);
    const c = candles[nearest];
    ctx.font = "12px sans-serif";
    if (o.side === "BUY") {
      ctx.fillStyle = "#138a5b";
      ctx.fillText("▲", cx - 6, Math.min(pad.top + plotH - 2, yOf(c.low) + 14));
    } else {
      ctx.fillStyle = "#c93b43";
      ctx.fillText("▼", cx - 6, Math.max(pad.top + 12, yOf(c.high) - 6));
    }
  }

  // 悬停十字准星
  if (state.hoverIndex !== null && candles[state.hoverIndex]) {
    const idx = state.hoverIndex;
    const c = candles[idx];
    const hx = xOf(idx);
    const hy = yOf(c.close);

    ctx.strokeStyle = "rgba(20, 25, 35, 0.35)";
    ctx.setLineDash([3, 3]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, pad.top);
    ctx.lineTo(hx, pad.top + plotH);
    ctx.moveTo(pad.left, hy);
    ctx.lineTo(width - pad.right, hy);
    ctx.stroke();
    ctx.setLineDash([]);

    $("kline-crosshair-bar").textContent =
      `${fmtTimeMs(c.ts)}   开:${fmtPrice(c.open)}  高:${fmtPrice(c.high)}  低:${fmtPrice(c.low)}  收:${fmtPrice(c.close)}   快线:${fmtPrice(c.fast_ema)}  慢线:${fmtPrice(c.slow_ema)}`;
  }
}

function drawLineChart(canvasId, emptyId, points, lineColor) {
  const canvas = $(canvasId);
  const empty = $(emptyId);
  if (!points || points.length < 2) {
    empty.classList.remove("hidden");
    const { ctx, width, height } = setupCanvas(canvas);
    ctx.clearRect(0, 0, width, height);
    return;
  }
  empty.classList.add("hidden");

  const { ctx, width, height } = setupCanvas(canvas);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 14, right: 64, bottom: 24, left: 10 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  let minV = Infinity;
  let maxV = -Infinity;
  for (const p of points) {
    if (p.value < minV) minV = p.value;
    if (p.value > maxV) maxV = p.value;
  }
  const span = maxV - minV || 1;
  minV -= span * 0.08;
  maxV += span * 0.08;

  const yOf = (v) => pad.top + ((maxV - v) / (maxV - minV)) * plotH;
  const xOf = (i) => pad.left + (i / (points.length - 1)) * plotW;

  ctx.strokeStyle = "#eef1f5";
  ctx.fillStyle = "#5e6a7d";
  ctx.font = "11px Consolas, monospace";
  ctx.lineWidth = 1;

  for (let r = 0; r <= 3; r++) {
    const val = minV + ((maxV - minV) * r) / 3;
    const y = yOf(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(val.toFixed(2), width - pad.right + 6, y + 4);
  }

  ctx.fillText(points[0].time, pad.left, height - 6);
  ctx.fillText(points[points.length - 1].time, Math.max(pad.left, width - pad.right - 95), height - 6);

  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 1.8;
  ctx.beginPath();
  points.forEach((p, idx) => {
    const x = xOf(idx);
    const y = yOf(p.value);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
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

  drawLineChart(
    "bt-canvas",
    "bt-empty",
    (res.equity_curve || []).map((pt) => ({ time: pt.time, value: Number(pt.equity) })),
    "#2e66b8"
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
          <td class="num">${t.time}</td>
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

async function fetchState(refresh = false) {
  try {
    const url = refresh ? "/api/state?refresh=1" : "/api/state";
    const data = await apiRequest(url);
    renderDashboard(data);
  } catch (err) {
    showToast(err.message, true);
  }
}

function bindEvents() {
  // 主标签页切换
  document.querySelectorAll("[data-main-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.mainTab;
      state.activeMainTab = tab;
      document.querySelectorAll("[data-main-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("view-live").classList.toggle("active", tab === "live");
      $("view-backtest").classList.toggle("active", tab === "backtest");
      $("live-legend").classList.toggle("hidden", tab !== "live");
      if (tab === "live") drawKlineChart();
      else if (state.lastBacktest) {
        drawLineChart(
          "bt-canvas",
          "bt-empty",
          state.lastBacktest.equity_curve.map((pt) => ({ time: pt.time, value: Number(pt.equity) })),
          "#2e66b8"
        );
      }
    });
  });

  // 底部账本标签页切换
  document.querySelectorAll("[data-ledger-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.ledgerTab;
      state.activeLedgerTab = tab;
      document.querySelectorAll("[data-ledger-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("ledger-orders").classList.toggle("active", tab === "orders");
      $("ledger-logs").classList.toggle("active", tab === "logs");
      $("ledger-equity").classList.toggle("active", tab === "equity");
      if (tab === "equity" && state.data) {
        drawLineChart(
          "equity-canvas",
          "equity-empty",
          (state.data.equity_snapshots || []).map((s) => ({
            time: s.created_at.slice(5, 16),
            value: Number(s.total_equity),
          })),
          "#138a5b"
        );
      }
    });
  });

  // K线悬停交互
  const klineCanvas = $("kline-canvas");
  klineCanvas.addEventListener("mousemove", (e) => {
    const candles = state.data?.candles || [];
    if (!candles.length) return;
    const rect = klineCanvas.getBoundingClientRect();
    const plotLeft = 10;
    const plotRight = rect.width - 68;
    const relX = e.clientX - rect.left - plotLeft;
    const plotW = Math.max(1, plotRight - plotLeft);
    const idx = Math.max(0, Math.min(candles.length - 1, Math.floor((relX / plotW) * candles.length)));
    if (state.hoverIndex !== idx) {
      state.hoverIndex = idx;
      drawKlineChart();
    }
  });
  klineCanvas.addEventListener("mouseleave", () => {
    state.hoverIndex = null;
    $("kline-crosshair-bar").textContent = "移动鼠标至图表查看单根 K 线与均线数值";
    drawKlineChart();
  });

  // 刷新行情
  $("btn-refresh").addEventListener("click", async () => {
    await fetchState(true);
    showToast("行情与账户已刷新");
  });

  // 启动/停止机器人
  $("btn-toggle-bot").addEventListener("click", async () => {
    try {
      if (state.data?.running) {
        await apiRequest("/api/bot/stop", { method: "POST" });
        showToast("已停止自动交易");
      } else {
        await apiRequest("/api/bot/start", { method: "POST" });
        showToast("已启动自动交易");
      }
      await fetchState(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // 单步检查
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

  // 手动买卖与重置模拟资金
  $("btn-manual-buy").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/buy", { method: "POST", body: JSON.stringify({}) });
      showToast("手动买入成功");
      await fetchState(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-manual-sell").addEventListener("click", async () => {
    try {
      await apiRequest("/api/trade/sell", { method: "POST", body: JSON.stringify({}) });
      showToast("手动卖出成功");
      await fetchState(false);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-reset-paper").addEventListener("click", async () => {
    try {
      await apiRequest("/api/paper/reset", { method: "POST" });
      showToast("模拟资金与记录已重置");
      await fetchState(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // 配置表单脏标记与保存
  const form = $("config-form");
  form.querySelectorAll("input, select").forEach((el) => {
    el.addEventListener("input", () => setFormDirty(true));
    el.addEventListener("change", () => {
      setFormDirty(true);
      updateLiveWarningVisibility();
    });
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      mode: $("cfg-mode").value,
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
      await fetchState(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // 历史回测
  $("btn-run-backtest").addEventListener("click", async () => {
    const btn = $("btn-run-backtest");
    btn.disabled = true;
    btn.textContent = "回测计算中...";
    try {
      const cfg = state.data?.config || {};
      const res = await apiRequest("/api/backtest", {
        method: "POST",
        body: JSON.stringify({
          symbol: $("cfg-symbol").value || cfg.symbol,
          timeframe: $("cfg-timeframe").value || cfg.timeframe,
          limit: Number($("bt-limit").value),
          initial_usdt: Number($("bt-initial").value),
          fast_period: Number($("bt-fast").value),
          slow_period: Number($("bt-slow").value),
          order_usdt: Number($("cfg-order-usdt").value || cfg.order_usdt),
          stop_loss_pct: Number($("cfg-sl").value ?? cfg.stop_loss_pct),
          take_profit_pct: Number($("cfg-tp").value ?? cfg.take_profit_pct),
          fee_rate: Number($("cfg-fee").value ?? cfg.fee_rate),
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
    if (state.activeMainTab === "live") drawKlineChart();
    if (state.activeMainTab === "backtest" && state.lastBacktest) {
      drawLineChart(
        "bt-canvas",
        "bt-empty",
        state.lastBacktest.equity_curve.map((pt) => ({ time: pt.time, value: Number(pt.equity) })),
        "#2e66b8"
      );
    }
    if (state.activeLedgerTab === "equity" && state.data) {
      drawLineChart(
        "equity-canvas",
        "equity-empty",
        (state.data.equity_snapshots || []).map((s) => ({
          time: s.created_at.slice(5, 16),
          value: Number(s.total_equity),
        })),
        "#138a5b"
      );
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  fetchState(true);
  setInterval(() => fetchState(false), 5000);
});
