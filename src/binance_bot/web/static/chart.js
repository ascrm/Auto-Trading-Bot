(() => {
  const THEME = {
    bg: "#131722",
    panel: "#1b202d",
    hover: "#242b3d",
    grid: "#1f2636",
    divider: "#2a3142",
    ink: "#e4e8f1",
    muted: "#848e9c",
    up: "#22ab94",
    upVol: "rgba(34, 171, 148, 0.36)",
    down: "#f23645",
    downVol: "rgba(242, 54, 69, 0.36)",
    gold: "#f0b90b",
    blue: "#4c8df6",
    dc10: "rgba(132, 142, 156, 0.55)",
  };

  function fmtPrice(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val)) || Number(val) === 0) {
      return "--";
    }
    const num = Number(val);
    if (num >= 1000) return num.toFixed(2);
    if (num >= 1) return num.toFixed(4);
    return num.toFixed(6);
  }

  function fmtVol(val) {
    const num = Number(val);
    if (Number.isNaN(num) || num <= 0) return "0";
    if (num >= 1e6) return `${(num / 1e6).toFixed(2)}M`;
    if (num >= 1e3) return `${(num / 1e3).toFixed(2)}K`;
    return num >= 1 ? num.toFixed(2) : num.toFixed(4);
  }

  function fmtTimeLabel(ms, showDate) {
    const d = new Date(ms);
    const pad = (n) => String(n).padStart(2, "0");
    const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    if (!showDate) return hm;
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
  }

  function setupCanvas(canvas) {
    const parent = canvas.parentElement;
    const style = window.getComputedStyle(parent);
    const padX = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
    const padY = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const dpr = window.devicePixelRatio || 1;
    const width = Math.max(300, Math.floor(parent.clientWidth - padX));
    const height = Math.max(160, Math.floor(parent.clientHeight - padY));
    const targetW = Math.floor(width * dpr);
    const targetH = Math.floor(height * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, width, height };
  }

  function formatLineTimeLabel(raw, showYear) {
    const text = String(raw || "");
    if (text.length >= 16 && text[4] === "-" && text[7] === "-") {
      return showYear ? text.slice(2, 16) : text.slice(5, 16);
    }
    return text;
  }

  function drawAxisTag(ctx, x, y, width, text, bgColor, textColor) {
    const h = 18;
    const top = Math.max(1, Math.min(y - h / 2, ctx.canvas.clientHeight - h - 1));
    ctx.fillStyle = bgColor;
    ctx.fillRect(x, top, width, h);
    ctx.fillStyle = textColor;
    ctx.font = "11px Consolas, monospace";
    ctx.fillText(text, x + 6, top + 13);
  }

  class KlineChart {
    constructor(canvas, emptyEl, options = {}) {
      this.canvas = canvas;
      this.emptyEl = emptyEl;
      this.onReadout = options.onReadout || null;

      this.candles = [];
      this.ticker = {};
      this.orders = [];
      this.activeOrderSymbol = "";
      this.activePosition = null;
      this.config = {};
      this.viewKey = "";

      this.visibleCount = 80;
      this.rightOffset = 0;
      this.maxCandles = 300;
      this.pad = { top: 18, right: 78, bottom: 26, left: 10 };

      this.hoverIndex = null;
      this.hoverX = null;
      this.hoverY = null;
      this.dragging = false;
      this.dragStartX = 0;
      this.dragStartOffset = 0;
      this.redrawPending = false;

      this._bindEvents();
    }

    _bindEvents() {
      this.canvas.addEventListener("wheel", (e) => {
        if (!this.candles.length) return;
        e.preventDefault();
        const rect = this.canvas.getBoundingClientRect();
        const plotW = Math.max(1, rect.width - this.pad.left - this.pad.right);
        const relRatio = Math.max(0, Math.min(1, (e.clientX - rect.left - this.pad.left) / plotW));

        const { start, count, total } = this.getVisibleRange();
        const anchorIdx = start + relRatio * Math.max(1, count - 1);
        const factor = e.deltaY < 0 ? 0.85 : 1.18;
        const minVisible = Math.min(16, total);
        const nextCount = Math.round(Math.max(minVisible, Math.min(total, count * factor)));
        if (nextCount === count) return;

        let nextStart = Math.round(anchorIdx - relRatio * Math.max(1, nextCount - 1));
        nextStart = Math.max(0, Math.min(total - nextCount, nextStart));
        this.visibleCount = nextCount;
        this.rightOffset = Math.max(0, total - (nextStart + nextCount));
        this.scheduleDraw();
      }, { passive: false });

      this.canvas.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || !this.candles.length) return;
        this.dragging = true;
        this.dragStartX = e.clientX;
        this.dragStartOffset = this.rightOffset;
        this.hoverIndex = null;
        this.hoverX = null;
        this.hoverY = null;
        this.canvas.classList.add("dragging");
      });

      window.addEventListener("mousemove", (e) => {
        if (!this.dragging || !this.candles.length) return;
        const rect = this.canvas.getBoundingClientRect();
        const plotW = Math.max(1, rect.width - this.pad.left - this.pad.right);
        const { count, total } = this.getVisibleRange();
        const stepX = plotW / Math.max(1, count);
        const deltaBars = Math.round((e.clientX - this.dragStartX) / Math.max(2, stepX));
        const maxOffset = Math.max(0, total - count);
        const nextOffset = Math.max(0, Math.min(maxOffset, this.dragStartOffset + deltaBars));
        if (nextOffset !== this.rightOffset) {
          this.rightOffset = nextOffset;
          this.scheduleDraw();
        }
      });

      window.addEventListener("mouseup", () => {
        if (!this.dragging) return;
        this.dragging = false;
        this.canvas.classList.remove("dragging");
      });

      this.canvas.addEventListener("mousemove", (e) => {
        if (!this.candles.length || this.dragging) return;
        const rect = this.canvas.getBoundingClientRect();
        const plotW = Math.max(1, rect.width - this.pad.left - this.pad.right);
        const relX = e.clientX - rect.left - this.pad.left;
        const relY = e.clientY - rect.top;
        if (
          relX < 0 ||
          relX > plotW ||
          relY < this.pad.top ||
          relY > rect.height - this.pad.bottom
        ) {
          if (this.hoverIndex !== null) {
            this.hoverIndex = null;
            this.hoverX = null;
            this.hoverY = null;
            this.scheduleDraw();
          }
          return;
        }
        const { start, count } = this.getVisibleRange();
        const localIdx = Math.max(0, Math.min(count - 1, Math.floor((relX / plotW) * count)));
        this.hoverIndex = start + localIdx;
        this.hoverX = e.clientX - rect.left;
        this.hoverY = relY;
        this.scheduleDraw();
      });

      this.canvas.addEventListener("mouseleave", () => {
        this.hoverIndex = null;
        this.hoverX = null;
        this.hoverY = null;
        this.scheduleDraw();
      });

      this.canvas.addEventListener("dblclick", () => {
        this.resetView();
      });
    }

    getVisibleRange() {
      const total = this.candles.length;
      if (!total) return { start: 0, end: 0, count: 0, total: 0 };
      const minVisible = Math.min(16, total);
      const count = Math.max(minVisible, Math.min(this.visibleCount, total));
      const maxOffset = Math.max(0, total - count);
      const offset = Math.max(0, Math.min(this.rightOffset, maxOffset));
      this.visibleCount = count;
      this.rightOffset = offset;
      const end = total - offset;
      const start = Math.max(0, end - count);
      return { start, end, count: end - start, total };
    }

    setData({ candles, ticker, orders, activeOrderSymbol, activePosition, config }) {
      const nextCandles = Array.isArray(candles) ? candles : [];
      const nextKey = config
        ? `${config.market || "spot"}:${config.symbol || ""}:${config.timeframe || ""}`
        : "";
      const prevLen = this.candles.length;
      const prevLastTs = prevLen ? Number(this.candles[prevLen - 1].ts) : 0;
      const newLastTs = nextCandles.length ? Number(nextCandles[nextCandles.length - 1].ts) : 0;

      this.ticker = ticker || {};
      this.orders = Array.isArray(orders) ? orders : [];
      this.activeOrderSymbol = activeOrderSymbol || "";
      this.activePosition = activePosition || null;
      this.config = config || {};

      if (nextKey !== this.viewKey) {
        this.viewKey = nextKey;
        this.candles = nextCandles;
        this.resetView();
        return;
      }

      if (prevLen > 0 && nextCandles.length > 0 && newLastTs > prevLastTs && this.rightOffset > 0) {
        const added = nextCandles.filter((bar) => Number(bar.ts) > prevLastTs).length;
        this.rightOffset += added;
      }
      this.candles = nextCandles;
      this.scheduleDraw();
    }

    updateLiveCandle(candle, ticker) {
      if (ticker) this.ticker = { ...this.ticker, ...ticker };
      if (candle && this.candles.length > 0) {
        const last = this.candles[this.candles.length - 1];
        if (Number(candle.ts) === Number(last.ts)) {
          this.candles[this.candles.length - 1] = candle;
        } else if (Number(candle.ts) > Number(last.ts)) {
          this.candles.push(candle);
          if (this.candles.length > this.maxCandles) {
            this.candles = this.candles.slice(-this.maxCandles);
          }
          if (this.rightOffset > 0) {
            this.rightOffset += 1;
          }
        }
      }
      this.scheduleDraw();
    }

    zoomIn() {
      const total = this.candles.length;
      if (!total) return;
      const minVisible = Math.min(16, total);
      this.visibleCount = Math.max(minVisible, Math.round(this.visibleCount * 0.78));
      this.scheduleDraw();
    }

    zoomOut() {
      const total = this.candles.length;
      if (!total) return;
      this.visibleCount = Math.min(total, Math.round(this.visibleCount * 1.28));
      this.scheduleDraw();
    }

    resetView() {
      const total = this.candles.length;
      this.visibleCount = Math.min(80, Math.max(16, total || 80));
      this.rightOffset = 0;
      this.hoverIndex = null;
      this.hoverX = null;
      this.hoverY = null;
      this.scheduleDraw();
    }

    scheduleDraw() {
      if (this.redrawPending) return;
      this.redrawPending = true;
      requestAnimationFrame(() => {
        this.redrawPending = false;
        this.draw();
      });
    }

    draw() {
      if (!this.candles.length) {
        this.emptyEl.classList.remove("hidden");
        const { ctx, width, height } = setupCanvas(this.canvas);
        ctx.clearRect(0, 0, width, height);
        if (this.onReadout) this.onReadout(null, 0, 0);
        return;
      }
      this.emptyEl.classList.add("hidden");

      const { ctx, width, height } = setupCanvas(this.canvas);
      ctx.fillStyle = THEME.bg;
      ctx.fillRect(0, 0, width, height);

      const pad = this.pad;
      const plotW = Math.max(100, width - pad.left - pad.right);
      const totalPlotH = Math.max(120, height - pad.top - pad.bottom);
      const priceH = Math.floor(totalPlotH * 0.78);
      const volGap = 12;
      const volTop = pad.top + priceH + volGap;
      const volH = Math.max(24, height - pad.bottom - volTop);

      const { start, end, count, total } = this.getVisibleRange();
      const visible = this.candles.slice(start, end);
      if (!visible.length) return;

      let minP = Infinity;
      let maxP = -Infinity;
      let maxVol = 0;
      for (const c of visible) {
        if (c.low < minP) minP = c.low;
        if (c.high > maxP) maxP = c.high;
        for (const k of ["ema200", "dc20_high", "dc20_low"]) {
          const v = c[k];
          if (v !== null && v !== undefined) {
            if (v < minP) minP = v;
            if (v > maxP) maxP = v;
          }
        }
        if (Number(c.volume || 0) > maxVol) maxVol = Number(c.volume || 0);
      }

      const lastBar = this.candles[this.candles.length - 1];
      const livePrice = Number(this.ticker?.last || lastBar.close || 0);
      const span = maxP - minP || Math.max(1e-6, maxP * 0.01);
      minP -= span * 0.07;
      maxP += span * 0.07;

      const yOf = (p) => pad.top + ((maxP - p) / (maxP - minP)) * priceH;
      const stepX = plotW / count;
      const xOf = (localIdx) => pad.left + (localIdx + 0.5) * stepX;

      const showDate = (visible[visible.length - 1].ts - visible[0].ts) > 36 * 3600 * 1000;

      // 网格与价格刻度
      ctx.font = "11px Consolas, monospace";
      ctx.lineWidth = 1;
      for (let r = 0; r <= 5; r++) {
        const val = minP + ((maxP - minP) * r) / 5;
        const y = Math.round(yOf(val)) + 0.5;
        ctx.strokeStyle = THEME.grid;
        ctx.beginPath();
        ctx.moveTo(pad.left, y);
        ctx.lineTo(width - pad.right, y);
        ctx.stroke();

        ctx.fillStyle = THEME.muted;
        ctx.fillText(fmtPrice(val), width - pad.right + 7, y + 4);
      }

      // 垂直时间网格与底部时间刻度
      const tickCount = Math.min(6, Math.max(2, Math.floor(plotW / 115)));
      let lastLabelRight = -Infinity;
      for (let t = 0; t < tickCount; t++) {
        const localIdx = Math.round((t / (tickCount - 1)) * (visible.length - 1));
        const x = Math.round(xOf(localIdx)) + 0.5;
        ctx.strokeStyle = THEME.grid;
        ctx.beginPath();
        ctx.moveTo(x, pad.top);
        ctx.lineTo(x, height - pad.bottom);
        ctx.stroke();

        const label = fmtTimeLabel(visible[localIdx].ts, showDate);
        const textW = ctx.measureText(label).width;
        const drawX = Math.max(pad.left, Math.min(width - pad.right - textW, x - textW / 2));
        if (drawX > lastLabelRight + 10) {
          ctx.fillStyle = THEME.muted;
          ctx.fillText(label, drawX, height - 8);
          lastLabelRight = drawX + textW;
        }
      }

      const sepY = pad.top + priceH + Math.floor(volGap / 2) + 0.5;
      ctx.strokeStyle = THEME.divider;
      ctx.beginPath();
      ctx.moveTo(pad.left, sepY);
      ctx.lineTo(width - pad.right, sepY);
      ctx.stroke();

      const axisX = Math.round(width - pad.right) + 0.5;
      ctx.strokeStyle = THEME.divider;
      ctx.beginPath();
      ctx.moveTo(axisX, 0);
      ctx.lineTo(axisX, height - pad.bottom);
      ctx.stroke();

      // 成交量柱
      const bodyW = Math.max(2, Math.min(18, stepX * 0.68));
      const volBase = volTop + volH;
      if (maxVol > 0) {
        for (let i = 0; i < visible.length; i++) {
          const c = visible[i];
          const x = xOf(i);
          const vH = Math.max(1, (Number(c.volume || 0) / maxVol) * volH);
          ctx.fillStyle = c.close >= c.open ? THEME.upVol : THEME.downVol;
          ctx.fillRect(x - bodyW / 2, volBase - vH, bodyW, vH);
        }
      }

      // 持仓参考线：入场价 / 动态止损 / 追踪激活价
      if (this.activePosition) {
        const refLines = [];
        const entry = Number(this.activePosition.entry_price || 0);
        const sl = Number(this.activePosition.stop_loss || 0);
        const act = Number(this.activePosition.trailing_activation || 0);
        if (entry > 0) refLines.push({ price: entry, label: `${this.activePosition.side === "SHORT" ? "空" : "多"}均价`, color: THEME.blue });
        if (sl > 0) refLines.push({ price: sl, label: "止损", color: THEME.down });
        if (act > 0) refLines.push({ price: act, label: "追踪激活", color: THEME.up });
        for (const ref of refLines) {
          if (ref.price < minP || ref.price > maxP) continue;
          const ry = Math.round(yOf(ref.price)) + 0.5;
          ctx.save();
          ctx.strokeStyle = ref.color;
          ctx.globalAlpha = 0.72;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(pad.left, ry);
          ctx.lineTo(width - pad.right, ry);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = ref.color;
          ctx.font = "10px Microsoft YaHei UI, sans-serif";
          ctx.fillText(ref.label, pad.left + 4, ry - 4);
        }
      }

      // 蜡烛图
      for (let i = 0; i < visible.length; i++) {
        const c = visible[i];
        const x = Math.round(xOf(i)) + 0.5;
        const isUp = c.close >= c.open;
        const color = isUp ? THEME.up : THEME.down;

        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = 1;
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

      // 叠加指标：EMA200、DC20、DC10
      const drawSeries = (key, color, lineWidth = 1.4, dash = []) => {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = lineWidth;
        if (dash.length) ctx.setLineDash(dash);
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < visible.length; i++) {
          const val = visible[i][key];
          if (val === null || val === undefined) continue;
          const x = xOf(i);
          const y = yOf(val);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
        ctx.restore();
      };
      drawSeries("ema200", THEME.gold, 1.7);
      drawSeries("dc20_high", THEME.blue, 1.2, [4, 3]);
      drawSeries("dc20_low", THEME.blue, 1.2, [4, 3]);
      drawSeries("dc10_high", THEME.dc10, 1.0, [2, 3]);
      drawSeries("dc10_low", THEME.dc10, 1.0, [2, 3]);

      // 成交标记（适配双向合约动作，忽略现货/永续与斜杠格式差异）
      if (this.activeOrderSymbol && this.orders.length) {
        const normOrderSym = (s) => String(s || "").replace(" (永续)", "").replace("/", "").toUpperCase();
        const matchRaw = normOrderSym(this.activeOrderSymbol);
        const barStepMs = visible.length >= 2 ? Math.abs(visible[1].ts - visible[0].ts) : 60000;
        const minTs = visible[0].ts - barStepMs;
        const maxTs = visible[visible.length - 1].ts + barStepMs;
        for (const o of this.orders) {
          if (normOrderSym(o.symbol) !== matchRaw) continue;
          const oms = new Date(o.created_at.replace(" ", "T")).getTime();
          if (Number.isNaN(oms) || oms < minTs || oms > maxTs) continue;
          let nearest = 0;
          let bestDiff = Infinity;
          for (let i = 0; i < visible.length; i++) {
            const diff = Math.abs(visible[i].ts - oms);
            if (diff < bestDiff) {
              bestDiff = diff;
              nearest = i;
            }
          }
          const cx = xOf(nearest);
          const bar = visible[nearest];
          const isBullMark = o.side === "OPEN_LONG" || o.side === "CLOSE_SHORT" || o.side === "PARTIAL_SHORT" || o.side === "BUY";
          ctx.beginPath();
          if (isBullMark) {
            const tipY = Math.min(pad.top + priceH - 10, yOf(bar.low) + 7);
            ctx.moveTo(cx, tipY);
            ctx.lineTo(cx - 5, tipY + 8);
            ctx.lineTo(cx + 5, tipY + 8);
            ctx.closePath();
            ctx.fillStyle = THEME.up;
          } else {
            const tipY = Math.max(pad.top + 10, yOf(bar.high) - 7);
            ctx.moveTo(cx, tipY);
            ctx.lineTo(cx - 5, tipY - 8);
            ctx.lineTo(cx + 5, tipY - 8);
            ctx.closePath();
            ctx.fillStyle = THEME.down;
          }
          ctx.fill();
          ctx.strokeStyle = THEME.bg;
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      }

      // 实时现价线与右轴标签
      if (livePrice >= minP && livePrice <= maxP) {
        const ly = Math.round(yOf(livePrice)) + 0.5;
        const liveColor = lastBar.close >= lastBar.open ? THEME.up : THEME.down;
        ctx.save();
        ctx.strokeStyle = liveColor;
        ctx.globalAlpha = 0.7;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(pad.left, ly);
        ctx.lineTo(width - pad.right, ly);
        ctx.stroke();
        ctx.restore();
        drawAxisTag(ctx, width - pad.right + 1, ly, pad.right - 2, fmtPrice(livePrice), liveColor, "#ffffff");
      }

      // 十字准星
      let readoutBar = lastBar;
      if (
        this.hoverIndex !== null &&
        this.hoverIndex >= start &&
        this.hoverIndex < end &&
        this.candles[this.hoverIndex]
      ) {
        const localIdx = this.hoverIndex - start;
        readoutBar = this.candles[this.hoverIndex];
        const hx = Math.round(xOf(localIdx)) + 0.5;
        const hy =
          this.hoverY !== null && this.hoverY >= pad.top && this.hoverY <= pad.top + priceH
            ? Math.round(this.hoverY) + 0.5
            : Math.round(yOf(readoutBar.close)) + 0.5;

        ctx.save();
        ctx.strokeStyle = "rgba(228, 232, 241, 0.35)";
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, pad.top);
        ctx.lineTo(hx, height - pad.bottom);
        ctx.moveTo(pad.left, hy);
        ctx.lineTo(width - pad.right, hy);
        ctx.stroke();
        ctx.restore();

        const cursorPrice = maxP - ((hy - pad.top) / priceH) * (maxP - minP);
        drawAxisTag(ctx, width - pad.right + 1, hy, pad.right - 2, fmtPrice(cursorPrice), THEME.hover, THEME.ink);

        const timeText = fmtTimeLabel(readoutBar.ts, true);
        ctx.font = "11px Consolas, monospace";
        const tw = ctx.measureText(timeText).width + 12;
        const tx = Math.max(pad.left, Math.min(width - pad.right - tw, hx - tw / 2));
        ctx.fillStyle = THEME.hover;
        ctx.fillRect(tx, height - pad.bottom + 2, tw, 18);
        ctx.fillStyle = THEME.ink;
        ctx.fillText(timeText, tx + 6, height - pad.bottom + 15);
      }

      if (this.onReadout) {
        this.onReadout(readoutBar, total, count);
      }
    }
  }

  function clearLineChart(canvasId, emptyId, message) {
    const canvas = document.getElementById(canvasId);
    const empty = document.getElementById(emptyId);
    if (empty) {
      if (message) empty.textContent = message;
      empty.classList.remove("hidden");
    }
    if (canvas) {
      const { ctx, width, height } = setupCanvas(canvas);
      ctx.clearRect(0, 0, width, height);
    }
  }

  function drawLineChart(canvasId, emptyId, points, lineColor, options = {}) {
    const canvas = document.getElementById(canvasId);
    const empty = document.getElementById(emptyId);
    if (!canvas || !empty) return;
    if (!points || points.length < 2) {
      empty.classList.remove("hidden");
      const { ctx, width, height } = setupCanvas(canvas);
      ctx.clearRect(0, 0, width, height);
      return;
    }
    empty.classList.add("hidden");

    const { ctx, width, height } = setupCanvas(canvas);
    ctx.fillStyle = THEME.panel;
    ctx.fillRect(0, 0, width, height);

    const pad = { top: 26, right: 86, bottom: 42, left: 16 };
    const plotW = Math.max(100, width - pad.left - pad.right);
    const plotH = Math.max(80, height - pad.top - pad.bottom);

    let minV = Infinity;
    let maxV = -Infinity;
    if (
      Number.isFinite(options.yMin) &&
      Number.isFinite(options.yMax) &&
      options.yMax > options.yMin
    ) {
      minV = options.yMin;
      maxV = options.yMax;
    } else {
      for (const p of points) {
        if (p.value < minV) minV = p.value;
        if (p.value > maxV) maxV = p.value;
      }
      const span = maxV - minV || 1;
      minV -= span * 0.08;
      maxV += span * 0.08;
    }

    const allTimes = Array.isArray(options.allTimes) && options.allTimes.length
      ? options.allTimes
      : points.map((p) => p.time);
    const totalCount = Math.max(points.length, allTimes.length, Number(options.totalCount) || 0);
    const yOf = (v) => pad.top + ((maxV - v) / (maxV - minV)) * plotH;
    const xOf = (i) => pad.left + (i / Math.max(1, totalCount - 1)) * plotW;

    const firstRaw = String(allTimes[0] || points[0].time || "");
    const lastRaw = String(options.endLabel || allTimes[allTimes.length - 1] || points[points.length - 1].time || "");
    const showYear = (
      firstRaw.length >= 16 &&
      lastRaw.length >= 16 &&
      firstRaw[4] === "-" &&
      lastRaw[4] === "-" &&
      firstRaw.slice(0, 4) !== lastRaw.slice(0, 4)
    );

    ctx.strokeStyle = THEME.grid;
    ctx.fillStyle = THEME.muted;
    ctx.font = "11px Consolas, monospace";
    ctx.lineWidth = 1;
    ctx.textAlign = "left";

    // 水平网格与纵轴刻度
    for (let r = 0; r <= 4; r++) {
      const val = minV + ((maxV - minV) * r) / 4;
      const y = Math.round(yOf(val)) + 0.5;
      ctx.strokeStyle = THEME.grid;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(width - pad.right, y);
      ctx.stroke();
      ctx.fillStyle = THEME.muted;
      ctx.fillText(val.toFixed(2), width - pad.right + 7, y + 4);
    }

    // 坐标轴基线
    const axisX = Math.round(width - pad.right) + 0.5;
    const axisY = Math.round(pad.top + plotH) + 0.5;
    ctx.strokeStyle = THEME.divider;
    ctx.beginPath();
    ctx.moveTo(axisX, pad.top);
    ctx.lineTo(axisX, axisY);
    ctx.moveTo(pad.left, axisY);
    ctx.lineTo(axisX, axisY);
    ctx.stroke();

    // 纵轴单位
    const yUnit = options.yUnit || "净值 (USDT)";
    ctx.fillStyle = THEME.muted;
    ctx.font = "11px Microsoft YaHei UI, sans-serif";
    ctx.textAlign = "right";
    ctx.fillText(yUnit, width - 6, 14);
    ctx.textAlign = "left";

    // 横轴均匀时间刻度（首尾必显且不裁切）
    ctx.font = "11px Consolas, monospace";
    const firstLabel = formatLineTimeLabel(firstRaw, showYear);
    const lastLabel = formatLineTimeLabel(lastRaw, showYear);
    const sampleW = Math.max(ctx.measureText(firstLabel).width, ctx.measureText(lastLabel).width, 68);
    const maxTicks = Math.max(2, Math.min(7, Math.floor(plotW / (sampleW + 28)) + 1));
    const tickY = axisY + 15;

    const firstW = ctx.measureText(firstLabel).width;
    const lastW = ctx.measureText(lastLabel).width;
    const lastDrawX = Math.max(pad.left, width - pad.right - lastW);

    ctx.strokeStyle = THEME.divider;
    ctx.beginPath();
    ctx.moveTo(Math.round(xOf(0)) + 0.5, axisY);
    ctx.lineTo(Math.round(xOf(0)) + 0.5, axisY + 4);
    ctx.moveTo(axisX, axisY);
    ctx.lineTo(axisX, axisY + 4);
    ctx.stroke();

    ctx.fillStyle = THEME.muted;
    ctx.fillText(firstLabel, pad.left, tickY);
    let prevRight = pad.left + firstW;

    for (let t = 1; t < maxTicks - 1; t++) {
      const idx = Math.round((t / (maxTicks - 1)) * (totalCount - 1));
      const raw = allTimes[Math.min(idx, allTimes.length - 1)] || "";
      const label = formatLineTimeLabel(raw, showYear);
      const tw = ctx.measureText(label).width;
      const cx = xOf(idx);
      const drawX = cx - tw / 2;
      if (drawX <= prevRight + 12 || drawX + tw >= lastDrawX - 12) continue;

      const gx = Math.round(cx) + 0.5;
      ctx.strokeStyle = THEME.grid;
      ctx.beginPath();
      ctx.moveTo(gx, pad.top);
      ctx.lineTo(gx, axisY);
      ctx.stroke();

      ctx.strokeStyle = THEME.divider;
      ctx.beginPath();
      ctx.moveTo(gx, axisY);
      ctx.lineTo(gx, axisY + 4);
      ctx.stroke();

      ctx.fillStyle = THEME.muted;
      ctx.fillText(label, drawX, tickY);
      prevRight = drawX + tw;
    }

    if (lastDrawX > prevRight + 8) {
      ctx.fillStyle = THEME.muted;
      ctx.fillText(lastLabel, lastDrawX, tickY);
    }

    // 横轴单位
    const xUnit = options.xUnit || (showYear ? "时间 (年-月-日 时:分)" : "时间 (月-日 时:分)");
    ctx.fillStyle = THEME.muted;
    ctx.font = "11px Microsoft YaHei UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(xUnit, pad.left + plotW / 2, height - 6);
    ctx.textAlign = "left";

    const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
    grad.addColorStop(0, `${lineColor}33`);
    grad.addColorStop(1, `${lineColor}00`);
    ctx.beginPath();
    points.forEach((p, idx) => {
      const x = xOf(idx);
      const y = yOf(p.value);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.lineTo(xOf(points.length - 1), pad.top + plotH);
    ctx.lineTo(xOf(0), pad.top + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    points.forEach((p, idx) => {
      const x = xOf(idx);
      const y = yOf(p.value);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    if (options.showHeadDot) {
      const lastIdx = points.length - 1;
      const lastPt = points[lastIdx];
      const hx = xOf(lastIdx);
      const hy = yOf(lastPt.value);
      ctx.beginPath();
      ctx.arc(hx, hy, 6, 0, Math.PI * 2);
      ctx.fillStyle = `${lineColor}44`;
      ctx.fill();
      ctx.beginPath();
      ctx.arc(hx, hy, 3, 0, Math.PI * 2);
      ctx.fillStyle = lineColor;
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1;
      ctx.stroke();
      drawAxisTag(ctx, width - pad.right + 1, hy, pad.right - 2, lastPt.value.toFixed(2), lineColor, "#ffffff");
    }
  }

  window.BotCharts = {
    KlineChart,
    drawLineChart,
    clearLineChart,
    fmtPrice,
    fmtVol,
    fmtTimeLabel,
  };
})();
