# 前端全局审查报告（FRONTEND_GLOBAL_AUDIT）

> **审查范围**：`frontend/src/**` 全量 52 个源码文件、`frontend/vite.config.ts` / `package.json` / `tsconfig*.json`，并交叉核对 `backend/src/binance_bot/gateway/{rest_routes.py,ws_hub.py,app.py,backtest_worker.py}`、`config/schemas.py`、`data/repository.py` 及 `docs/前端方案.md`。  
> **审查模式**：纯取证与审查，未修改任何业务代码。  
> **审查日期**：2026-12-25

---

## 一、执行摘要

### 1.1 静态与构建门禁结果

| 门禁命令 | 退出码 | 关键结果 |
| --- | :---: | --- |
| `npx tsc --noEmit` | `0` | **假通过**：根目录 `tsconfig.json` 为 `"files": []` 的 Project References 配置，单独执行 `tsc --noEmit` 不会检查 `src/`。 |
| `npx tsc -b --noEmit` | `2` | **失败**：`src/pages/BacktestPage.tsx(387,9): error TS2345: Argument of type 'KLineInterval' is not assignable to parameter of type '"15m" \| "1h" \| "4h" \| "1d"'. Type '"1m"' is not assignable to type '"15m" \| "1h" \| "4h" \| "1d"'.` |
| `npm run build`（`tsc -b && vite build`） | `2` | **失败**：阻断于上述 `BacktestPage.tsx:387` 类型错误。 |
| `npx vite build`（仅用于采集产物体积） | `0` | 存在 2 条构建警告：① `Circular chunk: react-vendor -> table-vendor -> react-vendor`；② `Some chunks are larger than 500 kB after minification`。 |
| Lint 检查 | N/A | `package.json` **未配置**任何 lint / format 脚本（无 ESLint / Biome / Prettier），但源码中残留 5 处 `// eslint-disable-next-line react-hooks/exhaustive-deps`。 |

**主要构建产物（Chunk）体积分布（`npx vite build` 实测）**：

| Chunk | 原始体积 | Gzip 体积 | 诊断 |
| --- | ---: | ---: | --- |
| `dist/assets/charts-echarts-CbfRQrps.js` | **1,037.06 kB** | 343.62 kB | `BacktestCharts.tsx:2` 全量 `import * as echarts from "echarts"` |
| `dist/assets/index-CsGRaP56.js` | **733.52 kB** | 235.30 kB | `TerminalPage` 同步引入 + `mockData.ts` 被 `endpoints.ts` / `useWatchlistStore.ts` 静态打入主包 |
| `dist/assets/charts-lwc-BFwAyOhO.js` | 187.26 kB | 60.56 kB | Lightweight Charts v5 主体（合理） |
| `dist/assets/table-vendor-dlCGQLIV.js` | 146.14 kB | 41.55 kB | 与 `react-vendor` 存在循环分包警告 |
| `dist/assets/date-picker-BVqVWUlp.js` | 110.33 kB | 30.87 kB | `react-day-picker` v10 + `date-fns` 体积偏大 |
| `dist/assets/BacktestPage-CyL38ofk.js` | 54.20 kB | 16.60 kB | 已做路由懒加载 |
| `dist/assets/react-vendor-BYPb-tMx.js` | 44.53 kB | 15.90 kB | 仅含 react / react-dom / react-router-dom |
| `dist/assets/SettingsPage-B0f3hdez.js` | 30.12 kB | 9.21 kB | 已做路由懒加载 |
| `dist/assets/RecordsPage-C-uMDDYF.js` | 19.50 kB | 5.62 kB | 已做路由懒加载 |
| 字体文件（`inter` + `jetbrains-mono` woff2 × 10） | **278.57 kB** | — | 包含当前 `zh-CN` 终端未使用的 `vietnamese`、`greek`、`greek-ext`、`cyrillic`、`cyrillic-ext` 子集 |
| `dist/assets/index-DwSSoJxb.css` | 39.86 kB | 10.21 kB | 合理 |

### 1.2 全量静态代码扫描结果

| 扫描项 | 命中情况 | 说明 |
| --- | --- | --- |
| `<select>` / `type="date"` / `type="range"` / `type="number"` | `0` | 已全部替换为 Radix Select / DatePicker / Slider / `NumberInput`（`type="text"`，免疫滚轮误改）。 |
| 原生 `<input type="checkbox">` | **`1`** | `TerminalPage.tsx:1141-1145`「设置止盈 / 止损 (TP/SL)」残留浏览器原生复选框。 |
| 裸 `<input>`（未走 `Input` 封装） | `1` | `SymbolPickerModal.tsx:690`（搜索框，视觉可接受但未复用组件）。 |
| `window.alert` / `confirm` / `prompt` | `0` | 无原生系统弹窗。 |
| TypeScript `any` / `@ts-ignore` / `@ts-expect-error` | `0` | 类型严格度较高（仅字符串字面量命中 `"any"`）。 |
| `eslint-disable` 注释 | `5` | `KLineChart.tsx:216,353,456`、`SyncedEquityChart.tsx:322,337`。 |
| `console.*` / `dangerouslySetInnerHTML` / `eval` | `0` | 无调试残留；但 `BacktestCharts.tsx:252` ECharts tooltip HTML 字符串未转义动态字段。 |
| 整个 Store 订阅 `useXxxStore()` | `0` | 全站已采用 selector 订阅。 |
| 未使用依赖 | `1` | `@radix-ui/react-tooltip`（`frontend/package.json:21`）在 `src/` 内零引用。 |
| 疑似未清理定时器/监听 | 需修 3 处 | `AppShell.tsx:135`（卸载未调 `wsClient.stop()` / StrictMode 重复订阅）；`SymbolPickerModal.tsx:998,1245`（拖拽缺 `onDragEnd`）；`KLineChart.tsx` / `SyncedEquityChart.tsx` / `BacktestCharts.tsx` 均已正确 `.remove()` / `.dispose()` / `.disconnect()`。 |
| 硬编码 Hex 色值 | **70+ 处** | 混用两代暗色色板（如 `#1C222B` / `#242B35` / `#2F3948` 与 `index.css` 的 `#1a202a` / `#2a3340` / `#3a4658`）。 |
| 超大源码文件（> 400 行） | **8 个** | `BacktestPage.tsx` (1648)、`TerminalPage.tsx` (1598)、`SymbolPickerModal.tsx` (1335)、`SettingsPage.tsx` (1309)、`RecordsPage.tsx` (967)、`mockData.ts` (830)、`KLineChart.tsx` (468)、`useWatchlistStore.ts` (437)。 |

### 1.3 实机浏览器验收结果（`http://127.0.0.1:5173`）

- **Console 报错统计**：内置浏览器 HUD 全程 **0 条 Console Error / 未捕获异常**（注：内置 WebView 沙箱无法挂接 `page.on('console')`，因此无法枚举非错误级别的 `console.warn` / `console.info`）。
- **Network 异常请求（后端离线首屏阶段）**：未启动本地 `127.0.0.1:8000` 后端时，Vite 代理对 `/api/v1/{watchlist,trading/snapshot,system/health,settings,market/klines,market/symbols}` 返回 **12 次 `500 Internal Server Error`**（`text/plain`，Dev StrictMode 双发 × 6 接口）；切至 Mock 模式后无新增 API 请求失败。
- **视口外层溢出检查**：
  - `1440×900`：`/terminal`、`/backtest`、`/records`、`/settings` 的 `html / body / #root` 均精确为 `1440×900`，**无外层滚动条**。
  - `1920×1080`：4 个页面均精确为 `1920×1080`，**无外层滚动条**。
- **虚拟滚动验证（`/records` → `成交明细`，共 5,200 条）**：单页 500 条启用 `@tanstack/react-virtual`；初始渲染 DOM **`30` 个 `tbody tr`**（29 条数据行 + 占位行），容器内下滚 `+2400px` 后为 **`44` 个 `tbody tr`**（42 条数据行 + 上下占位行），虚拟滚动真实生效。
- **关键实测截图证据**：
  - `C:\Users\ascrm\.gemini\antigravity\brain\4f79aaac-1554-434f-ac78-696d3bd14556\browser_sandbox\screenshots\step_14_shot_1_terminal_indicators_macd_1440x900.png`（盘面窄分屏表头折行、`操作` 列裁切、顶部行情条溢出、`MACD` 副图）
  - `C:\Users\ascrm\.gemini\antigravity\brain\4f79aaac-1554-434f-ac78-696d3bd14556\browser_sandbox\screenshots\step_23_shot_1_records_1440x900.png`（账本 `1440×900`、千分位缺失、精度与单位差异）
  - `C:\Users\ascrm\.gemini\antigravity\brain\4f79aaac-1554-434f-ac78-696d3bd14556\browser_sandbox\screenshots\step_31_shot_1_backtest_results_1440x900.png`（回测结果页：重播按钮压住 Y 轴、双轴标签重叠、UTC 与 UTC+8 混显、Toast 遮挡成交表）
  - `C:\Users\ascrm\.gemini\antigravity\brain\4f79aaac-1554-434f-ac78-696d3bd14556\browser_sandbox\screenshots\step_45_shot_1_backtest_dur_scrolled_hover.png`（持仓时长 tooltip 裸枚举 `CLOSE_SHORT`、重播按钮遮挡 `570.0 U`、`回撤% -0.7%` 叠压 `U` 后缀）
  - `C:\Users\ascrm\.gemini\antigravity\brain\4f79aaac-1554-434f-ac78-696d3bd14556\browser_sandbox\screenshots\step_52_shot_1_terminal_disconnected_1440x900.png`（模拟断线锁单、原生 checkbox、禁用按钮低对比度、Mock 断线误报「自动重连…」）
  - `C:\Users\ascrm\.gemini\antigravity\brain\3cce0717-1431-480c-ace1-94eef723e861\browser_evidence\4f79aaac-1554-434f-ac78-696d3bd14556\final_step_63.png`（`/settings` `1920×1080` 大面积右侧留白）

### 1.4 六大核心维度健康度简评

| 维度 | 等级 | 关键判断依据 |
| --- | :---: | --- |
| 1. 全局一致性（文案/视觉/口径/契约） | **D（较差）** | 存在 S2 回测历史真实契约错配；同屏混用 UTC 与 UTC+8；多处裸英文枚举；两代暗色色板并存；全站无千分位且金额/成交量/费率单位不统一。 |
| 2. 性能、高频渲染与内存安全 | **C+（中等偏下）** | 高频 Tick 直通 `.update()` 与 100ms 缓冲方向正确，但主包 733 kB + ECharts 1,037 kB 过大且存在循环分包；`KLineChart` 切指标全量重建并重置副图；`wsClient` 模式切换漏清缓冲。 |
| 3. 交易专业度、容错与风控防线 | **D+（有风险）** | 断线锁开仓与 `NumberInput` 防滚轮已到位，但「反手」非原子无胖手指校验、SL/TP 缺方向校验与 `Decimal` 解析、未校验 `max_single_order_usdt`、`http.ts` 吞没 422/502 真实错误。 |
| 4. UI 布局与交互体验细节 | **C（一般）** | 四页均无外层滚动条，但 `SyncedEquityChart` 重播按钮压 Y 轴刻度、双轴标签互相覆盖、盘面窄分屏裁切 `操作` 列、原生 checkbox 突兀、弹窗提交中可关闭。 |
| 5. 代码架构与可维护性 | **D+（偏臃肿）** | 5 个页面/组件文件高达 967–1,648 行；无 lint 门禁；`mockData` 静态打入生产主包；多处 Mock/Real 行为不一致。 |
| 6. 构建工程化 | **F（阻断）** | `npm run build` / `tsc -b --noEmit` 当前**无法通过**（`BacktestPage.tsx:387`）；`tsc --noEmit` 无法覆盖 Project References 造成误绿。 |

---

## 二、分级问题清单

### P0（阻断 / 严重缺陷）

#### `[P0-01]` `npm run build` 与 `tsc -b --noEmit` 编译失败
- **位置**：`frontend/src/pages/BacktestPage.tsx:387`（以及 `frontend/tsconfig.json`）
- **实测现象与风险**：执行 `npm run build`（`tsc -b && vite build`）退出码 `2`，报错：`src/pages/BacktestPage.tsx(387,9): error TS2345: Argument of type 'KLineInterval' is not assignable to parameter of type '"15m" | "1h" | "4h" | "1d"'. Type '"1m"' is not assignable to type '"15m" | "1h" | "4h" | "1d"'.`。同时 `s1TimeframeOptions`（`BacktestPage.tsx:339`）类型为 `KLineInterval[]`，而表单 Zod schema `timeframe` 仅允许 `"15m" | "1h" | "4h" | "1d"`；且直接运行 `npx tsc --noEmit` 因 `tsconfig.json` 配置 `"files": []` 返回 `0`，极易掩盖 CI/人工自检中的编译阻断。
- **具体修改方案**：
  1. 将 `BacktestPage.tsx:339` 定义局部类型 `type S1Timeframe = "15m" | "1h" | "4h" | "1d";`，并将 `s1TimeframeOptions` 收窄为 `useMemo<S1Timeframe[]>(...)`（`allowed` 数组与过滤谓词同步使用类型守卫 `(opt): opt is S1Timeframe => allowed.includes(opt as S1Timeframe)`）。
  2. 在 `package.json` 文档/检查流程中统一使用 `npm run typecheck`（`tsc -b --noEmit`）。

#### `[P0-02]` 策略二（S2）回测历史前后端契约严重错配
- **位置**：`backend/src/binance_bot/gateway/backtest_worker.py:415-420` vs `frontend/src/components/backtest/BacktestHistoryDrawer.tsx:13,84,232`、`frontend/src/pages/BacktestPage.tsx:677,1214`、`frontend/src/components/backtest/strategyMeta.ts:25-28`
- **实测现象与风险**：真实后端执行 S2 回测落库时，`strategy` 字段被改写为 `"s2_both"` / `"s2a_squeeze_long"` / `"s2b_exhaustion_short"`；而前端全部只识别 `"s2_oi_funding"`：
  1. 在 `BacktestHistoryDrawer` 选择「资金异动」筛选时，**所有真实 S2 历史记录全部被过滤消失**；
  2. 列表标题与结果顶栏把真实 S2 记录渲染为裸 ID（`s2_both`、`s2a_squeeze_long`）；
  3. 点击「回填参数」时，`item.strategy === "s2_oi_funding" ? "s2_oi_funding" : "s1_donchian"` 会**把真实 S2 历史记录静默回填为策略一 `s1_donchian`**，导致用户直接跑错策略。
- **具体修改方案**：
  1. 抽离 `normalizeBacktestStrategyId(raw)` 与 `strategyDisplayName(raw)` 统一映射 `"s2_oi_funding"` / `"s2_both"` / `"s2a_squeeze_long"` / `"s2b_exhaustion_short"`；
  2. 在 `handlePrefillConfig` 中根据 `s2a_squeeze_long` / `s2b_exhaustion_short` / `s2_both` 准确还原 `strategy: "s2_oi_funding"` 及 `enable2a` / `enable2b` 开关；
  3. 同步修正 `BacktestHistoryDrawer` 筛选逻辑（也可长期在后端保留原始 `strategy` 与子策略字段）。

#### `[P0-03]` 盘面「一键反手」为非原子双请求且跳过风控确认
- **位置**：`frontend/src/pages/TerminalPage.tsx:1405-1416`
- **实测现象与风险**：点击「反手」后前端串行调用 `await closePosition(...)` → `await placeOrder(...)`。若平仓成功但开仓失败（保证金不足、限频、网络抖动或交易所拒单），用户原仓位已被平掉且无任何状态补偿或明确引导；同时硬编码 `market: "futures"`、每次使用随机 `makeClientOrderId()` 且**绕过了 `fatFingerUsd` 与 `max_single_order_usdt` 校验**。
- **具体修改方案**：
  1. 最优解是由后端提供原子/受控的 `/api/v1/trading/positions/reverse` 接口（携带单一幂等 `clientOrderId`）；
  2. 若短期维持前端编排，至少在弹窗中展示反手名义额与 `fatFingerUsd` 告警、锁定提交期间关闭弹窗，并在「平仓成功但开仓失败」分支明确提示「原仓位已平，反向开仓未成功，请立即核对当前持仓」，避免用户误以为仍在原仓或已反手成功。

#### `[P0-04]` 下单与修改止盈/止损缺失方向合法性校验、单笔名义上限校验与精确解析
- **位置**：`frontend/src/pages/TerminalPage.tsx:990-1050, 1362-1391`
- **实测现象与风险**：
  1. **止盈止损方向无校验**：`OrderEntryPane` 与 `handleSaveProtection` 均未校验多单 `slPrice < 参考价 < tpPrice`、空单 `tpPrice < 参考价 < slPrice`。实盘/测试网若误填反向价格，可能导致条件单提交即刻市价触发亏损平仓。
  2. **裸浮点解析**：`handleSaveProtection`（`TerminalPage.tsx:1366-1367`）使用 `Number(rawSl)` / `Number(rawTp)` 而非 `toDec()`。
  3. **未接入 `max_single_order_usdt`**：`settingsQuery.data?.config.max_single_order_usdt` 在下单表单中完全未校验，用户可能填写远超风控红线的下单量直达后端。
- **具体修改方案**：
  1. 在 `orderSchema` 与 `handleSaveProtection` 中统一使用 `toDec()` 并校验 TP/SL 相对开仓/标记价方向；
  2. 从 `settingsQuery` 读取 `max_single_order_usdt`，在提交前给出即时红字拦截与提示；
  3. 下单前检查 `estMargin > availableBalance` 并给出保证金不足拦截。

#### `[P0-05]` `http.ts` 吞没非 JSON 代理错误与 FastAPI 422 校验详情
- **位置**：`frontend/src/api/http.ts:38-57`（实机触发：后端离线首屏返回 12 次 `500 text/plain`）
- **实测现象与风险**：
  1. 当 Vite 代理或 Nginx 返回非 JSON 错误页（如 `500` / `502` / `504` 纯文本或 HTML）时，`JSON.parse(text)` 抛出 `SyntaxError`，被 `catch` 吞掉并伪装成 `status: 0, code: "NETWORK_ERROR"`，丢失真实 HTTP 状态码与原因。
  2. FastAPI Pydantic 参数校验失败（HTTP `422`）返回 `{ detail: [{ loc, msg, type }] }`（无 `code` / `message`，且 `detail` 为数组），代码直接强转 `json.detail as Record<string, unknown>` 并回退为 `"Unprocessable Entity"`，用户完全看不到哪个字段非法。
- **具体修改方案**：
  1. `JSON.parse` 独立 `try/catch`，非 JSON 时保留 `resp.status` 并截取前 200 字符纯文本作为错误消息；
  2. 兼容 FastAPI 数组型 `detail`：提取首个 `{ loc, msg }` 拼装为可读中文/字段报错，保留 `status: 422`。

#### `[P0-06]` `wsClient` 切换模式漏清高频缓冲，且静默超时判定过于激进
- **位置**：`frontend/src/services/wsClient.ts:27-28, 54-62, 229, 239-247, 255`
- **实测现象与风险**：
  1. `stop()` / `reconnectNow()` 清除了 `flushTimer`，但**未清空 `pendingTickers` 与 `pendingSnapshot`**。当用户在 Mock 与真实后端之间切换时，`switchMockMode` 先执行 `clearTickers()`，100ms 后新一轮 `flushTimer` 会将切换前残留的 Mock Ticker/Snapshot 重新写回真实 Store，造成假行情/假持仓闪现。
  2. `startStaleWatcher` 只要 `Date.now() - lastMessageTs > 3500` 就直接将 `wsStatus` 置为 `STALE` 并锁定下单按钮（而心跳间隔是 2s）；浏览器后台标签页定时器节流或单次 1.6s 主线程抖动即可误触发「行情超时」锁仓告警。
  3. `handleMessage` 中 `PONG` 未校验 `msg.ts` 是否为客户端发出时间戳；若 `msg.ts` 为 `0` 或缺失，`Number(msg.ts || Date.now())` 会掩盖异常并伪造 `0ms` 延迟。
- **具体修改方案**：
  1. 在 `stop()` 中重置 `this.pendingTickers = {}`、`this.pendingSnapshot = null`、`this.lastMessageTs = 0`；
  2. 将 `STALE` 阈值放宽到合理心跳倍数（如 `6500ms`，约 3 个心跳周期）并监听 `document.visibilitychange` 在页面切回前台时立即补发 `PING` 并刷新 `lastMessageTs`；
  3. 仅在 `typeof msg.ts === "number" && msg.ts > 0` 时更新 `latencyMs`。

#### `[P0-07]` Mock API 层将 Zustand Action 函数展开进快照，且平仓/下单逻辑失真
- **位置**：`frontend/src/api/endpoints.ts:139-249`、`frontend/src/api/mock/mockWsEngine.ts:20, 97, 122, 133, 146`
- **实测现象与风险**：
  1. `cancelOrder`、`cancelAllOrders`、`closePosition`、`updatePositionProtection` 均执行 `tr.applySnapshot({ ...tr, ... })`，将整个 Zustand store（含 `applySnapshot`、`appendLog` 等方法及 `logs` 数组）混入 `TradingSnapshot` 契约对象，且硬编码 `activeMarket: "futures"`。
  2. Mock `closePosition`（`endpoints.ts:198`）仅按 `p.symbol !== req.symbol` 过滤，**忽略 `req.side`**（双向持仓模式下会同时误平多空双边）。
  3. Mock `placeOrder`（`endpoints.ts:139-149`）返回 `status: "FILLED"` 并写日志，但完全不更新持仓/挂单/余额。
  4. `MockWsEngine.barCache`（`mockWsEngine.ts:20, 61, 122`）键为 `${symbol}:${interval}`，缺少 `market`，导致现货与永续同名币种 K 线相互覆盖；`prev + move` 使用裸浮点加法（与第 130 行注释「全程使用 decimal.js」不符）；且 `mockDisconnectMode` 从 `DISCONNECTED` 切回 `ONLINE` 时不触发 `ws:reconnected` 快照对齐。
- **具体修改方案**：构造显式纯数据 `TradingSnapshot`（抽取 `pickSnapshotFromStore(tr)` 辅助函数）；`closePosition` 按 `symbol + side` 精确匹配；`barCache` key 改为 `${market}:${symbol}:${interval}`；模拟断线恢复时触发 `eventBus.emit("ws:reconnected", ...)`。

---

### P1（高影响问题）

#### `[P1-01]` 全站严重时区混乱：图表 UTC、表格/日志本地 UTC+8、筛选器混用
- **位置**：`frontend/src/components/charts/KLineChart.tsx:114-144`、`frontend/src/components/charts/SyncedEquityChart.tsx:209-243`、`frontend/src/utils/format.ts:62-75`、`frontend/src/pages/RecordsPage.tsx:59, 65`、`frontend/src/pages/BacktestPage.tsx:594`
- **实测现象与风险**：
  - 实测 `/terminal`（`15m` / `1h`）：K 线 X 轴默认按 **UTC** 显示（如最新 1h 棒显示 `25 12月 '26 06:00`），而同屏「策略日志」与「当前委托」使用 `formatTime`（浏览器本地 **UTC+8**，显示 `12-25 15:16:52`）。
  - 实测 `/backtest`（截图 `step_31`、`step_45`）：顶栏显示 `2026-11-17 08:00 ~ 2026-12-25 15:00`（本地时间），成交明细首行 `12-25 08:00:00`（本地时间），紧挨着的 K 线与净值图 X 轴却显示 `25日 06:00`（UTC）。
  - `/records` 中 `today` 快捷筛选用 `Date.UTC(...)`（UTC），`custom` 自定义日期却用 `new Date("${customStart}T00:00:00")`（本地时间），`7d`/`30d` 用滚动 `Date.now()`；而 `/backtest` 自定义日期又用 `T00:00:00Z`（UTC）。同一指标跨页/跨入口差 8 小时，极易导致对账错位。
- **具体修改方案**：全站统一时间口径（推荐中文终端统一 **UTC+8 / 浏览器本地时间**，或在图表右上角明确标注时区）：为 `KLineChart` 与 `SyncedEquityChart` 配置 `localization.timeFormatter` 与 `timeScale.tickMarkFormatter`；将 `RecordsPage` 的 `today` 与 `BacktestPage` 的 `custom` 统一为相同基准并在 `DateRangePicker` 文案中一致标注。

#### `[P1-02]` `SyncedEquityChart`「重播」按钮遮挡右侧 Y 轴刻度且双轴标签叠压
- **位置**：`frontend/src/components/charts/SyncedEquityChart.tsx:251-294, 361-389`（实测截图 `step_31`、`step_45`）
- **实测现象与风险**：
  1. 「重播」按钮固定在 `absolute right-2.5 top-1.5 z-10`，恰好覆盖右侧价格轴顶部刻度（`1440×900` 实测直接盖住 `580.0 U` / `570.0 U`；`1920×1080` 仍重叠）。
  2. `equitySeries` 与 `benchSeries` 的 `lastValueVisible` 与 `title` 标签紧贴叠加（`策略净值 568.1 U` 与 `买入持有 560.6 U` 相互挤压），底部 `ddSeries` 的 `回撤% -0.7%` 压住主轴刻度后缀（视觉呈现 `回撤% -0.7% U`）。
- **具体修改方案**：
  1. 将「重播 / 跳过」按钮移至 `BacktestPage` 双图卡片头栏（`指标` / `重置双图视角` 旁），彻底避开价格轴区域；
  2. 关闭 `benchSeries` 冗余轴标签（仅保留图例），增大 `dd` 副尺度与主尺度的 `scaleMargins` 间距，并将回撤图移至 Lightweight Charts v5 独立 `pane`（参考 `KLineChart` MACD 方案）以根治标签重叠。

#### `[P1-03]` 残留原生 HTML 复选框控件
- **位置**：`frontend/src/pages/TerminalPage.tsx:1141-1145`（实测截图 `step_52`）
- **实测现象与风险**：「设置止盈 / 止损 (TP/SL)」仍使用 `<input type="checkbox" className="h-3.5 w-3.5 accent-[#2962FF]" />`，在暗色面板上呈现刺眼的系统默认浅灰边框，与全站 Radix 控件风格割裂。
- **具体修改方案**：复用项目已有 `@/components/ui/switch`（或封装统一暗色 Radix Checkbox 组件）。

#### `[P1-04]` 多处直接渲染裸英文枚举与状态色/文案不一致
- **位置**：
  - `frontend/src/pages/TerminalPage.tsx:466, 701, 707`：挂单价格线 `title: 挂单 ${od.side}`、挂单表直接渲染 `LIMIT` / `LONG`。
  - `frontend/src/components/charts/BacktestCharts.tsx:252`（实测截图 `step_45`）：散点图 tooltip 显示 **`方向: CLOSE_SHORT`**，且未对动态字符串做 HTML 转义（潜在 XSS 风险）。
  - `frontend/src/pages/RecordsPage.tsx:493, 514`（实测确认）：资金划转表显示裸 `INITIAL` / `COMPLETED`，且 `status` 徽章硬编码 `variant="up"`（若后端返回 `FAILED` / `PENDING` 也会显示绿色）。
  - `frontend/src/pages/RecordsPage.tsx:310`：成交角色显示裸 `MAKER` / `TAKER`。
  - `frontend/src/components/layout/AppShell.tsx:205-209` vs `KillSwitchModal.tsx:66` vs `SettingsPage.tsx:686-688`：环境标识侧栏显示 `SIM` / `TEST` / `LIVE`，弹窗显示 `PAPER` / `TESTNET` / `LIVE`，设置页显示 `PAPER（本地模拟盘）` 等。
  - `frontend/src/utils/format.ts:144-146` 与 `KLineChart.tsx:373-376`：`PARTIAL_LONG`/`PARTIAL_SHORT` 统一塌缩为「分批平仓 / 分批」，`CLOSE_LONG`/`CLOSE_SHORT` 在图表上均显示「平仓」，丢失多空方向信息。
- **具体修改方案**：集中维护 `formatOrderType`、`formatTransferType`、`formatTransferStatus`（含徽章 variant 映射）、`formatTradingMode`、`formatOrderSide`（区分「平多/平空/分批平多/分批平空」），并在 `BacktestCharts` tooltip 中使用格式化文案及 HTML 转义。

#### `[P1-05]` 数值口径、千分位、单位、正负号与小数精度跨页不一致
- **位置**：`frontend/src/utils/format.ts:3-60`、`frontend/src/pages/RecordsPage.tsx:220-222, 292, 369, 608-634`、`frontend/src/components/charts/SyncedEquityChart.tsx:255, 269`、`frontend/src/pages/BacktestPage.tsx:511, 1408, 1433`、`frontend/src/pages/SettingsPage.tsx:1153, 1182, 1202`、`frontend/src/components/market/SymbolPickerModal.tsx:194`
- **实测现象与风险**：
  1. **全站缺失千分位分隔符**（`92641.96`、`33458.90`），大额价格与资金可读性弱。
  2. **零值符号与颜色矛盾**：`formatSignedUsdt(0)` → `"+0.00"`、`formatPct(0)` → `"+0.00%"`，而 `pnlColorClass(0)` 返回中性灰 `text-muted`。
  3. **超低价币种精度丢失**：`formatPrice(0.0000198)`（`PEPE`）与 `formatPrice(0.00000024)`（`SATS`）在 `format.ts:9` 固定 `toFixed(6)`，截断为 `0.000020` / `0.000000`。
  4. **成交额单位三套并存**：`KLineChart` 图例用 `K/M/B`（`formatVolume`），`SymbolPickerModal` 用 `万/亿`（`formatVolumeCn`），`SettingsPage` 用 `M USDT`（副标签又写「百万 USDT」）。
  5. **金额单位混用**：`/terminal` 与 `/records` 用 `USDT`，`/backtest` 与 `SyncedEquityChart`、`SettingsPage` 摘要混用缩写 `U`；`/records`「累计交易成本」副行 `手续费 14.38 · 资金费 -2.14` 省略单位。
  6. **手续费率与金额精度不一**：`/settings` 输入框展示小数 `0.0005` / `0.0008`，`/backtest` 摘要展示百分比 `0.05%` / `0.03%`；`/records` 已实现盈亏 `fee_total` 保留 2 位小数，成交明细 `fee` 与资金费 `amount` 保留 4 位；`SyncedEquityChart` 净值 Y 轴保留 1 位，卡片保留 2 位。
  7. **「今日盈亏」口径与标签错位**：后端 `repository.py:555` 的 `todayPnl` 仅统计 UTC 当日**已实现盈亏** `closed_pnl`，但 `/records`（`RecordsPage.tsx:220-222`）副标题写「当日已实现+浮动」，且 `较昨日` 用 `todayPnl / (totalEquity - todayPnl)` 混用已实现与含浮盈总权益。
  8. **持仓时长中英混杂**：`formatDuration` 输出 `3h 52m`、`13h 39m`，位于全中文账本列中。
- **具体修改方案**：在 `utils/format.ts` 统一千分位格式化（`Intl.NumberFormat` 或基于 `Decimal` 的字符串分组）、修正零值无 `+` 号、支持低价币种有效数字规则；全站统一金额单位（`USDT`）、成交额缩写（`K/M/B` 或 `万/亿` 二选一）与费率百分比展示；修正 `/records`「今日盈亏」副标题与收益率口径。

#### `[P1-06]` 盘面窄分屏裁切/换行、禁用态低对比度及 Mock 断线误导文案
- **位置**：`frontend/src/pages/TerminalPage.tsx:257, 540-570, 1196-1208`、`frontend/src/components/layout/AppShell.tsx:318-323`（实测截图 `step_14`、`step_52`）
- **实测现象与风险**：
  1. 在较窄宽度/左拉分屏时（`step_14`），`TerminalTopBar` 左侧 `资金费率` 与倒计时被 `overflow-x-auto` 静默裁切且无滚动提示；`当前持仓` 表头「止损 / 止盈」折成「止损 / 止\n盈」，**右侧 `操作`（止盈止损 / 反手 / 市价平仓）整列滚出可视区**。
  2. `1440×900` 实测（`step_52`），`当前持仓`「未实现盈亏 (ROE)」与「止损 / 止盈」均发生 2 行折行，行高膨胀。
  3. 断线禁用下单按钮 `opacity-100 bg-elevated text-muted`（「行情已断开，禁止下单」）在暗色背景上对比度偏低，辨识吃力。
  4. Mock 模式模拟 `DISCONNECTED` 时，顶部横幅仍显示「与后端 WebSocket 网关断开连接，已锁定开仓并正在自动重连…」，而实际上处于 Mock 离线模拟态、不会自动重连。
- **具体修改方案**：给盘面持仓表头统一 `whitespace-nowrap` 与合理 `min-w`，将 `操作` 列设为右侧粘性固定列（`sticky right-0 bg-panel`）；给 `TerminalTopBar` 设定精简断点；提高禁用态锁仓按钮文字对比度并加锁图标；为 `mockMode` 区分断线提示文案。

#### `[P1-07]` 弹窗/抽屉提交期间未阻止关闭，`KillSwitchModal` 文案不严谨
- **位置**：`frontend/src/components/layout/KillSwitchModal.tsx:49, 73`、`frontend/src/pages/TerminalPage.tsx:1212, 1514, 1557`
- **实测现象与风险**：
  1. `KillSwitchModal`、修改止盈止损弹窗、平仓/反手/撤单确认弹窗在 `submitting / editBusy / confirmBusy === true` 时仍允许点击「取消」、遮罩或按 `Esc` 立即关闭弹窗，导致在途请求的结果与 UI 状态脱节。
  2. `KillSwitchModal.tsx:73` 在 `wsStatus === "STALE"` 时仍提示「注意：当前 WebSocket 已断开」，且未考虑 `!health.engineAlive` 的引擎离线态。
- **具体修改方案**：在提交态下屏蔽 `onOpenChange` 关闭与「取消」按钮；按 `wsStatus === "STALE"` / `DISCONNECTED` / `engineOffline` 准确区分告警文案。

#### `[P1-08]` `KLineChart` 开关任意指标会全量重绘并销毁重建 MACD 副图
- **位置**：`frontend/src/components/charts/KLineChart.tsx:218-353, 421-457`
- **实测现象与风险**：
  1. `candleSeries.setData(candleData)` 与主图叠加指标、`MACD` 副图全部合并在同一个 `useEffect` 里。用户每勾选一次 `MA` / `BOLL` / `VOL`，都会重放全部 K 线数据并**销毁重建 Pane 1**，导致用户手动拖拽调整的副图高度被重置为 `0.74/0.26`。
  2. `eventBus.on("kline:update")`（`KLineChart.tsx:425-457`）只更新了 `candleSeries` 与 `volSeries`，**`MA`/`EMA200`/`BOLL`/`DC20`/`MACD` 在实时 Tick 与跨根收线时永不更新**，随行情推进指标曲线与最新 K 线逐渐脱节。
  3. 仅依赖 `bars` 变更时重置 `legend` 与 `barsBySecRef`；但图例 OHLC 始终为单一灰色 `text-muted`，未按涨跌着色。
- **具体修改方案**：拆分为 3 个独立 `useEffect`：① K 线与成交量主体数据；② 主图叠加指标序列；③ MACD 独立副图 Pane（仅在 `bars` 或 `indicators.macd` 变化时更新，保留用户 Pane 高度）。在实时 Tick 收线换棒时增量计算/刷新指标尾点。

#### `[P1-09]` `useWatchlistStore` 静态引入 Mock 数据、吞没同步失败、默认分组名误导现货
- **位置**：`frontend/src/stores/useWatchlistStore.ts:3, 10, 32-40, 56, 85, 169`
- **实测现象与风险**：
  1. 静态导入 `MOCK_WATCHLIST_GROUPS` 导致 `mockData.ts` 无法随代码分割剔除出生产主包，且真实后端模式下首屏加载完成前会先闪现 Mock 自选币种（若后续拉取失败则永远停留在假自选）。
  2. `enqueueSync` 末尾 `.catch(() => undefined)`；虽然 `AppShell` 当前内部 catch 弹了 toast，但同步失败后 UI 状态与后端数据**无回滚或待同步标记**，用户刷新即丢失操作。
  3. `DEFAULT_GROUP_NAME = "合约"` 硬编码，导致在全市场「现货」tab 收藏 `BTCUSDT (现货)` 时也提示 `已加入「合约」分组`，概念自相矛盾。
- **具体修改方案**：将默认分组语义改为「默认自选」或支持现货默认分组；将初始空数组与 Mock 默认数据解耦（仅 `mockMode` 动态加载）；同步失败时保留错误状态并提供重试/回滚。

#### `[P1-10]` `Ctrl/Cmd + K` 行为跨页割裂、`1–8` 快捷键未屏蔽修饰键、`CommandMenu` 先截断再搜索
- **位置**：`frontend/src/components/layout/AppShell.tsx:177-194`、`frontend/src/components/layout/CommandMenu.tsx:66-70`
- **实测现象与风险**：
  1. 实测在 `/terminal` 按 `Ctrl+K` 打开 `SymbolPickerModal`，在 `/records` 按 `Ctrl+K` 却打开 `CommandMenu`——在最核心的交易页用户**无法通过快捷键唤起全局命令面板**。
  2. `INTERVAL_KEYS`（`1`–`8`）监听器未排除 `e.ctrlKey || e.metaKey || e.altKey`，按 `Ctrl+1`（浏览器切标签页）或 `Alt+1` 时会副作用修改 K 线周期。
  3. `CommandMenu.tsx:68` 对 `symbolsQuery.data` 先执行 `.slice(0, 80)` 再交给 `cmdk` 搜索，排名靠后的小市值币种永远无法在命令面板搜到。
- **具体修改方案**：统一 `Ctrl/Cmd + K` 打开 `CommandMenu`（并在 `CommandMenu` 顶部保留选币入口，选币弹窗绑定独立快捷键如 `Ctrl/Cmd + P` 或 `/`）；快捷键判断增加 `if (e.ctrlKey || e.metaKey || e.altKey) return;`；`CommandMenu` 改为按输入关键字过滤后再 `.slice(0, 80)`。

#### `[P1-11]` `/records` 搜索无防抖、提示词与后端不符、CSV 仅导当前页、币种筛选受限
- **位置**：`frontend/src/pages/RecordsPage.tsx:162-171, 532-607, 779, 784`、`frontend/src/api/mock/mockData.ts:770`
- **实测现象与风险**：
  1. 关键词输入框 `onChange` 每次按键立刻修改 URL 并触发后端分页查询，缺乏防抖（Debounce）。
  2. 占位符统一写 `搜索单号 / 原因`，但后端 `repository.py:648-653` 中 `fills` 搜索 `symbol/client_order_id/strategy`（**不搜原因**），`closed_pnl` 搜索 `symbol/close_reason/strategy`（**不搜单号**）；而 Mock 版 `mockData.ts:770` 用 `JSON.stringify(row).includes(q)`，输入 `"fee"` / `"maker"` 等字段名也会误命中。
  3. 「导出 CSV」仅导出当前页（最多 500 条），当 `total > 500` 时未提示且未支持全量导出；且导出的 `side` 为裸英文枚举。
  4. `dedupedSymbols` 仅读取当前自选池，若历史交易币种已被移出自选则无法筛选。
  5. `fills` 方向筛选漏了 `BUY` / `SELL` / `PARTIAL_LONG` / `PARTIAL_SHORT`。
- **具体修改方案**：搜索输入增加 250–300ms 防抖；按 tab 精准对齐占位符与 Mock 过滤字段；导出 CSV 时若 `total > items.length` 明确标注「当前页」或循环分页拉取；币种下拉合并自选池与 `/api/v1/market/symbols`（或支持自由输入）。

#### `[P1-12]` 生产构建存在循环分包警告与两大超大 Chunk
- **位置**：`frontend/vite.config.ts:27-37`、`frontend/src/App.tsx:6`、`frontend/src/components/charts/BacktestCharts.tsx:2`
- **实测现象与风险**：`npx vite build` 报告 `Circular chunk: react-vendor -> table-vendor -> react-vendor`；`charts-echarts` 高达 **1,037.06 kB**（仅用了柱状、散点、热力 3 种图）；主入口 `index` 高达 **733.52 kB**（`TerminalPage` 未懒加载，且 `endpoints.ts` / `useWatchlistStore.ts` 静态引用 `mockData.ts` 及其 830 行数据生成器）。
- **具体修改方案**：
  1. `BacktestCharts.tsx` 改用 `echarts/core` 按需导入（`BarChart`、`ScatterChart`、`HeatmapChart` + 必要组件与 `CanvasRenderer`），体积预计可降至 ~350–450 kB；
  2. `mockData.ts` / `mockWsEngine.ts` 改为仅在 `mockMode` 下 `await import(...)` 动态加载（将常量 `DEFAULT_WATCHLIST_GROUP_ID` 与 `INTERVAL_MS_MAP` 抽离到轻量模块）；
  3. 调整 `manualChunks`（去掉 `react-vendor` / `table-vendor` 双向依赖或把 `react` 与 `@tanstack/*` 拆开避免循环引用），评估 `TerminalPage` 懒加载。

#### `[P1-13]` `/settings` 保存模式后未同步全局状态、切换网关未清缓存、测试连接语义不明
- **位置**：`frontend/src/pages/SettingsPage.tsx:432, 446-461, 463-485`
- **实测现象与风险**：
  1. 保存设置切换 `PAPER` → `TESTNET` / `LIVE` 后，仅更新了 `queryClient.setQueryData(["settings"], saved)`，**未同步更新 `useTradingStore.mode`**，侧栏环境徽章会继续停留在旧模式直到下一帧 WS 快照。
  2. 「应用地址并重连」仅调 `wsClient.reconnectNow()`，未执行 `queryClient.invalidateQueries()`，REST 数据仍停留在旧网关缓存。
  3. 表单修改 `proxy` / `apiKey` / `webhook` 后未点保存就点「测试连接」，后端实际测试的是**已落盘的旧配置**，界面无任何提示。
- **具体修改方案**：保存成功后若 `saved.mode` 变更则同步触发 `fetchTradingSnapshot` 更新 `useTradingStore`；切换网关后 `invalidateQueries()`；在 `isDirty` 且涉及连接字段时，「测试连接」旁提示「测试使用已保存配置，请先保存」。

#### `[P1-14]` StrictMode 下订阅计数翻倍与图表 `focusRange` 缺少边界/回放互斥保护
- **位置**：`frontend/src/components/layout/AppShell.tsx:135-169`、`frontend/src/components/charts/KLineChart.tsx:180`、`frontend/src/components/charts/SyncedEquityChart.tsx:303`、`frontend/src/pages/BacktestPage.tsx:1613-1614`
- **实测现象与风险**：
  1. `AppShell` 启动 `useEffect` 调用 `wsClient.start()` 与 `wsClient.subscribe(["account", "logs", "backtest"])`，清理函数未执行对应 `unsubscribe` / `stop()`。在 React 19 `StrictMode` 开发双挂载下，这些频道引用计数变为 `2`，后续难以真正退订。
  2. `KLineChart.focusRange` 与 `SyncedEquityChart.focusRange` 调用 `setVisibleRange` 未包 `try/catch` 且未按已加载 K 线首尾夹紧。
  3. `BacktestPage` 点击成交明细行联动图表时未判断 `isReplayingRef.current`，若正在播放净值回放动画会与 `fitContent()` 互相抢占视角。
- **具体修改方案**：在 `AppShell` cleanup 中正确配对 `wsClient.unsubscribe(...)`（并在卸载时停止重连/心跳定时器，或增加幂等保护）；`focusRange` 增加数据边界夹紧与 `try/catch`；回放中点击成交行时先中止回放再定位。

---

### P2（打磨与重构项）

#### `[P2-01]` 5 个核心文件职责严重膨胀（830–1,648 行）
- **位置**：`BacktestPage.tsx` (1648 行)、`TerminalPage.tsx` (1598 行)、`SymbolPickerModal.tsx` (1335 行)、`SettingsPage.tsx` (1309 行)、`RecordsPage.tsx` (967 行)、`mockData.ts` (830 行)
- **实测现象与风险**：单文件混杂 Zod schema、表单逻辑、表格列定义、子面板、弹窗与业务请求，局部修改影响面大、难以单测与复用。
- **具体修改方案**：按功能拆分（如 `terminal/{TopBar,OrderEntryPane,StrategyControlPane,AccountLedgerPanel,PositionModals}.tsx`、`backtest/{ConfigSidebar,KpiBar,TradesColumns}.tsx`、`symbol-picker/{BrowseView,ManageGroupsView}.tsx`、`settings/{AccountSection,StrategyRiskSection,NotifySection}.tsx`）。

#### `[P2-02]` 两代暗色色板并存与 70+ 处硬编码 Hex 色值
- **位置**：`App.tsx:78-80`、`BacktestCharts.tsx`、`KLineChart.tsx`、`SyncedEquityChart.tsx`、`VirtualDataTable.tsx:97`、`dialog.tsx:19`、`popover.tsx:21,141`、`select.tsx:46`、`segmented-control.tsx:43,52`、`slider.tsx:37`、`switch.tsx:11` 及多处 `text-[#7fa4ff]` / `text-[#6694ff]` / `text-[#ff7b8e]`
- **实测现象与风险**：`index.css` 定义了 `--bg-elevated: #1a202a`、`--border-base: #2a3340`、`--border-strong: #3a4658`，但弹窗/图表/Toast 仍硬编码旧色板 `#1C222B`、`#242B35`、`#2F3948`、`#0D1116`、`#1D2430`，蓝色辅助字号同时存在 `#7fa4ff` 与 `#6694ff`。
- **具体修改方案**：在 `index.css` 与 `tailwind.config.ts` 补齐 `--color-accent-soft` 等语义变量，替换所有 UI 组件硬编码 hex；图表组件统一从 CSS 变量读取（封装 `getChartTheme()`）。

#### `[P2-03]` 工程规范与冗余依赖/静态资源
- **位置**：`frontend/package.json:21`、`frontend/src/main.tsx:3-4`、`KLineChart.tsx` / `SyncedEquityChart.tsx`（5 处 `eslint-disable`）
- **实测现象与风险**：`@radix-ui/react-tooltip` 已安装但未使用；`@fontsource-variable/inter` 与 `jetbrains-mono` 全量导入，构建产物携带 5 个中文终端无用语言子集（合计 ~74 kB）；缺少 ESLint 配置导致 `eslint-disable` 注释沦为死注释。
- **具体修改方案**：移除未使用的 `@radix-ui/react-tooltip`；改用按字符集导入的 `@fontsource-variable/.../wght.css`（仅保留 `latin` / `latin-ext`）；补齐轻量 ESLint 或清理失效注释。

#### `[P2-04]` 可访问性与交互细节问题
- **位置**：`frontend/src/components/ui/date-picker.tsx:152,257`、`frontend/src/components/backtest/BacktestHistoryDrawer.tsx:241-249`、`frontend/src/components/market/SymbolPickerModal.tsx:996-1007,1244-1261`
- **实测现象与风险**：
  1. `DatePicker` 与 `DateRangePicker` 在 `<button>` 触发器内部嵌套了 `<span role="button">`，属于非法嵌套交互元素（键盘/屏幕阅读器异常）。
  2. `BacktestHistoryDrawer` 的「回填参数」按钮使用 `hidden group-hover:inline-flex`，触屏与纯键盘用户无法触发（缺少 `group-focus-within:inline-flex`）。
  3. `SymbolPickerModal` 的 HTML5 拖拽排序缺少 `onDragEnd` 清理；若拖到容器外取消，`dragGroupIdxRef` / `dragSymbolIdxRef` 会残留旧索引。
- **具体修改方案**：将清空按钮与触发按钮改为同级兄弟元素；给「回填参数」增加 `group-focus-within:inline-flex`；在拖拽节点补充 `onDragEnd` 重置 ref。

#### `[P2-05]` 其余视觉、边界与代码坏味道清单
- **`1920×1080` 大屏 `/settings` 留白过大**（截图 `final_step_63.png`）：内容左对齐且 `max-w-5xl` 受限，右侧出现近半屏空洞，可增加双栏诊断/当前生效摘要侧栏或合理居中/扩宽。
- **`/backtest` `1440×900` 视图折叠与 Toast 遮挡**（截图 `step_31`）：底部 3 张 ECharts 诊断图初始位于 900px 视口以下需滚动才完整可见；右下角 Sonner Toast 弹出时会遮盖成交明细 `净盈亏` 与 `原因` 列（可调整 Toast 位置至 `top-right` 或减小默认高度分配）。
- **`BacktestPage` 摘要截断 & 缺失 `market` prop**：左侧折叠摘要 `500 U · 允许做空 · 费率 0.05% · 滑点 ...` 发生省略（`step_31`）；`<KLineChart>`（`BacktestPage.tsx:1524`）未传 `market={resultMarket}`；`tradeRowKey`（`BacktestPage.tsx:209`）未包含索引，同时间戳同价分批成交可能触发 React key 冲突；回测页自动回退逻辑在真实后端自选水合前会用 Mock 自选初始化并可能闪现提示 Toast。
- **`VirtualDataTable` 细节**（`VirtualDataTable.tsx:97, 104`）：`header.getSize() !== 150` 使用 TanStack 默认魔法值；筛选/翻页时未将 `scrollTop` 归零。
- **`NumberInput` 粘贴兼容**（`number-input.tsx:103`）：粘贴带千分位逗号的数字（如 `1,234.56`）会被正则静默拒绝，建议在 `onPaste` 中先去除逗号与空格。
- **硬编码 URL 与未接通 Mock 逻辑**：`endpoints.ts:390` 与 `mockData.ts:824-827` 写死 `127.0.0.1` 代理/Redis；`endpoints.ts:331` `fetchBacktestDetail` Mock 实现仅凭 `runId.includes("2")` 决定币种；`endpoints.ts:370` `updateSettings` Mock 不持久化内存状态导致刷新即还原；`AppShell.tsx:155` 与 `RecordsPage.tsx:194` 的 15s 轮询在页面隐藏（`document.hidden`）和 Mock 模式下仍持续触发。

---

## 三、主动优化建议（高投入产出比体验升级）

站在高频量化交易用户视角，推荐以下 5 项超越「修 Bug」的升级：

1. **统一键盘流（TradingView / Hyperliquid 级操作效率）**：保留 `Ctrl/Cmd + K` 统一唤起全局命令面板（集切页、切币、调杠杆、暂停策略、熔断于一体），新增 `Alt+S` / `/` 专注切币、`B` / `S` 切多空面板、`Shift+Esc` 一键撤当前币种挂单，并在命令面板底部或帮助浮层提供快捷键速查表。
2. **盘面与账本双向联动 + 持仓行内微交互**：在 `/terminal` 点击持仓或委托行，自动切换至对应交易对并在 K 线图上高亮对应均价/止损/止盈线；支持在 K 线图上「按住拖拽」SL/TP 虚线直接修改保护价（确认后提交），大幅降低紧急风控操作路径。
3. **回测多结果横向对比（A/B 基准模式）**：在 `BacktestHistoryDrawer` 增加「固定为基准」勾选项，在 `SyncedEquityChart` 上叠加另一条半透明历史净值曲线，并展示收益率 / 回撤 / 夏普差值，避免量化调参时靠记忆来回切换。
4. **图表状态与用户工作区持久化**：将盘面指标开关（`MA`/`EMA200`/`BOLL`/`DC20`/`VOL`/`MACD`）、MACD 副图拉伸比例、右侧栏当前 Tab、回测底栏高度与时区偏好（`UTC` / `UTC+8` 切换器）统一持久化至 `localStorage`（按 schema 版本号管理），刷新不丢工作台。
5. **非侵入式实时风控 HUD 与连接质量面板**：将侧栏左下角仅悬停可见的 WS 状态点升级为点击展开的诊断 Popover（展示前端 WS RTT、币安 API RTT、时钟偏移、引擎最后心跳时间、重连计数、Spot/Futures/Private 三流状态），断线或严重告警发生时无需跳去 `/settings` 即可秒级定位根因。

---

## 四、推荐修复路线图

按风险从低到高、收益从大到小拆分为 3 个批次，确认后可逐批推进：

### Batch 1：止血修复（全部 P0，恢复可构建、契约正确与风控安全）
1. `[P0-01]` 修复 `BacktestPage.tsx:387` 类型收窄，恢复 `npm run build` / `tsc -b --noEmit` 通过。
2. `[P0-02]` 统一 S2 策略 ID 映射与回填逻辑，修复真实后端回测历史筛选丢失与错填为 S1。
3. `[P0-03]` & `[P0-04]` 补齐反手风控提示与非原子失败保护、SL/TP 方向校验（走 `Decimal`）、`max_single_order_usdt` 与保证金校验。
4. `[P0-05]` 强化 `http.ts` 对非 JSON 5xx 与 FastAPI 422 数组详情的解析。
5. `[P0-06]` 修复 `wsClient` 切换模式残留缓冲、`STALE` 阈值与 `visibilitychange` 补心跳、`PONG` RTT 校验。
6. `[P0-07]` 清理 `endpoints.ts` Mock 快照污染、修复 `closePosition` 忽略 `side`、`MockWsEngine.barCache` 补 `market` 维度与恢复对齐事件。

### Batch 2：一致性、视觉与交互体验修复（P1 核心项）
1. `[P1-01]` 统一全站时区展示与筛选基准（图/表/日志/回测/账本零偏差）。
2. `[P1-02]` 移出 `SyncedEquityChart`「重播」按钮并重构回撤副图 Pane，彻底解决刻度与标签叠压。
3. `[P1-03]` & `[P1-04]` 替换原生复选框为 `Switch`，清理全站裸英文枚举并补齐 `BacktestCharts` tooltip 转义。
4. `[P1-05]` 统一千分位、零值符号、低价币种精度、金额/成交额/费率单位及「今日盈亏」口径文案。
5. `[P1-06]` & `[P1-07]` 优化窄分屏持仓表头与粘性 `操作` 列、提升锁仓按钮对比度、区分 Mock 断线文案、提交态锁定弹窗关闭。
6. `[P1-10]` & `[P1-11]` & `[P1-13]` & `[P1-14]` 修正 `Ctrl/Cmd+K` 与 `1–8` 修饰键、`CommandMenu` 先搜后截、`/records` 防抖与导出提示、`/settings` 同步 mode 与清缓存、`AppShell` StrictMode 订阅配对与 `focusRange` 保护。

### Batch 3：性能、包体与架构重构（P1 性能 + P2 打磨）
1. `[P1-08]` 拆分 `KLineChart` 指标副作用与副图 Pane 生命周期，实时 Tick 增量更新指标尾点。
2. `[P1-09]` & `[P1-12]` `mockData` 动态懒加载与 `useWatchlistStore` 解耦、`BacktestCharts` 按需引入 ECharts、修复 `vite.config.ts` 循环分包警告。
3. `[P2-01]`–`[P2-05]` 逐步拆分 5 个超大文件、统一 CSS 变量色板（清零两代色板混用）、移除未使用依赖与多余字体子集、补充 ESLint、修复可访问性与大屏留白细节。
