Analyzed index.html:L1-18
Analyzed tailwind.config.ts:L1-30
Analyzed dialog.tsx:L1-54
Analyzed tabs.tsx:L1-44
Analyzed badge.tsx:L1-30

下面是一套面向当前项目的 **方案 A 完整前端 UI 升级方案（精装 Radix UI + Tailwind 暗色金融终端设计系统）**，涵盖字体体系、视觉 Token、极简依赖清单、9 类基础表单/交互组件规格与落地顺序（仅方案设计，不改代码）。

---

## 一、字体方案（解决“命令行感 / 工程感”的关键）

当前 [tailwind.config.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/tailwind.config.ts#L22-L24) 和 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css#L32) 把全局 `sans` 和 `mono` 都设成了 `JetBrains Mono`，且 [index.html](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/index.html#L8-L13) 外链 Google Fonts（本地/国内网络环境容易加载慢或失效）。

### 1. 字体家族拆分（中英混排金融终端黄金配对）

| 角色 | CSS 变量 / Tailwind 类 | 字体栈 | 适用范围 |
| --- | --- | --- | --- |
| **界面正文（无衬线）** | `font-sans`（全局默认 `body`） | `"Inter Variable", "Inter", "PingFang SC", "HarmonyOS Sans SC", "Microsoft YaHei UI", system-ui, sans-serif` | 导航、按钮、表单标签、下拉选项、弹窗说明、中文文案 |
| **金融数值与代码（等宽）** | `font-mono` / `.num` | `"JetBrains Mono Variable", "JetBrains Mono", "SFMono-Regular", "Consolas", monospace` | 价格、涨跌幅、余额、盈亏、百分比、时间戳、交易对代码（`ETHUSDT`）、单号、`<kbd>`、策略日志 |

**核心细节**：
1. **拉丁与中文分层**：`Inter` 仅渲染英文与标点，中文自然回退至系统最高清无衬线黑体（macOS 苹方 / Windows 微软雅黑 UI），避免引入数 MB 中文字体包拖慢首屏；为 `Inter` 开启 OpenType 特性 `font-feature-settings: "cv02", "cv03", "cv04", "cv11"`（增强 `1 / l / I` 和 `0 / O` 区分度）。
2. **数值强制等宽不抖动**：`.num` 类统一声明 `font-family: var(--font-mono); font-variant-numeric: tabular-nums lining-nums;`；中文表单标签与按钮文案不再混用等宽字体。
3. **离线自托管加载（替换 Google Fonts 外链）**：
   - 安装 `@fontsource-variable/inter` 与 `@fontsource-variable/jetbrains-mono`（在 `main.tsx` 直接 import），移除 [index.html](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/index.html#L8-L13) 的外链 `<link>`。
   - 好处：本地离线/内网部署 100% 稳定秒开，不依赖外网代理，消除字体回退闪烁。

### 2. 终端字号与排版阶梯（Type Scale）

| 层级 | 字号 / 行高 | 字重 | 典型场景 |
| --- | --- | --- | --- |
| **主价格 / 核心 KPI** | `20px–22px` / `1.2` | `700`（`.num`） | 盘面顶部最新价、账户总权益 |
| **页面 / 弹窗标题** | `16px` / `1.35` | `600` | `DialogTitle`、设置页分区标题 |
| **卡片标题 / 主导航** | `14px` / `1.4` | `600` / `500` | 顶栏 Tab、右侧卡片标题 |
| **表单控件 / 正文** | `13px` / `1.45` | `400` / `500` | `Input`、`Select`、`Button`、表格内容（金融终端用 `13px` 比 `14px` 信息密度更精致） |
| **表单标签 / 表头 / 徽章** | `12px` / `1.4` | `500` | Field Label、`<thead>`、`Badge`、按钮 `sm` |
| **微型提示 / 错误文案** | `11px` / `1.35` | `400` / `500` | 校验报错、合法范围提示、自选行次级信息 |

---

## 二、表面材质、边框与微交互 Token（告别“平面原生皮”）

目前表单像原生框，核心原因是：**输入框沉底纯黑 + 单一静态边框 + 零悬浮/聚焦反馈 + 零弹层动效**。升级 4 组基础 Token（扩展 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css) 与 [tailwind.config.ts](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/tailwind.config.ts)）：

1. **5 级暗色灰阶层次**：
   - `--bg-canvas: #0B0E11`（最底层画布 / 图表底）
   - `--bg-panel: #13171E`（主面板 / 卡片 / 弹窗底）
   - `--bg-control: #0E1218`（输入框 / 下拉触发器微凹内表面，区别于 panel）
   - `--bg-elevated: #1A202A`（粘性表头 / 悬浮浮层 / 分段选中滑块）
   - `--bg-hover: #222A36`（交互悬浮态）
2. **3 级边框明度阶梯**：
   - 常规分割：`--border-subtle: #1F2630`
   - 控件默认边框：`--border-base: #2A3340`
   - 控件悬浮边框：`--border-strong: #3A4658`（`hover:border-[var(--border-strong)]` 是去原生感最立竿见影的一笔）
3. **统一圆角与聚焦光晕**：
   - 表单控件与按钮统一 `rounded-md`（`6px`，替代偏生硬的 `rounded` `4px`）；弹窗/卡片统一 `rounded-lg`（`8px`）。
   - 聚焦态统一：`focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-accent/25`（错误态 `border-down focus-visible:ring-down/25`）。
4. **统一轻量动效（纯 CSS `@keyframes`，无需额外动画库）**：
   - 所有弹层（`Select` / `Popover` / `Dialog` / `DatePicker`）入场 `120ms cubic-bezier(0.16, 1, 0.3, 1)` 淡入 + `scale(0.97) → scale(1)`；遵守 `@media (prefers-reduced-motion: reduce)` 自动降级为无位移淡入。

---

## 三、依赖增量清单（极度克制）

在现有 [package.json](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/package.json) 上**仅新增 4 个轻量包**，不引入任何重型 UI 框架：

| 包名 | 用途 | 替代对象 |
| --- | --- | --- |
| `react-day-picker` + `date-fns` | 暗色定制 `DatePicker` / `DateRangePicker` | 彻底替换原生 `<input type="date">` |
| `@radix-ui/react-popover` | 标准化弹层定位、焦点管理、碰撞翻转 | 升级替代手写 [popover.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/popover.tsx) |
| `@fontsource-variable/inter` | 本地自托管西文无衬线可变字体 | 补齐界面正文字体 |
| `@fontsource-variable/jetbrains-mono` | 本地自托管等宽数字字体 | 替换 Google Fonts 外链 |

---

## 四、基础组件精装设计规格（共 9 个核心组件）

### 1. `Input`（升级 [input.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/input.tsx)）
- **视觉升级**：采用组合容器壳（`div` 承载 `bg-control border border-line rounded-md transition-colors hover:border-line-strong focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/25`），内部 `<input>` 透明无边框。
- **内置扩展能力**（消除各页手写 `relative + absolute` 图标与裸 `<input>`）：
  - `size`: `"sm"` (`h-8`, 32px，盘面/筛选栏) ｜ `"md"` (`h-9`, 36px，设置/回测主表单)
  - `prefix` / `suffix` 槽位（如左侧搜索图标 `Search`，右侧单位 `USDT` / 快捷按钮「最新价」）
  - `clearable?: boolean`（有值时右侧显示 `×` 一键清空）
  - `passwordToggle?: boolean`（密码/API Secret/Webhook 框自带明暗文小眼睛切换）
  - `invalid?: boolean`（一键切换红框 `border-down` + 红光晕）

### 2. `NumberInput`（新建 `components/ui/number-input.tsx`，金融专用数值框）
- **核心痛点解决**：
  - 彻底替代全站所有原生 `<input type="number">`（消除难看的浏览器原生上下箭头）；
  - 底层用 `type="text" inputMode="decimal"` 搭配严格数值过滤，**彻底杜绝“鼠标悬停输入框滚轮滑动误改下单价/杠杆”的交易事故**；
  - 强制 `.num`（等宽数字）；支持失焦自动精度规整、上下键按 `step` 微调。
- **可选附属控件**：
  - `unit?: string`（如 `USDT`、`%`、`x`、`秒`，以右侧弱化分割线嵌在框内）
  - `stepper?: boolean`（可选暗色定制 `− / +` 或极简微调按钮，用于杠杆、持仓数等整数项）

### 3. `Button`（升级 [button.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/button.tsx)）
- **质感与层级增强**：
  - 实心主按钮（`default` / `buy` / `sell`）增加顶部 1px 微高光内描边 `shadow-[inset_0_1px_0_rgba(255,255,255,0.18)]` 与柔和底阴影，摆脱死板色块感；
  - `secondary` 改为 `bg-elevated border border-line hover:bg-hover hover:border-line-strong`；
  - 增加微按压反馈 `active:scale-[0.985]`；
  - 新增 `loading?: boolean` 属性：自动渲染旋转 `Loader2` 图标并锁定点击，统一所有提交/测连/回测按钮的加载反馈。
- **尺寸规范**：`xs (h-7)`、`sm (h-8)`、`default (h-9)`、`icon (h-8 w-8)`、`icon-sm (h-7 w-7)`。

### 4. `Select`（升级 [select.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/select.tsx)）
- **触发器对齐**：与 `Input` 共用同一套边框、圆角、悬浮提亮与聚焦光晕；展开时保持 `data-[state=open]:border-accent`；右侧 `ChevronDown` 增加 `transition-transform duration-150 group-data-[state=open]:rotate-180`。
- **弹层质感**：
  - 默认 `sideOffset={4}`，宽度自动匹配触发器 `min-w-[var(--radix-select-trigger-width)]`；
  - 容器采用 `rounded-lg border border-[#2F3948] bg-panel p-1 shadow-[0_14px_36px_rgba(0,0,0,0.6)]` + 120ms 淡入微缩放动效；
  - 选项行（`SelectItem`）支持 `rounded-md py-1.5 text-[13px]`，高亮态 `data-[highlighted]:bg-hover`，已选态 `data-[state=checked]:bg-accent/12 data-[state=checked]:text-ink` + 左侧蓝钩，支持分组标题 `SelectLabel` 与分割线 `SelectSeparator`。

### 5. `DatePicker` & `DateRangePicker`（新建 `components/ui/date-picker.tsx`，消灭原生日期框）
- **应用落点**：[BacktestPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/BacktestPage.tsx#L849-L853) 回测起止日期、[RecordsPage.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/pages/RecordsPage.tsx#L617-L625) 账本自定义时间区间。
- **外观与交互**：
  ```text
  触发器（36px/32px，与 Input/Select 视觉完全一致）：
  ┌──────────────────────────────────────────┐
  │ 📅  2026-12-01  →  2026-12-25       [×] │
  └──────────────────────────────────────────┘

  点击展开暗色双区浮层（Radix Popover + react-day-picker）：
  ┌────────────┬─────────────────────────────┐
  │ 快捷区间    │  ‹      2026年 12月      ›  │
  │ ────────── │  一  二  三  四  五  六  日   │
  │ 今日       │      1   2   3   4   5   6  │
  │ 近 7 天    │  7   8   9  10  11  12  13  │
  │ 近 14 天   │ 14  15 [16  17  18  19  20] │  ← 起止蓝底圆角，区间柔蓝底
  │ 近 30 天   │ 21  22  23  24  25• 26  27  │  ← 今日底部微蓝点；未来日灰禁
  │ 本月       │ 28  29  30  31              │
  └────────────┴─────────────────────────────┘
  ```
- **细节约束**：中文星期与月份（`date-fns/locale/zh-CN`）、所有日期单元格严格 `tabular-nums`、支持键盘方向键与直接清空。

### 6. `SegmentedControl`（新建 `components/ui/segmented-control.tsx`）
- **收口目标**：统一替换当前散落在各页手写的原生 `<button>` 分段组——盘面 `做多/做空`、`市价/限价`、K 线周期 `1m–1d`、自选栏 `自选/永续/现货`、账本 `今日/7D/30D/全部`。
- **视觉质感**：
  - 外轨：`bg-[#0D1116] p-0.5 rounded-md border border-line/80`；
  - 选中块：`bg-elevated text-ink rounded-[5px] shadow-sm ring-1 ring-white/[0.06]`（买/卖支持 `tone="buy" | "sell"` 切换语义高亮色）。

### 7. `Switch` 与 `Slider`（升级 [switch.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/switch.tsx)、[slider.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/slider.tsx)）
- **`Switch`**：尺寸由偏紧促的 `h-4 w-7` 升级为 `h-5 w-9`（Thumb `h-4 w-4` 带微弱投影 `shadow-sm`），开启态 `bg-accent` + 柔和边框，关闭态 `bg-[#1D2430] border-line-strong`，状态辨识度显著提高。
- **`Slider`**（对标 Binance 下单比例滑块）：
  - 轨道上渲染 `0% / 25% / 50% / 75% / 100%` 五个离散刻度节点（已滑过节点点亮为 `bg-accent`）；
  - Thumb 设为 `h-3.5 w-3.5` 白色边框 + 深色中心环（或菱形节点），拖动/悬浮时上方浮现黑底蓝边百分比气泡（如 `50%`）。

### 8. `FormField`（新建 `components/ui/form-field.tsx`）
- **统一全站表单行布局**（消除校验报错抖动与标签风格不统一）：
  ```text
  [Label (12px font-medium text-muted)]     [右侧辅注：如 "范围 1–10x" 或 "填入最新价"]
  [ 输入控件槽（Input / NumberInput / Select / DatePicker）                         ]
  [ 固定 min-h-[16px] 底部行：红字报错优先，无报错时显示简短说明                     ]
  ```
- 自动透传 `htmlFor` 与 `aria-invalid`，确保点击标签可聚焦对应控件，报错出现不再把下方按钮顶跳。

### 9. `Dialog` & `Popover`（升级 [dialog.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/dialog.tsx)、[popover.tsx](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/components/ui/popover.tsx)）
- `Dialog`：遮罩改为 `bg-black/65 backdrop-blur-[2px]`；内容卡片升级 `rounded-lg border-[#2F3948] shadow-[0_24px_60px_rgba(0,0,0,0.7)]` + 入场微缩放动效 + `overscroll-behavior: contain`。
- `Popover`：切换为 `@radix-ui/react-popover` 封装统一 `PopoverContent`（与 `SelectContent` 共用边框、阴影、圆角与动效语言），同时保留 `TagAssignPopover` 的锚点/右键定位能力。

---

## 五、分阶段改造路线（建议顺序）

1. **阶段 1 — 字体与核心 Token 底座（改动最小、视觉提升最直接）**
   - 接入 `@fontsource-variable/inter` + `@fontsource-variable/jetbrains-mono`，拆分 `tailwind.config.ts` 的 `sans` / `mono`，补全 [index.css](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/index.css) 灰阶边框 Token 与弹层动效。
2. **阶段 2 — 精装全部基础组件（`src/components/ui/`）**
   - 升级 `Button`、`Input`、`Select`、`Switch`、`Slider`、`Dialog`、`Popover`；
   - 新增 `NumberInput`、`DatePicker / DateRangePicker`、`SegmentedControl`、`FormField`。
3. **阶段 3 — 四页替换清理原生控件**
   - `/terminal`：下单价格/数量/TP/SL 切 `NumberInput`、方向/订单类型切 `SegmentedControl`、搜索框收口到 `Input`；
   - `/backtest`：起止日期切 `DateRangePicker`，K 线根数/资金/费率切 `NumberInput` + `FormField`；
   - `/records`：时间快捷条切 `SegmentedControl`、自定义起止日期切 `DateRangePicker`、搜索框用 `Input clearable`；
   - `/settings`：全部风控数值项切 `NumberInput`（内置单位 + 范围提示 + `FormField`），API Secret/Webhook 启用 `passwordToggle`。

这套方案保持原有技术栈纯净，实施后整个终端会具备类似 **TradingView / Hyperliquid / Linear 暗色版** 的紧凑精致感，同时彻底消除浏览器原生日期框和原生数字框带来的违和感。如果需要我把这份方案补充进设计文档，或直接进入开发对话按阶段落地，随时告诉我。