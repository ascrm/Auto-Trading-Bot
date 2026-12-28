# 前端全局深度审计报告（FRONTEND_GLOBAL_AUDIT_V2）

> **审计基准**：全量只读取证 `frontend/src/**`（共 71 个源码文件）及工程配置（`package.json`、`vite.config.ts`、`tsconfig*.json`、`tailwind.config.ts`、`index.html`），交叉核对后端 `gateway/{rest_routes.py,ws_hub.py,backtest_worker.py}`、`config/schemas.py`、`core/backtest.py`、`engine/drift_monitor.py`、`optimizer/{chat_agent.py,orchestrator.py,ledger.py,profiles.py,search.py,vault.py,portfolio_sim.py}`、`data/repository.py`，对照 [docs/优化方案.md](file:///e:/Workspace/Github/Auto-Trading-Bot/docs/优化方案.md) 与历史报告 [FRONTEND_GLOBAL_AUDIT.md](file:///e:/Workspace/Github/Auto-Trading-Bot/FRONTEND_GLOBAL_AUDIT.md) 闭环复核。  
> **审计模式**：严格只读（`git status --short` 零变更）。  
> **审计日期**：2026-12-28

---

## 1. 执行摘要

### 1.1 构建与类型门禁及产物 Chunk 分布

| 门禁命令 | 退出码 | 实测结论 |
| --- | :---: | --- |
| `npm --prefix frontend run typecheck`（`tsc -b --noEmit`） | **`2`（失败）** | [BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L7)：`error TS6133: 'DEFAULT_S2_PARAMS' is declared but its value is never read.` |
| `npm --prefix frontend run build`（`tsc -b && vite build`） | **`2`（失败）** | 被上述 `TS6133` 阻断，**当前主分支无法产出生产包**。 |
| `Set-Location frontend; npx vite build`（仅用于采集产物与告警） | `0`（含 2 告警） | ① `[esbuild css minify] WARNING Expected identifier but found "-" [css-syntax-error]`（`-: T.Z;`）；② `Some chunks are larger than 500 kB after minification`（`charts-echarts` 为 `536.04 kB`）。**旧版循环 Chunk 告警已消除**。 |
| ESLint / 单元测试 | **未配置** | `package.json` 无 `lint` / `test` 脚本；源码仍残留 1 处无意义 `eslint-disable`。 |

**生产构建主要产物（Chunk）实测分布**：

| 产物文件 | 原始体积 | Gzip 体积 | 审计诊断 |
| --- | ---: | ---: | --- |
| `dist/assets/charts-echarts-Brue7r_z.js` | **536.04 kB** | 178.65 kB | 已改为 `echarts/core` 按需导入（较 V1 `1,037 kB` 降幅 48%），但因叠加 `Line/Bar/Heatmap/Scatter/VisualMap`，仍略超 500 kB 告警线 |
| `dist/assets/react-vendor-BDYMRx36.js` | 423.68 kB | 130.61 kB | React 19 + Router + TanStack Query/Table/Virtual 合并打包，**已消除循环分包** |
| `dist/assets/charts-lwc-CgpXKubZ.js` | 187.27 kB | 60.56 kB | Lightweight Charts v5 主体（合理） |
| `dist/assets/index-DrurZUNF.js` | **181.98 kB** | 61.24 kB | 较 V1 `733.52 kB` 下降 75%（5 大路由全部 `lazy` + Mock 全异步拆分） |
| `dist/assets/ui-vendor-BOc8rXFe.js` | 152.98 kB | 47.53 kB | Radix UI + cmdk + lucide-react |
| `dist/assets/OptimizerPage-BUTo6VHl.js` | 136.93 kB | 36.98 kB | 优化工作台独立路由 Chunk |
| `dist/assets/date-picker-CGzdiYQc.js` | 101.20 kB | 27.44 kB | `react-day-picker` + `date-fns` 独立分包 |
| `dist/assets/types-DdbYi_bZ.js` | 98.06 kB | 27.84 kB | `react-hook-form` + `zod` 共享表单校验 Chunk |
| `dist/assets/TerminalPage-nxV1tKiZ.js` | 92.41 kB | 27.82 kB | 盘面页已懒加载 |
| `dist/assets/BacktestPage-BrrFMk55.js` | 77.79 kB | 21.66 kB | 回测页懒加载 |
| `dist/assets/SettingsPage-BLd3Fov7.js` | 32.06 kB | 9.31 kB | 设置页懒加载 |
| `dist/assets/RecordsPage-CF-9Zu4i.js` | 20.78 kB | 5.94 kB | 账本页懒加载 |
| `mockData` / `mockOptimizerData` / `mockWsEngine` | 26.36 / 21.19 / 3.69 kB | 9.54 / 7.03 / 1.99 kB | **均已彻底抽离为按需动态加载异步 Chunk，未污染主包** |
| 字体文件（`inter` + `jetbrains-mono` × 4） | 189.13 kB | — | **冗余 cyrillic/greek/vietnamese 子集已清理**，仅保留 `latin` / `latin-ext` |
| `dist/assets/index-L0xct0HD.css` | 45.42 kB | 8.80 kB | 含 1 条被 Tailwind 误扫正则产生的非法 CSS 规则 `.\[-\:T\.Z\] { -: T.Z; }` |

---

### 1.2 全量静态代码扫描汇总

| 扫描项 | 命中数 | 关键位置与判定 |
| --- | :---: | --- |
| TypeScript `any` / `as unknown as` / `@ts-ignore` / `@ts-expect-error` | `0` | 类型严格度优秀 |
| 无意义 `eslint-disable` 注释 | **`1`** | [AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L428)（项目未安装 ESLint） |
| 原生 `<select>` / `input[type=checkbox\|number\|date\|range]` | `0` | V1 残留的 TP/SL 原生 checkbox 已替换为 `Switch` |
| 裸 `<input>`（未走 `Input` / `NumberInput` 封装） | **`2`** | [SymbolPickerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/market/SymbolPickerModal.tsx#L690)、[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L777) |
| `window.alert` / `confirm` / `prompt` / `dangerouslySetInnerHTML` / `eval` / `console.*` | `0` | 全部清零；ECharts 自定义 HTML tooltip 均已接入 `escapeHtml` |
| 整 Store 订阅 `useXxxStore()` | `0` | 全部使用细粒度 selector |
| Tailwind 失效容器查询 `@[640px]:` 或失效高度 `h-13` | `0` | 已全部清理并改为 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css#L230-L280) 原生 `@container` |
| 未使用 npm 依赖 | `0` | V1 冗余的 `@radix-ui/react-tooltip` 已移除；全量 31 个运行时依赖均有引用 |
| 脱离 Token 的硬编码 Hex（排除 `index.css` 与 `chartTheme.ts` fallback） | **`3`** | [BacktestCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/BacktestCharts.tsx#L153)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L419)（`#3b1d24`/`#0e3325`）、[KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L431)（`#a855f7`） |
| 定时器 / 监听 / 副作用清理隐患 | **`4`** | [AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L391-L419)（中止旧流回调串写与竞态清 `abortRef`）；[AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx#L120-L153)（无 `AbortController`）；[MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L44)（未清理 `setTimeout`）；[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L369-L379)（折叠时仍挂载/轮询） |
| 超大源码文件（> 400 行） | **`18`** | 其中 7 个超 1,000 行：`TerminalPage.tsx` (1,735)、`BacktestPage.tsx` (1,512)、`SettingsPage.tsx` (1,385)、`SymbolPickerModal.tsx` (1,271)、`OptimizerPage.tsx` (1,091)、`endpoints.ts` (1,036)、`RecordsPage.tsx` (1,025) |

---

### 1.3 实机浏览器验收摘要（`http://127.0.0.1:5173`）

- **测试矩阵**：覆盖 `1440×900`、`1920×1080`、`1280×720` 三档视口与全部 5 大页面（`/terminal`、`/backtest`、`/optimizer`、`/records`、`/settings`）；首次加载时本地后端在线（`PAPER` 模拟模式，引擎心跳在线），随后切换至 Mock 离线演示模式逐页实测。
- **主机核验截图**：[final_step_56.png](file:///C:/Users/ascrm/.gemini/antigravity/brain/e2552432-becb-42f5-9a1f-b9ed72b244a2/browser_evidence/dce76c7a-a574-411f-a52f-5804ee41002d/final_step_56.png)（`/settings` `1920×1080` 居中布局与 `CONNECTED`/`ALIVE`/`Spot: connected · Fut: connected · Priv: idle` 英文状态实景）。
- **核心实机发现（均已在源码中交叉核验根因）**：
  1. **Console Error（实测 1 类）**：在 `/optimizer` 连续发送第 2 条对话消息时，控制台报 React 重复 Key 错误（`Encountered two children with the same key ... 3`），源码溯源为 [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L782) 直接返回了可变数组引用导致原地 `push` 污染 React 状态。
  2. **Network 请求**：真实后端首屏出现 1 次 `/api/v1/market/klines` 请求中断（`status: 0`，紧随 200 重试，由 React 19 StrictMode 双挂载取消触发）；切 Mock 模式后 0 失败请求。
  3. **外层视口溢出**：5 大页面在 `1440×900`、`1920×1080`、`1280×720` 外层 `html`/`body` 均无溢出（`scrollWidth === clientWidth`、`scrollHeight === clientHeight`）。
  4. **内部局部溢出/裁切**：① `/optimizer` 右侧工作栏收窄至 `360px` 后，顶栏将关闭 `X` 按钮挤出右边界外（甚至放大回 `1920×1080` 仍卡在 `360px`）；② `/terminal` 持仓表粘性 `操作` 列在 `1440×900` 覆盖 `止损 / 止盈` 列约 `72px`，在 `1280×720` 覆盖整列并压住 `未实现盈亏` 约 `26.6px`；③ `WFA 演进` 图表底部 `500` 刻度压住 `回撤%` 轴标题；④ `SyncedEquityChart` 回撤副图 `-3.59%` 当前值标签与 Y 轴刻度叠压；⑤ `/backtest` `1440×900` KPI 副文本与成交表 `原因` 列右侧省略/裁切。
  5. **Kill Switch 实机穿透验证**：在 `/terminal` 触发全局熔断后，**顶部未出现任何全局高危熔断横幅**，切至右侧「手动下单」Tab 后 `开多 ETHUSDT` 按钮**仍处于可点击启用状态**。
  6. **虚拟列表验证**：`/records` → `成交明细`（5,200 行）初始渲染 `30` 个 `tbody tr`，滚动 `+2400px` 后为 `43` 个 `tbody tr`，虚拟滚动有效。

---

### 1.4 七大维度量化评分与总判定

| 审计维度 | 评级 | 百分制 | 核心评判依据 |
| --- | :---: | :---: | --- |
| 维度一：前后端 API / WS / SSE 契约对齐 | **B-** | 78 | 主体 REST/WS 契约一致，`http.ts` 已修 422/非 JSON 报错；但 S2 天数上限（28 vs 180）与归档同步接口错配，SSE 非 2xx 暴露裸 JSON 且断流无兜底 |
| 维度二：交易终端风控防线与数值精度 | **C-** | 62 | TP/SL 方向校验、`max_single_order_usdt`、保证金校验、`Decimal` 工具链已大幅补强；但 **Kill Switch 未锁手动下单与缺全局横幅**、**切币不重置下单表单与胖手指竞态** 触及 P0 红线 |
| 维度三：优化工作台与 AI 对话 Agent | **C** | 67 | 平级三栏、提问圆点轨、人机共决提案卡、系统状态中心视觉与功能完成度高；但存在 **解封/激活弹窗提交前即关闭、重置退化无确认、流式切线程串写、Mock 重复 Key 报错、360px 关闭按钮被挤出屏幕、`AgentChatDrawer` 缺确认/IME/提案渲染** |
| 维度四：高频渲染性能、图表生命周期与内存安全 | **B-** | 76 | 路由懒加载、Mock 异步分包、WS 100ms 缓冲、图表卸载与 Pane 拆分改善明显；但 `KLineChart` 实时 Tick 每帧全量 $O(N \cdot P)$ 重算全部指标且切指标丢弃实时棒、回测同币切换不 `fitContent`、ECharts 仍 536 kB |
| 维度五：全局一致性（Token/文案/口径/时区/枚举） | **B-** | 75 | V1 的两代色板、千分位、核心枚举已大幅统一；但仍存 3 处跨组件 UTC/UTC+8 时区混用、`SettingsPage`/`DriftStatusPanel`/`AntiOverfitReportDrawer` 零星英文枚举、`U`/`USDT` 与轮次 0/1 索引混用 |
| 维度六：Mock 模式隔离与架构可维护性 | **C+** | 71 | Mock 模块代码分割彻底；但 `mockAgentMessages` 返回可变引用引发崩溃、`mockOptimizerData` 激活/重置/解封状态失真且触发 CSS 压缩告警，7 个核心文件超千行、无 lint/单测 |
| 维度七：历史审计与重构方案闭环度 | **B** | 80 | V1 7 项 P0 中 5 项关闭、1 项部分修复、1 项被新 `TS6133` 取代再次阻断构建；`docs/优化方案.md` 约 90% 落地，但 360px 容器查询漏改顶栏、`ConfirmActionDialog` 漏包重置退化与提交态锁定 |

> **整体可用性 / 安全总判定：暂不可直接发版 / 上实盘（NO-GO — Conditional on Wave 1 修复）**  
> 原因：存在 **6 项 P0 级阻断与交易安全红线缺陷**（生产构建直接失败、Kill Switch 未阻断手动下单且缺全局警示、切币残留旧价/旧量错单风险、盲测解封/参数激活确认弹窗未锁定提交态且重置退化无二次确认、AI 流式对话切线程串写与重复 Key 运行时错误、全局抽屉无确认删对话）。修复 Wave 1 全部 P0 后方可进入测试网联调，修复 Wave 2 核心 P1 后方可考虑实盘放行。

---

## 2. 分级问题清单

### P0 — 阻断构建、交易安全红线与严重状态机缺陷

#### `[P0-01]` `npm run typecheck` 与 `npm run build` 编译阻断失败（未使用的导入 `TS6133`）
- **精准定位**：[BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L7)
- **实测证据 / 复现路径**：执行 `npm --prefix frontend run typecheck` 与 `npm --prefix frontend run build` 均以退出码 `2` 终止，报错：`src/components/backtest/BacktestParamsSections.tsx(7,3): error TS6133: 'DEFAULT_S2_PARAMS' is declared but its value is never read.`（`tsconfig.app.json` 开启了 `noUnusedLocals: true`）。
- **风险与影响**：CI 与本地构建门禁完全阻断，无法产出生产部署包。
- **可直接落地的修复方案**：删除 [BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L7) 中多余的 `DEFAULT_S2_PARAMS` 导入（文件内实际使用的是 `mergeS2Params`），随后重新验证 `npm --prefix frontend run build` 退出码为 `0`。

#### `[P0-02]` Kill Switch 激活熔断后缺失全局高危横幅，且盘面「手动下单」与策略启动按钮未锁定
- **精准定位**：
  - [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L105)、[AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L390-L469)
  - [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L860-L945)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1194-L1220)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1443)
- **实测证据 / 复现路径**：
  1. [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1443) 仅定义 `const isLocked = isUpstreamDegraded(wsStatus, health, mockMode)`，**完全未纳入 `killSwitchState.systemHalted` 与 `dailyBreakerActive`**。
  2. 实机在 `/terminal` 点击左下角红色熔断盾牌 → `立即全平并停机` 后：顶部**未出现任何全局高危熔断横幅**（仅左侧 52px 侧栏的 9px 环境徽章多了一圈 `ring-1 ring-down`）；切换右侧 Tab 至「手动下单」时，主按钮 `开多 ETHUSDT` 仍为可用态（`disabled === false`），且「自动策略」下的策略开关与「手动扫一轮」在 `systemHalted === true` 时同样未禁用。
- **风险与影响**：触发紧急熔断停机或单日亏损熔断后，交易员切换页面或停留在「手动下单」标签页时看不到醒目熔断状态，甚至可能误点开新仓或在 Mock/测试网绕过前端熔断锁单。
- **可直接落地的修复方案**：
  1. 在 [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L390) 顶栏横幅区最高优先级新增红色高危横幅：当 `killSwitchState.systemHalted || killSwitchState.dailyBreakerActive` 时全局常驻展示熔断原因，并提供跳转盘面或确认后「解除熔断」入口；
  2. 在 [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1443) 区分 `isConnectionLocked` 与 `isHalted = killSwitchState.systemHalted || killSwitchState.dailyBreakerActive`，将 `isOrderLocked = isConnectionLocked || isHalted` 传入 `OrderEntryPane` 与 `StrategyControlPane`，熔断时按钮锁定并明确显示「系统已熔断，禁止开仓」。

#### `[P0-03]` 盘面切换交易对时未清空手动下单表单，且胖手指二次确认弹窗存在标的竞态错单风险
- **精准定位**：[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L986-L1080)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1131)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1324-L1366)
- **实测证据 / 复现路径**：
  1. `OrderEntryPane` 无任何监听 `[activeSymbol, activeMarket]` 重置表单的 `useEffect`。若用户在 `DOGEUSDT`（约 0.36 USDT）填写数量 `1000` 或在 `BTCUSDT`（约 94,000 USDT）填写限价 `93000` / 止盈 `98000` / 止损 `91000`，再通过选币弹窗或 `Ctrl+K` 切换至 `ETHUSDT` / `BTCUSDT`，**旧币种的价格、数量、止盈止损全部原样残留在输入框中**。
  2. `pendingFatFinger` state 仅保存 `{ values, notionalText }`，**未快照 `symbol` 与 `market`**，提交时 [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1051-L1060) 直接读取最新的 `activeSymbol` / `activeMarket` props；若弹窗打开期间通过快捷键切换标的，将向错误标的发单。
  3. 同样地，持仓修改止盈止损弹窗 [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1486-L1520) 校验方向时使用的是打开弹窗瞬间快照的 `editingPos.markPrice`，而非实时最新标记价。
- **风险与影响**：典型高频量化终端“串币/错价/错量”胖手指事故源（例如 `DOGE` 数量 `1000` 切到 `BTC` 直接提交千万级委托或用 `BTC` 价挂 `ETH` 限价单即刻穿价成交）。
- **可直接落地的修复方案**：
  1. 在 `OrderEntryPane` 中新增 `useEffect(() => { form.reset({ side: form.getValues("side"), type: form.getValues("type"), price: "", quantity: "", tpPrice: "", slPrice: "" }); setSizePct(0); setPendingFatFinger(null); }, [activeSymbol, activeMarket])`；
  2. `pendingFatFinger` 增加 `symbol` / `market` 快照字段，并在 `executeOrder` 中强制使用快照内的 `symbol`/`market`（或在标的变更时自动关闭弹窗）；
  3. `handleSaveProtection` 实时从 `useTradingStore` / `useMarketStore` 读取该持仓当前 `markPrice` 进行方向校验。

#### `[P0-04]` 盲测锁箱一次性解封与参数包激活确认弹窗在提交前即关闭（锁失效）；重置实盘退化监控无二次确认
- **精准定位**：
  - [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L386-L391)（`HoldoutVaultSection`）
  - [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L752-L760)（`StrategyProfilesSection`）
  - [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L465-L476)（`DriftMonitorSection`）
  - [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L583-L633)
- **实测证据 / 复现路径**：
  1. `HoldoutVaultSection` 的 `ConfirmActionDialog` `onConfirm` 写为 `setConfirmUnsealOpen(false); onUnseal();`；`StrategyProfilesSection` 写为 `setPendingProfile(null); onActivateProfile(pid);`。两者均在异步请求发起前**立刻关闭确认弹窗**，导致传入的 `loading={unsealing}` / `loading={activatingId === ...}` 与 `preventClose={loading}` 形同虚设（而 `unsealOptimizerHoldout` 超时高达 `120s`）。
  2. `DriftMonitorSection` 的「复盘后重置为正常」按钮直接 `onClick={onResetDrift}`，**完全未经过 `ConfirmActionDialog` 二次确认**！后端 [drift_monitor.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/drift_monitor.py#L85-L98) 会将 L2（降仓 0.5x）或 L3（因实盘显著负期望而自动停策略）直接重置为 `NORMAL`（恢复 1.0x 满仓风险）。
- **风险与影响**：① 解封（全局永久消耗 1 次）与激活实盘参数包在途状态丢失反馈、可能误操作其他入口；② 误点「复盘后重置为正常」会在未复盘时直接解除 L2/L3 自动退化风控保护，触及人机共决安全红线。
- **可直接落地的修复方案**：
  1. 将 `onUnseal` / `onActivateProfile` / `onResetDrift` 签名改为返回 `Promise<void>`，在确认弹窗 `onConfirm` 中 `await onUnseal()` 成功后再关闭弹窗（失败则保留弹窗以便重试，提交期间由 `loading` + `preventClose` 锁死）；
  2. 为 `DriftMonitorSection` 的「复盘后重置为正常」接入 `ConfirmActionDialog`（`tone="danger"`，摘要展示当前退化等级、风险倍率与触发原因列表，明确警示将恢复 1.0x 满仓风险）。

#### `[P0-05]` 流式对话状态机切线程跨会话串写、并发覆盖与 Mock 可变引用引发 React Duplicate Key 报错
- **精准定位**：
  - [AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L136-L175)、[AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L309-L420)
  - [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L780-L785)、[endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L912-L915)、[endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L991)
- **实测证据 / 复现路径**：
  1. **实机复现 Console Error**：在 `/optimizer` 连续发 2 条消息，第 2 条触发 `Encountered two children with the same key ... 3`。根因：[endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L782) `fetchAgentMessages` 直接返回 `mockAgentMessages.get(threadId)` 内部可变数组引用，`AgentWorkspace.tsx:169` 将其直接存入 React state；发第 2 条消息时 `endpoints.ts:913` 执行 `list.push(userMsg)` 原地修改了 React state，随后 `meta` 回调又把 `tempUser` 替换为同一个 `userMsg`，导致 `messages` 出现重复 `id: 3`（同理 `done` 时出现重复助手消息）。
  2. **跨线程串写与流锁破坏（Real 与 Mock 均存在）**：当用户在线程 A 流式生成中途切换到线程 B（或新建/删除线程）时，`useEffect`（[AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L138-L162)）调用 `abortRef.current?.abort(); abortRef.current = null;` 并加载线程 B 消息；但异步 `catch (err)`（L391-L418）**未校验当前会话与流代际（generation/controller 归属）**，紧接着把线程 A 已生成的部分文本及 `OptimizerProposalCard` **直接 `setMessages(prev => [...prev, ...])` 写入线程 B**，并弹出误导性 `已停止生成` Toast！更严重的是，若用户在线程 B 已发起新流，旧流的 `finally`（L418-L419）会执行 `abortRef.current = null; setStreaming(false);`，**直接破坏线程 B 的停止按钮与流式状态机**。
  3. **非 Abort 错误残留脏消息**：`sendMessage` 遇到网络错误或 400 校验错时（L411-L414），未移除乐观插入的 `tempUser` 也未回填用户输入（导致输入内容永久丢失且页面残留伪发送成功气泡）。
- **风险与影响**：实机直接产生 React 重复 Key 崩溃隐患；真实流式对话中切换/删除线程会把错误会话的 AI 优化提案卡片串写到当前线程（携带错误 `threadId`），或造成流状态机永久失控。
- **可直接落地的修复方案**：
  1. 在 `AgentWorkspace` 引入单调递增 `streamRunIdRef`（或在 `catch`/`finally`/`onEvent` 全链路校验 `if (abortRef.current !== controller) return;`），切线程/删除/卸载时先递增代际再 `abort()`，旧流的任何回调、`catch`、`finally` 一律静默忽略；
  2. 仅当用户显式点击「停止」按钮（`manualStopRef.current = true`）触发 `AbortError` 且仍处于当前流代际时，才保留截断消息并提示「已停止生成」；非中止异常时移除 `tempUser` 并恢复输入框文本；
  3. [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L782) 改为返回浅拷贝 `[...(mockAgentMessages.get(threadId) ?? [])]`，且 `AgentWorkspace` 合并 `done` 消息时按 `id` 去重。

#### `[P0-06]` 全局 `AgentChatDrawer`（`Ctrl+J`）删除对话无二次确认、中文 IME 误发且丢弃提案卡片与线程隔离
- **精准定位**：[AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx#L120-L173)、[AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx#L276-L336)、[AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx#L369)
- **实测证据 / 复现路径**：
  1. **删除无二次确认**：L169 `handleDeleteThread` 点击垃圾桶图标即直接 `await deleteAgentThread(activeThreadId)`，无 `ConfirmActionDialog` 保护。
  2. **中文 IME 误发**：L369 仅判断 `e.key === "Enter" && !e.shiftKey`，未排除 `e.nativeEvent.isComposing || e.keyCode === 229`，拼音选词回车直接发残句。
  3. **吞掉提案卡片与 `system_card`**：非 `/optimizer` 页面打开全局抽屉后，虽然复用同一后端线程与 `/api/v1/agent/chat`（后端 [chat_agent.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L645-L648) 会返回 `metadata.proposals` 与 `metadata.reasoning`），但抽屉渲染层**完全忽略了 `proposals`、`reasoning` 与 `role === "system_card"`**（把系统卡片当普通助手气泡渲染）。
  4. **切线程串写**：发送等待期间（最长 120s，无取消按钮）切换下拉线程，旧响应返回后 L139 强行 `setActiveThreadId(reply.threadId)` 并把旧消息写回当前列表。
- **风险与影响**：一键误删全部审计历史对话；跨页查看同一线程时丢失关键优化提案与会话卡片；中文输入体验严重受损。
- **可直接落地的修复方案**：接入 `ConfirmActionDialog` 保护删除；补齐 IME 保护与 `Esc` 关闭；复用 `OptimizerProposalCard` / `SessionSummaryCard` 渲染逻辑（或统一复用到同一轻量对话组件），为请求补充请求代际守卫与取消支持。

---

### P1 — 高危交互、契约对齐、性能与安全隐患

#### `[P1-01]` 优化工作台右侧平级工作栏在 `360px` 宽度下顶栏溢出，关闭 `X` 按钮被挤出屏幕外且宽度单向锁死
- **精准定位**：
  - [AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L136-L188)
  - [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L206-L247)
- **实测证据 / 复现路径**：
  1. 实机在 `1280×720` / `1440×900` / `1920×1080` 验证：当右侧栏收缩至下限 `360px` 时，[AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L176) 中 `<span className="hidden sm:inline">问 AI 审计</span>` 误用**视口媒体查询 `sm:inline`** 而非 `@container inspector` 查询；在桌面视口下该文字始终显示，导致顶栏子项总宽约 `394px > 360px`，**将关闭按钮 `X` 挤出视口右侧边缘（实测 `1280px` 视口下 `X` 位于 `x=1270..1298`、`1920px` 视口下位于 `x=1909..1937`）**，用户无法点击关闭。
  2. 同时 [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L206-L227) `clampPanelsToContainer` 在窗口缩窄时直接覆写 `rightWidth` 状态到 `360`，但未区分“用户偏好宽度 (`preferredRightWidth`)”与“有效渲染宽度”，导致窗口重新放大到 `1920×1080` 后右侧栏永久锁死在 `360px`（且粘性 6 Tab 在 `360px` 宽度下截断后两个 Tab 且无横向滚动渐隐提示）。
- **风险与影响**：直接违反 [docs/优化方案.md](file:///e:/Workspace/Github/Auto-Trading-Bot/docs/优化方案.md#L12)“360px~860px 全宽段容器自适应无裁切”验收要求，窄屏或拖拽至最小宽度时右侧栏丧失关闭入口。
- **可直接落地的修复方案**：
  1. 在 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css#L250) 中添加 `@container inspector (max-width: 440px) { .inspector-ai-label { display: none; } }`，将 `AntiOverfitReportDrawer.tsx:176` 的 `hidden sm:inline` 替换为 `inspector-ai-label`，并精简分段按钮在窄容器下的水平 padding（确保 `360px` 宽时总宽 `<= 330px`，`X` 按钮始终稳居框内）；
  2. 将 `OptimizerPage` 的 `leftWidth`/`rightWidth` 改为保存**用户偏好宽**，渲染时由 `useMemo` 根据最新 `containerWidth` 动态派生 `effectiveLeftWidth` / `effectiveRightWidth`，窗口放宽时自动平滑恢复默认/偏好宽度。

#### `[P1-02]` 前后端 S2 回测周期天数上限（28 天 vs 180 天）与历史归档同步接口契约错配
- **精准定位**：
  - 后端：[rest_routes.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L362)、[rest_routes.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L811-L828)、[schemas.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/config/schemas.py#L394)
  - 前端：[BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L41-L45)、[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L689-L696)、[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L1005-L1010)、[strategyMeta.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/strategyMeta.ts#L6)
- **实测证据 / 复现路径**：后端 `BacktestRunRequest.days` 允许 `2–180` 天、`/backtest/strategies` 元数据声明 options 为 `[3, 7, 14, 28, 60, 90, 180]` 并新增了 `POST /api/v1/market/sync-s2-archive` 用于同步长达 180 天的 Binance Vision OI/买卖比归档数据。但前端 Zod schema 硬编码 `.max(28, "回测天数须在 2–28 之间")`，下拉框仅有 `3/7/14/28/custom`，且 `endpoints.ts` 完全未接入 `/api/v1/market/sync-s2-archive`。
- **风险与影响**：前端既无法利用后端已实现的 60/90/180 天 S2 长周期回测与归档同步，在「历史回测抽屉」点击「回填参数」载入 `days > 28` 的真实后端历史记录时，还会直接触发表单 Zod 校验失败无法运行。
- **可直接落地的修复方案**：将 `BacktestParamsSections.tsx:45` `days` 上限放宽至 `180`，在 `strategyMeta.ts` 与 `BacktestPage.tsx` 补齐 `60 / 90 / 180` 选项，并在 [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts) 接入 `syncS2Archive(symbol, days)`（在 S2 选择 `>28` 天或自定义早于 30 天时提供一键同步历史归档按钮）。

#### `[P1-03]` 同屏/跨页仍残留三处 UTC 与 UTC+8 本地时区混用
- **精准定位**：
  1. 回测页头栏 vs 图表/表格：[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L1228) vs 后端 [backtest.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py#L31) & [backtest_worker.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/backtest_worker.py#L249)
  2. 优化器 WFA 净值曲线 vs 亏损单/盲测窗：[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L126-L133) vs [AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L641) & [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L254)
  3. 账本页「今日」筛选 vs「今日已实现盈亏」KPI：[RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L65-L68) vs [RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L735) & 后端 [repository.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L1170)
- **实测证据 / 复现路径**：
  - 真实后端下，回测顶栏直接渲染后端 UTC 字符串 `metrics.startTime ~ metrics.endTime`，而紧邻的 K 线、净值图与成交明细已改为浏览器本地 UTC+8（同屏相差 8 小时；Mock 模式 [mockData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockData.ts#L554) 用本地时间掩盖了该问题）。
  - 优化器 [OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L126) 直接截断 `c.time.slice(5, 16)`（后端 [portfolio_sim.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/portfolio_sim.py#L32) 与 Mock 均产出 UTC 字符串），与同面板下方 `formatFullTime`（UTC+8）差 8 小时。
  - `/records` 上方 KPI 写明 `UTC 当日已平仓`，下方「今日」快捷按钮却按本地 00:00（UTC+8）截断，每日 00:00–08:00 北京时间对账必然出现 8 小时偏差。
- **风险与影响**：复盘定位 K 线时间、核算当日盈亏与审计盲测截断点时容易出现 8 小时错位。
- **可直接落地的修复方案**：① `BacktestPage` 优先用 `result.klines[0].ts` / 尾棒 `ts` 经 `formatTime`/`formatFullTime` 格式化显示区间；② `OptimizerCharts` 的 X 轴改用 `formatTime(c.ts)` 而非字符串切片 `c.time.slice(5, 16)`；③ `/records` 明确统一口径（要么后端 `todayPnl` 支持传 `tzOffsetMin` 按本地日切，要么前端「今日」筛选标注并与 `todayPnl` 保持同一日切基准）。

#### `[P1-04]` 盘面「当前持仓」粘性 `操作` 列在 `1440×900` 与 `1280×720` 下默认覆盖关键风控数值列
- **精准定位**：[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L573)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L648-L659)
- **实测证据 / 复现路径**：实机测量显示 `当前持仓` 9 列总宽约 `1,069px`，而盘面左侧分栏在 `1440×900` 默认宽约 `999px`、在 `1280×720` 约 `884px`。因为 `操作` 列宽达 `234px` 且设置 `sticky right-0 bg-panel`：
  - `1440×900` 下 `操作` 列直接覆盖 `止损 / 止盈` 列约 `72px`（SL/TP 保护价被截断仅剩半截）；
  - `1280×720` 下完全盖住 `止损 / 止盈` 且压住 `未实现盈亏 (ROE)` 约 `26.6px`。
- **风险与影响**：交易员在最常用的 1440p/1280p 屏幕一眼看不到持仓止损/止盈价与完整浮盈，存在漏盯保护价的实盘操作风险。
- **可直接落地的修复方案**：收紧持仓表格列内边距（`px-2` 替代 `px-3`）、合并「开仓均价 / 标记价」或将 `操作` 列 3 个文字按钮改为紧凑形态（如 `SL/TP` 图标按钮 + `反手` + `平仓`，将操作列宽从 `234px` 压降至 `~145px`），使 9 列总宽在 `960px` 内完整免遮挡展示。

#### `[P1-05]` `KLineChart` 实时 Tick 每帧全量 $O(N \cdot P)$ 重算全部指标、数组无限增长且切指标丢弃实时 K 线；回测同币切换不重置视角
- **精准定位**：
  - [KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L375-L378)（`fitKey` 判断）
  - [KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L395-L495)（指标 `useEffect` 依赖旧 `bars` prop）
  - [KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L595-L662)（实时 `kline:update` 回调）
- **实测证据 / 复现路径**：
  1. `kline:update` 高频回调中，每来一次 Tick 就对整个 `workingBars` 调用全量 `calcSMA`×3、`calcEMA`、`calcBollingerBands`（嵌套双循环 $O(N \cdot 20)$）、`calcDonchian`（$O(N \cdot 20)$）与 `calcMACD` 并仅取最后 1 个元素；且 `workingBars.push(evt.bar)` 没有任何长度上限，长时间开盘（如 1m 周期运行 24h）内存与 CPU 随棒数线性恶化。
  2. 主图叠加指标与 MACD 的 `useEffect` 依赖的是 REST 传入的静态 `[bars, ...]`，而非 `barsRef.current`。实时盘面运行一段时间后，用户勾选/取消任意指标，**所有指标曲线会瞬间回退截断到初始 REST 长度，丢失全部新收线 K 线**。
  3. `lastFitTargetRef` 仅按 `${market}:${symbol}:${interval}` 判断是否调用 `fitContent()`。在 `/backtest` 同一币种同一周期（如 `ETHUSDT 1h`）重新运行不同时间区间或加载另一条历史记录时，`fitKey` 不变，**K 线图不会重置视角**，可能停留在旧时间区间导致画面错位或空白。
- **风险与影响**：长时运行卡顿、指标与最新 K 线脱节、回测历史切换视角错乱。
- **可直接落地的修复方案**：
  1. 为 `workingBars` 设置滑动上限（如 `MAX_LIVE_BARS = 1000`）；对 `SMA`/`BOLL`/`DC20` 尾点计算改为仅取最后 `period` 根的 $O(P)$ 增量计算，对 `EMA`/`MACD` 缓存倒数第 2 根状态实现 $O(1)$ 增量更新；
  2. 指标开关切换时读取 `barsRef.current`（并仅在新 `bars` prop 引用变化时重置 `barsRef.current`）；
  3. 为 `KLineChart` 新增可选 `fitTriggerKey?: string`（在 `BacktestPage` 传入 `result.runId`），变化时必定执行 `fitContent()`。

#### `[P1-06]` SSE 流式对话非 2xx 错误暴露裸 JSON、损坏帧与中途断流静默丢内容；`OptimizerProposalCard` 提交态刷新丢失
- **精准定位**：
  - [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L1014-L1038)
  - [AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L380-L418)
  - [OptimizerProposalCard.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/OptimizerProposalCard.tsx#L21-L23)、[useOptimizerStore.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/stores/useOptimizerStore.ts#L25)
- **实测证据 / 复现路径**：
  1. `streamAgentChatMessage` 在 `!resp.ok` 时直接 `throw new Error(errText.slice(0, 200))`，未像 `http.ts` 一样解析 FastAPI 返回的 `{ code, message }`，导致如超 4000 字符报错时 Toast 直接弹出原始 JSON 字符串 `{"code":"MESSAGE_TOO_LONG","message":...}`。
  2. 若网络代理中途正常断开连接或 `done` 帧 JSON 损坏被 L1036 `catch {}` 吞掉，`streamAgentChatMessage` 正常 resolve 却未触发 `done` 回调：`AgentWorkspace` 退出 `try` 后 `finally` 设 `streaming = false`，**既未清空 `streamContent`/`streamProposals` 也未将其落入 `messages` 列表**，已流式输出的全部内容在界面瞬间消失！
  3. `submittedProposals` 仅存于非持久化 Zustand 内存，刷新页面后历史消息中已启动过的提案卡片重新变回「待人工确认」并开放「确认并启动优化」按钮，易触发重复启动。
- **风险与影响**：断流时丢弃 AI 审计结论与提案卡；刷新后可能重复提交相同优化实验（触发后端盲测区间防重叠报错或浪费算力）。
- **可直接落地的修复方案**：
  1. SSE `!resp.ok` 复用 `http.ts` 的错误体解析逻辑提取 `message`；`streamAgentChatMessage` 返回是否收到 `done` 帧（或在 `AgentWorkspace` 维护 `receivedDone` 标记），若流正常结束却未收到 `done` 且有累计内容，保留截断消息并主动 `invalidateQueries(["agent-messages", resolvedTid])` 与后端对账；
  2. 在 `AgentWorkspace` / `OptimizerProposalCard` 中将 `submittedProposals` 持久化至 `localStorage`（或依据当前线程后续 `system_card` 消息的 `session_launched` 自动识别已提交状态），并为 `handleLaunch` 增加同步 `ref` 锁防同帧连点。

#### `[P1-07]` 优化工作台隐藏侧栏缺少 `inert` 导致键盘 Tab 焦点穿透不可见 DOM，且 `< 992px` 视口右侧栏裁切
- **精准定位**：[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L661-L671)、[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L860)、[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L1083-L1094)
- **实测证据 / 复现路径**：
  1. 左右侧栏收起时通过 `width: 0; opacity: 0; pointer-events-none` 保持 DOM 常驻，但未加 `inert` 属性与 `aria-hidden="true"`，按 `Tab` 键仍可聚焦到不可见的搜索框、删除按钮、6 个 Tab 及参数包激活按钮，按 `Enter` 会盲触发隐藏按钮！
  2. 当三栏同时展开且浏览器窗口宽度 `< 992px`（`52 + 200 + 380 + 360 = 992px`）时，`clampPanelsToContainer` 受下限限制停止收缩，外层 `overflow-hidden` 直接裁切掉右侧工作栏右半边（包含关闭按钮）。
- **风险与影响**：键盘可访问性破损且存在盲触发风险；半屏分屏窗口下右侧栏被截断不可操作。
- **可直接落地的修复方案**：在收起态的外层容器同步设置 `aria-hidden={!open}` 与原生 `inert={!open}`（React 19 原生支持 boolean `inert`）；在 `< 1040px` 视口展开右侧栏时自动收起左侧对话栏（互斥优先），确保三栏总宽永不超容器。

#### `[P1-08]` 图表轴标签压盖、优化轮次 0/1 索引混用与退化阈值文案与后端判定存在漂移
- **精准定位**：
  - [OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L118-L154)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L211)
  - [SyncedEquityChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/SyncedEquityChart.tsx#L305-L315)
  - [AiAuditTimeline.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AiAuditTimeline.tsx#L66)
  - [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L416-L443)、[DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L533-L585) vs 后端 [drift_monitor.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/drift_monitor.py#L254-L270)
- **实测证据 / 复现路径**：
  1. **实机验证压盖**：`WfaEvolutionCharts` 上网格 `top: 28, height: "54%"` 结束于 `185px`，下网格 `top: "70%"` 始于 `203px`，`yAxis[1].name = "回撤%"` 直接叠压在上图底部刻度 `500` 上；`SyncedEquityChart` 回撤 Pane 仅高 `58px`，`lastValueVisible: true` 红色标签压住 Y 轴刻度。
  2. **轮次编号同屏矛盾**：顶栏与 `SessionSummaryCard` 均按 1-based 显示 `R1/3`、`R2/3`、`R3/3`，而 `OptimizerCharts.tsx:211` 显示 `R0 / R1 / R2`，`AiAuditTimeline.tsx:66` 显示 `Round 0 · Attempt 1`。
  3. **退化阈值文案与后端逻辑不一致**：后端 `drift_monitor.py:255-266` 实际判定为：滑点 L1 `> 1.8x`、连亏 L1 `>= ceil(1.1×MCL)` / L2 `>= ceil(1.4×MCL)`、PF L1 `< 0.85` / L2 `< 0.70`、Page-Hinkley 仅 L2 `>= 4.5`（无 L1 线）；而前端卡片写为 `警示 1.5x / 越界 2.0x`、`警示 80% / 越界 100%`、`L1 ≥ 3.0 / L2 ≥ 4.5`，可能误导用户对告警触发时机的理解。
- **风险与影响**：图例刻度遮挡影响读数；轮次编号混乱导致对照审计轨迹错位；退化红线文案与实盘自动降仓阈值不符。
- **可直接落地的修复方案**：① `WfaEvolutionCharts` 上网格改为 `height: "48%"`、下网格 `top: "72%", height: "18%"` 或将「回撤%」移至标题；`SyncedEquityChart` 关闭 `ddSeries` 的 `lastValueVisible`（左上角图例已展示最大回撤）或增大容器高度；② 全站统一 1-based 轮次显示 `第 {roundIndex + 1} 轮` / `R{roundIndex + 1}`；③ 将 `DriftStatusPanel` 4 项阈值与提示文案精确对齐 `drift_monitor.py` 规则。

#### `[P1-09]` 参数包激活漏清 `["settings"]` 缓存，且 Mock 模式下参数包激活/盲测解封/退化重置/LLM 设置保存均失真
- **精准定位**：
  - [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L615-L620)
  - [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L698-L742)
  - [mockOptimizerData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockOptimizerData.ts#L606-L650)
  - [mockData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockData.ts#L996-L1030)
- **实测证据 / 复现路径**：
  1. **真实模式缓存不一致**：在 `/optimizer` 激活新参数包后，`OptimizerPage.tsx:615` 刷新了 `optimizer-profiles`/`optimizer-meta`/`optimizer-detail`，**唯独漏了 `queryClient.invalidateQueries({ queryKey: ["settings"] })`**，导致跳转到 `/settings` 时「当前 S1 参数包」仍显示旧值（直到 60s 过期）。
  2. **Mock 状态失真**：① `unsealOptimizerHoldout(sessionId)` 未传 `sessionId` 给 `unsealMockHoldout()`，且硬编码 `profileId: "s1_donchian_20261227_demo01"`（解封 2 次即产生重复 React Key）；② `activateStrategyProfile` 在 Mock 下未修改 `mockProfiles` 数组，触发 refetch 后状态立刻回退回 `CANDIDATE`；③ `updateMockSettings` 漏保存 `optLlmBaseUrl`/`optLlmApiKey`/`optLlmModel`/`optLlmTimeoutSec`。
- **风险与影响**：真实模式下设置页显示过期生效参数包；Mock 模式下核心人机共决闭环（解封 → 激活 → 配置验证）无法真实演练。
- **可直接落地的修复方案**：在 `OptimizerPage.tsx:615` 补充 `queryClient.invalidateQueries({ queryKey: ["settings"] })`；修复 `mockOptimizerData.ts` 按 `sessionId` 解封、动态生成唯一 `profileId`、在内存持久化激活状态，并在 `updateMockSettings` 同步持久化 LLM 4 个字段。

#### `[P1-10]` `CreateOptimizerModal` 越界输入被静默钳制；盘面「一键反手」仍为前端非原子编排
- **精准定位**：
  - [CreateOptimizerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/CreateOptimizerModal.tsx#L119-L125)
  - [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1577-L1605)
- **实测证据 / 复现路径**：
  1. `CreateOptimizerModal` 使用 `Math.max(6, Math.min(24, Number(lookbackMonths) || 12))` 等语句，若用户输入 `3`（月）或 `50`（USDT）或清空为空串，界面**无红框、无错误提示**，提交时直接静默按 `6` 月 / `500` USDT 发出请求。
  2. 盘面「一键反手」虽已补齐 `maxSingleOrderUsdt` 拦截、胖手指提示、提交期间禁关弹窗与半失败告警，但本质仍是前端串行 `closePosition` → `placeOrder`，后端尚未提供原子/单幂等 ID 的 `/api/v1/trading/positions/reverse` 接口（若平仓后浏览器断网/刷新则无恢复跟踪）。
- **风险与影响**：用户在优化弹窗以为按自己输入的参数运行，实际跑了完全不同的默认/钳制值；反手在极端网络抖动下仍有半成功风险。
- **可直接落地的修复方案**：为 `CreateOptimizerModal` 全部基础数字字段补齐显式范围校验、`invalid` 态与底部报错汇总（禁止越界时提交而非静默钳制）；中长期在后端增加 `/api/v1/trading/positions/reverse` 原子编排接口替代前端两步请求。

---

### P2 — 中等一致性、Markdown 稳定性、IME 与交互体验缺陷

#### `[P2-01]` 生产构建触发 CSS 压缩语法警告（正则被 Tailwind 误扫）且 `charts-echarts` 仍超 500 kB
- **精准定位**：[mockOptimizerData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockOptimizerData.ts#L519)、[vite.config.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/vite.config.ts#L30-L35)
- **实测证据 / 复现路径**：`mockOptimizerData.ts:519` 的 `.replace(/[-:T.Z]/g, "")` 中的 `[-:T.Z]` 被 Tailwind v3 内容扫描器误识别为任意 CSS 属性语法，生成非法规则 `.\[-\:T\.Z\] { -: T.Z; }`，导致 Vite `esbuild css minify` 报 `[css-syntax-error]` 告警；同时 `charts-echarts` 合并了回测页与优化页 4 种图类，产物 `536.04 kB` 仍触发 Rollup `> 500 kB` 警告。
- **风险与影响**：构建日志存在 CSS 语法错误告警与垃圾规则注入；大 Chunk 影响首次访问图表页解析速度。
- **可直接落地的修复方案**：将正则改为 `new RegExp("[-:T.Z]", "g")` 或 `/[\-:T\.Z]/g`（打破 `[prop:val]` 匹配模式）即可彻底消除 CSS 告警；可按需将 `ScatterChart` / `LineChart` 与 `HeatmapChart` 或按路由保留独立分包以压至 `< 500 kB`。

#### `[P2-02]` `MarkdownRenderer` 存在流式代码块跳动、公式乘号误转斜体与表格转义缺陷
- **精准定位**：[MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L5-L33)、[MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L69-L73)、[MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L200-L235)、[MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L268)
- **实测证据 / 复现路径**：
  1. **XSS 安全审计结论**：组件全程采用 React JSX 渲染，**未渲染任何 `<a>`/`<img>`/`dangerouslySetInnerHTML`**，无 XSS 注入面。
  2. **流式未闭合代码块抖动**：L268 `content.split(/```([\s\S]*?)```/g)` 仅匹配完整闭合块；流式输出代码段尚未收到尾部 ```` ``` ```` 前，Python 注释 `# ...` 会被误渲染为 `<h1>`、`-` 误渲染为列表，闭合瞬间剧烈跳动。
  3. **量化公式乘号损坏**：L6 正则 `\*[^*\n]+\*` 会把 AI 解释公式中的 `2 * ATR * 1.5` 误解析为 `2 `<em>` ATR `</em>` 1.5`，直接吞掉两个乘号 `*`！
  4. **嵌套与扩展缺口**：`` **`adx_threshold`** `` 在 `<strong>` 内保留原始反引号；`#### 四级标题` 未处理直接原样显示 `####`；`parseTableRow` 直接 `.split("|")` 会切碎表格单元格内的 `` `a | b` `` 或 `\|`；超长 64 位 SHA256 在 `<code>` / 列表项内缺 `break-all`。
- **风险与影响**：量化策略公式被破坏（乘号消失引发严重语义误读），流式输出闪烁，长指纹撑破布局。
- **可直接落地的修复方案**：改为状态机按行解析（遇到未闭合 ```` ``` ```` 立即进入流式 `CodeBlock`）；斜体正则限制起止边界不邻接空格（`/(?<!\s)\*(?!\s)[^*\n]+?(?<!\s)\*/`）；支持 `####`、`~~删除线~~`、安全白名单 `https?://` 链接、加粗内部递归 `renderInline` 及 `<code>` 的 `break-all`。

#### `[P2-03]` 全站仍残留零星裸英文枚举、状态词与单位不一致
- **精准定位**：
  - [SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L954)、[SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L1166-L1185)（实机截图 [final_step_56.png](file:///C:/Users/ascrm/.gemini/antigravity/brain/e2552432-becb-42f5-9a1f-b9ed72b244a2/browser_evidence/dce76c7a-a574-411f-a52f-5804ee41002d/final_step_56.png) 直接可见 `CONNECTED`、`ALIVE`、`Spot: connected · Fut: connected · Priv: idle`）
  - [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L236)（`已密封 (SEALED)`）、[DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx#L453-L458)（裸 `s1_donchian` 与 `PAPER`/`LIVE`）
  - [AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L503)（`Fold #1`）、[AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L577)（`净盈亏(U)`）、[AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx#L626)（`2.0h` 未复用 `formatDuration`）
  - [OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L139)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L578)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L636)（混用 `U` 与 `USDT`）
- **风险与影响**：破坏全站中文化专业终端一致性。
- **可直接落地的修复方案**：复用 `formatStrategyName`、`formatTradingMode`、`formatDuration`，在 `format.ts` 补充 `formatWsStatus` / `formatStreamState`，全站金额单位统一为 `USDT`、`Fold #N` 改为 `第 N 折`、移除 `(SEALED)` 裸枚举。

#### `[P2-04]` 多处文本输入缺失中文 IME 防误发保护与残留 2 处裸 `<input>`
- **精准定位**：
  - [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L777-L788)（对话重命名：裸 `<input>` 且 `Enter` 无 IME 保护）
  - [SymbolPickerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/market/SymbolPickerModal.tsx#L627)、[SymbolPickerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/market/SymbolPickerModal.tsx#L690)、[SymbolPickerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/market/SymbolPickerModal.tsx#L934)、[SymbolPickerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/market/SymbolPickerModal.tsx#L1029)（选币搜索框为裸 `<input>`；新建分组/重命名分组/搜索回车均无 `!e.nativeEvent.isComposing && e.keyCode !== 229` 判断）
- **风险与影响**：中文拼音输入分组名或重命名对话时，按回车确认候选词直接提交未拼完的拼音字母。
- **可直接落地的修复方案**：统一抽离 `isImeEnter(e)` 辅助函数接入上述 4 处 `Enter` 处理，并将 2 处裸 `<input>` 替换为 `Input` 封装或统一暗色输入样式类。

#### `[P2-05]` 跨页入口衔接、筛选滚动重置与小屏截断细节
- **精准定位 & 实测证据**：
  1. [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L462-L466)：L2/L3 全局退化横幅点击「查看退化监控」仅调用 `navigate("/optimizer")`，未调用 `useOptimizerStore.getState().openDriftModal("drift")`，用户落地后看不到退化面板。
  2. [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L166-L175)：后端 [drift_monitor.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/drift_monitor.py#L304) 对 `DRIFT_RECOVERED` 发送 `level: "INFO"`，前端将其落入 `else` 弹黄色 `toast.warning`（应为 `toast.success` / `toast.info`）。
  3. [CommandMenu.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/CommandMenu.tsx#L222)：在 `/optimizer` 按 `Ctrl+K` 选择「打开 AI 量化审计助手」调用 `setAgentOpen(true)`，当下无效果（该路由不渲染 `AgentChatDrawer`），但切去其他页面时会突然意外弹出抽屉；应像 [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L228) 一样区分路由。
  4. [AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx#L180)：未监听 `Escape` 键关闭（实机确认按 `Esc` 无效）。
  5. [OptimizerSessionsDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerSessionsDrawer.tsx#L73-L79) 与 [BacktestHistoryDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestHistoryDrawer.tsx#L98-L103)：筛选条件变更时未重置 `scrollRef.current.scrollTop = 0`，下滚后切小结果集可能白屏。
  6. [BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L1318-L1324)：实机验证 `1440×900` / `1280×720` 下 KPI 卡片 1 副文本截断（`基准 +1...`），`成交明细` 最右 `原因` 列裁切。

---

### P3 — 工程债务与细节打磨

#### `[P3-01]` 核心页面与 API 文件体积严重膨胀（7 个文件 > 1,000 行）
- **精准定位**：`TerminalPage.tsx` (1,735)、`BacktestPage.tsx` (1,512)、`SettingsPage.tsx` (1,385)、`SymbolPickerModal.tsx` (1,271)、`OptimizerPage.tsx` (1,091)、`endpoints.ts` (1,036)、`RecordsPage.tsx` (1,025)。
- **风险与影响**：单文件耦合多个业务领域与状态，重构冲突率高、难以编写细粒度单测。
- **可直接落地的修复方案**：按领域拆分 `api/{market,trading,backtest,records,settings,optimizer,agent}.ts` 与 `pages/terminal/*`、`pages/settings/*`、`pages/optimizer/*` 子模块。

#### `[P3-02]` 工程质量门禁缺位与残留细项
- **精准定位**：[package.json](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/package.json#L6-L11)、[AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx#L428)、[BacktestCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/BacktestCharts.tsx#L153)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L419)、[KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L431)
- **实测证据 & 建议**：
  1. 缺少 ESLint 与 Vitest（至少应为 `math.ts`、`format.ts`、`http.ts`、`MarkdownRenderer.tsx`、S2 回测回填映射与 SSE 解析补单测）；清理 `AgentWorkspace.tsx:428` 失效 `eslint-disable` 注释（用 `useCallback` 或 ref 封装 `sendMessage`）。
  2. 将 3 处图表硬编码色（热力图过渡色 `#3b1d24`/`#0e3325`、MA25 紫色 `#a855f7`）收入 `index.css` / `chartTheme.ts`。
  3. 后端已提供 `GET /api/v1/settings/audit`（配置审计日志）与 `POST /api/v1/market/sync-s2-archive`，可在设置页/回测页按需接入。

#### `[P3-03]` 细微精度、语义地标与冗余请求优化
- **精准定位**：
  - [SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L232)、[SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L456) 与 [RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L254)（百万成交额/累计成本仍用原生浮点运算，建议改用 `toDec`）；
  - [RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L622)（CSV 导出文件名 `new Date().toISOString().slice(0, 10)` 使用 UTC 日期，应改为本地日期）且页面外层缺少 `<main>` 语义地标；
  - [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L965)（Mock 提案文案写「请点击**上方**卡片确认」，但卡片实际渲染在正文**下方**）；
  - [OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx#L557-L660)（`AttributionCharts` 在空数据时未清空并显示「暂无数据」空态占位）；
  - [OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx#L369-L374)（`detailQuery` 在右侧栏关闭时仍每 4s 轮询运行中详情，且 `AppShell` 与 `OptimizerPage` 对 `["drift-status"]` 双重轮询）；
  - [MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx#L44)（`CodeBlock` 的 `1500ms` `setTimeout` 卸载未清理）。

---

## 3. 历史审计（`FRONTEND_GLOBAL_AUDIT.md`）回归与 `docs/优化方案.md` 闭环核查表

### 3.1 `FRONTEND_GLOBAL_AUDIT.md` 逐项回归核查

| 原编号 | 历史问题摘要 | 当前状态 | 核查定位与说明 |
| :---: | --- | :---: | --- |
| `P0-01` | `BacktestPage.tsx:387` 类型错误阻断 `build` | **回归（新阻断点）** | 原 `BacktestPage.tsx` `S1Timeframe` 已修复，但新增的 [BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L7) 未使用 `DEFAULT_S2_PARAMS` 再次阻断 `typecheck` 与 `build`（见 `P0-01`） |
| `P0-02` | S2 回测历史契约错配（筛选消失/裸ID/错填S1） | **已关闭** | [strategyMeta.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/strategyMeta.ts#L106-L157)、[BacktestHistoryDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestHistoryDrawer.tsx#L85)、[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L653) 统一映射（新增 S2 `days>28` 契约缺口记入 `P1-02`） |
| `P0-03` | 盘面「一键反手」非原子双请求且跳风控 | **部分修复** | [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1560-L1605) 已补齐 `maxSingleOrderUsdt` 拦截、胖手指告警、提交锁与半失败告警+快照重拉；仍缺后端原子接口（见 `P1-10`） |
| `P0-04` | 下单/改 TP/SL 缺方向校验、单笔上限与 `Decimal` | **已关闭** | [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1085-L1135) 与 [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1486-L1538) 已接入 `toDec`、多空方向校验、`maxSingleOrderUsdt` 与保证金校验 |
| `P0-05` | `http.ts` 吞没非 JSON 5xx 与 FastAPI 422 数组详情 | **已关闭** | [http.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/http.ts#L50-L97) 已独立 `try/catch` 解析并兼容 FastAPI 数组型 `detail`（SSE 流报错解析欠缺记入 `P1-06`） |
| `P0-06` | `wsClient` 切模式漏清缓冲、STALE 过激、PONG 假 0ms | **已关闭** | [wsClient.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/services/wsClient.ts#L92-L96)、[wsClient.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/services/wsClient.ts#L283)、[wsClient.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/services/wsClient.ts#L317) 已清缓冲、放宽至 `6500ms` + `visibilitychange` 补心跳、校验 `msg.ts` |
| `P0-07` | Mock 快照污染 Zustand Action、平仓漏 `side`、`barCache` 漏 `market` | **已关闭** | [endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts#L78-L93) 已抽离 `pickSnapshotFromStore`、`closePosition` 匹配 `side`、[mockWsEngine.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockWsEngine.ts#L70) 已补 `market` 维度与重连事件 |
| `P1-01` | 全站时区混乱（UTC vs UTC+8） | **部分修复** | `KLineChart`/`SyncedEquityChart` 已本地化、`RecordsPage`/`BacktestPage` 自定义日期统一本地；但仍残留 3 处 UTC/UTC+8 混用（见 `P1-03`） |
| `P1-02` | `SyncedEquityChart` 重播按钮压 Y 轴与双轴叠压 | **部分修复** | 重播按钮已迁至顶栏、回撤迁至独立 Pane 1、关闭 `benchSeries` 轴标；但回撤 Pane 高度仅 58px 导致 `-3.59%` 标签仍压 Y 轴刻度（见 `P1-08`） |
| `P1-03` | 盘面 TP/SL 残留原生 checkbox | **已关闭** | [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx#L1217) 已替换为 Radix `Switch` |
| `P1-04` | 多处裸英文枚举与 ECharts tooltip 未转义 | **部分修复** | `TerminalPage` 挂单、`BacktestCharts`（含 `escapeHtml`）、`RecordsPage` 划转/角色均已修复；但 `SettingsPage` / `DriftStatusPanel` / `AntiOverfitReportDrawer` 仍有残留（见 `P2-03`） |
| `P1-05` | 缺千分位、零值符号、低价截断、单位/口径不一 | **已关闭** | [format.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/utils/format.ts#L5-L75) 已补千分位、去零值 `+`、动态低价精度（最高 10 位）、统一 `K/M/B` 与中文时长、修正 `/records`「今日已实现盈亏」文案 |
| `P1-06` | 盘面窄屏裁切、禁用按钮低对比度、Mock 断线误导文案 | **部分修复** | 禁用态对比度与 Mock 断线文案已修复；但持仓粘性 `操作` 列在 `1440`/`1280` 遮盖 `止损/止盈` 与 `未实现盈亏`（见 `P1-04`） |
| `P1-07` | 弹窗提交中可关闭、`KillSwitchModal` 文案不严谨 | **部分修复** | `DialogContent` 新增 `preventClose`，`KillSwitchModal` 与 `TerminalPage` 弹窗已修；但新增的 `HoldoutVaultSection` / `StrategyProfilesSection` 确认弹窗提前关闭导致锁失效（见 `P0-04`） |
| `P1-08` | `KLineChart` 切指标重建副图且实时 Tick 不更新指标 | **部分修复** | 已拆分 4 个独立 `useEffect` 与 MACD 复用；但引入了每帧全量重算性能退化与切指标丢弃实时棒问题（见 `P1-05`） |
| `P1-09` | `useWatchlistStore` 静态引 Mock、同步失败无重试、默认名「合约」 | **已关闭** | 已改为动态 `import()`、增加 `retrySync` Toast 按钮、默认分组更名「默认自选」 |
| `P1-10` | `Ctrl+K` 跨页割裂、`1–8` 缺修饰键屏蔽、`CommandMenu` 先截后搜 | **已关闭** | [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L220-L256) 与 [CommandMenu.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/CommandMenu.tsx#L73-L86) 已全部修复 |
| `P1-11` | `/records` 搜索无防抖、占位符错、CSV 仅导当前页、币种受限 | **已关闭** | [RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L118-L135)、[RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L597-L619) 已实现 300ms 防抖、全市场币种、多页循环导出与中文方向 |
| `P1-12` | 循环分包警告与两大超大 Chunk | **部分修复** | 循环分包与主包 733 kB（降至 182 kB）已彻底解决；`charts-echarts` 降至 `536.04 kB` 仍略超 500 kB（见 `P2-01`） |
| `P1-13` | `/settings` 切模式不同步、切网关不清缓存、测试连接无提示 | **已关闭** | [SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L472-L480)、[SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L540)、[SettingsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/SettingsPage.tsx#L774) 已全部修复 |
| `P1-14` | StrictMode 订阅翻倍与 `focusRange`/回放互斥 | **已关闭** | [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx#L204-L212)、[KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx#L290)、[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L1553) 已配对清理与互斥保护 |
| `P2-01`~`P2-05` | 大文件拆分、色板、冗余依赖/字体、A11y、大屏留白 | **部分修复** | 两代色板、冗余字体、`@radix-ui/react-tooltip`、DatePicker 嵌套 button、拖拽 `onDragEnd`、`/settings` 1920 居中、`NumberInput` 粘贴逗号、Toast 位置均已关闭；**大文件拆分、ESLint/单测与部分细节仍存在**（见 `P3-01`~`P3-03`） |

### 3.2 `docs/优化方案.md` 重构落地核验

| 方案承诺核心能力 | 落地状态 | 偏差定位 |
| --- | :---: | --- |
| 平级三栏无遮罩分屏 + 拖拽调宽 + 双击复位 + `localStorage` 持久化 + 收起防折行动画 | **基本达标（2 处缺陷）** | 缩窄后不自动恢复偏好宽（`P1-01`）；隐藏侧栏无 `inert` 且 `<992px` 裁切（`P1-07`） |
| 左侧栏搜索图标化滑出（含 `Esc` 与筛选提示点）+ 时间分组 + 删除确认 | **已落地（1 处小缺陷）** | 内联重命名仍为裸 `<input>` 且缺 IME 保护（`P2-04`） |
| 顶栏全控件统一 `h-8` + 增强实验选择器 + 硬风控并入「系统状态」 | **已落地** | 实机验证所有顶栏控件均为 `32px` 对齐 |
| 对话主舞台：左侧圆点导航轨（Hover 预览 + 跳转高亮）+ 回顶/回底按钮 + 去框化流 + IME 保护 + 骨架屏 | **基本达标（2 处缺陷）** | 流式切线程串写 & Mock 重复 Key（`P0-05`）；`MarkdownRenderer` 乘号/未闭合代码块缺陷（`P2-02`） |
| 右侧工作栏 360~860px 原生 `@container` 自适应 + 吸顶 6 Tab + 报告/记录双视图 + 图表 rAF 防抖 | **未完全达标** | 顶栏 `问 AI 审计` 误用视口 `sm:inline` 导致 `360px` 挤飞 `X` 按钮（`P1-01`）；WFA Y 轴 `500` 与 `回撤%` 叠压（`P1-08`）；记录列表筛选不回顶（`P2-05`） |
| 全套三段式弹窗 + 统一 `ConfirmActionDialog` + 退化健康度进度条 + 硬风控只读 Tab + 4 维搜索范围条 | **未完全达标** | 解封/激活弹窗提交前即关闭导致 `loading` 锁失效、重置退化漏接 `ConfirmActionDialog`（`P0-04`）；退化阈值文案与后端微漂（`P1-08`）；基础输入框越界静默钳制（`P1-10`） |

---

## 4. 修复执行路线图

### Wave 1：编译止血与交易/人机共决安全红线（全部 P0 — 发版前置必做）
1. **恢复构建门禁**（`P0-01`）：清理 [BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx#L7) 未使用导入。
   - **验收**：`npm --prefix frontend run typecheck` 与 `npm --prefix frontend run build` 均退出码 `0`。
2. **交易终端熔断与防错单防线**（`P0-02`、`P0-03`）：修改 [AppShell.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/layout/AppShell.tsx)、[TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx)。
   - **验收**：触发 Kill Switch 后所有路由顶部显示红色高危横幅，「手动下单」与「自动策略」启动按钮立即锁死；切换币种自动清空旧价格/数量/TP/SL 并关闭胖手指确认框；保护价校验使用实时标记价。
3. **优化工作台危险操作确认锁闭环**（`P0-04`）：修改 [DriftStatusPanel.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/DriftStatusPanel.tsx)、[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx)。
   - **验收**：盲测解封、参数包激活在请求完成前确认弹窗保持打开并锁定关闭；点击「复盘后重置为正常」必须经 `ConfirmActionDialog` 二次确认。
4. **AI 对话状态机与全局抽屉安全加固**（`P0-05`、`P0-06`）：修改 [AgentWorkspace.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentWorkspace.tsx)、[AgentChatDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/AgentChatDrawer.tsx)、[endpoints.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/endpoints.ts)。
   - **验收**：连续多轮对话 0 Console Error；流式输出中途切换/新建/删除线程不串写内容、不破坏新流停止按钮；全局 `Ctrl+J` 抽屉删除有二次确认、IME 回车不误发、支持提案卡渲染与 `Esc` 关闭。

### Wave 2：契约对齐、核心布局与高频图表修复（全部 P1）
1. **优化工作台自适应与状态完整性**（`P1-01`、`P1-06`、`P1-07`、`P1-08`、`P1-09`、`P1-10`）：修改 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css)、[AntiOverfitReportDrawer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/AntiOverfitReportDrawer.tsx)、[OptimizerPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/OptimizerPage.tsx)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx)、[CreateOptimizerModal.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/CreateOptimizerModal.tsx)、[OptimizerProposalCard.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/OptimizerProposalCard.tsx)、[mockOptimizerData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockOptimizerData.ts)、[mockData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockData.ts)。
   - **验收**：右侧栏拖至 `360px` 关闭 `X` 按钮完全可见且窗口放大自动恢复偏好宽；隐藏侧栏 `inert` 生效；WFA 与回撤图零轴标重叠；参数包激活联动刷新 `["settings"]`；越界表单显式拦截。
2. **S2 回测契约与全站时区统一**（`P1-02`、`P1-03`）：修改 [BacktestParamsSections.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/BacktestParamsSections.tsx)、[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx)、[strategyMeta.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/backtest/strategyMeta.ts)、[RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx)、[OptimizerCharts.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/optimizer/OptimizerCharts.tsx)。
   - **验收**：S2 支持 `2–180` 天并可一键同步归档；5 大页面同屏图表/表头/表格/筛选器时间零 8 小时偏差。
3. **盘面窄屏持仓表与 `KLineChart` 性能重构**（`P1-04`、`P1-05`）：修改 [TerminalPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/TerminalPage.tsx)、[KLineChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/KLineChart.tsx)、[SyncedEquityChart.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/charts/SyncedEquityChart.tsx)。
   - **验收**：`1440×900` 与 `1280×720` 下持仓 `止损 / 止盈` 与 `未实现盈亏` 零遮挡；实时 Tick 仅做 $O(1)/O(P)$ 增量指标更新、切指标保留实时棒、回测切历史必重设视角。

### Wave 3：构建告警清零、文案/Markdown 打磨与工程门禁（P2 & P3）
1. **消除构建告警与分包优化**（`P2-01`）：修复 [mockOptimizerData.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/mock/mockOptimizerData.ts#L519) 正则写法消除 CSS 压缩报错；优化 ECharts 分包压至 `< 500 kB`。
2. **Markdown、全局中文化、IME 与细节收口**（`P2-02`~`P2-05`、`P3-03`）：升级 [MarkdownRenderer.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/agent/MarkdownRenderer.tsx) 状态机与公式保护；清零 `SettingsPage`/`DriftStatusPanel`/`AntiOverfitReportDrawer` 英文枚举与 `U` 缩写；补齐 `SymbolPickerModal`/`OptimizerPage` IME 保护与抽屉滚动归零；修正 `AppShell` 退化横幅联动打开弹窗与 `INFO` 通知着色。
3. **架构拆分与工程门禁建设**（`P3-01`、`P3-02`）：逐步拆分超千行页面与 `endpoints.ts`；引入 ESLint + Vitest 核心单测套件纳入发版门禁。