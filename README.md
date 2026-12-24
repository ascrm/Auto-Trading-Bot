# Auto-Trading-Bot

币安 U 本位永续合约与现货行情监控、双策略自动交易、回测复盘与全量账本审计系统。

## 架构概览

```text
Auto-Trading-Bot/
├── docker-compose.yml        # 本地 Redis 7 容器配置（noeviction + AOF）
├── .env.example              # 运行模式、总线模式、代理与 API 密钥模板
├── backend/                  # 异步双进程交易后端（FastAPI + TradingEngine）
│   ├── pyproject.toml
│   ├── src/binance_bot/
│   │   ├── config/           # Pydantic v2 配置与前后端共享 DTO 契约
│   │   ├── core/             # 纯 Python 策略、风控与回测核心
│   │   ├── bus/              # BusAdapter 抽象、RedisBus 与 InMemoryBus
│   │   ├── data/             # aiosqlite WAL 账本与 DuckDB/Parquet 行情数据湖
│   │   ├── execution/        # PaperBroker / BinanceBroker（2026 Algo 保护单 + 限频器）
│   │   ├── streams/          # 纯 asyncio 公开行情与私有成交推送流
│   │   ├── engine/           # 交易引擎、健康监控、对账器与告警通知
│   │   ├── gateway/          # FastAPI REST 路由、WebSocket Hub 与回测进程池
│   │   └── launcher.py       # 双进程守护启动器
│   └── tests/                # 核心回归与集成测试
├── frontend/                 # React 19 + TypeScript + Vite + Lightweight Charts v5
│   └── src/
│       ├── api/              # REST 封装与离线 Mock 引擎
│       ├── components/       # UI 基础组件、K线/净值/ECharts 图表与虚拟滚动表格
│       ├── pages/            # 盘面 / 回测 / 账本 / 设置
│       ├── services/         # WebSocket 单例客户端、EventBus 与模式切换
│       └── stores/           # Zustand 状态管理
└── data/                     # 运行时数据目录（trading.db、config.json、market、logs）
```

## 快速启动

1. **安装依赖（首次）**

```powershell
# 后端依赖
.venv\Scripts\pip.exe install -e "./backend[dev]"

# 前端依赖
npm --prefix frontend install
```

2. **配置环境变量（可选）**

复制 `.env.example` 为 `.env`。本地模拟盘（`RUN_MODE=PAPER`）无需填密钥；如需代理访问币安，填写 `BINANCE_PROXY` / `HTTPS_PROXY`。支持两种总线模式：
- `BUS_BACKEND=redis`（默认，需启动 Redis 容器）
- `BUS_BACKEND=memory`（进程内总线，适合测试与单进程调试）

3. **启动 Redis 与后端**

```powershell
docker compose up -d redis
.venv\Scripts\binance-launcher.exe
```

也可分终端独立启动：

```powershell
.venv\Scripts\binance-engine.exe
.venv\Scripts\binance-gateway.exe
```

4. **启动前端**

```powershell
npm --prefix frontend run dev
```

访问 `http://127.0.0.1:5173`。无后端时也可在页面切换至「Mock 演示」模式离线预览全部界面。

## 质量门禁命令

```powershell
# 前端
npm --prefix frontend run typecheck
npm --prefix frontend run build

# 后端
cd backend
..\.venv\Scripts\ruff.exe check .
..\.venv\Scripts\mypy.exe src/binance_bot
..\.venv\Scripts\pytest.exe -v
```
