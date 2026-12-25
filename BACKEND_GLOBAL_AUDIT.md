# 后端全局深度审查报告（BACKEND_GLOBAL_AUDIT）

> **审查范围**：`backend/src/binance_bot/**`（37 个源码模块，共 10,938 行）、`backend/tests/**`（2 个测试文件）、`backend/pyproject.toml`、`docker-compose.yml`、`.env.example`、`data/config.json` 及运行日志 `data/logs/*.log`，并交叉核对 `docs/后端方案.md`、`docs/策略.md`、`docs/前端方案.md` 与 `frontend/src/{types,api,services,pages}/**`。  
> **审查模式**：严格只读取证与实测诊断，**未修改任何业务代码**；运行态冒烟测试全部通过 `BOT_DATA_DIR` 隔离在临时目录执行，未污染 `data/trading.db` 与 `data/config.json`。  
> **运行环境**：Windows 11（`win32`）、Python `3.15.3`（`.venv`）、FastAPI `0.168.4`、Uvicorn `0.58.0`、aiohttp `3.14.5`、aiosqlite `0.22.1`、DuckDB `2.0.1`、PyArrow `27.0.0`、redis-py `8.2.1`。  
> **审查日期**：2026-12-25

---

## 一、执行摘要

### 1.1 静态门禁、单测与核心算法变更核验结果

| 检查项 | 执行命令（工作目录 `backend/`） | 退出码 | 实测结果摘要 |
| --- | --- | :---: | --- |
| **Ruff 静态规范** | `..\.venv\Scripts\ruff.exe check .` | **`1`** | **失败：发现 44 处报错**（27 处可自动修复，1 处 unsafe fix）：`FURB157`×13、`BLE001`×9、`PLR1730`×7、`TRY004`×6、`I001`×4、`SIM114`×2、`SIM102`×2、`RUF100`×1（`bus/redis_bus.py:292` 无效 `noqa`）。 |
| **Mypy 类型检查** | `..\.venv\Scripts\mypy.exe src/binance_bot` | **`1`** | **失败：2 个文件共 4 处类型报错**（扫描 37 个文件）：`config/settings.py:273 [arg-type]`、`launcher.py:70,72,89 [call-overload]`。（注：在仓库根目录执行未加载 `backend/pyproject.toml` 时为 6 处报错，额外报 `data/market_store.py:35-36 [import-untyped]`）。 |
| **Pytest 单元与集成测试** | `..\.venv\Scripts\pytest.exe -vv --tb=short` | **`1`** | **失败：19 passed, 1 failed（1.40s）**。失败用例：`tests/test_backend_integration.py::test_watchlist_rest_and_engine_sync`（第 504 行 `assert engine.config.watchlist_tags[0]["id"] == "tag_core"` → `IndexError: list index out of range`）。 |
| **核心算法 `git diff`** | `git diff 529c285:src/binance_bot/core/{strategy,risk,backtest}.py backend/src/binance_bot/core/...` | `0` | **相对重构前基线 `529c285` 无非预期公式改动**：`core/risk.py` 0 改动；`core/strategy.py` 仅 1 行类型注解（L119）；`core/backtest.py` 仅增 `UTC`、可选 `progress_cb` 及 `trades`/`equity_curve` 的 `ts` 字段。`core/` 导入校验确认 **零网络 / 零文件 IO**。 |

### 1.2 高危模式全局扫描结果

| 扫描类别 | 命中情况 | 关键定位与实证 |
| --- | --- | --- |
| **`asyncio` 路径内同步阻塞调用** | 存在 3 类风险 | ① `gateway/app.py:59` 停机时同步调用 `bt_manager.shutdown()` → `ProcessPoolExecutor.shutdown(wait=True)`（`backtest_worker.py:388`）；② `gateway/ws_hub.py:147` 订阅 `kline` 时在客户端读循环内同步 `await send_command(..., timeout=3.0)` 阻塞后续频道与心跳；③ `config/settings.py` 与 `data/market_store.py` 同步文件/DuckDB/PyArrow 读写在运行期已通过 `asyncio.to_thread` 包装，但进程内 `threading.Lock` 无法跨进程保护。 |
| **裸异常 / 静默吞异常** | 命中 10+ 处 | 9 处 `except Exception` 被 Ruff `BLE001` 命中（均有日志）；**真正静默吞异常**：`engine/trading_engine.py:1066` `_scan_s2_pool` 调用 `await asyncio.gather(..., return_exceptions=True)` 后完全丢弃返回值，候选池协程异常无任何日志输出。 |
| **绕过 `Decimal` 的原生 `float` 运算** | 大面积存在 | ① **`core/risk.py`、`core/strategy.py`、`core/backtest.py` 100% 使用原生 `float`**（零 `Decimal`）；② `data/repository.py:30-34, 72-180` 所有金额/价格/数量/盈亏字段均以 SQLite `REAL` 存储并经 `float()` 落库、SQLite `SUM()` 浮点累加；③ `trading_engine.py:625, 860, 1028, 1216` 在风控审批边界反复将 `Decimal` 强转 `float`。 |
| **旧版 Flask / Jinja2 / SSE / 线程锁残留** | 源码已清，环境与锁有残留 | `backend/src/` 中零 Flask/Jinja2/SSE/`_trade_lock`/`_state_lock`；但 `.venv` 仍残留 `Flask 3.1.3`、`Jinja2 3.1.6`、`Werkzeug 3.1.9`、`ccxt 4.5.98`、`requests 2.34.2` 及旧入口 `binance-bot.exe`；`data/market_store.py:16` 使用 `_WRITE_LOCK = threading.Lock()`。 |
| **硬编码密钥 / 代理 / 绝对路径** | `0` 处 | `backend/src/` 未发现硬编码 API Key/Secret、代理地址或本地绝对路径（默认端口/地址仅 `127.0.0.1:8000`、`redis://127.0.0.1:6379/0`）。 |

### 1.3 运行态冒烟实测结果（`RUN_MODE=PAPER`，隔离 `BOT_DATA_DIR`）

1. **`BUS_BACKEND=memory` 网关独立启动实测**（`uvicorn binance_bot.gateway.app:create_app --factory --port 18101`）：
   - `GET /api/v1/system/health` → **HTTP 200**，返回 `{"status": "DISCONNECTED", "mode": "PAPER", "engineAlive": false, "lastEngineHeartbeatTs": 0, ...}`（证实 `memory` 模式未挂载 `TradingEngine`）。
   - `GET /api/v1/trading/snapshot` → **HTTP 200**，仅返回静态兜底快照（`strategies: []`，`haltReason: "引擎尚未就绪或未连接"`）。
   - `GET /api/v1/backtest/strategies` → **HTTP 200**，返回 `2` 个策略元数据（`s1_donchian`、`s2_oi_funding`）。
   - `GET /api/v1/settings` → **HTTP 200**，API Key/Secret/Webhook 均已掩码，但 `proxy`（`http://127.0.0.1:7890`）与 `redisUrl`（`redis://127.0.0.1:6379/0`）原文明文返回。
   - `POST /api/v1/strategy/control`（`{"action": "PAUSE"}`）→ **HTTP 504（耗时 8.01s）**，响应体 `{"code":"ENGINE_TIMEOUT","message":"","detail":{}}`（**既证实引擎缺失，又暴露 `InMemoryBus` 超时异常消息为空串**）。
   - `/ws` 实测：`PING` → `PONG` 正常返回（`measured_rtt_ms=0`，`engineAlive=False`）；订阅 `["account","kline:futures:ETHUSDT:4h","logs","backtest"]` 后 **0 条事件推送**，且实测暴露 `kline` 频道同步等待 3s 引擎指令超时拖慢了同帧后续 `logs`/`backtest` 订阅。
   - 短周期回测实测（`POST /api/v1/backtest/run`，`ETHUSDT 4h`，`startTs=1790000000000`, `endTs=1798000000000`，命中本地 Parquet 无外网依赖）：**HTTP 200（耗时 1.20s）**，Windows `spawn` 模式下 `ProcessPoolExecutor` 成功序列化执行并落库 `backtest_runs`（`runId=bt_1798185563_bf9452`，`barCount=355`，`tradeCount=4`，`finalEquity=502.18`）；**同时实测坐实两项定量缺陷**：`equityCurve[0]` 为 `{'ts': 1792886400000, 'time': '2026-10-25 08:00', 'equity': 500.0, 'benchmark': 427.7633}`（基准曲线首点偏差 -14.45%，且请求起期被预热吞掉 33.3 天）。
   - 优雅停机（`CTRL_BREAK_EVENT`）：输出 `gateway_shutting_down` → `gateway_stopped`，**无 `Unclosed client session`、无未销毁 Task、无僵尸子进程**。
2. **`TradingEngine` + `WebSocketHub` + `InMemoryBus` 联合生命周期、重启恢复与缺陷复现实测**：
   - `SQLITE_JOURNAL_MODE=('wal',)` 确认生效；停机后 `REMAINING_TASKS_AFTER_SHUTDOWN=[]`，零 `Unclosed client session` 告警。
   - 重启恢复验证：Boot 1 触发盈利峰值更新（`peak_equity=559.73992`）并执行 `KILL_ALL`（`system_halted=True`），关闭后 Boot 2 在同一 `trading.db` 上启动，成功从 `kv_state` 完整恢复 `peak_equity=559.73992`、`daily_start_equity=500.0`、`system_halted=True`、`running=False`。
   - **实测坐实多项 P0/P1 缺陷**：
     - `KILL_ALL` 熔断停机（`system_halted=True`）后发送 `PLACE_ORDER`，返回 `ok=True, status='FILLED'`（**彻底绕过 Kill Switch**）；
     - `engine.start()` 完成 300ms 后 `bot:snap:health` 仍为 `None`（首跳健康检测被 REST `/fapi/v1/time` 重试阻塞）；
     - 模拟盘多单 `tp_price=2100` 在 `mark=2200` 时 `evaluate_position_exit` 返回 `NONE`（**止盈永不触发**）；
     - 同一 `client_order_id="reduce_dup_001"` 连续两次提交 `reduce_only=True` 平仓 0.1 ETH，两次均 `ok=True` 且剩余仓位归 0（**幂等失效致双倍平仓**）；
     - 模拟限价单成交后 `orders` 表写入 `('lim_dup_001', 'FILLED')` 与 `('lim_dup_001f', 'FILLED')` 两条重复记录；
     - 新建 `LIVE` 净值 300U（默认 `paper_initial_usdt=500`）或净值毛刺 `0.0` 均立即触发 `kill_switch_triggered=True`；
     - `BinanceRateLimiter` 跨 65s 收到 `X-MBX-USED-WEIGHT-1M: 10` 后 `used_weight` 仍卡死在 `2200`；
     - `query_records(tab="fills", side="LONG")` 仅返回 2 条 `OPEN_LONG`，漏掉全部 `CLOSE_LONG` 记录。
3. **`BUS_BACKEND=redis` 双进程入口实测**（`binance_bot.engine.runner` 与 `uvicorn binance_bot.gateway.app:create_app --factory`）：
   - 在当前沙箱网络隔离环境下（`127.0.0.1:6379` 不可达），两进程均在 `RedisBus.connect()` 阶段因 `redis.exceptions.TimeoutError` 快速退出（`engine` 退出码 `1`，`gateway` 退出码 `3`），**无启动重连退避机制**，但 `finally` 清理链完整（输出 `redis_closed` / `engine_shutdown_complete` / `gateway_stopped`，无资源泄漏）。
   - 交叉审阅宿主机历史真实运行日志 `data/logs/{launcher,engine,gateway}.log`（2026-12-24 至 2026-12-25）：证实 Redis 存活时双进程可正常联调并由 `launcher` 优雅停机，同时暴露生产实证——前端每次切币/切周期均触发 `market_ws` 整条永续 WebSocket 断连重连（`streams` 4→6→8→10→12→10→8→6 反复断线重建）。

### 1.4 六大核心维度健康度评分与总评

| 审查维度 | 评分 | 核心结论 |
| --- | :---: | --- |
| **1. 量化策略与资金风控准确性** | **D（45/100）** | 核心指标公式与基线一致且 `core/` 保持纯计算，但 `PLACE_ORDER` 绕过 Kill Switch、切模式/0 净值毛刺会误触发实盘全平、模拟盘 TP 失效、`core/` 与账本全链路 `float` 化、回测 S1 缺资费且基准起点错误。 |
| **2. 交易执行安全、幂等与自愈闭环** | **F（35/100）** | **实盘不可上线**：`BinanceBroker` 市价单缺 `newOrderRespType=RESULT` 致开仓返回 `ACK` 直接跳过硬止损单与落账；`ORDER_TRADE_UPDATE` 忽略自有限价单成交；`PaperBroker` `reduce_only` 破坏幂等；对账器不清理孤儿 TP 且兜底止损未校标记价；限频器跨分钟不重置且 418 后仍放行。 |
| **3. 全异步并发、进程隔离与性能表现** | **D+（52/100）** | 事件循环无明显同步网络 IO、Windows `spawn` 回测与停机资源释放表现良好，但 `BUS_BACKEND=memory` 未挂载引擎、`ws_hub` 串行发送无超时可被慢客户端拖死、`RedisBus` 执行过期指令、`market_ws` 每次切币整条重连。 |
| **4. 存储层、行情数据湖与数据一致性** | **C-（58/100）** | SQLite WAL 启用且 `config.json` 原子写入到位，但账本无多表事务（单笔成交 4 次独立 commit）、无 `mode` 隔离导致 `RESET_PAPER` 可清实盘数据、Parquet 写锁仅限单进程且同步逻辑无法发现中间断档。 |
| **5. 前后端契约对齐、WS 协议与安全边界** | **D+（50/100）** | `PUT /watchlist` 标签/分组双模型冲突直接打挂 `pytest`；`proxy`/`redisUrl` 未脱敏、无法清空 `HTTP_PROXY`、网关 `rest` 不随设置热更新、切 `LIVE` 未校空仓；422/404 错体不统一；`fills` 方向筛选漏平仓单；S2 回测历史策略名错配。 |
| **6. 架构整洁度、跨平台兼容与可观测性** | **C（62/100）** | 整体分层清晰、Windows `1M -> 1month` 目录隔离与 `SIGBREAK` 停机已考虑，但 `ruff`/`mypy`/`pytest` 三门禁全红、`trading_engine.py` 膨胀至 1,434 行、`launcher` 退出与重启策略脆弱、日志缺敏感脱敏与完整追踪上下文。 |

> **总判定**：当前后端处于**“模拟盘联调基本成形、但实盘资金安全与门禁健康度严重不达标”**状态，**严禁在修复 P0 之前切入 `TESTNET`/`LIVE` 实盘运行**。

---

## 二、分级问题清单

### P0（致命 / 阻断）

#### `[P0-01]` `BinanceBroker` 市价开仓缺少 `newOrderRespType=RESULT`，实盘返回 `ACK` 将跳过硬止损单与成交落账（仓位裸奔）
- **位置**：`backend/src/binance_bot/execution/binance_broker.py:259-270, 310-330, 378-412`；`backend/src/binance_bot/engine/trading_engine.py:468-473`
- **实测证据与潜在后果**：
  1. `place_order` 构造 `POST /fapi/v1/order` 参数（L259-269）时**未传 `"newOrderRespType": "RESULT"`**。币安 U 本位永续合约 `POST /fapi/v1/order` 默认 `newOrderRespType=ACK`，市价单同步响应为 `status="NEW"`、`executedQty="0"`、`avgPrice="0.00000"`。
  2. L322 判断 `if filled_qty > ZERO and state in (OrderState.FILLED, OrderState.PARTIAL):` 为 `False`，导致后续 **交易所端 `STOP_MARKET` 硬止损单（L328-375）、`LIVE_POS_META_KEY` 策略元数据落盘（L378-401）以及 `fills` 成交落账（L402-413）全部被静默跳过**！
  3. 即使私有流随后推送 `ORDER_TRADE_UPDATE`，`trading_engine.py:471` 判断 `if cid and existing is None:`（因 `place_order` 已在 L272 写入 `orders` 表，`existing` 非空）直接忽略该成交事件。最终导致实盘开仓后长达最多 30 秒处于**完全无交易所止损的裸奔状态**，随后由 `reconciler` 误判为 `manual` 仓位并套用写死的 3% 兜底止损（策略原定止损、追踪参数、分批止盈与冷却期全部丢失）。单测之所以未发现，是因为 `test_backend_integration.py:137-143` mock 了 `status="FILLED", executedQty="0.1"` 掩盖了真实币安默认 `ACK` 行为。
- **具体修复方案**：
  1. 在 `BinanceBroker.place_order` 对 `MARKET`（及需要同步结果）订单强制附加 `params["newOrderRespType"] = "RESULT"`；
  2. 若 `MARKET` 单响应仍为 `NEW`/`PARTIALLY_FILLED`（或 `filled_qty == 0`），进行有界短轮询 `fetch_order_by_client_id`（如 3 次 × 300ms）确认最终成交量与均价后再执行 `set_protection_orders`；
  3. 同步改造 `trading_engine.py:_on_user_event`，允许 `ORDER_TRADE_UPDATE` 按 `client_order_id` 更新自有订单状态、补写 `fills`（按成交 ID `tradeId` 去重）并在限价单首次成交时自动补挂预设的 `sl_price`/`tp_price` 保护单。

#### `[P0-02]` 手动下单 `PLACE_ORDER` 彻底绕过 Kill Switch 熔断、单日亏损熔断、并发仓上限与 `_entry_lock`
- **位置**：`backend/src/binance_bot/engine/trading_engine.py:1197-1241, 846-888`
- **实测证据与潜在后果**：
  1. 冒烟实测实证：触发 `KILL_ALL` 后确认 `systemHalted: True`，紧接着发送 `PLACE_ORDER`（`ETHUSDT LONG 0.05`），返回 `BusReply(ok=True, data={'orderId': 'PAPER-3', 'status': 'FILLED', 'price': 2602.08})`——**系统处于熔断停机锁死状态下仍成功开出新仓**！
  2. 代码审查确认 `_handle_command("PLACE_ORDER")`（L1197-1241）仅检查了 `max_single_order_usdt`，完全未检查 `risk_state["system_halted"]`、`risk_state["daily_breaker_active"]`、`max_concurrent_positions` 及极端负资金费率拦截，且未加 `self._entry_lock`（非 `reduce_only` 开仓可与并发策略扫描竞态突破 3 仓上限）。
  3. 同时 `_scan_s1_pool`（L846-888）在风控审批与下单阶段也未持有 `self._entry_lock`，与 `_scan_s2_pool`（L1020）不对称，多策略同周期并发扫描或手动干预时可击穿并发持仓上限。
- **具体修复方案**：
  1. 在 `PLACE_ORDER` 处理非 `reduce_only` 开仓时强制进入 `async with self._entry_lock:`，首先拦截 `system_halted`（返回 `RISK_HALTED`）与 `daily_breaker_active`（返回 `DAILY_BREAKER_ACTIVE`），并校验并发仓位上限与单币不重复持仓；`reduce_only=True` 仅允许减仓/平仓通行；
  2. 将 `_scan_s1_pool` 的风控审批与 `place_order` 纳入 `async with self._entry_lock:` 串行化保护，并在锁内重新拉取最新 `snap["raw_positions"]`。

#### `[P0-03]` 风控状态未按运行模式隔离且未防 0 净值毛刺，首次启动/切换 TESTNET·LIVE 或接口毛刺将误触发 Kill Switch 全平实盘
- **位置**：`backend/src/binance_bot/engine/trading_engine.py:213-233, 622-635, 1141-1185`；`backend/src/binance_bot/core/risk.py:80-108`
- **实测证据与潜在后果**：
  1. 复现实证：`BotConfig(paper_initial_usdt=500.0, max_drawdown_pct=20.0)` 下，若以 `300.0` USDT 实盘账户首次启动，或因网络/接口毛刺某次快照返回 `total_equity=0.0`，`evaluate_drawdown_guards` 实测分别输出 `drawdown_pct=40.0, kill_switch_triggered=True` 与 `drawdown_pct=100.0, kill_switch_triggered=True`。
  2. `_load_persisted_state`（L215-224）在无历史记录时无条件用 `paper_initial_usdt` 初始化 `peak_equity` 与 `daily_start_equity`，未按真实账户净值冷启动初始化；
  3. `kv_state` 中 `risk_state`、`cooldowns` 均未按 `mode` 隔离（共用键 `"risk_state"`），当用户在设置页从模拟盘（如 `peak_equity=1000`）热切至 `TESTNET`/`LIVE`（如真实净值 `500`）时，`_reinit_runtime` 不重置/切换 `risk_state`，首次 `_monitor_once()` 立即算出 50% 回撤并**误触发 Kill Switch 市价强平实盘全部仓位**。
- **具体修复方案**：
  1. 将风控状态与冷却期按模式分键持久化：`risk_state:{mode}`、`cooldowns:{mode}`；首次无记录时在首次成功获取有效账户快照（`total_equity > 0`）后再用真实净值初始化 `peak_equity` 和 `daily_start_equity`；
  2. 在 `_monitor_once()` 与 `evaluate_drawdown_guards()` 中防御异常零值/负值快照：当 `total_equity <= 0` 且存在活跃持仓或前一次净值远大于 0 时，先标记快照异常并强制二次校验，严禁单次 0 净值毛刺直接拉响 Kill Switch；
  3. `_reinit_runtime` 切换模式后重新调用 `_load_persisted_state()` 加载目标模式的独立风控状态。

#### `[P0-04]` `BUS_BACKEND=memory` 单进程模式未挂载 `TradingEngine`，零 Redis 入口完全不可用
- **位置**：`backend/src/binance_bot/gateway/app.py:29-62`；`backend/src/binance_bot/launcher.py:55-93`；`backend/src/binance_bot/bus/memory_bus.py:77-86`
- **实测证据与潜在后果**：
  1. `docs/后端方案.md` §7.3 明确要求：`BUS_BACKEND=memory` 时单入口在同一事件循环内挂载 `engine` + `gateway`。
  2. 实测在 `RUN_MODE=PAPER BUS_BACKEND=memory` 下启动 `gateway`：`GET /api/v1/system/health` 恒返回 `status="DISCONNECTED", engineAlive=false`；`POST /api/v1/strategy/control` 在 8.01s 后返回 `HTTP 504 {"code":"ENGINE_TIMEOUT","message":"","detail":{}}`；`/ws` 订阅无任何行情、账户与日志推送。
  3. 若运行 `python -m binance_bot.launcher` 且 `BUS_BACKEND=memory`，`launcher.py:69-72` 仍拉起两个独立操作系统子进程，各自持有独立的进程内 `InMemoryBus`，双方彻底失联且无法通信。
  4. 附带缺陷：`InMemoryBus.send_command`（`memory_bus.py:84`）直接透传 `asyncio.wait_for` 抛出的空消息 `TimeoutError()`，导致网关返回 `message: ""`，违背统一可读错误体契约。
- **具体修复方案**：
  1. 在 `gateway/app.py` 的 `lifespan` 中判断 `if env.bus_backend == "memory":` 时，实例化并启动共享同一 `bus` 与 `repo` 的 `TradingEngine`（`await engine.start()`），并在 `finally` 中先停 `ws_hub` 再 `await engine.shutdown()`；
  2. 在 `launcher.py` 中当 `env.bus_backend == "memory"` 时仅启动单进程网关（避免误拉无通信能力的独立 `engine` 进程导致双引擎抢占 SQLite）；
  3. `InMemoryBus.send_command` 捕获 `TimeoutError` 并重新抛出带上下文信息的 `TimeoutError(f"引擎处理指令超时 ({action}, timeout={timeout:.1f}s)")`，与 `RedisBus` 完全一致。

#### `[P0-05]` 自选标签与分组双模型冲突导致 `pytest` 门禁失败，且配置重载会静默丢失 `label`/`tagIds`
- **位置**：`backend/src/binance_bot/gateway/rest_routes.py:143-177`；`backend/src/binance_bot/engine/trading_engine.py:1379-1391`；`backend/src/binance_bot/config/settings.py:166-184, 553-560`；`backend/tests/test_backend_integration.py:504`
- **实测证据与潜在后果**：
  1. 运行 `pytest` 实测失败：`tests/test_backend_integration.py:504` 抛出 `IndexError: list index out of range`（`engine.config.watchlist_tags` 为空列表 `[]`）。
  2. 根因链路清晰：`PUT /api/v1/watchlist`（`rest_routes.py:150-160`）在未传 `groups` 时更新了 `watchlist_tags` 与 `watchlist` 并置 `watchlist_groups=None`；随后 `validate_config(merged)` 触发 `BotConfig.model_post_init`（`settings.py:557-560`），自动迁移并**回填了非空的 `new_cfg.watchlist_groups`**；紧接着 `rest_routes.py:168-174` 把非空 `groups` 发给引擎；引擎 `UPDATE_WATCHLIST`（`trading_engine.py:1380`）命中 `if p.get("groups") is not None:` 分支，直接跳过更新 `self.config.watchlist_tags`！
  3. 更隐蔽的持久化破坏：`save_config(new_cfg)` 将非空 `watchlist_groups` 写入 `data/config.json` 后，下次重启调用 `load_config()` 再次触发 `model_post_init` 的 `if self.watchlist_groups is not None: self.watchlist = flatten_watchlist_groups(self.watchlist_groups)`，而 `flatten_watchlist_groups`（`settings.py:176-183`）硬编码 `label=""`, `tagIds=[]`, `addedAtTs=0`——**每次重启都会静默清空全部自选备注、标签关联与添加时间**。
- **具体修复方案**：
  1. 统一自选数据模型的权威源（若以分组为权威，显式保留每个 symbol 的元数据或同步维护 `watchlist_tags`；若双轨兼容，`rest_routes.py` 仅在客户端显式提交 `body.groups is not None` 时才向引擎传 `groups`，并同时同步 `tags`）；
  2. `flatten_watchlist_groups` 合并已有 `watchlist` 映射以保留 `label`/`tagIds`/`addedAtTs`，避免重启重载抹除用户数据；
  3. 修复 `trading_engine.py:1379-1391`，确保 `tags` 与 `groups` 在引擎内存态与落盘配置完全一致，并使 `test_watchlist_rest_and_engine_sync` 回归通过。

#### `[P0-06]` `PaperBroker` `reduce_only` 下单破坏 `client_order_id` 幂等致双倍平仓，且 `takeProfit` 在模拟盘永不触发
- **位置**：`backend/src/binance_bot/execution/paper_broker.py:139-149, 424`；`backend/src/binance_bot/core/strategy.py:488-589`；`backend/src/binance_bot/engine/trading_engine.py:706-745`
- **实测证据与潜在后果**：
  1. **幂等性失效复现实证**：持有 `0.2 ETH` 多单时，用完全相同的 `client_order_id="reduce_dup_001"` 连续两次调用 `place_order(quantity=0.1, reduce_only=True)`，两次均返回 `ok=True`，但实际写入的订单号被 `close_position`（L424）替换为两个全新随机 `b_manual_cls_*`，**原 `client_order_id` 从未入库，导致同一请求重试直接把 0.2 ETH 全部双倍平光**（实测 `remaining_positions=0`）。
  2. **模拟盘止盈彻底失效复现实证**：持多单 `entry=2000, tp_price=2100`，当 `mark=2200` 时，`evaluate_position_exit` 实测返回 `PositionExitDecision(action='NONE')`。走查确认 `core/strategy.py:488-589` 及 `trading_engine.py:640-750` 全程从未检查 `take_profit` 字段；用户在盘面或下单面板填写的止盈价在模拟盘纯属摆设，永不成交。
  3. 附带缺陷：`PaperBroker.close_position`（L372-380）签名接收 `side: str | None = None` 却完全未校验 `side == pos["side"]`，传入反向 `side` 仍会误平当前持仓。
- **具体修复方案**：
  1. `PaperBroker.close_position` 增加可选 `client_order_id: str | None = None` 参数，当从 `place_order(reduce_only=True)` 转调时透传并持久化 `req.client_order_id`，确保重试命中幂等查重；同时校验 `side` 不为空时必须与 `pos["side"]` 匹配；
  2. 在 `evaluate_position_exit`（或 `_monitor_once` 的 Paper 分支）补充 `take_profit > 0` 触发判定（`LONG`: `high_check >= tp`，`SHORT`: `low_check <= tp`），触发后执行平仓并记账。

#### `[P0-07]` WebSocket 广播串行发送无超时且订阅 `kline` 同步阻塞 3s，单个慢客户端可拖死全站推送
- **位置**：`backend/src/binance_bot/gateway/ws_hub.py:85-100, 147-153, 255-298`
- **实测证据与潜在后果**：
  1. `_send_json`（L85-90）直接 `await ws.send_text(...)` 无超时控制，且 `_broadcast_channels`（L92-100）和 `PUB_RISK` 分支（L290-296）在 `_fanout_loop` 与 `_ticker_flush_loop` 内对所有客户端**串行 `for ws in ...: await`**。一旦任意一个浏览器标签页后台休眠或网络拥塞导致 TCP 发送缓冲满，该 `await` 将无限挂起，**彻底卡死全站所有客户端的 `ACCOUNT_UPDATE`、`RISK_ALERT`、`KLINE_UPDATE`、`TICKER_UPDATE` 推送**。
  2. 冒烟实测实证：客户端发送 `SUBSCRIBE ["account", "kline:futures:ETHUSDT:4h", "logs", "backtest"]` 时，`_add_subscription` 处理第 2 个频道 `kline` 时在客户端读循环内同步 `await self.bus.send_command("SUBSCRIBE_CHANNEL", ..., timeout=3.0)`（L147-153），当引擎未就绪或繁忙时直接卡死客户端 3 秒，导致同帧的 `"logs"`、`"backtest"` 订阅延迟 3 秒才注册，直接漏掉 1.2s 内完成的回测进度事件。
  3. `_fanout_loop`（L265-298）与 `_ticker_flush_loop`（L255-263）均无顶层异常兜底，任何未捕获异常将导致后台任务静默终止，此后所有 WS 客户端彻底失声。
- **具体修复方案**：
  1. 为每个 WS 连接分配独立的有界 `asyncio.Queue(maxsize=256)` 与独立发送协程（Writer Task），配合 `asyncio.wait_for(ws.send_text(...), timeout=2.0)`；队列满时对 `TICKER_UPDATE`/`KLINE_UPDATE` 丢旧保新，对慢/卡死客户端主动断连清理，绝不阻塞广播主循环；
  2. 将 `SUBSCRIBE_CHANNEL` 通知引擎操作异步化（`asyncio.create_task` 或独立后台通知队列），绝不在客户端 WS 消息解析循环内同步等待 3 秒；
  3. 为 `_fanout_loop` 与 `_ticker_flush_loop` 添加 `except Exception` 告警与自愈重试循环。

#### `[P0-08]` `RedisBus` 消费控制指令未校验 TTL 且不处理 PEL 挂起消息，引擎恢复后会延迟执行已超时的旧下单/平仓指令
- **位置**：`backend/src/binance_bot/bus/redis_bus.py:249-302`；`docker-compose.yml:7`
- **实测证据与潜在后果**：
  1. 网关通过 `send_command(..., timeout=5.0~8.0)` 将 `PLACE_ORDER`/`CLOSE_POSITION`/`KILL_ALL` 写入 `bot:cmd:stream`；若引擎短暂卡顿、断连或重启超过 8 秒，网关已向用户返回 `504 ENGINE_TIMEOUT`（用户可能据此手动补单或放弃）。
  2. 当引擎随后恢复并调用 `xreadgroup(..., streams={CMD_STREAM: ">"})`（L254-260）时，**完全未检查 `cmd.created_at_ms` 是否已过期**，直接执行几分钟甚至几小时前已超时作废的下单/平仓指令，极易在行情剧烈变化后引发非预期实盘成交或重复下单。
  3. 此外，`consume_commands` 仅读取 `">"`，若引擎在处理指令中途崩溃未执行 `xack`（L302），该消息将永久滞留在 Redis PEL（Pending Entries List）中永不清理；配合 `docker-compose.yml:7` 的 `--maxmemory 128mb --maxmemory-policy noeviction`，长期堆积或大快照/AOF 逼近上限时 Redis 将直接报 `OOM` 拒绝所有写操作。
- **具体修复方案**：
  1. 在 `BusCommand` 中携带 `expires_at_ms`（如 `created_at_ms + int(timeout * 1000) + 2000`），`consume_commands` 收到已过期指令（尤其是交易类 `PLACE_ORDER`/`CLOSE_POSITION`/`CANCEL_*`）时**严禁执行**，直接回复 `COMMAND_EXPIRED` 并 `xack`；
  2. 引擎启动时通过 `XAUTOCLAIM` / `XPENDING` 清理历史过期 PEL 积压消息并 `xack`，并在 `xadd` 保留 `maxlen=1000` 基础上对 `bot:snap:*` / `bot:cmd:reply:*` 统一设合理 TTL。

#### `[P0-09]` 下单与修改止盈/止损缺方向及格式校验；`UPDATE_TP_SL` 单独改 TP 或清零 SL 在实盘完全失效
- **位置**：`backend/src/binance_bot/config/schemas.py:178-198`；`backend/src/binance_bot/engine/trading_engine.py:1276-1305`；`backend/src/binance_bot/execution/paper_broker.py:153-201`；`backend/src/binance_bot/execution/binance_broker.py:265-269, 470-535`
- **实测证据与潜在后果**：
  1. **方向未校验**：`PlaceOrderRequest` 与 `UpdateProtectionRequest` 未校验 `LONG` 须满足 `slPrice < 参考价 < tpPrice`、`SHORT` 须满足 `tpPrice < 参考价 < slPrice`。实盘反向填值会导致币安条件单报 `-2021 Order would immediately trigger` 或瞬间市价止损。
  2. **`clientOrderId` 字符集未校验**：`schemas.py:179` 仅限制长度 `4..36`，未按币安规范校验 `^[\.A-Z\:/a-z0-9_-]{1,36}$`，传入空格或中文将触发实盘 `-1100` 拒单。
  3. **`LIMIT` 缺 `price` 静默变市价**：`PlaceOrderRequest.price` 可为 `None`，提交 `type="LIMIT", price=None` 时，`PaperBroker`（L153）直接绕过限价分支按**市价立即成交**，`BinanceBroker`（L266）发无 `price`/`timeInForce` 的限价单被交易所拒单。
  4. **实盘 `UPDATE_TP_SL` 逻辑断层**：`trading_engine.py:1286-1303` 仅在 `if sl_in > ZERO:` 时才调用 `broker.set_protection_orders(...)`：
     - 用户**仅修改止盈 `takeProfit`**（未改 `stopLoss` 或 `stopLoss=None`）时，`sl_in == 0`，实盘根本不会向币安下发 `TAKE_PROFIT_MARKET`，只在本地数据库自欺欺人地改了展示值；
     - 用户将 `stopLoss` 设为 `0`（清空止损）时，实盘**未撤销交易所端旧 `STOP_MARKET` Algo 单**，前端显示“无止损”，而币安实盘依然挂着旧止损单随时触发。
- **具体修复方案**：
  1. 在 `PlaceOrderRequest` 添加 Pydantic `model_validator`：`clientOrderId` 正则校验、`type == "LIMIT"` 时必填 `price > 0`；
  2. 在 `TradingEngine` 的 `PLACE_ORDER` 与 `UPDATE_TP_SL` 中基于 `order_px`/`mark` 严格校验 `sl`/`tp` 价格方向；
  3. 拆分 `set_protection_orders` 对 SL 与 TP 的独立增改撤能力：`stopLoss == 0` 明确撤旧 SL Algo 单；仅更新 `takeProfit` 时独立下新 TP 并撤旧 TP（而非依赖 `sl_in > 0`）。

#### `[P0-10]` `core/` 与 SQLite 账本大面积绕过 `Decimal` 使用原生 `float`/`REAL`，`PaperBroker` 未按步进截断且无强平机制
- **位置**：`backend/src/binance_bot/core/risk.py:1-175`；`backend/src/binance_bot/core/backtest.py:1-686`；`backend/src/binance_bot/data/repository.py:30-34, 72-180`；`backend/src/binance_bot/execution/paper_broker.py:194-250, 553`；`backend/src/binance_bot/engine/trading_engine.py:625, 860, 1028, 1216`
- **实测证据与潜在后果**：
  1. 与 `docs/后端方案.md` §2/§6.1“所有资金/价格/数量/费率/盈亏/回撤内部计算全部使用 `Decimal`，严禁裸用 `float`”存在系统性违背：`core/risk.py`（以损定仓、两级回撤熔断）、`core/backtest.py` 全部采用原生 `float` 累加与比较；`repository.py` 将所有金额列建为 SQLite `REAL` 并经 `_num() -> float` 转换，长期高频成交后 `SUM(net_pnl)`、`SUM(fee)` 会产生二进制浮点累计尾差。
  2. `PaperBroker.place_order` 未调用 `rest.get_symbol_rules` 执行 `floor_step` / `round_tick` 截断（例如自动策略算出的 `qty = Decimal("200") / Decimal("3000") = 0.066666666666...` 直接按无限小数成交），导致模拟盘与实盘最小步进与名义门槛校验口径脱节。
  3. `PaperBroker` 仅在快照展示时计算 `liquidationPrice`（L553），**从未在价格触及强平价时触发逐仓强平**；在无止损或极端插针下，模拟盘单仓亏损可穿透初始保证金甚至将账户净值打成负数，严重失真。
- **具体修复方案**：
  1. 将 `core/risk.py` 的以损定仓与两级回撤计算重构为 `Decimal` 内部运算（保持外部接口兼容或统一接收 `Decimal | float` 并通过 `Decimal(str(x))` 转换，不改变数学公式口径）；
  2. `PaperBroker` 在下单前接入交易对 `stepSize`/`tickSize` 规范化（无网络时回退默认安全精度），并在 `_monitor_once()` 中为 `PaperBroker` 增加逐仓强平检查（触及 `liquidationPrice` 强制平仓并扣除剩余保证金）；
  3. SQLite 账本在保持兼容的同时，对精确汇总类查询改用 Python `Decimal` 汇总或将关键账本精度字段迁移为 `TEXT` 定点数字符串存储。

---

### P1（高风险 / 影响稳定性与数据一致性）

#### `[P1-01]` 实盘 `BinanceBroker` 缺失时钟偏移补偿与 `429` 重试；挂止损重试换 ID、漏撤旧 TP；对账器漏洞多处
- **位置**：`backend/src/binance_bot/execution/binance_broker.py:130-156, 293-305, 480-535, 725-798`；`backend/src/binance_bot/engine/reconciler.py:44-91`
- **实测证据与潜在后果**：
  1. `_signed_request`（L136）直接使用本机 `int(time.time() * 1000)`，未结合 `HealthMonitor` 测得的 `clock_drift_ms` 做时间校准，本机慢/快 > 500ms 即实盘报 `-1021` 拒单；遇 HTTP `429`（L150）直接抛异常未按 `Retry-After` 退避重试。
  2. `place_order` 异常处理（L293-305）调用 `fetch_order_by_client_id` 反查时若代理刚好断连再抛 `ClientError`，异常直接未捕获溢出，订单永久僵死为 `PENDING`。
  3. `set_protection_orders`（L480-499）3 次重试每次重新生成不同 `clientAlgoId`（`sl0`/`sl1`/`sl2`），若首次超时但币安已收单，重试会挂出重复止损单；且更新 `take_profit`（L518-534）**从未撤销旧 `take_profit_order_id`**，反复修改会堆积多张孤儿止盈单。
  4. `fetch_account_snapshot`（L725-734）未拉取 `openAlgoOrders`，实盘挂出的 `STOP_MARKET`/`TAKE_PROFIT_MARKET` 在前端“当前委托”列表完全隐身，且 `cancel_order` 仅调 `DELETE /fapi/v1/order` 无法撤销 Algo 单。
  5. `PositionReconciler.reconcile_once`（`reconciler.py:44-91`）存在三处漏洞：① 第 1 步发现仓位已平仅发告警，未触发快照刷新/冷却期/平仓盈亏对账；② 第 2 步补挂裸奔兜底止损基于 `entry_price * (1 ± 3%)` 而非 `mark_price`，若实盘浮亏已超 3%，补挂单直接报 `-2021` 失败；③ 第 3 步 `sl_by_sym` 只收集 `STOP_MARKET`，**仓位归零后残留的 `TAKE_PROFIT_MARKET`/`TRAILING_STOP_MARKET` 孤儿单永远不会被清理**。
- **具体修复方案**：
  1. 在 `BinanceBroker` 引入动态 `time_offset_ms`（遇 `-1021` 自动同步 `serverTime` 并重试一次）及 `429` `Retry-After` 退避（仅对幂等读及带固定 `clientOrderId` 的请求安全重试）；
  2. `set_protection_orders` 3 次重试复用同一 `clientAlgoId`（超时反查 `openAlgoOrders`），并在挂出新 TP 后自动撤销旧 `take_profit_order_id`；`fetch_account_snapshot` 合并 `openAlgoOrders` 展示并支持 `cancel_order` 识别撤销 Algo 单；
  3. `PositionReconciler` 改为收集所有类型 Algo 条件单以彻底清理孤儿单；兜底止损以 `min(entry, mark)`（多单）/ `max(entry, mark)`（空单）做基准防止 `-2021`；发现漂移后回调引擎强制同步状态与补录账本。

#### `[P1-02]` 实盘私有流 `ORDER_TRADE_UPDATE` 忽略自有限价单成交，外部强平/止损账本失真且不触发冷却期
- **位置**：`backend/src/binance_bot/engine/trading_engine.py:462-502`；`backend/src/binance_bot/execution/binance_broker.py:378-399, 415-456, 798`
- **实测证据与潜在后果**：
  1. `trading_engine.py:471` 仅在 `existing is None` 时处理 `ORDER_TRADE_UPDATE`，导致实盘所有自有 `LIMIT` 挂单成交后：`orders.status` 永久停留在 `OPEN`、`fills` 不记账、且开仓时附带的止损保护单永远不会被挂出。
  2. 实盘仓位若被交易所端 `STOP_MARKET` 或强平触发平仓，`BinanceBroker.fetch_account_snapshot`（L798）会先默默删除 `LIVE_POS_META_KEY[sym]`，而 `_on_user_event`（L486-501）写入的 `closed_pnl` 将 `entry_price` 错写成 `exit_price`（`last_px`）、`open_ts_ms` 错写成 `close_ts_ms`（`hold_sec=0`）、`return_pct=0`、`strategy="exchange"`，且**未记录 S1（4h）/ S2B（12h）止损冷却期**，极易在剧烈波动中被立刻二次开仓连续扫损。
  3. 实盘手动加仓已有币种时，`binance_broker.py:378-399` 直接覆盖 `meta_map[raw_sym]`，丢弃原均价、原总仓位与累计开仓手续费。
  4. 实盘 `BinanceBroker.place_order` 使用写死的 `TAKER_EST_FEE_RATE = 0.0005` 估算手续费而非记录币安真实 `commission`，长期与真实账单存在偏差。
- **具体修复方案**：
  1. `ORDER_TRADE_UPDATE` 改为按成交唯一键（`tradeId`）幂等落账，覆盖自有订单状态推进、真实手续费回填与限价单成交后自动挂保护单；
  2. 在删除 `meta_map[sym]` 前，先由 `_on_user_event` 读取其中的 `strategy`/`entry_price`/`opened_at_ms`/`init_stop_loss` 精确计算 `closed_pnl`、收益率并触发对应策略止损冷却期；
  3. 实盘加仓时按加权均价合并 `entry_price`、累加 `qty` 与 `entry_fee_share`。

#### `[P1-03]` SQLite 账本缺乏多表事务原子性，且全表无 `mode` 隔离导致 `RESET_PAPER` 可误删实盘历史
- **位置**：`backend/src/binance_bot/data/repository.py:72-180, 244-500, 750-769`；`backend/src/binance_bot/execution/paper_broker.py:251-304, 422-470`；`backend/src/binance_bot/engine/trading_engine.py:1399-1420`
- **实测证据与潜在后果**：
  1. `TradingRepository` 每个写方法各自获取 `_write_lock` 并单独 `await conn.commit()`。以 `PaperBroker.close_position`（L422-470）为例，单次平仓依次执行 `_save_wallet`（commit 1）→ `create_order`（commit 2）→ `add_fill`（commit 3）→ `add_closed_pnl`（commit 4）四次独立事务；任意一步异常或强杀进程即造成钱包余额、持仓与盈亏账本永久对不上。
  2. `orders`、`fills`、`closed_pnl`、`funding_fees`、`transfers` 五张核心账本表均**无 `mode` 字段**（仅 `equity_snapshots` 有 `mode`）。切换 `PAPER`/`TESTNET`/`LIVE` 后，不同环境的资金曲线、今日盈亏、累计手续费全部混算在一起；更严重的是 `reset_paper_ledger`（`repository.py:756`）直接 `DELETE FROM orders/fills/closed_pnl/funding_fees/transfers`，**若库中已有实盘/测试网交易记录会被一并清空**。
  3. `RESET_PAPER`（`trading_engine.py:1399-1420`）重置 `self.running = False` 时未写入 `kv_state["engine_running"] = False`，重启后引擎会自动恢复运行。
- **具体修复方案**：
  1. 在 `TradingRepository` 中新增 `async with repo.transaction():` 统一事务上下文（持 `_write_lock` 执行 `BEGIN IMMEDIATE` → 多表写入 → `COMMIT` / 异常 `ROLLBACK`），将 `orders + fills + closed_pnl + kv_state` 纳入单一原子事务；
  2. 为核心账本表增加 `mode TEXT NOT NULL DEFAULT 'PAPER'` 列（兼容旧库启动时 `ALTER TABLE` 自动迁移），`get_records_summary`、`query_records` 与 `reset_paper_ledger` 严格按当前 `mode` 隔离过滤；
  3. `RESET_PAPER` 同步落库 `engine_running=False`。

#### `[P1-04]` `BinanceRateLimiter` 跨分钟权重不重置且 `418` 封禁期间仍放行请求
- **位置**：`backend/src/binance_bot/execution/rate_limiter.py:42-79`
- **实测证据与潜在后果**：
  1. 复现实证：`rl.update_from_headers({"X-MBX-USED-WEIGHT-1M": "2200"})` 后等待 65 秒再收到 `{"X-MBX-USED-WEIGHT-1M": "10"}`，`rl.used_weight` 仍停留在 **`2200`**！根因在 L46-49：L46-47 先将 `self._window_started_mono = now`，导致 L49 的 `now - self._window_started_mono < 60.0` 永远为 `True`，`else weight` 成为死代码，高水位被永久卡死（直至恰好被 `acquire` 的 `_refill` 清零）。
  2. 当触发币安 `418 IP Ban`（L54-59）时，`acquire` 仅 `await asyncio.sleep(min(remain, 5.0))` 后便直接 `return` **放行请求继续打向币安**——即使 `priority="normal"` 的扫描请求也不拦截，在币安规则下会导致 IP 封禁时间指数级延长（数小时甚至数天）。
  3. 权重 >= 90% 时，所有并发扫描协程释放 `_lock` 后统一在窗口末同时醒来形成惊群，瞬间再次打满权重。
- **具体修复方案**：
  1. 修复 `update_from_headers`：跨分钟窗口重置时直接置 `self._used_weight = weight`，且若币安返回权重明显低于当前值（说明币安自然分钟已翻转）直接采用最新值；
  2. `is_banned` 期间对非平仓/风控（`priority != "high"`）请求直接抛出 `RuntimeError("IP_BANNED_CIRCUIT_OPEN")` 熔断拦截，绝不放行加重封禁；
  3. 90% 限流退避加入随机抖动（jitter）避免惊群。

#### `[P1-05]` `MarketDataStore` 进程内锁无法防护多进程写 Parquet，`sync_klines`/`sync_derivatives` 存在中间断档盲区
- **位置**：`backend/src/binance_bot/data/market_store.py:16, 102-118, 199-255`
- **实测证据与潜在后果**：
  1. `_WRITE_LOCK = threading.Lock()`（L16）仅保护单进程内线程。当网关并发处理 `/api/v1/market/klines` 与回测同步、或存在多进程读写同一 `YYYY-MM.parquet` 时：读取-合并-替换存在竞态丢更新风险；在 **Windows NTFS** 上，若 DuckDB 正打开同一 `.parquet` 执行 `read_parquet`，并发 `os.replace(tmp_path, target)` 会直接抛 `PermissionError: [WinError 5/32]`，且 `tmp_path` 未做 `try/finally` 清理导致磁盘残留 `.tmp` 垃圾文件。
  2. **中间断档盲区**：`sync_klines`（L209-220）仅检查全目录的 `MIN(ts)` 与 `MAX(ts)`。若本地先后缓存过 `2025-01` 与 `2026-12` 两段不连续数据，`min_ts..max_ts` 会掩盖中间长达 22 个月的空洞，后续查询/回测中间区间永远不会补拉，静默返回 0 根 K 线。
  3. **`sync_derivatives` 缺陷**（L241-253）：仅根据 `open_interest_5m` 的边界决定是否同步，完全不检查 `taker_ratio_5m` 与 `funding_rate` 是否存在或有缺口；且前置补拉时重复拉取整个 `[start_ms, end_ms]` 而非仅缺口段。
- **具体修复方案**：
  1. 为每个目标分区文件引入跨进程文件锁（如 `msvcrt.locking` / `fcntl.flock` 或 `filelock` 轻量实现），并在 Windows 上对 `os.replace` 增加短暂重试与 `try/finally` 清理失败 `tmp_path`；
  2. `sync_klines` 改为在 `[start_ms, end_ms]` 内检查实际条数与相邻时间戳间隔（或逐月检查覆盖完整性），精准识别并补齐中间断档；
  3. `sync_derivatives` 分别校验 `oi`、`ratio`、`funding` 三类数据集的覆盖区间并独立增量补拉。

#### `[P1-06]` 回测引擎定量口径与交互缺陷：Benchmark 基准错位、S1 吞掉起期、缺资费结算、`asyncMode`/取消不可用
- **位置**：`backend/src/binance_bot/gateway/backtest_worker.py:48-63, 217-229, 381-470`；`backend/src/binance_bot/core/backtest.py:21, 169, 329, 375`
- **实测证据与潜在后果**：
  1. **实测 Benchmark 基准点错位 -14.45%**：冒烟回测返回 `equityCurve[0] = {'ts': 1792886400000, 'equity': 500.0, 'benchmark': 427.7633}`。根因：`backtest_worker.py:48` 使用 `candles[0]["close"]`（200 根预热期起点）作为基准价，而净值曲线从 `candles[200]` 起算，导致基准收益曲线与账户净值起点完全错位。
  2. **S1 指定 `startTs` 吞掉前 200 根有效区间**：冒烟实测请求 `startTs=1790000000000`（2026-09-22），结果 `startTime` 变成 `2026-10-25 08:00`——`backtest_worker.py:446` 未像 S2（L451）那样在 `startTs` 之前预拉 `200 * step_ms` 预热 K 线，导致用户选定 7 天 1h 区间时会直接因 `< 210` 根报错，长区间则默默丢掉前 200 根。
  3. **S1 回测漏算资金费率与强平**：`simulate_s1_backtest`（`core/backtest.py:329`）硬编码 `funding_pnl=0.0`，未按 `docs/策略.md` §5 阶段 2 要求接入合约历史资金费率结算，且无逐仓强平判定；此外 `end_idx = len(candles) - 2` 在历史区间回测时会固定丢弃最后一根已闭合 K 线。
  4. **取消接口与 `asyncMode` 实际不可用**：`BacktestRunRequest.asyncMode` 被 `BacktestManager.run` 完全忽略，`POST /api/v1/backtest/run` 同步阻塞到回测彻底结束才返回 `jobId`，前端无法用接口返回的 `jobId` 调 `POST /api/v1/backtest/cancel/{jobId}`（仅在 Redis 模式下靠提前推送的 WS 进度拿到 `jobId`，而 `BUS_BACKEND=memory` 子进程因 `redis_url=""` 彻底丢弃 `20%..92%` 全部进度）。
  5. 停机时 `BacktestManager.shutdown()`（L388）在 `async def lifespan` 中同步调用 `self._executor.shutdown(wait=True)`，若存在运行中回测会阻塞网关停机循环。
- **具体修复方案**：
  1. `_compute_advanced_stats` 取 `equity_curve[0]["ts"]` 对应的 `candle_close_map[first_ts]` 作为 `base_close`，确保首点 `benchmark == initial_usdt`；
  2. S1 指定 `startTs` 时前置补拉 `200 * step_ms` 预热 K 线，并接入历史 `funding_rate` 结算与逐仓强平模拟；
  3. 实现 `asyncMode=True` 立即返回 `{jobId, runId, status: "RUNNING"}` 及查询状态端点（或通过 `multiprocessing.Manager().Queue()` 兼容 `memory` 模式进度推送），停机时 `await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=True)`。

#### `[P1-07]` 配置安全与热更新多处漏洞：代理/Redis 凭据明文泄露、`HTTP_PROXY` 无法清空、网关 REST 不热更新、环境变量覆盖 `.env`
- **位置**：`backend/src/binance_bot/gateway/rest_routes.py:424-505, 525`；`backend/src/binance_bot/gateway/app.py:33, 81-98`；`backend/src/binance_bot/config/settings.py:453, 610-636`；`backend/src/binance_bot/bus/redis_bus.py:66`
- **实测证据与潜在后果**：
  1. **凭据脱敏遗漏**：`GET /api/v1/settings` 将 `proxy`、`redisUrl` 原文明文返回（实测见摘要 1.3），且 `redis_bus.py:66` 与 `launcher.py:68` 直接打入日志。一旦代理带账密（`http://user:pass@host:port`）或 Redis 带密码（`redis://:pwd@host:6379/0`），凭据将在前端接口与日志文件中明文泄露。
  2. **`HTTP_PROXY` 无法被清空**：`PUT /api/v1/settings`（`rest_routes.py:478-480`）仅写 `BINANCE_PROXY` 与 `HTTPS_PROXY`，未同步更新 `HTTP_PROXY`；而 `EnvSettings.effective_proxy`（`settings.py:453`）回退读取 `self.http_proxy`，导致用户清空代理后旧 `HTTP_PROXY` 依然生效。
  3. **进程环境变量优先级覆盖 `.env`**：`EnvSettings` 继承 Pydantic `BaseSettings`，操作系统环境变量（`os.environ`）优先级高于 `.env` 文件。若通过 Docker/Shell 环境变量启动（如 `RUN_MODE=PAPER` 或 `HTTPS_PROXY=...`），在页面修改设置并写入 `.env` 后，热重载重新读取 `EnvSettings()` 仍返回旧 `os.environ` 值，修改静默失效。
  4. **网关 `app.state.rest` 永不热更新**：`PUT /api/v1/settings` 更改代理或切换 `TESTNET`/`LIVE` 后，仅通知引擎重建连接，网关自身的 `app.state.rest` 仍沿用启动时的旧 `proxy` 和 `use_testnet`，导致 `POST /api/v1/settings/test-connection`、`/api/v1/market/klines` 与回测同步持续走旧配置。
  5. **实盘切换防误切不足**：`rest_routes.py:459-462` 切换 `LIVE` 仅校验 `confirmLiveText == "LIVE"`，未校验当前是否仍有未平持仓，也未校验 `BINANCE_API_KEY`/`BINANCE_API_SECRET` 已非空配置。
- **具体修复方案**：
  1. 新增 `mask_url_credentials(url)` 对 `proxy` 与 `redisUrl` 中的 `userinfo@` 做掩码输出并在日志处理器中全局脱敏；
  2. `PUT /api/v1/settings` 清空代理时同时更新 `HTTP_PROXY`、`HTTPS_PROXY`、`BINANCE_PROXY`，并在更新 `.env` 时同步更新当前进程及引擎相关环境变量覆盖；
  3. `PUT /api/v1/settings` 后热重建 `request.app.state.rest`（并同步到 `backtest_manager.rest`）；
  4. 切至 `LIVE` 前强制校验：① `confirmLiveText == "LIVE"`；② 目标实盘 API Key & Secret 均已配置；③ 当前引擎无活跃持仓（或要求显式二次确认）。

#### `[P1-08]` 公开流切币/切周期整条断连重连制造监控盲窗；`HealthMonitor` 首跳被 REST 重试阻塞误报引擎失联
- **位置**：`backend/src/binance_bot/streams/market_ws.py:148-215`；`backend/src/binance_bot/engine/health_monitor.py:45-88`；`data/logs/engine.log:140-156`
- **实测证据与潜在后果**：
  1. 生产日志实证（`data/logs/engine.log:140-156`）：2026-12-25 `02:20:40`–`02:21:17` 切币/切周期期间，永续 WS 连续 6 次断连重连（`streams` 8→10→12→10→8→6）。根因：`market_ws.py:155` 只要订阅集变化即 `await ws.close()` 整条重建，造成 400ms–1100ms `!markPrice@arr@1s` 监控盲窗，同时 `HealthMonitor`（L72-86）见 `ws_futures == "connecting"` 瞬间上报 `DISCONNECTED` 触发前端误锁下单。
  2. 冒烟实测实证：`engine.start()` 完成 300ms 后 `bot:snap:health` 仍为 `None`。根因：`HealthMonitor.tick()`（L45-59）在首次写 `SNAP_HEALTH` 前同步等待 `fetch_server_time_ms()`，网络抖动时 4 次重试可阻塞 10–40 秒，期间 `/api/v1/system/health` 持续误报 `engineAlive: false`。
  3. 若 `ws_futures == "connected"` 但从未收到首包（`last_futures_ts == 0`），`futures_stale` 判定为 `False` 不会告警。
- **具体修复方案**：
  1. 改造 `BinanceMarketWS` 使用币安原生 WS `{"method": "SUBSCRIBE", "params": [...]}` / `{"method": "UNSUBSCRIBE", "params": [...]}` 帧级增量变更订阅，杜绝切币断连；
  2. `HealthMonitor` 将 `/fapi/v1/time` 校验拆分为独立非阻塞后台任务，确保每 2 秒心跳快照必按时落盘；短暂重连宽限期内不直接翻 `DISCONNECTED`。

#### `[P1-09]` 模拟盘资金费率结算存在 `next_funding_ms` 翻页竞态；模拟限价成交写重复订单且不冻结保证金
- **位置**：`backend/src/binance_bot/engine/trading_engine.py:648-657`；`backend/src/binance_bot/execution/paper_broker.py:165-178, 240, 345-379`
- **实测证据与潜在后果**：
  1. `trading_engine.py:650-653` 依赖 `now_ms >= int(mp_info["next_funding_ms"])` 判定资费结算，但币安 `!markPrice@arr@1s` 整点瞬间就会将 `nextFundingTime` 翻到 8 小时后，1 秒轮询极大概率永不命中；且 `last_funding_settled_ts` 仅存内存重启丢失。
  2. 复现实证：模拟限价单 `lim_dup_001` 成交后，SQLite `orders` 表写入 `('lim_dup_001', 'FILLED')` 与 `('lim_dup_001f', 'FILLED')` 两条重复记录（`paper_broker.py:349-369`），且挂单记录的 `exchange_order_id`（`PAPER-{cid[-8:]}`）与 `wallet["open_orders"]` 主键（`PAPER-{db_id}`）不一致。
  3. `paper_broker.py:240` 计算 `used_margin` 未计入挂单冻结保证金，可超额挂出远超余额的限价委托。
- **具体修复方案**：
  1. 在模拟持仓中持久化 `tracked_next_funding_ms` 与最近费率，一旦当前时间跨过或推送值翻页即结算并更新；
  2. 模拟限价成交改为就地更新原 `client_order_id` 订单并统一 `order_id` 命名；计算可用保证金时扣除 `open_orders` 冻结保证金与预估手续费。

#### `[P1-10]` 策略二 OI/买卖比缺失时间戳连续性校验，`_scan_s2_pool` 静默吞异常，`S1`/`S2B` 移损忽略实盘失败结果
- **位置**：`backend/src/binance_bot/core/strategy.py:348-356, 424-431`；`backend/src/binance_bot/engine/trading_engine.py:727-741, 833-841, 1066`
- **实测证据与潜在后果**：
  1. `evaluate_s2a_entry`/`evaluate_s2b_entry` 以数组下标 `oi_values[-4]`、`-13`、`-24:` 隐式假设 5m 序列零缺失，遇数据断档或陈旧缓存会算出失真增跌幅。
  2. `_scan_s2_pool`（L1066）`await asyncio.gather(..., return_exceptions=True)` 完全丢弃返回值，候选池单币异常全部无声吞没。
  3. `trading_engine.py:727-741`（2B 分批止盈后移保本）与 `833-841`（S1 追踪移损）调用 `set_protection_orders` 后均未校验 `prot.ok`，实盘拒单时仍覆盖本地止损并输出“止损移至 XXX”虚假日志。
- **具体修复方案**：
  1. 对传入 S2 的 OI/买卖比序列校验最新时间戳新鲜度与间隔连续性；
  2. 遍历 `_scan_s2_pool` 的 `gather` 结果，透传 `CancelledError` 并按 `symbol` 记录警告日志；
  3. 严格检查 `prot.ok`，失败时推送 `RISK_ALERT` 且不修改本地止损值。

#### `[P1-11]` 前后端契约多处偏差与缺口：S2 历史策略名错配、422/404 错体不统一、`fills` 筛选漏平仓单、缺 `response_model`
- **位置**：`backend/src/binance_bot/gateway/backtest_worker.py:415-420, 480`；`backend/src/binance_bot/gateway/app.py:81-98`；`backend/src/binance_bot/gateway/rest_routes.py:242-267, 309`；`backend/src/binance_bot/data/repository.py:617-627`；`backend/src/binance_bot/config/schemas.py:165, 242`
- **实测证据与潜在后果**：
  1. `backtest_worker.py:415-420` 入库把 `s2_oi_funding` 改写为 `s2_both`/`s2a_squeeze_long`/`s2b_exhaustion_short`，导致前端历史抽屉按策略二筛选全部消失、回填参数误切为策略一（与 `FRONTEND_GLOBAL_AUDIT.md` `[P0-02]` 吻合）。
  2. `gateway/app.py` 未捕获 `RequestValidationError`（422）与 `HTTPException`（404/405），返回原生 `{"detail": ...}` 而非统一 `{"code","message","detail"}`；500 处理器直接暴露 `str(exc)`。
  3. 复现实证：`query_records(tab="fills", side="LONG")` 仅返回 `OPEN_LONG`，漏掉所有 `CLOSE_LONG`/`PARTIAL_LONG`。
  4. `rest_routes.py:309` 策略一周期 Schema 漏 `"1d"`；5 个交易变更接口均缺 `response_model`（`DELETE /orders/{id}` 成功返回空 `{}`）；`TradingSnapshotDTO` 缺 `watchlistGroups`；`/records/list` 与 `/settings.config` 为 `snake_case` 与全局 `camelCase` 混用。
- **具体修复方案**：
  1. `backtest_runs.strategy` 保持原始 `"s2_oi_funding"`（子策略存 `config_json`）；
  2. `app.py` 补全 422/404 统一错误处理器并对 500 消息脱敏；
  3. 修正 `repository.py:618-625` 方向过滤覆盖 `OPEN_*`/`CLOSE_*`/`PARTIAL_*`；补齐 `"1d"`、交易变更端点 `response_model` 与 `watchlistGroups`。

#### `[P1-12]` 静态门禁全红（`mypy` 4 错 / `ruff` 44 错）与核心风险路径测试盲区
- **位置**：`backend/src/binance_bot/config/settings.py:273`；`backend/src/binance_bot/launcher.py:70,72,89`；`backend/tests/test_backend_integration.py`
- **实测证据与潜在后果**：
  1. `mypy src/binance_bot` 4 处真实类型错误：`settings.py:273`（`int(Any | int | None)`）与 `launcher.py:70,72,89`（`Popen(**dict[str, int])` 不匹配 overload）；`ruff check .` 共 44 处报错（见摘要 1.1）。
  2. 现有 20 个单测完全未覆盖 `RedisBus` Stream/超时、`WebSocketHub` 订阅/节流/断连、`BacktestManager` Windows `spawn` 执行与取消、`PositionReconciler` 补挂与孤儿清理、`HealthMonitor` 断流与时钟偏移、`BinanceRateLimiter` 跨分钟/418、`PaperBroker` 限价/资费/止盈及 `BinanceBroker` `ACK` 响应。
- **具体修复方案**：修复上述 4 处 `mypy` 与 44 处 `ruff` 报错，并按风险路径补齐 8 大模块自动化单测与冒烟测试。

#### `[P1-13]` 告警通知器 `webhook_override` 渠道识别错位且未实现 Telegram，`UserDataWS` 缺 JSON 容错与限频管控
- **位置**：`backend/src/binance_bot/engine/notifier.py:33-52`；`backend/src/binance_bot/streams/user_data_ws.py:114-145`
- **实测证据与潜在后果**：
  1. `AlertNotifier._build_payload`（L34）按 `self.webhook_url` 而非 `target` 判断飞书/钉钉格式，使用 `webhook_override` 测试未保存地址时协议错位；宣称支持但实际未适配 Telegram Bot API `sendMessage`（缺 `chat_id`）。
  2. `user_data_ws.py:139` 调用 `json.loads` 无 `JSONDecodeError` 容错，畸形帧会触发整条私有流重连；`_keepalive_loop` 固定 30m 休眠未在重连换 key 后重置，且 `listenKey` 请求未走 `BinanceRateLimiter`。
- **具体修复方案**：`_build_payload` 改为基于 `target` 判断并补充 Telegram 适配；`user_data_ws.py` 增加 JSON 容错、接入共享限频器并在重建 `listenKey` 后重置续期计时。

---

### P2（打磨与优化）

#### `[P2-01]` 超大单体文件与职责耦合
- **位置**：`trading_engine.py`（1,434 行）、`binance_broker.py`（882 行）、`repository.py`（721 行）、`paper_broker.py`（720 行）、`rest_routes.py`（568 行）
- **实测证据与潜在后果**：`TradingEngine` 集 WS 回调、风控监控、策略扫描、指令路由、热重载与统计缓存于一身；`rest_routes.py` 直接实例化 `BinanceBroker`/`AlertNotifier` 并编排落盘，改动耦合面大。
- **具体修复方案**：将 `trading_engine.py` 拆分为 `command_handler.py`、`scanner.py`、`position_monitor.py` 与轻量化中枢；`rest_routes.py` 按域拆分路由模块。

#### `[P2-02]` `launcher.py` 守护策略脆弱，`RedisBus` 缺启动重试且 `InMemoryBus` 队列无界
- **位置**：`backend/src/binance_bot/launcher.py:76-94`；`backend/src/binance_bot/bus/redis_bus.py:52-66, 194-213`；`backend/src/binance_bot/bus/memory_bus.py:33-37`
- **实测证据与潜在后果**：`engine_restarts` 永不清零；`gateway` 退出（L92）直接跳出主循环并**顺带终止仍在护盘的 `engine`**；`RedisBus.connect()` 无启动重试，每次 `send_command` 均新建/关闭 `pubsub` 连接；`InMemoryBus.subscribe` 队列无界存在积压 OOM 风险。
- **具体修复方案**：引擎连续稳定运行满 10 分钟重置重启计数，网关异常退出独立拉起不牵连引擎；`RedisBus.connect()` 增退避重试；`InMemoryBus` 订阅队列设 `maxsize` 满时丢旧保新。

#### `[P2-03]` SQLite 复合索引缺失与 `logs`/`equity_snapshots` 无限增长
- **位置**：`backend/src/binance_bot/data/repository.py:110-180`；`backend/src/binance_bot/engine/trading_engine.py:755-767`
- **实测证据与潜在后果**：`closed_pnl` 缺 `(symbol, close_ts_ms)`/`(strategy, close_ts_ms)`，`funding_fees` 缺 `(symbol, ts_ms)`，`logs` 缺 `(level, ts_ms)`；`equity_snapshots` 每分钟落盘年增 ~52.5 万行且无清理策略。
- **具体修复方案**：补齐上述复合索引；增加每日低峰期清理/降采样任务（`logs` 保留 30 天，`equity_snapshots` 7 天前按小时聚合）。

#### `[P2-04]` 结构化日志缺全局敏感信息脱敏处理器与统一交易上下文
- **位置**：`backend/src/binance_bot/logging_setup.py:18-68`；`backend/src/binance_bot/engine/trading_engine.py`
- **实测证据与潜在后果**：`structlog` 处理器链无密钥/代理账密/签名脱敏过滤器；大量日志将 `symbol` 混写在消息文本中，未结构化绑定 `client_order_id`/`strategy`/`symbol`。
- **具体修复方案**：在 `logging_setup.py` 新增 `redact_secrets_processor`；交易与风控路径统一绑定 `symbol`、`client_order_id`、`strategy`。

#### `[P2-05]` 虚拟环境残留旧依赖与死代码/无入口命令清理
- **位置**：`backend/pyproject.toml`；`backend/src/binance_bot/engine/trading_engine.py:1399`；`.venv`
- **实测证据与潜在后果**：`.venv` 残留 `Flask 3.1.3`、`Jinja2 3.1.6`、`Werkzeug 3.1.9`、`ccxt 4.5.98`、`requests 2.34.2` 及 `binance-bot.exe`；`RESET_PAPER` 指令无 REST 端点暴露；`pyproject.toml` 未显式固化 `[tool.ruff.lint]` 规则集。
- **具体修复方案**：按需暴露 `POST /api/v1/trading/paper/reset` 或清理死分支；重建洁净 `.venv`；在 `pyproject.toml` 固化 Ruff 规则。

#### `[P2-06]` 跨平台与边界细节：`backtest.py` 时区混用、`1M` 固定 30 天步长、`market_store` 临时文件泄漏
- **位置**：`backend/src/binance_bot/core/backtest.py:21`；`backend/src/binance_bot/data/market_store.py:72, 115-118`；`backend/src/binance_bot/execution/binance_rest.py:216`
- **实测证据与潜在后果**：`_fmt_ts` 用本地时区而 `_utc_date` 用 UTC，跨时区报告不一致；`TIMEFRAME_MS["1M"]` 固定 30 天在 31 天月分页可错位；Parquet 写入失败未清理 `tmp_path`。
- **具体修复方案**：统一 `_fmt_ts` 为 UTC；`1M` 分页推进改为 `last_ts + 1`；`tmp_path` 加 `try/except` 清理。

---

## 三、7×24 实盘级主动优化建议（超越“找 Bug”）

1. **实盘盘前硬自检（Pre-Flight Gate）与冷启动状态水合闭环**：启动 `TESTNET`/`LIVE` 自动交易前强制校验时钟偏移（`<300ms`）、API 权限、单向持仓、`exchangeInfo` 预热、遗留 `PENDING` 订单反查与裸奔仓位接管，不通过禁止进入 `running=True`。
2. **实盘滑点、资费突变与异常行情熔断监控**：统计信号价 vs 成交均价滑点分布，连续滑点超阈（如 `>0.35%`）或短时高频断流/限频时自动降级暂停开新仓并推送高优告警。
3. **接入 `data.binance.vision` 历史归档下载器**：补齐每日 `metrics`（5m OI + 主动买卖比）、K 线与资金费率离线下载，突破币安 REST 30 天上限，支持策略二 3–6 个月跨周期样本外回测。
4. **回测异步任务队列与结果压缩存储**：落地真正的 `asyncMode=True` 异步提交/状态轮询与进度推送，并对 `backtest_runs.result_json` 做压缩/分拆存储，避免单行 MB 级膨胀拖慢 SQLite。
5. **7×24 混沌压测脚本与内部可观测指标端点**：新增 `/api/v1/system/metrics`（输出 `eventLoopLagMs`、限频权重水位、WS 连接/丢帧数、下单 RTT、对账耗时）及混沌压测脚本（满载回测 + 慢 WS 客户端 + 强杀重启网关 + Redis 瞬断），量化验收 7×24 稳定性。

---

## 四、推荐修复路线图（分 3 批执行，待确认后启动）

### Batch 1：资金安全、实盘防裸奔与 P0 核心止血（最高优先级）
- **覆盖问题**：`P0-01`、`P0-02`、`P0-03`、`P0-06`、`P0-09`、`P0-10`、`P1-01`、`P1-02`
- **核心改动**：
  - `BinanceBroker` 市价单补 `newOrderRespType=RESULT` + 成交确认轮询 + 时钟偏移补偿 + `429` 重试 + 保护单固定 `clientAlgoId` 与撤旧 TP + 快照合并 Algo 单；
  - `TradingEngine` 封堵 `PLACE_ORDER` 绕过 Kill Switch/单日熔断/并发上限漏洞，统一 `_entry_lock`，风控状态按 `mode` 分键持久化并拦截 0 净值毛刺；修复 `UPDATE_TP_SL` 独立改 TP / 清零 SL 与方向校验；修复 `_on_user_event` 自有限价单成交与外部强平/止损账本及冷却期；
  - `PaperBroker` 修复 `reduce_only` 幂等、补全 `takeProfit` 触发、补齐 `stepSize`/`tickSize` 截断与逐仓强平；`core/risk.py` 内部迁至 `Decimal`；`PositionReconciler` 清理全部孤儿 Algo 单并以标记价防 `-2021`。
- **回归验证方式**：新增并运行定向 `pytest` 覆盖 `ACK` 响应补挂硬止损、熔断锁死禁手动开仓、切模式/0 净值防误触发、模拟盘 `reduce_only` 幂等与 TP 触发、对账孤儿 TP 清理与浮亏补挂方向。

### Batch 2：异步稳定性、IPC/存储一致性与前后端契约对齐
- **覆盖问题**：`P0-04`、`P0-05`、`P0-07`、`P0-08`、`P1-03`、`P1-04`、`P1-05`、`P1-06`、`P1-07`、`P1-08`、`P1-09`、`P1-10`、`P1-11`、`P1-12`、`P1-13`
- **核心改动**：
  - 打通 `BUS_BACKEND=memory` 单进程挂载；`ws_hub` 改每客户端有界发送队列+超时与异步订阅通知；`redis_bus` 增指令 TTL 过期拦截与 PEL 清理；
  - `repository` 实现多表原子事务与 `mode` 字段隔离；`market_store` 跨进程文件锁 + 中间断档检测；`rate_limiter` 修复跨分钟重置与 418 严格熔断；
  - `market_ws` 改原生 `SUBSCRIBE/UNSUBSCRIBE` 零断连切币；`health_monitor` 非阻塞时间检测；修复 `PUT /watchlist` 双模型冲突、`settings` 脱敏/清 `HTTP_PROXY`/热更网关 REST/防误切 `LIVE`、S2 回测历史策略名、回测 Benchmark 起点与 S1 预热/资费、`fills` 方向筛选、422/404 统一错体、`notifier` 渠道修复；清零 `mypy`（4 处）与 `ruff`（44 处）报错。
- **回归验证方式**：`ruff check .`、`mypy src/binance_bot`、`pytest` 三门禁 **100% 全绿**；复跑 `RUN_MODE=PAPER`（`memory` 与 `redis`）冒烟实测，确认慢 WS 客户端不阻塞、切币零断连、`equityCurve[0].benchmark == initialUsdt`、重启 `gateway` 时 `engine` 零中断。

### Batch 3：架构解耦、性能打磨、可观测性与 7×24 强化
- **覆盖问题**：`P2-01`–`P2-06` + 第三节 5 项 7×24 主动增强
- **核心改动**：拆分 `trading_engine.py` 与 `rest_routes.py`；加固 `launcher.py` 守护与 `RedisBus` 重试；补齐 SQLite 复合索引与冷热归档；`structlog` 全局脱敏与交易上下文；统一 UTC 口径；落地盘前自检、滑点异常监控、`data.binance.vision` 下载器与混沌压测脚本。
- **回归验证方式**：运行 7×24 混沌压测脚本并验证 `/api/v1/system/metrics` 事件循环延迟与停机零资源泄漏。
