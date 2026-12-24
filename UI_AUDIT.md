# 量化交易终端实机 UI/UX 验收报告（UI_AUDIT）

> **审查立场**：资深金融交易终端（参考 Binance / TradingView / Hyperliquid）产品体验审查  
> **规格依据**：`docs/前端方案.md`（工作区根目录未单独存放 `FRONTEND_SPEC.md`，该文档即前端开发规格书原文）  
> **代码改动**：**0 文件**（全程严格只读审查，仅新增本报告 `UI_AUDIT.md`）  
> **问题统计**：**P0 阻断交互 5 项** ｜ **P1 明显视觉或布局瑕疵 11 项** ｜ **P2 专业度打磨 5 项**

---

## 1. 验收环境与实机执行矩阵

- **本地服务**：`cd frontend && npm run dev`（默认端口 `5173` 已被占用，Vite 自动切换至 `http://127.0.0.1:5174/`）。
- **视口覆盖**：`1440×900` 与 `1920×1080` 双桌面视口。
- **数据源说明**：验收时本地后端 Gateway（`127.0.0.1:8000`）与 Redis（`redis://127.0.0.1:6379/0`）处于存活状态。冷启动阶段直连实时后端完成了基线采集；随后通过 `/settings` 开启「前端 Mock 离线调试模式」完成四页全量巡检；断线模拟阶段通过临时将浏览器客户端 `WebSocket URL` 指向无效端口 `ws://127.0.0.1:19999/ws` 并关闭 Mock 触发真实断线保护，验毕已恢复为 `ws://127.0.0.1:5174/ws` 并重开 Mock。
- **实机截图证据**（全部来自内置浏览器各轮最新截图，以 `high` 分辨率逐张审查）：
  - `/terminal` @ `1440×900`（Mock 正常态）：`final_step_30.png`
  - `/terminal` @ `1440×900`（MACD + 拖拽分屏 + `Ctrl+K` 命令面板）：`final_step_67.png`
  - `/terminal` @ `1920×1080`（真实断线告警 + 锁定下单按钮）：`final_step_81.png`
  - `/backtest` @ `1440×900`（回测结果态，双图压扁至 `18px`）：`final_step_121.png`
  - `/backtest` @ `1920×1080`（双图压扁至 `238px` + 散点图裁切 + 表头穿透重叠）：`final_step_129.png`
  - `/records` @ `1440×900`（`成交明细` 下滚 `300px`，表头滚出 + 分页浮叠 + 徽章错色）：`final_step_163.png`
  - `/records` @ `1920×1080`（`已实现盈亏` Tab，分页条被表体遮挡穿透）：`final_step_169.png`
  - `/settings` @ `1440×900`（`策略与风控护栏`，非法值静默无反馈 + 白色微调箭头）：`final_step_190.png`
  - `/settings` @ `1920×1080`（`环境与账户`，`LIVE` 确认框 + 连通性自检 + 左右 `398px` 留白）：`final_step_198.png`

### 7 项核心交互实测结果

| 序号 | 核心交互 | 实测结果 | 关键异常摘要 |
| --- | --- | --- | --- |
| 1 | 切换 K 线周期（`1m`–`1d` + 快捷键 `1`–`6`） | 部分异常 | 按钮与数字键 `1`/`4` 均响应，但 Mock 各周期价位相互独立、切换时价格轴剧烈跳变（如 `1m` `3163.18` vs `1h` `3349.41`）且强制重置缩放 |
| 2 | 开关技术指标（MA / EMA200 / BOLL / DC20 / VOL / MACD / 持仓线 / 买卖点） | 异常 | `MACD` 无独立副图分隔线且与 `VOL`/价格区挤压重叠；`买卖点` 开关无数据源（零标记变化）；切换指标强制 `fitContent()` 重置缩放；无左上角 OHLCV 数值图例 |
| 3 | 拖拽分屏面板（横向 & 纵向 `PanelResizeHandle`） | 部分异常 | 轮次 2 实测拖拽横条（`-97.42px`/`+28.23px`）与纵条（`-60px`）后 K 线 canvas 可自适应；但轮次 1 初次进入 `1440×900` 时 canvas 曾卡在 `656×522`（留 `360px` 右侧黑边并裁切底部 `18px`） |
| 4 | 打开 `Ctrl+K` 命令面板 | 部分异常 | `Ctrl+K` 可呼出、方向键可切换、`Escape` 可关闭；但右上角关闭按钮 `X` 与搜索框右侧 `24px` 重叠，列表限高裁切底部指令，缺 `DialogDescription` 与关闭按钮 `aria-label` |
| 5 | 触发模拟断线状态 | 阻断/有安全缺口 | 顶栏切为红点 `WS 断开`、出现黄色告警条、右下角下单按钮禁用；但「启动引擎」「立即扫一轮」、3 条策略开关、顶栏「暂停策略」「一键全平」与委托行内「撤单」均未锁；且 Mock 模式下 `!mockMode` 绕过断线锁并缺失独立断线模拟入口 |
| 6 | 回测页点击交易行检查图表联动 | 阻断/部分异常 | 点击行确会调用 `focusRange`（`1920×1080` 截图可见 K 线聚焦至 `平仓` 箭头），但双图外框在 `1440×900` 被压扁至 `18px`、`1920×1080` 压扁至 `238px`（净值图 `0px` 完全不可见）；按 `成交价`/`方向` 排序后点击行显示 `当前聚焦: --` |
| 7 | 设置页表单校验 | 阻断 | 切换 `LIVE` 未填确认词有 Toast 拦截；但 `模拟盘初始本金 = 1`、`默认逐仓杠杆 = 50`、`单日最大亏损熔断 = 99` 点击「保存设置」后完全静默（无红框、无行内错误、无 Toast）；本地胖手指阈值填 `-100` 被静默忽略却弹成功 Toast |

---

## 2. 浏览器控制台与网络请求审计

| 测试阶段 | 场景说明 | HUD Console Errors | Unhandled Promise Rejection | HTTP 4xx / 5xx / 失败请求 | WebSocket 状态与备注 |
| --- | --- | --- | --- | --- | --- |
| 阶段一：冷启动 | `mockMode = false`，首次访问 `/terminal`（`1440×900`） | `0` | `0` | `0 / 50`（全部 `200 OK`：`klines`、`snapshot`、`health`） | 本地后端存活，直连 `ws://127.0.0.1:5174/ws`，顶栏 `PAPER 模拟盘` / `WS 41ms → 1ms` |
| 阶段二：Mock 模式全量验收 | 四页 × 双视口 + 全部交互 + `Ctrl+K`（轮次 1–9） | `0` | `0` | `0`（无失败请求） | 顶栏 `MOCK 本地演示` / `WS 12ms ~ 25ms` |
| 阶段三：断线模拟 | 临时改客户端 `wsUrl = ws://127.0.0.1:19999/ws` 且关闭 Mock（`1920×1080`） | `0` | `0` | `0 / 2`（HTTP 仍连本地 `127.0.0.1:8000`） | 原生 WS 握手失败被前端捕获，触发红点 `WS 断开`、黄色告警条与锁单（内置网络面板仅记录 HTTP/fetch/XHR，不列出 WS 握手帧） |

> **工具可观测性限制说明**：内置浏览器测试环境运行于隔离 Web Worker 中，未开放 `page.on('console')` / `page.evaluate`，因此无法直接捕获 `console.warn` 输出。但通过 DOM 属性与源码交叉审查确认：`frontend/src/components/layout/CommandMenu.tsx:39-40` 与 `frontend/src/components/ui/dialog.tsx:16-27` 中 `CommandMenu` 的 `<DialogContent>` 未提供 `<DialogDescription>` 或 `aria-describedby={undefined}`，DOM 节点缺少 `aria-describedby`（标准 Chrome DevTools 控制台中会触发 Radix UI `Missing Description or aria-describedby for {DialogContent}` Accessibility Warning），且关闭按钮 `<DialogPrimitive.Close>` 缺少 `aria-label`。

---

## 3. 问题清单

## 【P0 阻断交互】

### P0-1｜左下台账「当前持仓」「当前委托」选项卡完全空白，无法查看持仓、挂单与执行平仓/撤单
- **所属页面**：`/terminal`
- **截图看到的现象**：在 `1440×900`（`final_step_30.png`、`final_step_67.png`）与 `1920×1080`（`final_step_81.png`）全部 3 张截图中，无论处于 Mock 态（`当前持仓 (2)`、`当前委托 (1)`）还是实时后端态（`当前持仓 (0)`、`当前委托 (0)`），选中「当前持仓」或「当前委托」时 tab 下方整个 `213px`~`344px` 区域完全为空白 `#14181F`（无表头、无数据行、无空状态文案）；仅点击「策略日志」时日志列表才挂载显示。DOM 检查显示 `[aria-controls]` 指向的 `positions`/`orders` 节点为空壳（`role=""`、`class=""`、`innerHTML=""`），而 `logs` 节点在非激活时仍受 Tailwind 样式影响干扰布局。
- **对应组件路径**：
  - `frontend/src/pages/TerminalPage.tsx:384`、`451`、`514`
  - `frontend/src/components/ui/tabs.tsx:35-38`
- **具体改进方案**：
  1. 根因核验：`TerminalPage.tsx:514` 为 `<TabsContent value="logs" className="flex h-full flex-col overflow-hidden">`，同时声明了 `.flex` 与 `h-full`；而 `tabs.tsx:38` 未声明 `data-[state=inactive]:hidden`。在 Tailwind v3.4 中 utilities 层的 `.flex` 权重高于 Preflight 的 `[hidden] { display: none }`，导致非激活的 `logs` 空节点仍以 `display: flex; height: 100%` 占据全部剩余高度，将激活态的 `positions` / `orders`（`flex-1`）压缩至 `0px` 高度（不可见）。
  2. 在 `frontend/src/components/ui/tabs.tsx:38` 为 `TabsContent` 默认追加 `data-[state=inactive]:hidden`（彻底阻止任何 `flex`/`grid` 类覆盖原生 `[hidden]`）。
  3. 将 `TerminalPage.tsx:514` 的 `className` 改为 `flex-1 min-h-0 flex-col overflow-hidden data-[state=active]:flex`，并为 `positions`（`:384`）与 `orders`（`:451`）补齐 `min-h-0 data-[state=inactive]:hidden`，确保三张 Tab 互斥独占剩余空间。

### P0-2｜核心回测 K 线图与净值/水下回撤双图容器被压缩裁切，1440×900 下完全不可见
- **所属页面**：`/backtest`
- **截图看到的现象**：
  - 在 `1440×900`（`final_step_121.png`）中，位于 KPI 摘要条与「月度收益热力图」之间的双图外框被压扁至仅 **`18px` 高**，仅露出顶部工具栏 `ETHUSDT` 与 `EMA200`/`DC20`/`VOL`/`买卖点` 按钮的最上沿像素，整个 `310px` K 线图与 `255px` 净值/回撤双图 **100% 不可见**，且 `<main>` 容器总高恰好 `852px`（无纵向滚动条，用户根本无法滚出查看）。
  - 在 `1920×1080`（`final_step_129.png`）中，双图外框虽扩大至 **`238px` 高**，但总内容高为 `604px`（`39px` 标题栏 + `310px` K 线 + `255px` 净值图）：K 线图底部约 `82px` 及整个时间轴被下沿裁切，下方的 `SyncedEquityChart` 可见高度为 **`0px`**（彻底不可见），导致规格书核心验收点「K 线 + 净值/回撤严格联动双图」与「点击交易行联动双图」完全无法使用。
- **对应组件路径**：
  - `frontend/src/pages/BacktestPage.tsx:940`（`<div className="overflow-hidden rounded border border-line bg-panel">`）
  - `frontend/src/pages/BacktestPage.tsx:990`（净值图外框 `h-[255px]`）与 `frontend/src/components/charts/SyncedEquityChart.tsx:342,390`
- **具体改进方案**：
  1. 在 `BacktestPage.tsx:940` 的双图外框补充 `shrink-0`，并为 `<main>` 内 KPI 区、ECharts 卡片、成交明细外框均补充 `shrink-0`，确保 `<main>` 正确触发纵向滚动而不是压缩图表高度。
  2. `SyncedEquityChart.tsx:342` 标题栏实测 `45px`、`:390` 图表容器设为 `min-h-[210px]`，两者相加 `255px` 无任何余量；将 `BacktestPage.tsx:990` 外框高度放宽至 `h-[270px]` 或将 `SyncedEquityChart.tsx:390` 改为 `min-h-0 flex-1` 并在外框使用 `h-[260px]`，防止换行时裁切底部时间轴。
  3. 同步在 `BacktestPage.tsx:940` 为 K 线图工具栏补充 `MACD` 开关以与盘面页能力对齐，并在点击成交明细行时自动将双图滚动至可视区（`scrollIntoView({ behavior: "smooth", block: "nearest" })`）。

### P0-3｜`VirtualDataTable` 撑高至 `19538px`，虚拟滚动与粘性表头失效，底部分页条浮叠穿透数据行
- **所属页面**：`/records`
- **截图看到的现象**：
  - 在 `1440×900`（`final_step_163.png`）中，`成交明细`（当前页 500 条）将 `VirtualDataTable` 外框直接撑高至 **`19538px`**，内部滚动容器同为 **`19536px`**（等于 `<table>` 自身高度，内部可滚动量为 `0`）。滚轮下滚 `300px` 后，滚动的是整页而非表格：顶部 6 张 KPI 卡、筛选条、Tabs 栏与 `<thead>` 表头全部滚出视口；底部分页条的 **`上一页` 按钮直接浮叠穿透在 `2026-12-24 14:41:07` 行文字 `s2b_exhaustion_short` 上**，`第 1 / 11 页` 与 `下一页` 被表体遮挡标记 `[occluded]`。
  - 在 `1920×1080`（`final_step_169.png`）顶部 `scrollTop = 0` 下，`已实现盈亏` Tab 同样撑高至 `19538px`，右下角 **`上一页` 直接压在 `2026-12-23 20:23:07` 行 `+11.27%` 与 `追踪止盈` 之间重叠穿透**，无法正常翻页。
- **对应组件路径**：
  - `frontend/src/components/tables/VirtualDataTable.tsx:76`（外层容器缺失 `h-full` / `min-h-0`）
  - `frontend/src/pages/RecordsPage.tsx:658,667,676,685`（传入 `heightClassName="h-full min-h-[340px]"` 但父外层 `VirtualDataTable` 未约束高度）
- **具体改进方案**：
  1. 在 `VirtualDataTable.tsx:76` 为外框容器增加 `h-full min-h-0`（或通过可选 `wrapperClassName` 允许调用方传入 `h-full`），并将内部滚动容器改为 `min-h-0 flex-1 overflow-auto`，避免表格按全量高度撑爆父级 `flex-1` 槽位。
  2. 在 `RecordsPage.tsx` 中将最外层容器的 `overflow-y-auto` 改为 `overflow-hidden`，使 6 张 KPI 卡、筛选条与 Tabs 固定在顶部，仅由 `VirtualDataTable` 内部容器执行 5,000+ 行虚拟滚动并维持 `thead` 真正吸顶，底部分页条固定贴底不再被遮挡。

### P0-4｜`/settings` 与 `/backtest` 核心表单 Zod 校验错误完全静默，用户点击提交无任何反馈
- **所属页面**：`/settings`、`/backtest`
- **截图看到的现象**：
  - 在 `/settings` →「策略与风控护栏」（`final_step_190.png`，`1440×900`）中，将 `模拟盘初始本金 (USDT)` 改为 `1`（schema 最小 `10`）、`默认逐仓杠杆 (x)` 改为 `50`（schema 最大 `10`）、`单日最大亏损熔断 (%)` 改为 `99`（schema 最大 `30`），点击右上角 `保存设置` 并等待 `1.5s` 后：**无任何红框（`ariaInvalidCount = 0`）、无任何行内错误文案、无任何 Toast 提示**，按钮完全像“点不动”。
  - 在 `/backtest`（`1440×900` 实测）中，将 `K 线根数` 改为 `100`（最小 `220`）或 `初始资金（USDT）` 改为 `5`（最小 `10`），点击 `开始回测` 后同样无任何红框、无行内错误文案、无 Toast（仅触发原生 HTML5 `:invalid` 静默拦截）。
- **对应组件路径**：
  - `frontend/src/pages/SettingsPage.tsx:201`（`handleSave` 未传 `onInvalid` 回调）、`:554` / `:558` / `:574` 等全部数值输入框均未渲染 `form.formState.errors.*`
  - `frontend/src/pages/BacktestPage.tsx:693`（`limit`）、`:722`（`initialUsdt`）及 `feeRate` / `slippageRate` 均未渲染 `form.formState.errors.*`；提交回调未传 `onInvalid`
- **具体改进方案**：
  1. 在 `SettingsPage.tsx` 与 `BacktestPage.tsx` 的 `<form>` 增加 `noValidate` 属性（避免浏览器原生英文气泡或静默拦截与 Zod 规则冲突），并在 `form.handleSubmit(onValid, onInvalid)` 中实现 `onInvalid`：弹出汇总 Toast 指出具体不合法字段，并自动切换/滚动聚焦到首个错误字段（`focusError`）。
  2. 为所有受 Zod 校验的输入框补充 `aria-invalid`、错误态边框 `border-down`、以及预留固定行高（`min-h-[16px]`）的行内中文错误文案；同时在 `settingsSchema` 与 `backtestFormSchema` 中为每条规则写清中文错误提示与允许区间（如 `"杠杆范围 1–10x"`、`"K 线根数须在 220–5000 之间"`）。

### P0-5｜断线风控锁定覆盖不全（高危按钮仍可点击），且限价单允许空价格直接提交
- **所属页面**：`/terminal`、全局（`AppShell`）
- **截图看到的现象**：
  - 在 `1920×1080` 真实断线态（`final_step_81.png`）下，顶栏显示红点 `WS 断开` 与黄色告警条，右下角主下单按钮虽已锁定禁用，但以下高危操作仍保持 **`disabled = false` 可点击状态**：顶栏 `暂停策略`、顶栏 `一键全平`、右侧 `启动引擎`（亮绿色）、`立即扫一轮`、3 条策略单条开关按钮；同时源码中委单行内 `撤单` 按钮也未绑定 `isLocked`。此外，`!mockMode` 硬编码导致 Mock 模式下无法通过 UI 触发断线保护演练。
  - 在 `/terminal` 右侧切换 `限价单` 后，**清空委托价格**并填入数量 `0.1`，点击提交直接绕过校验并弹出 Toast **`已提交 ETHUSDT 开多 委托`**（注：经清空 Toast 隔离复核，数量 `0` 与 `-1` 已被 `orderSchema` 拦截未提交，但仍会错误显示负的预估保证金与手续费）。
- **对应组件路径**：
  - `frontend/src/pages/TerminalPage.tsx:52-59`（`orderSchema` 中 `price` 为 `.optional()` 未做限价必填校验）
  - `frontend/src/pages/TerminalPage.tsx:104`（`isLocked = !mockMode && ...`）
  - `frontend/src/pages/TerminalPage.tsx:499,625,641,664,675`（撤单与策略控制按钮未加 `disabled={isLocked}`）
  - `frontend/src/components/layout/AppShell.tsx:185,194`（顶栏策略控制未提示断线风险状态）
- **具体改进方案**：
  1. 在 `orderSchema` 增加 `.superRefine()`：当 `type === "LIMIT"` 时要求 `toDec(price).gt(0)`，否则报错 `"限价单必须填写大于 0 的委托价格"`。
  2. 明确断线态按钮风控策略：断线时禁用开仓下单、「启动引擎」、「立即扫一轮」与开启策略开关；对「一键全平」「市价平仓」「撤单」若需保留应急逃生通道，应显式提示“WS 已断开，将通过 REST 强制提交并可能存在滑点/状态延迟”，并增加二次确认弹窗，而不是静默可点。
  3. 在 `/settings`「系统与诊断」的 Mock 模式下增加「模拟 WS 断线 / 超时」调试开关，移除 `isLocked` 中粗暴的 `!mockMode` 短路，以便无后端环境下也能完整验收断线风控锁。

---

## 【P1 明显视觉或布局瑕疵】

### P1-1｜Tailwind 缺失 `elevated` 色值定义，导致粘性表头完全透明并产生文字穿透重叠
- **所属页面**：`/backtest`、`/records`（全局复用 `VirtualDataTable`）
- **截图看到的现象**：`1920×1080` 截图 `final_step_129.png` 的「成交明细」表格向下滚动 `80px` 后，表体行 `12-23 16:00:00 开空 3596.45 0.1041 374.22 0.1871 跌破DC20低点放量` **直接穿透表头 `时间 / 方向 / 成交价 (USDT) ...` 重叠显示，表头彻底不可读**。`/backtest` 的 9 格 KPI 卡片、图表标题栏与 `/records`（`final_step_169.png`）的表头也全部变成透明背景，与主画布 `#0B0E11` 混成一片，丧失卡片层级。
- **对应组件路径**：
  - `frontend/tailwind.config.ts`（`theme.extend.colors` 仅定义 `canvas`/`panel`/`hover`/`line`/`ink`/`muted`/`up`/`down`/`warn`/`accent`，缺失 `elevated`）
  - `frontend/src/components/tables/VirtualDataTable.tsx:85`（`bg-elevated`）
  - `frontend/src/pages/BacktestPage.tsx:152,786,941,1082`
  - `frontend/src/components/charts/SyncedEquityChart.tsx:342`
- **具体改进方案**：在 `frontend/tailwind.config.ts` 中补充 `elevated: "#1A2029"`（或将上述 `bg-elevated` 统一替换为已定义的 `bg-panel`/`bg-hover` 及 CSS 变量 `--bg-elevated`），确保 `sticky` 表头具有 100% 不透明实色背景，彻底杜绝滚屏透字重叠。

### P1-2｜`/terminal` 初次进入 `1440×900` 时 K 线图右侧留出 `360px` 黑边且底部时间轴被裁切
- **所属页面**：`/terminal`
- **截图看到的现象**：轮次 1 截图 `final_step_30.png`（`1440×900`）中，K 线容器宽 `1016.64px`、高 `504px`，但内部 `lightweight-charts` `<canvas>` 总宽仅 **`656px`**，价格轴右侧出现约 **`360px` 宽的纯黑无效空白区**；同时 `<canvas>` 总高 **`522px`** 超出容器 `18px`，底部时间轴刻度（`11日` / `13日` / `20日`）被下沿腰斩裁切。（轮次 2 刷新及拖拽后恢复自适应占满，属初次挂载/视口变化时的尺寸同步缺陷。）
- **对应组件路径**：`frontend/src/components/charts/KLineChart.tsx:108-110,151-161`
- **具体改进方案**：在 `KLineChart` 初始化 `ResizeObserver` 后立即通过 `requestAnimationFrame` 主动同步一次 `el.clientWidth` 与 `el.clientHeight`（或使用 `autoSize: true` 配置项交由 Lightweight Charts v5 原生监听容器尺寸），并确保外层容器带 `overflow-hidden`，消除首屏黑边与时间轴裁切。

### P1-3｜`/terminal` `1440×900` 右侧交易栏纵向溢出，主下单按钮首屏被腰斩，报错还引起 `20px` 抖动
- **所属页面**：`/terminal`
- **截图看到的现象**：`1440×900` 截图 `final_step_30.png` 中，右侧栏可视高度 `804px`，内部 3 张卡片与间距总高约 **`847.3px`**（切换 `限价单` 后达 `913px+`），导致主提交按钮 **`开多 ETHUSDT`（`y=882.3..918.3`）在首屏底部被裁切一半以上**；当数量框触发错误提示 `数量必须大于 0` 时，表单高度从 `494.30px` 突变至 `514.29px`，产生 **`20px` 纵向跳动**。
- **对应组件路径**：`frontend/src/pages/TerminalPage.tsx:563-813`
- **具体改进方案**：收紧右侧栏内边距与卡片垂直间距（如 `p-2.5`、`gap-1.5`，将 3 条策略开关合并为更紧凑单行 `py-1.5` 或默认折叠非当前策略详情），确保 `1440×900` 下包含 `限价单` 的主提交按钮在首屏完整可见无需滚动；为数量错误提示预留固定占位容器或以 floating tooltip/内联紧凑行显示，避免提交失败时按钮下跳抖动。

### P1-4｜切换 Mock 模式后顶栏行情与自选池残留旧后端缓存，造成价位严重割裂与下拉选项缺失
- **所属页面**：全局（`AppShell`、`/terminal`、`/backtest`、`/records`、`CommandMenu`）
- **截图看到的现象**：
  - `final_step_30.png` 中 K 线图与持仓线均为 Mock 价位（现价 **`3498.04`**、`TP 3480.00`、`均价 3285.40`、`SL 3218.00`），但顶栏行情概览条却仍显示切换前真实后端的 **`ETHUSDT 1542.84`**（标记价 `1542.83`），`填入最新价` 填入的也是错误的 `1542.84`（价差超 126%）。
  - `final_step_67.png` 中 `CommandMenu` 的「自选交易对」仅剩 **`BTCUSDT` 和 `ANTUSDT` 两项**（当前正在浏览的 `ETHUSDT` 与 `SOLUSDT` 均消失）；同样导致 `/backtest` 快捷币按钮与 `/records` 币种筛选下拉框缺失 `ETHUSDT`、`SOLUSDT`、`DOGEUSDT`。
- **对应组件路径**：
  - `frontend/src/api/mock/mockWsEngine.ts:65`（直接复用 `market.tickers[sym]?.last` 作为下一 Tick 基准价，未在 `start()` 时重置）
  - `frontend/src/components/layout/AppShell.tsx:57,225`、`frontend/src/components/layout/CommandMenu.tsx:108`、`frontend/src/pages/SettingsPage.tsx:637`（切换 `mockMode` 未清空 `tickers`、未重置 `watchlist`、未失效全部 React Query 缓存）
- **具体改进方案**：封装统一的 `switchMockMode(next)` action：清空 `useMarketStore.tickers`、重新拉取 `fetchTradingSnapshot()` 覆盖 `watchlist` / 持仓 / 挂单、调用 `queryClient.invalidateQueries()` 刷新除 `klines` 外的全部缓存（`settings`、`records-*`、`backtest-*`），并在 `MockWsEngine.start()` 中重置基准价缓存。

### P1-5｜`/terminal` 策略日志「暂停滚屏」语义与实现反向，且会破坏级别筛选
- **所属页面**：`/terminal`
- **截图看到的现象**：切换至 `策略日志` Tab 后，点击 `暂停滚屏`（文案变成 `继续滚屏`）并等待 6 秒，顶部计数仍从 `策略日志 (32)` 持续增长至 `(33)`→`(64)`，且新日志继续插入顶部；同时点击 `ERROR`、`RISK` 筛选按钮后，列表仍混杂显示 `INFO`、`SIGNAL`、`RISK` 全部日志，过滤失效。
- **对应组件路径**：`frontend/src/pages/TerminalPage.tsx:243-246`（`if (logPaused) return logs;`——暂停时竟直接跳过 `logFilter` 返回实时 `logs`）
- **具体改进方案**：将暂停逻辑改为快照冻结（开启暂停时将当前 `logs` 深拷贝或截取到 `frozenLogsRef` / `frozenLogs` state，并累计新到达条数提示如「已暂停 · 3 条新日志待显示」），且 `logFilter` 始终作用于当前展示的日志数组（`const base = logPaused ? frozenLogs : logs;`）。

### P1-6｜`/terminal` `MACD` 无独立副图且与 `VOL` 挤压，缺左上角 OHLCV 图例，切指标/周期重置缩放
- **所属页面**：`/terminal`
- **截图看到的现象**：
  - `final_step_67.png` 背景可见开启 `MACD` 后未建立独立副图或水平分隔线，MACD 柱与双线直接叠绘在主画布底部，与 `VOL` 成交量柱挤压在同一个区域（`VOL` 最新标签 `5.22K`/`6.39K` 悬浮在价格区间内）；正常态 `final_step_30.png` 右侧 `止损 SL 3218.00` 也与 `volSeries` 末尾值 `157.17` 紧贴冲突。
  - 图表左上角完全空缺，无标的、周期、`O/H/L/C/V` 及已开指标实时数值图例。
  - 先用滚轮放大局部 K 线后，任意点击开关指标均触发 `fitContent()` 强制缩回全览视图。
  - Mock 各周期使用独立种子随机游走，切周期出现剧烈价位断层（如 `1m` `3163` vs `1h` `3349`），使持仓线飞出可视区。
- **对应组件路径**：
  - `frontend/src/components/charts/KLineChart.tsx:128-132,249-269`
  - `frontend/src/api/mock/mockData.ts:52`（`hashSymbol(sym) + stepMs` 导致各周期无统一基准收盘价）
- **具体改进方案**：
  1. 利用 `lightweight-charts` v5 的多 Pane API（`chart.addSeries(..., paneIndex)`）将 `VOL` 与 `MACD` 拆至独立副图 pane 并配明确分隔线，同时关闭 `volSeries` 在主价格轴上的 `lastValueVisible` 避免遮挡 `止损 SL` 标签。
  2. 新增左上角半透明悬浮图例（通过 `subscribeCrosshairMove` + ref 更新文本，避免 React 重渲染），实时显示 `O/H/L/C/V` 及 MA/EMA/BOLL 数值。
  3. 仅在 `symbol` 或 `interval` 切换、或首次加载数据时调用 `fitContent()`，开关指标不重置用户当前缩放视角；Mock 生成器应锚定统一最新价倒推各周期 K 线。

### P1-7｜`CommandMenu` (`Ctrl+K`) 关闭按钮与搜索框重叠，且底部快捷指令被裁切
- **所属页面**：全局（`CommandMenu` / `Dialog`）
- **截图看到的现象**：`1440×900` 截图 `final_step_67.png` 中：
  - 搜索输入框无右侧内边距，右上角绝对定位的关闭按钮 `X`（`24×24`）与输入框右侧 **`24px` 区域直接重叠**；
  - 弹窗总高 `367px`，`快捷指令` 分组第 2 项 `暂停全部自动策略` 在底部被**腰斩裁切**，第 3 项 `打开全局熔断（一键全平）` 完全滚出可视区（`[offscreen]`），需要额外滚动才能看到最关键的紧急指令。
  - 关闭按钮缺失 `aria-label`，且缺少 `<DialogDescription>`（导致 Radix Accessibility 隐患）。
- **对应组件路径**：
  - `frontend/src/components/layout/CommandMenu.tsx:39-49`
  - `frontend/src/components/ui/dialog.tsx:25-27`
- **具体改进方案**：为 `Command.Input` 容器右侧预留 `pr-10`（或为 `CommandMenu` 的 `<DialogContent>` 隐藏默认右上角 `X` 改用底部 `Esc 关闭` 提示栏）；将 `Command.List` 的 `max-h-80` 放宽至 `max-h-[420px]` 以便 3 组常用指令首屏完整可见；为 `DialogPrimitive.Close` 添加 `aria-label="关闭弹窗"`，并在 `CommandMenu` 补充 `<DialogDescription className="sr-only">搜索交易对、切换页面或执行快捷指令</DialogDescription>`。

### P1-8｜`/backtest` ECharts 纵轴标题顶部裁切、热力图「月份」与色阶条重叠、KPI 基线不齐且副文案换行
- **所属页面**：`/backtest`
- **截图看到的现象**：
  - `final_step_121.png`（`1440×900`）的「月度收益热力图」中：左上方纵轴标题 **`年份` 被 canvas 上边缘裁切半截**；底部横轴标题 **`月份` 直接压在红绿 `visualMap` 色阶条正上方重叠**；色阶条无数值刻度；`01月~08月` 全空无说明。
  - `final_step_129.png`（`1920×1080`）的「持仓时长 vs 盈亏」散点图中，左上方 **`盈亏 (USDT)` 被 canvas 上边缘裁切半截**；「盈亏分布」的 `笔数` 同样上缘轻度裁切。
  - 9 格 KPI 卡片在 `1440×900`（单卡 `114.66px`）中，`期末 516.25 USDT` **折成 2 行**；且因卡片使用 `justify-between`，无副文案的 5 张卡片（`年化收益率`/`买入持有基准`/`最大回撤`/`夏普比率`/`索提诺比率`）大号数字贴底对齐，与有副文案的 4 张卡片（`总收益率`/`胜率`/`盈亏比`/`交易笔数`）**数字水平基线严重参差不齐**（在 `1920×1080` `final_step_129.png` 上尤其明显）。
- **对应组件路径**：
  - `frontend/src/components/charts/BacktestCharts.tsx:98-132,185-200,253-267`
  - `frontend/src/pages/BacktestPage.tsx:152-158,870`
- **具体改进方案**：
  1. 在 `BacktestCharts.tsx` 中将 3 张图的 `grid.top` 从 `20`/`24` 增加至 `34`（或 `nameGap: 8`）消除纵轴名称裁切；热力图加大 `grid.bottom` 至 `68`（或移除冗余 `月份` 标题），并为 `visualMap` 显式配置 `text: ["+max%", "-max%"]` 与 `bottom: 4`。
  2. `KpiCell` 改用 `justify-start`（统一标题顶部对齐、数值同一水平基线、副文案固定占底部 `min-h-[16px]` 行），并将 `BacktestPage.tsx:870` 的 9 列断点从 `xl:grid-cols-9` 调整为 `md:grid-cols-3 2xl:grid-cols-9`（或 `xl:grid-cols-5 2xl:grid-cols-9`），确保 `1440px` 下单卡宽充足不换行。

### P1-9｜`/backtest` 排序后点击成交行「当前聚焦」显示 `--`，重跑不重置排序，切页结果全部丢失
- **所属页面**：`/backtest`
- **截图看到的现象**：
  - 按 `成交价 (USDT)` 升序点击第 3 行（`12-07 16:00:00`）或按 `方向` 排序后点击第 1 行（`12-23 04:00:00`），表格上方均错误显示 **`当前聚焦: --`**；且重新点击「开始回测」不会重置上一次的排序状态。
  - 从 `/backtest` 点击顶栏「账本」再切回「回测」，刚才执行的完整回测结果**全部丢失**，重置为空态「尚未执行回测」，违背规格书第 1.1 条「切换页面不丢失状态」。
  - `focusRange(row.ts, row.ts)` 固定左右 `±6h` 窗口，在 `15m` 或 `1d` 周期下缩放比例失真且无交易区间背景高亮。
- **对应组件路径**：
  - `frontend/src/pages/BacktestPage.tsx:1029-1036`（`onRowClick` 中 `idx` 取自排序后视图行号，上方 `find` 却按未排序原数组 `result.trades` 下标匹配）
  - `frontend/src/pages/BacktestPage.tsx:171`（`result` 存于组件本地 `useState`，切路由即销毁）
  - `frontend/src/components/charts/KLineChart.tsx:143-149` & `SyncedEquityChart.tsx:287-293`
- **具体改进方案**：
  1. 使用稳定唯一主键（如 `${row.ts}-${row.side}-${row.price}-${row.amount}` 或后端/Mock 赋予唯一 `id`）替代 `idx` 作为 `getRowKey` 与 `selectedTradeKey`，并在 `onRowClick` 时直接保存 `selectedTradeTs`；重新运行回测时清空 `sorting` 与选中行。
  2. 将最近一次回测结果与表单参数上提至轻量 Zustand Store（`useBacktestStore`）或 React Query 缓存，切页返回无缝保留。
  3. `focusRange` 改为按当前 K 线 `interval` 的毫秒步长自适应窗口（如 `±20 * intervalMs`），并支持绘制高亮垂直区间/标记圈选选中笔。

### P1-10｜`/records` 中 `OPEN_LONG` 错显为红色，Mock 时间范围筛选完全失效且缺「自定义」，大屏搜索框过宽
- **所属页面**：`/records`
- **截图看到的现象**：
  - `1440×900` 截图 `final_step_163.png` 中，`成交明细` Tab 下所有 **`OPEN_LONG`（开多）方向徽章全部错误显示为红色（`bg-down/15 text-down`）**，与 `CLOSE_LONG`（平多）完全无法区分（而 `已实现盈亏` 的 `LONG` 为绿色）。
  - 点击 `今日`、`7D`、`30D`、`全部` 后，条数全部纹丝不动保持 **`共 5200 条`**，且筛选栏缺失规格书第 6 页要求的「自定义」时间范围选择器；`全部方向` 下拉仅有 `LONG/SHORT/BUY/SELL`，与 `成交明细` 的 `OPEN_LONG/CLOSE_LONG` 不匹配。
  - `1920×1080` 截图 `final_step_169.png` 中，`搜索单号 / 原因 / 备注` 输入框被 `flex-1` 拉伸至 **`1037.03px` 宽**（占整行 55%），大面积空旷失衡。
- **对应组件路径**：
  - `frontend/src/pages/RecordsPage.tsx:117`（`const bull = s === "BUY" || s === "LONG";` 未覆盖 `OPEN_LONG`）
  - `frontend/src/pages/RecordsPage.tsx:520-585`（缺自定义日期区间、搜索框缺 `max-w-*`）
  - `frontend/src/api/mock/mockData.ts:520-544`（`getMockRecordsList` 未接收/过滤 `startTs` 与 `endTs`）
- **具体改进方案**：
  1. 统一方向徽章语义函数（`OPEN_LONG` / `LONG` / `BUY` 绿色实描边，`OPEN_SHORT` / `SHORT` / `SELL` 红色，`CLOSE_LONG` / `CLOSE_SHORT` 使用中文标签与柔和中性/方向区分色），并同步扩充 `方向` 下拉选项。
  2. 在 `mockData.ts` 补充 `startTs`/`endTs` 过滤并在 `RecordsPage.tsx` 添加「自定义」起止日期选择器；在 `RecordsPage.tsx` 为搜索框添加 `max-w-[360px]`。

### P1-11｜`/settings` 原生数字输入框出现刺眼白色微调箭头，`1920×1080` 浪费近半宽屏空间，非法胖手指阈值弹成功 Toast
- **所属页面**：`/settings`
- **截图看到的现象**：
  - `1440×900` 截图 `final_step_190.png` 中，聚焦 `模拟盘初始本金 (USDT)` 时右侧原生上下微调箭头区域呈**刺眼纯白色方块底**，严重破坏暗色交易终端一致性。
  - `1920×1080` 截图 `final_step_198.png` 中，`form.mx-auto.max-w-4xl` 固定 `896px` 宽，在 `1692px` 的 `<main>` 内**左右两侧各空出 `398px`（合计 `796px` = 47% 纯空白死区）**。
  - 在「系统与诊断」中，将 `本地胖手指确认阈值 (USDT)` 改为 **`-100`** 后点击 `应用地址并重连`，输入框仍保留 `-100`，但系统静默忽略非法值并弹出绿色成功 Toast **`前端网关地址已更新并触发重连`**，造成“已生效”的严重误导。
- **对应组件路径**：
  - `frontend/src/index.css`（缺失 `color-scheme: dark`）
  - `frontend/src/pages/SettingsPage.tsx:354`（`max-w-4xl`）
  - `frontend/src/pages/SettingsPage.tsx:281-287`（`handleApplyClientEndpoints`）
- **具体改进方案**：
  1. 在 `frontend/src/index.css` 的 `:root` 或 `html` 中声明 `color-scheme: dark;`，统一暗色原生滚动条、日期选择器与数字输入框微调箭头样式（或隐藏 `type="number"` spin button）。
  2. 将 `SettingsPage.tsx:354` 放宽为 `max-w-5xl` 或按宽屏响应式改为双列卡片栅格（左侧配置 + 右侧实时风控预览/诊断），避免 `1920px` 下近半屏纯黑留白。
  3. 在 `handleApplyClientEndpoints` 中校验 `localFatFinger`（有限正数）以及 `localRest` / `localWs` URL 格式（`ws://` 或 `wss://`），不合法时直接弹出错误 Toast 并标红字段，禁止静默忽略后提示成功。

---

## 【P2 专业度打磨】

### P2-1｜全站表格数值列未右对齐，部分 Tab 计数缺失 `tabular-nums`，小数点难以纵向扫读
- **所属页面**：`/backtest`、`/records`、`/terminal`
- **截图看到的现象**：`final_step_121.png`、`final_step_129.png`、`final_step_163.png`、`final_step_169.png` 中，所有金额、价格、数量、手续费、盈亏、收益率列（如 `101119.28` / `0.366200` / `63.6879`）全部**左对齐**，违反 Binance / TradingView / Hyperliquid 数字右对齐规范，无法快速比较数量级；`/terminal` 左下 Tab 计数（`当前持仓 (2)`、`策略日志 (64)`）未挂 `tabular-nums`，数字增长时会轻微左右抖动。
- **对应组件路径**：
  - `frontend/src/components/tables/VirtualDataTable.tsx:84,178`
  - `frontend/src/pages/BacktestPage.tsx:419-455`、`frontend/src/pages/RecordsPage.tsx:121-290`、`frontend/src/pages/TerminalPage.tsx:378-380,385`
- **具体改进方案**：在 `VirtualDataTable` 支持列 `meta: { align: "right" }`（自动为 `<th>` 和 `<td>` 加 `text-right`），将全部价格/数量/金额/费用/盈亏/百分比列统一右对齐；给 Tab 计数徽标及状态数字补齐 `.num`（`font-mono tabular-nums`），并对 `/records` 顶栏第 6 张 KPI `累计手续费 / 资金费` 中的负值 `-2.14` 单独使用 `pnlColorClass` 着色。

### P2-2｜断线禁用按钮沿用低对比暗绿色，部分按钮热区过小，高危操作缺少专业二次确认弹窗
- **所属页面**：`/terminal`
- **截图看到的现象**：
  - `final_step_81.png` 中右下角禁用态 `行情已断开，禁止下单` 沿用绿色 `bg-up/45` 配深墨色文字，语义上绿色代表“可买入”且对比度极差，极易误判；右侧 `暂停引擎` 暗红字叠暗红底，对比度弱于 `立即扫一轮`。
  - `市价单` / `限价单` 切换项垂直高度仅 **`19px`**，数量比例滑块圆点仅 **`12×12px`**，低于桌面高频交易舒适热区（`≥28px` / `≥16px`）。
  - 胖手指保护使用阻塞式原生白框 **`window.confirm`**（`TerminalPage.tsx:185`），破坏暗色交易终端沉浸感；持仓表格缺少规格书第 6 页要求的「一键反手」「修改止盈止损」与平仓二次确认。
- **对应组件路径**：
  - `frontend/src/pages/TerminalPage.tsx:185,428-445,660-675,705-715,745-755,802`
  - `frontend/src/components/ui/slider.tsx:17`、`frontend/src/components/ui/button.tsx:20`
- **具体改进方案**：断线锁定态按钮改为独立 `bg-hover text-muted border border-line` 或 `bg-warn/15 text-warn` 警示样式；提高 `danger` 按钮文字亮度与边框对比；放大 `市价单/限价单` 点击热区至 `h-7 px-2`、滑块 thumb 至 `h-4 w-4`；以暗色 Radix `Dialog` 替代原生 `window.confirm` 并补齐持仓反手/改 TP-SL/平仓确认功能。

### P2-3｜下单估算负值与硬编码 `3x` 杠杆、「买卖点」开关为空摆设、持仓表格缺 `250ms` 闪烁反馈
- **所属页面**：`/terminal`
- **截图看到的现象**：在数量框输入 `-1` 时，虽提交被 Zod 拦截，但下方预估栏仍展示 **`预估保证金 (3x) -514.28 USDT`、`预估手续费 -0.7714 USDT`**；杠杆硬编码为 `3x` 未读取当前币种设置；点击 `买卖点` 开关前后图表无任何箭头标记变化（`TerminalPage.tsx` 未向 `KLineChart` 传 `markers`）；规格书要求的持仓价格/盈亏 `250ms` 闪绿/闪红仅做在顶栏最新价上。
- **对应组件路径**：`frontend/src/pages/TerminalPage.tsx:166,342,360-367,786`
- **具体改进方案**：预估计算前校验 `toDec(watchQty).gt(0)`（否则统一展示 `--`），从账户/设置读取实际杠杆替代硬编码 `3`；在 `/terminal` 接入真实或 Mock 的 `markers`（无数据时将 `买卖点` 置灰并提示“暂无策略信号”）；为持仓行标记价与 uPnL 复用 `.flash-up` / `.flash-down` 动画。

### P2-4｜Mock 回测截断 `720` 根至 `480` 根、`平多`/`平空` 色义混淆、账本暴露内部策略 ID 且缺 Error 态与 URL 同步
- **所属页面**：`/backtest`、`/records`
- **截图看到的现象**：
  - `final_step_121.png` 中左侧输入框显示 `K 线根数 = 720`，但结果摘要黄标却写 `评估 480 根 1h K线`（静默截断，误导复盘）；`成交明细` 中 `平多`（卖出平多）标绿、`平空`（买入平空）标红，与买卖方向直觉冲突。
  - `final_step_169.png` 中 `策略` 列直接展示内部英文 ID（`s1_donchian`、`s2a_squeeze_long`、`s2b_exhaustion_short`、`manual`），且 Mock 数据中出现 `LONG` 配 `s2b_exhaustion_short`（做空策略却标做多）的语义矛盾；`总手续费` 强制 4 位小数（如 `0.8100`）而汇总卡为 2 位小数。
  - `/backtest` 与 `/records` 均缺失 `isError` 失败重试 UI，筛选条件（Tab、时间范围、交易对、关键词）未同步到 URL 查询参数，刷新即丢。
- **对应组件路径**：
  - `frontend/src/api/mock/mockData.ts:261,445-465`
  - `frontend/src/pages/BacktestPage.tsx:400-416`
  - `frontend/src/pages/RecordsPage.tsx:164,199,590-596`
- **具体改进方案**：Mock 回测放开支持真实输入 `limit`（或明确提示“演示模式上限 480 根”）；`平多`/`平空` 使用空心/中性色徽章区分“开仓”与“平仓”；映射策略 ID 为中文可读名并修正 Mock 策略与方向匹配；补齐接口失败时的 Error 占位与重试按钮，将账本筛选状态同步到 URL Query。

### P2-5｜设置页 Webhook 密码遮掩、副标题错配、大额无千分位、孤立栅格与排版细节打磨
- **所属页面**：`/settings`、全局
- **截图看到的现象**：
  - `final_step_190.png` 中 `策略一最小成交额` 显示 `100000000`、`30000000`，缺少千分位或单位提示（难一眼区分 10M 与 100M）；输入框缺少取值范围提示（如 `1–10x`、`1–30%`）；5 个开关放 2 列与 11 个输入框放 3 列均留出末尾孤立空格；页面副标题 `密钥与 Webhook 地址均以脱敏占位符回显；未修改时保存将保留原值。` 固定显示在所有 4 个分区（包括无密钥的「策略与风控护栏」与「系统与诊断」）。
  - `通知与告警` 的 Webhook 使用 `type="password"` 无法核对链接，切换分区或关闭页面时无未保存变更提醒；`final_step_198.png` 三个空 API 密钥框无「留空保持原值 / 未配置」占位说明；`final_step_81.png` 断线横幅使用 `...` 而非标准省略号 `…`。
- **对应组件路径**：
  - `frontend/src/pages/SettingsPage.tsx:359-363,519-596,608-612`
  - `frontend/src/components/layout/AppShell.tsx:213`
- **具体改进方案**：按 `section` 动态渲染副标题；为 Webhook 输入框增加明暗文切换眼睛图标，为空 API Key/Secret 添加 `placeholder="未配置（留空保持原值）"`；在数值标签旁标明合法区间与单位（如 `最小成交额 (M USDT)`）；引入 `form.formState.isDirty` 检测并在切走前弹窗确认（`beforeunload` + 路由拦截）；全站 `...` 替换为 `…`。

---

## 4. 逐页三维度审查总表

| 页面 | 信息密度与空间利用 | 交易终端专业感 | 交互死角 |
| --- | --- | --- | --- |
| `/terminal` | 首屏 `1440×900` 右侧栏溢出 `43.3px` 腰斩主下单按钮；轮次 1 初次进入图表留 `360px` 黑边并裁切底部 `18px`；`1920×1080` 策略行与工具栏留白偏宽，底部空出 `162px` | `MACD` 无独立副图挤压 `VOL`；无左上角 OHLCV 数值图例；断线禁用按钮呈暗灰绿色低对比；原生 `window.confirm` 破坏暗色质感；缺持仓 `250ms` 闪烁反馈；Tab 计数缺 `tabular-nums` | **P0**「当前持仓」「当前委托」完全空白；**P0** 限价单空价格可提交、断线时多个控制按钮未锁；`暂停滚屏` 与日志过滤失效；`买卖点` 开关无数据；切 Mock 残留实盘 Ticker 与残缺自选列表 |
| `/backtest` | **P0** 双图外框 `1440×900` 压扁至 `18px`、`1920×1080` 压扁至 `238px`（净值图 `0px`）；9 格 KPI 在 `1440px` 折行且基线不齐；热力图/散点图纵轴标题顶部裁切且「月份」重叠色阶条 | `bg-elevated` 透明致粘性表头文字穿透重叠；数值列全左对齐；`平多`/`平空` 徽章色义混淆；摘要黄标写 `480` 根与表单 `720` 根冲突 | **P0** 表单校验静默无提示；排序后点击行 `当前聚焦: --`；切页丢失回测结果；重跑不重置排序；缺 Error 态与 URL 持久化 |
| `/records` | **P0** `VirtualDataTable` 撑高至 `19538px` 盖住底部分页条并滚出全部 KPI 与表头；`1920×1080` 搜索框过宽达 `1037px` | `OPEN_LONG` 全错显为红色徽章；表头 `bg-elevated` 透明；全部数字列左对齐；策略列暴露内部 ID 且 Mock 存在 `LONG` 配做空策略矛盾 | 时间范围 `今日/7D/30D` 在 Mock 下无效且缺「自定义」；方向筛选枚举与 `成交明细` 错配；币种下拉缺 `ETHUSDT`/`SOLUSDT`；缺 Error 态与 URL 同步 |
| `/settings` | `1920×1080` 表单左右各留白 `398px`（合计 `796px` 死区）；开关/输入框网格留孤立空格 | 数字输入框获焦现刺眼白色微调箭头（缺 `color-scheme: dark`）；大额数字无千分位；副标题跨分区错配；Webhook 为密码框无法核对 | **P0** 非法风控值点击「保存设置」完全静默无提示；本地胖手指阈值填 `-100` 静默忽略却弹成功 Toast；切换分区与关闭页面无未保存提醒 |

---

*报告产出时间：2026-12-24 ｜ 验收方式：内置浏览器双视口实机交互 + 截图目视审查 + DOM 测量 + 源码行号交叉核验*
