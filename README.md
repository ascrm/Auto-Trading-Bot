# 币安现货双均线自动交易机器人

基于 Python + CCXT + Flask + SQLite 的币安现货双均线自动交易系统，采用标准 `src/` 工程化分层架构，内置独立 Web 可视化控制台。

## 核心能力

- **三模式运行**：
  - `paper`（本地模拟盘）：拉取币安公开实时行情与 K 线，本地 SQLite 模拟撮合记账，无需 API 密钥即可体验完整流程。
  - `demo`（币安 Demo 模拟交易）：连接币安官方 Demo Trading 环境下单。
  - `live`（实盘交易）：使用真实账户下单，切换时需勾选二次风险确认。
- **双均线趋势策略（EMA）**：基于**已收盘 K 线**判定金叉买入、死叉卖出，避免未收盘前信号反复闪烁；支持百分比止损与止盈。
- **独立风控模块**：单笔下单金额上限校验、禁止持仓重复买入、当日最大亏损自动熔断。
- **可视化操作台**：实时 K 线与双均线叠加图表、历史回测与资金曲线、手动买入/卖出、成交记录与运行日志查看。
- **工程化日志与配置**：标准 `logging` 控制台 + 按大小轮转的文件日志（`data/logs/bot.log`），与 SQLite 日志双写；支持通过 `BOT_DATA_DIR` 指定数据目录。

## 目录结构

```text
自动交易/
├── .venv/                         # 项目独立虚拟环境（隔离依赖）
├── pyproject.toml                 # 项目元数据、依赖、入口脚本与工具配置
├── .env.example                   # API Key、代理与端口配置模板
├── .gitignore
├── README.md
├── src/
│   └── binance_bot/
│       ├── __init__.py
│       ├── __main__.py            # 入口：python -m binance_bot / binance-bot
│       ├── config.py              # 配置模型、路径定义与校验
│       ├── core/                  # 纯核心逻辑（不依赖 Web 或数据库）
│       │   ├── strategy.py        # 纯 Python EMA 计算与交叉信号
│       │   ├── risk.py            # 仓位与日亏损熔断风控检查
│       │   └── backtest.py        # 纯内存历史回测模拟
│       ├── infra/                 # 外部设施适配层
│       │   ├── logger.py          # 轮转文件日志与控制台日志
│       │   ├── storage.py         # SQLite 持久化封装
│       │   └── exchange.py        # CCXT 币安现货封装 (paper / demo / live)
│       ├── services/              # 业务调度层
│       │   └── engine.py          # 后台交易循环、回测调度与状态管理
│       └── web/                   # 界面与 HTTP 接口层
│           ├── app.py             # Flask 应用工厂 create_app()
│           ├── routes.py          # Blueprint 路由定义
│           ├── templates/         # HTML 模板
│           └── static/            # CSS 与前端 Canvas 图表脚本
└── tests/                         # 单元测试目录占位
```

## 快速启动

1. **激活虚拟环境**（项目已创建 `.venv`，如需重建可执行 `python -m venv .venv`）

```powershell
.\.venv\Scripts\Activate.ps1
```

2. **以可编辑模式安装项目依赖**（首次或更新依赖时执行）

```powershell
pip install -e .
```

如需开发工具（`pytest` / `ruff`），可执行 `pip install -e ".[dev]"`。

3. **（可选）配置密钥**

使用**本地模拟盘**无需配置密钥，直接启动即可。

如需连接币安 Demo 或实盘，复制 `.env.example` 为 `.env` 并填入对应密钥：

```ini
BINANCE_API_KEY=你的API_KEY
BINANCE_API_SECRET=你的API_SECRET
BINANCE_PROXY=
FLASK_PORT=5000
```

4. **启动服务并打开控制台**

```powershell
python -m binance_bot
# 或直接使用安装的入口命令：
binance-bot
```

浏览器访问：<http://127.0.0.1:5000>

## 安全提示

- 实盘 API Key **只勾选现货交易权限，严禁开启提币权限**，并建议在币安后台绑定 IP 白名单。
- 绝不要将 `.env` 或真实密钥提交到代码仓库。
- 新参数或新策略建议按 `历史回测 -> 本地模拟盘 -> 币安 Demo -> 极小资金实盘` 的顺序逐步验证。
