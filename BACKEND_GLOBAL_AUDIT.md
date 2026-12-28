# 后端系统全局深度审计报告（V2）

> **审计基准**：`backend/src/binance_bot/**`（53 个源码模块，约 20,900 行）、`backend/tests/**`（3 个测试文件，29 条用例）、`backend/pyproject.toml`、`docker-compose.yml`、`.env.example`，交叉核对 `frontend/src/{types,api,services}/**` 与历史报告 [BACKEND_GLOBAL_AUDIT.md](file:///e:/Workspace/Github/Auto-Trading-Bot/BACKEND_GLOBAL_AUDIT.md)。  
> **审计铁律核验**：全程严格只读，未修改任何源码/测试文件，未读取或暴露生产 `.env` 密钥，未触碰 `data/` 目录；全部运行态冒烟与漏洞复现均通过临时 `BOT_DATA_DIR` 与临时 `.env` 隔离执行，结束后 `git status --short` 为空，无残留子进程、无未关闭 `ClientSession` 或遗留协程 Task。  
> **实测环境**：Windows 11 (`win32`)、Python `3.15.3`（`.venv`）、FastAPI `0.168.4`、Uvicorn `0.58.0`、aiohttp `3.14.5`、aiosqlite `0.22.1`、DuckDB `2.0.1`、PyArrow `27.0.0`、redis `8.2.1`、`optuna` **未安装**。  
> **审计日期**：2026-12-28

---

## 1. 执行摘要

### 1.1 静态门禁与测试套实测表（工作目录 `backend/`）

| 门禁项 | 执行命令 | 退出码 | 关键实测输出与结论 |
| --- | --- | :---: | --- |
| **Ruff 静态规范** | `..\.venv\Scripts\ruff.exe check .` | **`1`** | **失败：40 处报错**（9 处自动修，19 处 unsafe fix）：`RUF046`×18、`BLE001`×9、`I001`×5、`RUF022`×1、`RUF007`×1、`SIM118`×1、`SIM102`×1、`SIM117`×1、`UP041`×1、`TRY004`×1、`PYI041`×1。 |
| **Mypy 类型检查** | `..\.venv\Scripts\mypy.exe src/binance_bot` | **`1`** | **失败：4 个文件 14 处报错**（较 V1 的 4 处**恶化**）：`optimizer/search.py:133,208`、`data/repository.py:1266,2096`、`optimizer/portfolio_sim.py:589,597-599,604-606,608`、`optimizer/chat_agent.py:779,781`。 |
| **Pytest 测试套** | `..\.venv\Scripts\pytest.exe -vv --tb=short` | **`1`** | **失败：5 failed, 24 passed（2.37s）**（较 V1 的 1 failed **恶化**）：<br>1. `test_binance_broker_idempotency_and_algo_only_cancel_all`：`LIVE_POS_META_KEY` 已迁至 `positions` 表，测试仍查 `kv_state` 返回 `None`；<br>2. `test_watchlist_rest_and_engine_sync`、`test_backtest_run_rejects_symbol_not_in_watchlist`、`test_watchlist_groups_rest_put_and_engine_sync`：`_load_cfg(request)` 签名变更致 mock `TypeError`；<br>3. `test_next_open_no_lookahead`：`early1 == []`（构造的 `_make_candles` 在 `i=215` 处偏离 `EMA200` 达 ~17 ATR ≥ `max_stretch_atr=8.0`，全程无交易，无未来函数护栏测试实际失效）。 |

**测试套“假绿测试”审计结论**：
- `test_binance_broker_emergency_close_when_sl_fails` 与 `test_binance_broker_market_result_and_ack_poll` 直接 Mock `set_protection_orders` 与 `_signed_request`，完全掩盖了真实交易所三大场景：① `MARKET` 单部分成交后第二笔 WS 成交被 `_sync_filled_cids` 吞掉；② `set_protection_orders` 重试同一 `clientAlgoId` 遇超时/`-4116` 未反查 `openAlgoOrders` 致误触发紧急平仓；③ 实盘 `LIMIT` 单异步成交后不挂保护单。
- `test_manual_order_blocked_under_kill_switch` 仅测直接调用 `_handle_command("PLACE_ORDER")`，未覆盖 `PUT /settings {"config": {"mode": "LIVE"}}` 绕过守卫、未覆盖 0 净值毛刺经 5s 缓存连吃 3 Strike、未覆盖 `PaperBroker` 挂单撮合绕过单日熔断/并发上限。
- `test_optimizer_guards.py` 未覆盖 6m→24m 跨长度 Holdout 重叠率绕过、未覆盖 `unseal_holdout` 并发竞态、未覆盖 WFA 下采样夏普膨胀与 `PerformanceDriftMonitor` 重置回弹。

### 1.2 高危模式全量 AST 静态扫描表

| 扫描维度 | 命中数 | 关键精准定位与研判 |
| --- | :---: | --- |
| **`asyncio` 路径内同步阻塞调用** | **4 处实锤** | ① [orchestrator.py:424-439](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L424-L439) 与 [orchestrator.py:776-783](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L776-L783) 在 `async def` 内直接同步调用 DuckDB `load_klines`/`load_derivatives`（阻塞 FastAPI 网关事件循环）；② [profiles.py:93](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/profiles.py#L93) 与 [profiles.py:251](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/profiles.py#L251) 直接调用 `path.read_text()`/`tmp.write_text()`。 |
| **裸 `except Exception` / 异常丢失** | **17 处宽捕获 / 2 处丢异常** | 17 处 `except Exception`（0 处纯 `pass`）；**真正丢异常/吞错**：① [backtest_worker.py:815-827](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/backtest_worker.py#L815-L827) `asyncMode=True` 后台 `create_task` 无 `try/except` 与错误事件广播，异常成孤儿任务；② [trading_engine.py:716-724](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L716-L724) `_load_active_s1_profile` 吞掉 `ProfileTamperedError` 导致 `ACTIVATE_PROFILE` 返回 `ok=True`。 |
| **绕过 `Decimal` 的原生 `float`/`REAL`** | **全量残留** | [core/strategy.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/strategy.py)、[core/backtest.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py)、[optimizer/portfolio_sim.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/portfolio_sim.py) 仍为 100% `float`；[repository.py:173-270](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L173-L270) 6 张核心账本表列类型仍为 SQLite `REAL`（仅 `positions` 迁为 `TEXT`）。 |
| **硬编码密钥 / 脱敏遗漏** | **0 硬编码 / 3 处泄露面** | 源码无硬编码 Key/Secret；但 [logging_setup.py:19-28,83-87](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/logging_setup.py#L19-L28) 漏脱 `Bearer`/`sk-`/`access_token`/Telegram Bot Token 且位于 `format_exc_info` 之前导致异常堆栈明文落盘；[chat_agent.py:812](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L812) 与 [rest_routes.py:859](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L859) 向前端原样透传异常字符串与未掩码 `baseUrl`。 |
| **动态 SQL 拼接** | **11 处（均受白名单/常量约束）** | [repository.py:1347,1351,1364](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L1347-L1364)、[ledger.py:124,509](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/ledger.py#L124) 等动态子句仅拼固定列名/表名白名单，全部用户输入经 `?` 参数化绑定，未发现 SQL 注入。 |

### 1.3 隔离运行态冒烟与漏洞实测结果（临时 `BOT_DATA_DIR`）

1. **`BUS_BACKEND=memory` 单进程全栈生命周期实测**（`uvicorn 127.0.0.1:18201`）：
   - `GET /api/v1/system/health` → **HTTP 200**，`engineAlive: True, mode: "PAPER", status: "STALE"`（内嵌引擎已正常挂载）。
   - `GET /api/v1/trading/snapshot` → **HTTP 200**，`strategies: 3`、`haltReason: ""`。
   - `GET /api/v1/optimizer/meta` & `/drift` → **HTTP 200**，`activeStatus: "DEFAULT"`、`level: "NORMAL"`。
   - `/ws` 实测：`PING` → `PONG(engineAlive=True, healthStatus="STALE")`，`SUBSCRIBE` 立即首推 `ACCOUNT_UPDATE`。
   - 停机退出：`gateway_shutting_down` → `engine_shutting_down` → `engine_shutdown_complete` → `gateway_stopped`，`REMAINING_TASKS = []`，零 `Unclosed client session`。
2. **关键漏洞实测坐实清单（全部隔离复现成功）**：
   - `PUT /api/v1/settings {"config": {"mode": "LIVE"}}`（持仓中、无 `confirmLiveText`、无 API Key）→ **HTTP 200，`engine.mode == "LIVE"`**（直接击穿实盘三重守卫，随后 `_monitor_loop` 每秒报错崩溃）。
   - `BinanceBroker` 单次返回 `0` 净值毛刺（5s 快照缓存内调用 3 次 `_monitor_once`）→ 仅发 1 次 REST 快照请求（3 次签名 GET），`system_halted=True, close_all_calls=1`（**单次毛刺 2 秒内误触发 Kill Switch 全平**）。
   - `WebSocketHub._enqueue_client` 满载 256 条 `TICKER_UPDATE` 后投递 `CRITICAL_RISK_ALERT(droppable=False)` → **`CRITICAL_RISK_ALERT_present=False`**（关键风控告警被静默丢弃）。
   - `simulate_s1_backtest(..., enable_drawdown_guard=False)` 与 `simulate_s2_backtest(..., enable_drawdown_guard=False)` → 均立即抛出 **`KeyError: 'daily_breaker_active'`**。
   - `check_holdout_overlap` 对比 6m 已消费盲测与 24m 新会话 → 报告重叠率 **`0.250 <= 0.50` 放行**，但旧盲测 100% 数据被重复使用；且 WFA 折边界 `is_end == oos_start`、`oos_end[k] == oos_start[k+1]` 均存在 1-bar 重复评估。
   - `PerformanceDriftMonitor` 实测 1.0% 真实滑点 → 检出 `avgSlippageRate = 0.0`；1500U 账户仅回撤 ~5.1% 却按硬编码 500U 算出 `20.24%` 误触发 L3 `PAUSED`；人工 `reset()` 后下次评估**立即反弹回 `PAUSED`**。
   - `PaperBroker` 持有 `ETHUSDT LONG` 时提交 `reduce_only=True, side="BUY", type="LIMIT", price=2500` → **`ok=True, status=FILLED, fill_px=2000.0, rem_qty=0.1`**（无视错误方向与限价类型，直接市价平仓）。
   - `StrategyProfileStore.mark_profile_active` 连续激活两个参数包 → 列表同时出现两个 `ACTIVE`；篡改数据库参数后 `ACTIVATE_PROFILE` 返回 `reply_ok=True`。
   - `load_env_settings()` 在 `os.environ["RUN_MODE"]="TESTNET"` 且 `.env` 为 `PAPER` 时 → 返回 **`PAPER`**（`.env` 反向覆盖进程环境变量）。
   - Windows `spawn` `ProcessPoolExecutor` 回测 + 取消实测 → `status=DONE, barCount=60, eq0.benchmark=500.0`、取消 `status=CANCELED`，均正常。
   - `AgentChatTools` + 本地 Mock LLM `/agent/chat/stream` 中断实测 → `SEALED` 盲测拒读、`propose_optimizer_run` 不自动启动任务、客户端断连即时终止上游连接并保存 `truncated=True`，零遗留 Task；但 UTF-8 跨块拆汉字实测 `"量化审计中"` 被静默破坏为 `"化审计中"`。

### 1.4 七大核心维度量化评分与实盘准入总判定

| 审计维度 | 等级 | 百分制 | 核心评语 |
| --- | :---: | :---: | --- |
| **一、量化策略核心、回测引擎与数值精度** | **C-** | **58/100** | `core/` 零 IO、Benchmark 首点与 S1 资费/强平已修复，但关回撤开关即崩、S2 回测丢时间戳、`eval_start_ts` 未透传、无步进/最小名义校验、单测无未来函数用例失效。 |
| **二、实盘交易执行、风控闭环与故障自愈** | **F** | **42/100** | **多处实盘资金阻断**：0 净值毛刺经 5s 缓存 2 秒误触发全平、实盘限价成交零保护单裸奔、市价部分成交漏保护与漏账、保护单重试未反查误平仓、切模式漏迁 `drift_monitor`。 |
| **三、AI 防过拟合优化器、盲测锁箱与退化监控** | **D** | **48/100** | 盲测重叠锁可被拉长回溯期 100% 绕过、解封存在 TOCTOU 竞态、DEV/HOLDOUT 与 WFA 边界 1-bar 泄露、下采样使夏普虚高 41%~100%、退化监控滑点死代码/500U 硬编码/重置必回弹。 |
| **四、AI Advisor 与全局只读 Chat Agent 安全边界** | **B-** | **74/100** | 工具层物理只读与 `SEALED` 隔离到位、Human-in-the-Loop 严守，但存在 SSE 拆字节吞汉字、全线忽略代理配置、未限长 `context` 注入 system prompt 与异常信息直透。 |
| **五、异步并发、双进程总线、WS/SSE 与数据层** | **D+** | **55/100** | 内存单进程与 SQLite 原子事务落地，但 `ws_hub` 满队列反丢 `RISK_ALERT`/`ACCOUNT_UPDATE`、优化器同步 DuckDB 阻塞网关循环、每笔交易全表扫账本。 |
| **六、REST/WS 契约一致性、配置热更新与安全** | **D** | **46/100** | `PUT /settings {"config":{"mode":"LIVE"}}` 彻底绕过实盘三重守卫、`.env` 反向压过 `os.environ`、422 错体与前端不兼容、优化器/Agent 路由无 Pydantic 校验且缺 `response_model`。 |
| **七、历史审计回归、Windows 兼容与可维护性** | **D** | **45/100** | `ruff`/`mypy`/`pytest` 三门禁全红且 `mypy`/`pytest` 较 V1 恶化、日志脱敏漏项且未覆盖堆栈、单体膨胀至 2,148 行、`.venv` 仍残留旧包且缺 `optuna`。 |

> ### 实盘上线准入总判定：**严禁上线（NO-GO）**
> 当前代码库存在 **9 项 P0 级实盘资金与防过拟合阻断缺陷**（涵盖实盘模式护栏被直接绕过、单次 0 净值毛刺 2 秒强平全仓、实盘限价成交仓位裸奔、保护单重试误触发紧急平仓、WS 丢弃关键风控告警、盲测锁箱重叠护栏被绕过等），且 `ruff` / `mypy` / `pytest` 三大工程门禁全部红灯。在 Wave 1 全部 P0 清零并通过定向回归前，**严禁接入任何 `LIVE` 或高额 `TESTNET` 资金**。

---

## 2. 分级问题清单

### P0（致命 / 实盘阻断）

#### `[P0-01]` `PUT /api/v1/settings` 可通过 `config.mode="LIVE"` 彻底绕过实盘确认词、密钥与空仓三重守卫
- **精准定位**：[rest_routes.py:617-656](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L617-L656)
- **实证与触发路径**：
  - `update_settings` 先执行 `merged.update(body.config)`（L619），随后**仅在 `if body.mode:`（L626）内校验** `confirmLiveText == "LIVE"`、API Key/Secret 非空及当前无持仓。
  - 当请求体为 `{"config": {"mode": "LIVE"}}`（`body.mode` 为 `None`）时，三条红线全部跳过，直接落盘 `bot_settings` 并向引擎发送 `UPDATE_SETTINGS` 切换为 `LIVE` 模式。
  - **隔离实测输出**：持 `ETHUSDT` 模拟多单且无密钥时，`PUT /settings {"mode":"LIVE"}` 返回 `400 LIVE_CONFIRM_REQUIRED`；改为 `{"config":{"mode":"LIVE"}}` 返回 **`200 OK, returned_mode=LIVE, engine_mode=LIVE`**，引擎立即热切至 `LIVE` 且 `_monitor_loop` 每秒报错崩溃。同时 `env_updates["RUN_MODE"]` 未写入，造成 SQLite 与 `.env` 裂脑。
- **潜在后果**：前端误传或任意本地脚本调用即可在有持仓、无二次确认情况下将运行态切入真实主网 `LIVE`，引发非预期真金实盘交易或引擎失控。
- **可直接落地的修复方案**：
  1. 在 `update_settings` 中先计算 `target_mode = (body.mode or (body.config or {}).get("mode") or current_cfg.mode).upper()`，禁止 `body.config` 静默篡改 `mode`；
  2. 将 `confirmLiveText == "LIVE"`、实盘 API Key/Secret 非空、当前空仓三项校验改为基于 `target_mode == "LIVE" and current_cfg.mode != "LIVE"` 统一执行，并同步写入 `env_updates["RUN_MODE"] = target_mode`；
  3. 同步拦截 `body.config` 直接写入未经 `StrategyProfileStore.load_and_verify_profile` 验签的 `active_s1_profile_id`。

#### `[P0-02]` 0 净值毛刺防护被 `BinanceBroker` 5 秒快照缓存击穿，实盘单次异常返回将在 2 秒内误触发 Kill Switch 全平
- **精准定位**：[trading_engine.py:868-895](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L868-L895)；[binance_broker.py:70,938-947](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L70)
- **实证与触发路径**：
  - `_monitor_loop` 每 **1 秒**调用一次 `_monitor_once()`（L1072），`_monitor_once` 调用 `fetch_account_snapshot(price_map)`（默认 `force=False`），而 `BinanceBroker` 对账户快照缓存 **5 秒**（`_snapshot_ttl_sec = 5.0`）。
  - 一旦币安 REST 返回一次瞬时异常快照 `totalMarginBalance="0"`，该 `0.0` 快照会被缓存 5 秒：第 1 秒 `strike=1`（忽略）→ 第 2 秒读同一缓存 `strike=2`（忽略）→ 第 3 秒读同一缓存 `strike=3` → 直接调用 `evaluate_drawdown_guards(..., 0.0)` 算出 `drawdown_pct=100%` 并调用 `_trigger_kill_switch` 市价全平所有实盘仓位！
  - **隔离实测输出**：`[POC_ZERO_EQ_CACHE_BYPASS] signed_rest_calls=3 (1 snapshot=3 calls), system_halted=True, close_all_calls=1`。
- **潜在后果**：币安节点短暂抖动返回一次 `0` 净值即可在 2 秒内将正常盈利的实盘仓位全部市价强平并永久熔断停机。
- **可直接落地的修复方案**：
  1. `_monitor_once` 检测到 `cur_equity <= 0.0 and (snap["raw_positions"] or prev_peak > 0.0)` 时，先调用 `self.broker.invalidate_cache()` 并执行带短间隔（如 `await asyncio.sleep(1.0)`）的 `fetch_account_snapshot(price_map, force=True)` 强制刷新核实；
  2. 仅统计**来自不同强制刷新响应（`force=True` 且有真实 REST 返回）**的连续 0 净值次数，且当存在有效 `raw_positions` 却 `total_equity == 0` 时，直接判定为数据异常拒触发 Kill Switch 并推送 `CRITICAL` 告警，不自动市价砸盘。

#### `[P0-03]` 实盘 `LIMIT` 单异步成交后完全不挂交易所硬止损/止盈单（仓位裸奔），且部分成交丢失仓位数量与手续费
- **精准定位**：[binance_broker.py:349-364,435-551](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L435-L551)；[trading_engine.py:591-696](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L591-L696)
- **实证与触发路径**：
  1. 实盘挂出带 `slPrice`/`tpPrice` 的 `LIMIT` 委托时，`place_order` 返回 `OPEN`、`filled_qty=0`，`req.sl_price` / `req.tp_price` **未落盘到 `orders` 表或 `kv_state`**；
  2. 当该限价单后续在交易所成交，私有流触发 `_handle_order_trade_update`（[trading_engine.py:654-696](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L654-L696)），代码硬编码写入 `"stop_loss": "0", "take_profit": "0", "stop_order_id": ""`，**全程从未调用 `broker.set_protection_orders(...)`**！
  3. 若该 `LIMIT` 单分多笔部分成交，首笔执行 `self._protected_limit_cids.add(cid)`（L661），第二笔因 `cid not in self._protected_limit_cids` 为 `False` 被直接跳过，导致 `positions` 表中的 `qty` 和 `entry_fee_share` 少记后续成交。
  4. **同类部分成交缺陷（`MARKET` 单）**：[binance_broker.py:438-441](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L438-L441) 当市价单同步返回 `PARTIALLY_FILLED`（如成交 50%）时，将 `cid` 加入 `_sync_filled_cids` 并仅按已成交 50% 挂 `STOP_MARKET`；剩余 50% 经 `ORDER_TRADE_UPDATE` 到达时被 `is_sync_filled(cid)`（[trading_engine.py:604](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L604)）直接丢弃，结果 **50% 实盘仓位永久无止损且 `fills` 漏记**。
  5. 另：[binance_broker.py:446](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L446) `if req.sl_price:` 导致开仓仅设 `tp_price` 不设 `sl_price` 时跳过 `set_protection_orders`，本地却把 `take_profit` 写入 `positions` 造成“假止盈单”。
- **潜在后果**：实盘限价开仓后长达 30 秒处于 100% 无止损裸奔状态，随后被对账器套用写死 3% 止损并永久丢失用户预设 SL/TP；市价大单拆笔部分成交时一半仓位无止损保护。
- **可直接落地的修复方案**：
  1. 在 `orders` 表新增 `sl_price REAL DEFAULT 0`、`tp_price REAL DEFAULT 0`、`meta_json TEXT DEFAULT '{}'` 列（兼容 `ALTER TABLE` 迁移），挂 `LIMIT` 单时持久化预设保护参数；
  2. `_handle_order_trade_update` 改以成交累计量 `cum_qty` 与 `trade_id`（落库唯一约束 `fills.exchange_trade_id`）去重，彻底移除按整单屏蔽的 `_sync_filled_cids` 与 `_protected_limit_cids`；每当 `cum_qty` 增长且存在预设 `sl_price`/`tp_price` 时按最新持仓总量幂等调用 `set_protection_orders`；
  3. `binance_broker.py:446` 条件改为 `if req.sl_price or req.tp_price:`，并仅在 `req.sl_price` 挂单失败时触发紧急平仓。

#### `[P0-04]` `BinanceBroker.set_protection_orders` 复用 `clientAlgoId` 重试时遇超时未反查，直接触发误紧急平仓或残留重复止损单
- **精准定位**：[binance_broker.py:678-704,445-483](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L678-L704)
- **实证与触发路径**：
  - `set_protection_orders` 生成固定 `fixed_sl_cid` 后循环 3 次提交 `POST /fapi/v1/algoOrder`。
  - 若第 1 次请求币安已成功挂单但代理/网络读超时（`TimeoutError`），第 2、3 次携带同一 `clientAlgoId` 重试会被币安以 HTTP 400（重复 `clientAlgoId` / `-4116`）拒绝。
  - 循环结束后 `new_algo_id` 仍为 `""`，返回 `ProtectionResult(ok=False)`——**全程从未调用 `get_open_algo_orders(raw_sym)` 反查 `fixed_sl_cid` 是否已经生效**！
  - 调用方 `place_order`（L455）见到 `not prot.ok` 立即执行 `close_position("挂止损单连续失败，紧急市价平仓")`，白白市价平掉刚开的正常仓位、承担双边滑点手续费，且可能遗留刚挂出的 Algo 单。
- **潜在后果**：实盘开仓遇瞬时回包抖动即反复“刚开就被误紧急全平”，在震荡行情下反复损耗本金。
- **可直接落地的修复方案**：
  - 在 `set_protection_orders` 的 `except` 分支内，先调用 `open_algos = await self.get_open_algo_orders(raw_sym)` 检索 `str(a.get("clientAlgoId")) == fixed_sl_cid`；若已存在则提取其 `algoId` 视为成功立即 `break`，仅当确认未挂单时才继续重试。对 `TAKE_PROFIT_MARKET` 同样实施先反查再重试。

#### `[P0-05]` `WebSocketHub._enqueue_client` 满队列策略写反，背压时直接丢弃 `RISK_ALERT` / `ACCOUNT_UPDATE` / `PONG`
- **精准定位**：[ws_hub.py:100-110](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/ws_hub.py#L100-L110)
- **实证与触发路径**：
  ```python
  def _enqueue_client(self, state: _ClientState, payload_text: str, *, droppable: bool = True) -> None:
      if state.queue.full():
          if not droppable:
              return   # <-- 逻辑写反！队列满时直接把不可丢消息 return 丢弃！
  ```
  - 当客户端消费稍慢或行情爆发填满 256 槽队列（全部为 `TICKER_UPDATE`/`KLINE_UPDATE`），随后到达的 `RISK_ALERT`（Kill Switch 告警、对账裸奔告警）、`ACCOUNT_UPDATE`、`PONG`（前端心跳）均传 `droppable=False`，命中 `if not droppable: return` 被直接丢弃！
  - **隔离实测输出**：`[POC_WSHUB_CRITICAL_DROP] queue_size=256, CRITICAL_RISK_ALERT_present=False`。
  - 叠加隐患：[memory_bus.py:37-46](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/bus/memory_bus.py#L37-L46) `InMemoryBus.subscribe(ALL_PUB_CHANNELS)` 共用单个 256 槽队列，高频行情亦可将未消费的 `PUB_RISK`/`PUB_ACCOUNT` 挤出队列。
- **潜在后果**：极端插针行情（恰恰最需要风控推送的时刻）前端丢失 Kill Switch 告警、丢失最新持仓快照、丢失 `PONG` 心跳导致误锁交易界面。
- **可直接落地的修复方案**：
  1. 在 `_ClientState` 中拆分为**高优队列（`priority_queue`：PONG / ACCOUNT / RISK / BACKTEST / OPTIMIZER，队列满时淘汰旧的同类 `ACCOUNT_UPDATE` 或断开极度卡死客户端）**与**可丢行情队列（`market_queue`：KLINE / TICKER，满时 `get_nowait()` 丢旧保新）**，`_client_writer_loop` 优先消费 `priority_queue`；
  2. `InMemoryBus` 将控制/风控频道与高频行情频道分离缓冲或不对 `PUB_RISK`/`PUB_ACCOUNT` 执行 FIFO 挤出。

#### `[P0-06]` 盲测锁箱（Holdout Vault）防重叠护栏可被 100% 绕过，且存在并发解封 TOCTOU 竞态与 1-bar 边界泄露
- **精准定位**：[vault.py:182-187,210-219](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/vault.py#L182-L219)；[ledger.py:308-334,372-415](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/ledger.py#L308-L334)；[orchestrator.py:748-854](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L748-L854)
- **实证与触发路径**：
  1. **重叠率护栏被 100% 绕过**：`check_holdout_overlap`（[vault.py:216-219](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/vault.py#L216-L219)）仅计算 `inter / span_a`（新盲测区间长度），而非 `inter / min(span_a, span_b)`。当用户先以 `lookbackMonths=6` 消费 36 天盲测后，再以 `lookbackMonths=24`（盲测 144 天）新建会话，`36 / 144 = 25% <= 50%`，**直接绕过锁定，100% 重复复用已消费盲测数据**！
     - **隔离实测输出**：`[POC_HOLDOUT_OVERLAP] new_vs_old=0.250 (<=0.50!), old_in_new=1.000`。
  2. **并发解封 TOCTOU 竞态**：`unseal_holdout`（[orchestrator.py:754-843](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L754-L843)）先读 `audit["status"] == "SEALED"`，**在未原子占锁的情况下**执行数秒的两轮多币种 Holdout 回测，回测结束后才调用 `consume_holdout_audit`。并发双点击会同时进入盲测仿真；若回测中途取消/异常，已读取的盲测信息仍保留 `SEALED` 状态。
  3. **同指纹建封覆盖问题**：`create_holdout_audit`（[ledger.py:322](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/ledger.py#L322)）使用 `INSERT OR IGNORE` 且仅查 `status='CONSUMED'`，同小时内发起的两个会话共享同一 `dataset_fingerprint` 行，后者静默挂载到前者的审计记录上。
  4. **1-bar 边界泄露**：`VaultSealedMarketReader(mode="DEV")` 使用 `int(r["ts"]) <= self.dev_end_ms`（[vault.py:187](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/vault.py#L187)），包含开盘于 `dev_end_ms`、收盘于 `dev_end_ms + step_ms` 的 K 线；而 `unseal_holdout` 从 `eval_start_ms=dev_end_ms` 开评（[orchestrator.py:800](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L800)），造成 DEV 与 HOLDOUT 重叠 1 根 K 线。
- **潜在后果**：用户或自动化流程可反复试探同一段历史盲测区间，彻底瓦解“一次性盲测”防过拟合体系，把伪 Alpha 参数送上实盘。
- **可直接落地的修复方案**：
  1. `check_holdout_overlap` 改为对称最大覆盖率：`inter / max(1, min(span_a, span_b))`（覆盖旧盲测超过 50% 或被旧盲测覆盖超过 50% 均拒绝）；`create_holdout_audit` 改为拒绝同指纹已存在任何非失败会话的重复建封（取消 `INSERT OR IGNORE`）；
  2. `unseal_holdout` 改为**先原子占锁**：在读取任何 Holdout K 线前，执行 `UPDATE opt_holdout_audits SET status='UNSEALING', unsealed_at_ms=? WHERE dataset_fingerprint=? AND status='SEALED'`（`rowcount == 0` 立即抛 `HoldoutVaultError`），完成后置为 `CONSUMED`（异常则置为 `CONSUMED_ERROR`，严禁回滚为 `SEALED`）；
  3. `VaultSealedMarketReader(mode="DEV")` 改为严格截断收盘时间：`int(r["ts"]) + step_ms <= self.dev_end_ms`（即 `int(r["ts"]) < self.dev_end_ms`），实现与 `eval_start_ms = dev_end_ms` 的零重叠物理隔离。

#### `[P0-07]` `TradingEngine` 热切模式遗漏迁移 `drift_monitor.mode`，模拟盘亏损会直接暂停实盘 S1 策略；且冷启动先建 Broker 后读 SQLite 配置
- **精准定位**：[trading_engine.py:86-102,735-754,1443-1510](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1443-L1510)；[gateway/app.py:55-76](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/app.py#L55-L76)
- **实证与触发路径**：
  1. `TradingEngine.start()`（L739）按启动时模式创建 `self.drift_monitor = PerformanceDriftMonitor(mode=self.mode, ...)`。当用户在设置页热切模式（如 `PAPER` → `LIVE`）触发 `_reinit_runtime`（L1443）时，代码重建了 `broker`/`rest`/`market_ws`/`user_data_ws`/`reconciler` 并更新了 `health_monitor.mode`，**唯独忘记更新/重建 `self.drift_monitor`**！
  2. 于是 `drift_monitor` 仍在后台用 `mode="PAPER"` 查询 `closed_pnl`，一旦模拟盘曾触发 L2/L3，其 `risk_scale=0.5/0.0` 与 `_pause_strategy_for_drift` 会直接作用于 **`LIVE` 实盘 S1**（反之 `LIVE` 实盘连续亏损也不会被监控）。同时 `_reinit_runtime` 亦未重新调用 `_load_active_s1_profile()`。
  3. 冷启动裂脑：`TradingEngine.__init__`（L86-102）使用旧 `config.json` 决定了 `self.mode` 并创建了 `self.broker`/`self.rest`，直到 `start()`（L735）才从 SQLite 读取权威配置 `self.config = await self.repo.ensure_bot_config_seeded(self.config)`。若 SQLite `bot_settings` 中的 `mode` 或 `leverage`/`fee_rate` 与 `config.json` 不一致，引擎将用错误的 Broker（如拿着 `PaperBroker` 跑在标称 `LIVE` 的配置上）启动。
- **潜在后果**：实盘与模拟盘状态串库，实盘策略被模拟盘历史数据误暂停或实盘退化完全失明；重启后可能以错配模式运行。
- **可直接落地的修复方案**：
  1. 在 `_reinit_runtime` 中先取消旧 `engine-drift` 任务，按新 `self.mode` 重新实例化 `PerformanceDriftMonitor`、`await self._load_active_s1_profile()`、`await self.drift_monitor.load_state()` 并重新启动 `engine-drift` 任务；
  2. 在 `TradingEngine.start()` 加载完 SQLite `self.config` 后，若 `self.config.mode.upper() != self.mode` 或参数变化，统一重建 `self.mode`、`self.rest`、`self.broker`（在 `PaperBroker` 下同步 `update_params`），消除 `__init__` 与 SQLite 的配置裂脑。

#### `[P0-08]` `load_env_settings()` 让 `.env` 无条件压过进程 `os.environ`，破坏隔离实测与容器环境注入（易误连实盘）
- **精准定位**：[config/settings.py:648-656](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/config/settings.py#L648-L656)
- **实证与触发路径**：
  - `load_env_settings()` 显式读取 `PROJECT_ROOT / ".env"` 中的 `UI_EDITABLE_ENV_KEYS` 并作为**最高优先级位置/关键字参数**传给 `EnvSettings(**overrides)`，直接覆盖了 Pydantic `BaseSettings` 原生的“进程环境变量 > `.env` 文件”优先级。
  - **隔离实测输出**：`[POC_ENV_OVERRIDE] os.environ=TESTNET, .env=PAPER -> loaded.run_mode=PAPER`。
  - 反向场景更致命：一旦宿主机 `.env` 处于 `RUN_MODE=LIVE` 并填有主网 API Key，运维或测试在同机设置 `RUN_MODE=PAPER BOT_DATA_DIR=/tmp/test` 启动隔离实例，**`load_env_settings()` 会静默忽略 `RUN_MODE=PAPER`，直接以 `LIVE` + 真实主网密钥启动！**
- **潜在后果**：隔离测试、CI 或 Docker 覆盖环境变量时静默连上真实币安主网，造成资金风险；同时 `update_env_file` 无条件写 `PROJECT_ROOT / ".env"` 会污染宿主生产配置。
- **可直接落地的修复方案**：
  1. 区分“启动注入环境”与“运行时热改持久化”：仅在 `os.environ` 中不存在显式覆盖（或新增 `BOT_ENV_PATH` 环境变量且默认跟随 `BOT_DATA_DIR` / `PROJECT_ROOT`）时采用 `.env`；对于 UI 热更新，直接写 `.env` 并同步写 `os.environ`（[settings.py:712-717](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/config/settings.py#L712-L717) 已有此逻辑），无需让 `dotenv_values` 反向压过 `os.environ`；
  2. 当 `BOT_DATA_DIR` 被显式指定且 `BOT_ENV_PATH` 未指定时，默认将 `ENV_PATH` 隔离至 `DATA_DIR / ".env"`，防止测试/沙箱污染仓库根目录 `.env`。

#### `[P0-09]` 回测引擎关闭回撤熔断（`enableDrawdownGuard=False`）必现 `KeyError` 崩溃
- **精准定位**：[core/backtest.py:254-260,459,525,665-671,829](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py#L254-L260)
- **实证与触发路径**：
  - `simulate_s1_backtest`（L254-260）与 `simulate_s2_backtest`（L665-671）初始化 `risk_state` 字典时均**漏写 `"daily_breaker_active": False`**；
  - 当用户在回测面板取消勾选“启用回撤熔断”（`enableDrawdownGuard=False`）时，`evaluate_drawdown_guards` 被跳过，`risk_state` 永远不会获得该键，循环首根 K 线执行 `not risk_state["daily_breaker_active"]`（L459 / L525 / L829）即崩溃。
  - **隔离实测输出**：`[POC_DD_GUARD_S1] CRASHED: KeyError: 'daily_breaker_active'`；`[POC_DD_GUARD_S2] CRASHED: KeyError: 'daily_breaker_active'`。
- **潜在后果**：回测功能核心开关完全不可用，且在 `asyncMode=True` 下产生未捕获后台协程异常致前端永久卡死 `RUNNING`。
- **可直接落地的修复方案**：
  - 在 `core/backtest.py`（L254、L665）及 `optimizer/portfolio_sim.py`（L372）的 `risk_state` 初始字典中补全 `"daily_breaker_active": False, "kill_switch_triggered": False`，并将读取处统一防御性改为 `bool(risk_state.get("daily_breaker_active"))`。

---

### P1（高危 / 影响资金安全、算法可信度与系统稳定性）

#### `[P1-01]` `PerformanceDriftMonitor` 存在三大逻辑失效：滑点检测恒为 0、硬编码 500U 误停 1500U 实盘、人工重置后 5 分钟必回弹
- **精准定位**：[drift_monitor.py:86-100,112-190,247-270](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/drift_monitor.py#L86-L190)；[binance_broker.py:428](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L428)；[paper_broker.py:440](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/paper_broker.py#L440)
- **实证与触发路径**：
  1. **滑点检测彻底死代码**：SQL 比较 `fills.price` 与 `orders.price`（L175），但 `BinanceBroker.place_order`（L428）与 `PaperBroker._execute_open_fill`（L440）在成交后均将 `orders.price` 写成真实成交价 `avg_price`/`fill_price`，与 `fills.price` 完全相等！实测 1.0% 真实滑点检出 **`avgSlippageRate = 0.0`**。
  2. **500U 硬编码误停 1500U 实盘**：L166 硬编码 `eq_base = 500.0` 计算策略回撤。面向 1500 USDT 主网账户时，仅 76 USDT 正常回撤（5.07%）即被算成 `15.2% > 15.0%`，**直接触发 L3 自动停掉实盘 S1 策略**！实测输出：`[POC_DRIFT_BUGS] actual_slip=1.0% -> detected_avg_slip=0.0, strat_dd_on_1500U=20.24%, level=PAUSED`。
  3. **人工 `reset()` 5 分钟后必然回弹**：`reset()`（L86-100）仅把内存/状态改回 `NORMAL`，未持久化 `resetAtTs` 游标。5 分钟后 `run_loop` 再次查全量历史 `closed_pnl`（无 `close_ts_ms > resetAtTs` 过滤），立即重新命中历史连亏/回撤反弹回 `PAUSED`！实测输出：`[POC_DRIFT_RESET_BOUNCE] after reset() -> next evaluate_once() level=PAUSED`。
  4. 另：Page-Hinkley 偏移量 `delta = b_exp_r - 0.5 * b_std_r` 在默认 `b_exp_r=0.15, b_std_r=1.2` 时为 `-0.45`，导致每笔亏 `-0.4R` 时 `delta - rv = -0.05 < 0`，统计量永不累积（无法捕捉缓慢负期望漂移）。
- **潜在后果**：退化监控在大仓位账户误停正常策略、在真高滑点环境完全失灵、且人工复盘解锁无效。
- **可直接落地的修复方案**：
  1. 在 `orders` 表增加 `signal_price REAL DEFAULT 0` 记录下单前参考价（不被成交均价覆盖），滑点计算改为 `abs(f.price - o.signal_price) / o.signal_price`；
  2. `eq_base` 改取当前模式真实账户起始净值（如最新 `equity_snapshots` 或 `risk_state.peak_equity`）；
  3. `reset()` 持久化 `resetAtTs = now_ms`，`evaluate_once()` 仅统计 `close_ts_ms > resetAtTs` 的新交易（激活新参数包时亦自动重置游标）；
  4. Page-Hinkley 改为监测期望低于容忍阈值 `delta = max(0.0, b_exp_r - 0.25 * b_std_r)` 或直接以 `0.0` 为零期望基准累加 `max(0.0, (b_exp_r - 0.15) - rv)`。

#### `[P1-02]` WFA 样本外拼接曲线在指标计算前被下采样，夏普/索提诺虚高 41%~100%，且邻域高原跳过 2x 滑点压测虚高评分
- **精准定位**：[portfolio_sim.py:634,704-715,778,826-830](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/portfolio_sim.py#L634)；[orchestrator.py:559-569](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L559-L569)
- **实证与触发路径**：
  1. `simulate_s1_portfolio` 在返回时即对每折曲线调用 `_downsample_curve(equity_curve, max_points=360)`（L634）。对于标准 30 天 1h OOS 折（720 根），曲线被压缩一半（间距变为 2h）；60 天 OOS 折（1440 根）间距变为 4h。
  2. `run_wfa_evaluation` 直接拼接这些下采样曲线并传入 `_merge_fold_metrics` → `_compute_metrics`，而 `_compute_metrics` 仍按原始 `step_ms`（1h）年化（`sqrt(8760)`）！结果单步收益均值放大 $k$ 倍、标准差放大 $\sqrt{k}$ 倍，**Sharpe 与 Sortino 系统性虚高 $\sqrt{k}$ 倍（30d 折虚高 +41.4%，60d 折虚高 +100%！）**，且最大回撤漏掉下采样丢弃的谷底。
  3. WFA 折切分（[portfolio_sim.py:663-666](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/portfolio_sim.py#L663-L666)）设 `oos_s = is_e` 且 `cursor += eff_step`，配合闭区间 `eval_start_ms <= ts <= eval_end_ms`，导致每折 `IS` 与 `OOS` 及相邻 `OOS` 折交界点重复评估 1 根 K 线，并在每折末尾强制平仓（`"窗口期末盯市结算"`）人为制造额外交易数灌水 `closedTrades`。
  4. 高原邻域评估（[orchestrator.py:559](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L559)）传 `compute_stress=False`，此时 `portfolio_sim.py:829` 把 `doubleSlippageReturnPct` 填成 **1x 滑点收益**，使 `compute_single_utility` 给全部邻域点虚高打分，掩盖孤岛尖峰并拉低 `spikePenalty`。
- **潜在后果**：劣质/过拟合参数被虚高夏普与邻域分误送过 `PromotionGate`。
- **可直接落地的修复方案**：
  1. `simulate_s1_portfolio` 返回原始全分辨率 `rawEquityCurve` 供 `run_wfa_evaluation` 拼接计算指标与真实最大回撤，仅在最终持久化/前端返回层调用 `_downsample_curve`；
  2. WFA 折边界改为左闭右开 `[eval_start_ms, eval_end_ms)`，消除边界 K 线重复；期末未平仓位按盯市计入 `final_equity` 但不记入 `closedTrades` 笔数门槛；
  3. 邻域效用计算显式剔除 `ret_2x` 项（或对中心点与邻域采用完全同口径的 1x 效用比较），避免中心点用 2x 而邻域用 1x 的不对称偏差。

#### `[P1-03]` 实盘运行态多处执行器与风控边角漏洞：`start()` 漏传对账回调与限频器、杠杆热改不生效、暂停 S1 中断持仓移损、实盘平仓与交易所止损竞态
- **精准定位**：[trading_engine.py:757-776,989-1006,1085,1596,1770](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L757-L776)；[binance_broker.py:249-269,553-605](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L249-L269)；[reconciler.py:74-80](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/reconciler.py#L74-L80)
- **实证与触发路径**：
  1. **启动漏传回调与限频器**：`TradingEngine.start()` 创建 `BinanceUserDataWS`（L757）未传 `rate_limiter=self.rate_limiter`；创建 `PositionReconciler`（L768）未传 `on_position_disappeared=self._on_position_disappeared`（仅 `_reinit_runtime` 传了），正常实盘启动时仓位外部平仓后对账器不会触发快照刷新与清理。
  2. **热改杠杆对实盘无效**：`UPDATE_SETTINGS`（L1770）未更新 `BinanceBroker.leverage` 且未清空 `BinanceBroker._margin_ready`（[binance_broker.py:249-269](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L249-L269)），修改杠杆后已交易币种仍沿用旧杠杆。
  3. **暂停 S1（含 L3 退化自动暂停）同步停止已有仓位追踪移损**：`_pause_strategy_for_drift` 置 `enable_s1_donchian=False`，而 `_scan_s1_pool` 首行即 `if not self.config.enable_s1_donchian: return`（L1085），导致已有 S1 持仓丧失保本与 ATR 追踪移损。
  4. **实盘 `_monitor_once` 与交易所原生 `STOP_MARKET` 竞态**：[trading_engine.py:989-993](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L989-L993) 在 `LIVE`/`TESTNET` 下对已挂交易所 `STOP_MARKET`/`TAKE_PROFIT_MARKET` 的持仓仍由软件秒级触发 `close_position` 市价平仓，与交易所条件单同毫秒竞争成交，易引发 `-2022 ReduceOnly Order is rejected` 或部分成交与私有流账本冲突。
  5. **`reconciler.py:74` 不校验止损单数量**：`if sym in sl_by_sym: continue` 仅检查存在性，若加仓或部分成交导致止损单 `quantity < pos.qty`，对账器静默放行，超出部分裸奔。
  6. **手动 `reduceOnly` 减仓受单笔名义上限误拦截**：[trading_engine.py:1596](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1596) 未对 `reduce_only=True` 豁免 `max_single_order_usdt`，仓位盈利膨胀超 500U 时用户无法通过减仓单平仓；实盘 `BinanceBroker.place_order(reduce_only=True)` 全平后亦未清理 `positions` 元数据及残留 Algo 单。
- **潜在后果**：实盘杠杆错配、老仓失去追踪保护、平仓被风控限额卡死或与交易所止损竞态出错。
- **可直接落地的修复方案**：
  1. 补齐 `start()` 中 `BinanceUserDataWS(..., rate_limiter=self.rate_limiter)` 与 `PositionReconciler(..., on_position_disappeared=self._on_position_disappeared)`；
  2. `BinanceBroker` 新增 `update_leverage(leverage)` 并清空 `_margin_ready`；`UPDATE_SETTINGS` 同步调用；
  3. 将“已有 S1 持仓的保本/追踪移损”从 `_scan_s1_pool` 拆出独立运行（不受 `enable_s1_donchian=False` 或 `running=False` 阻塞，只要有 S1 持仓即持续护盘）；
  4. 在 `LIVE`/`TESTNET` 下，若持仓已存在有效 `stop_order_id`/`take_profit_order_id`，`_monitor_once` 对硬止损/固定止盈给予短宽限期（如 2s 确认交易所未触发再兜底），避免与交易所条件单同毫秒抢单；
  5. `reconciler.py` 比对 `sum(sl.quantity) >= pos.qty * 0.99`，不足即重建全量止损单；`PLACE_ORDER` 对 `reduce_only=True` 豁免 `max_single_order_usdt`，`BinanceBroker.place_order(reduce_only=True)` 全平后同步清理 `positions` 与 `cancel_all_algo_orders`。

#### `[P1-04]` `StrategyProfileStore` 多包同时 `ACTIVE` 且 `ACTIVATE_PROFILE` 吞掉篡改异常仍返回成功
- **精准定位**：[profiles.py:232-243](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/profiles.py#L232-L243)；[trading_engine.py:716-724,1798-1803](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1798-L1803)；[rest_routes.py:926-933](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L926-L933)
- **实证与触发路径**：
  1. `mark_profile_active`（[profiles.py:238](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/profiles.py#L238)）只将新包设为 `'ACTIVE'`，从未将同策略旧 `'ACTIVE'` 包降级为 `'CANDIDATE'`/`'ARCHIVED'`。实测输出：`[POC_MULTI_ACTIVE] statuses=[('a650af', 'ACTIVE'), ('f285f0', 'ACTIVE')]`。
  2. `ACTIVATE_PROFILE`（[trading_engine.py:1798-1803](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1798-L1803)）先落库篡改后的 `profileId`，再调用 `_load_active_s1_profile()`——后者捕获并吞掉 `ProfileTamperedError`！结果指令返回 `BusReply(ok=True)`，数据库却永久残留被篡改的 `active_s1_profile_id`。实测输出：`[POC_TAMPER_SWALLOWED] reply_ok=True, active_id=..., s1_enabled=False`。
  3. 激活新参数包时既未检查是否存在 S1 活跃仓位（热切换中途改变在途仓位追踪参数），也未重置 `drift_monitor` 基线统计游标，且网关与引擎重复写两次 `save_bot_config(..., source="activate_profile")`。
- **潜在后果**：参数包状态混乱、被篡改包静默入库、旧包退化状态污染新包上线。
- **可直接落地的修复方案**：
  1. `mark_profile_active` 在同一事务内先执行 `UPDATE strategy_profiles SET status = 'CANDIDATE' WHERE strategy = ? AND status = 'ACTIVE' AND profile_id != ?`；
  2. `ACTIVATE_PROFILE` 先验签再更新 `config`；若验签失败直接返回 `BusReply(ok=False, error_code="PROFILE_TAMPERED")` 且不落库；切换成功后同步重置 `drift_monitor` 游标并去除引擎侧重复 `save_bot_config`。

#### `[P1-05]` `PaperBroker` `reduce_only` 忽略方向与 `LIMIT` 类型，且模拟限价撮合可击穿单日熔断与最大持仓数
- **精准定位**：[paper_broker.py:217-237,550-601](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/paper_broker.py#L217-L237)；[trading_engine.py:863-868](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L863-L868)
- **实证与触发路径**：
  1. `PaperBroker.place_order` 在 `if req.reduce_only:`（L217）直接转调 `close_position(..., ratio)`，未传 `side` 校验相反方向，也未处理 `order_type == "LIMIT"`。
  2. **隔离实测输出**：持 `ETHUSDT LONG` 时发 `reduce_only=True, side="BUY", type="LIMIT", price=2500` → `[POC_PAPER_RO_BUG] ok=True, status=FILLED, fill_px=2000.0, rem_qty=0.1`（同向限价挂单被错误按当前市价平掉半仓）。
  3. `_monitor_once` 调用 `check_pending_orders(price_map)`（[trading_engine.py:864](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L864)）时未检查 `daily_breaker_active` 与 `len(positions) >= max_concurrent_positions`，模拟限价单成交可突破最大并发持仓上限。
- **潜在后果**：模拟盘与实盘行为严重背离，误导策略与手动操作验证。
- **可直接落地的修复方案**：
  1. `reduce_only=True` 必须校验下单方向与持仓相反（`LONG` 仅允许 `SELL`/`SHORT`，`SHORT` 仅允许 `BUY`/`LONG`）；`LIMIT` 减仓单入挂单簿等待触价而非市价即成；
  2. `check_pending_orders` 传入 `max_positions` 与 `can_open` 标志，熔断或满仓时拒绝撮合非减仓限价单。

#### `[P1-06]` AI Chat Agent / Advisor 存在 SSE 拆包吞汉字、全线忽略代理、未限长 `context` 注入 System Prompt 与重查询阻塞
- **精准定位**：[chat_agent.py:276,466-483,517,675,727](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L727)；[ai_advisor.py:72-88,118](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/ai_advisor.py#L72-L88)；[rest_routes.py:836,1109](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L836)
- **实证与触发路径**：
  1. **UTF-8 多字节流式乱码/丢字**：[chat_agent.py:727](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L727) 使用 `chunk.decode("utf-8", errors="ignore")` 直接解码 `iter_any()` 任意长度分片。实测输出：`[POC_SSE_UTF8_CORRUPT] corrupted=data: {"choices":[{"delta":{"content":"化审计中"}}]}`（3 字节汉字“量”跨 TCP 包被静默丢弃）。
  2. **三处 LLM 请求全部忽略代理**：`AIOptimizerAdvisor._post_chat`（[ai_advisor.py:84](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/ai_advisor.py#L84)）、`QuantChatAgent`（[chat_agent.py:479,717](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L717)）及 `POST /settings/test-llm`（[rest_routes.py:836](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L836)）均未向 `session.post` 传递 `proxy=env.effective_proxy or None`，在需代理访问 OpenAI/境外 LLM 的网络环境下全部失效。
  3. **未限长未过滤 `context` 直注 System Prompt**：`POST /agent/chat` 与 `/agent/chat/stream`（[rest_routes.py:1096,1115](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L1096)）接收任意 `dict` 的 `context`，直接 `json.dumps` 拼进 `role="system"` 提示词（[chat_agent.py:675](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L675)），可注入超长文本或覆盖系统指令。
  4. **工具层放大查询体积**：`get_optimizer_session_audit` 调用 `ledger.get_session_detail`（加载最多 60 个完整 Trial 含大体积 `equity_curve_json`/`neighborhood_json`），再丢弃 95% 字段，高并发时浪费内存与 SQLite I/O。
  5. **未捕获 LLM 首包挂起中断**：`stream_chat` 仅在收到 chunk 后检查 `is_disconnected()`，上游卡死无回包时客户端 Abort 不会立刻取消上游连接（需等到 90s 超时）。
- **潜在后果**：中文回答偶发缺字、代理环境下 AI 全面不可用、异常上下文可撑爆 Token 或实施系统级 Prompt 注入。
- **可直接落地的修复方案**：
  1. 使用 `codecs.getincrementaldecoder("utf-8")(errors="replace")` 替代 `chunk.decode(..., errors="ignore")`；
  2. 为 `AIOptimizerAdvisor`、`QuantChatAgent`、`/settings/test-llm` 统一传递 `proxy=env.effective_proxy or None`（并对 `optLlmBaseUrl` 校验仅允许 `http`/`https`）；
  3. 在路由层用 Pydantic 模型白名单约束 `context`（仅允许 `route`/`sessionId`/`activeSessionId`/`symbol`/`linkedSessionIds` 且总序列化字节 `<= 1024`），并脱敏返回给客户端的错误消息；
  4. 新增轻量级 `ledger.get_session_audit_summary(session_id)` 仅查询 `best_trial` 与必要聚合字段。

#### `[P1-07]` REST 契约与校验多处失配：422 错体与前端解析不兼容、新增路由裸 `dict` 无校验、`RISK_ALERT.level` 枚举冲突
- **精准定位**：[gateway/app.py:117-125](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/app.py#L117-L125) vs [frontend/src/api/http.ts:62-75](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/api/http.ts#L62-L75)；[rest_routes.py:798-1139](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L798-L1139)；[trading_engine.py:1012,1141](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1012)；[drift_monitor.py:296](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/drift_monitor.py#L296) vs [frontend/src/types/trading.ts:69,122](file:///e:/Workspace/Github/Auto-Trading-Bot/frontend/src/types/trading.ts#L69)
- **实证与触发路径**：
  1. **422 校验错体不兼容**：后端 `RequestValidationError` 返回 `{"code":"VALIDATION_ERROR","message":"请求参数校验失败","detail":{"errors":[...]}}`（实测 `[SMOKE1_422] detail_type=dict`），而前端 `http.ts:62` 判断 `Array.isArray(parsed.detail)`，导致所有 422 字段级校验提示丢失。
  2. **14 个新增 REST 端点裸接 `dict[str, Any]` 且缺 `response_model`**：`/market/sync-s2-archive`、`/settings/test-llm`、`/optimizer/**`、`/agent/**` 均未定义 Pydantic 请求/响应 Schema；实测传缺失 `symbol` 或 `days="abc"` 给 `/market/sync-s2-archive` 直接触发未捕获 `ValueError` → HTTP 500 `INTERNAL_ERROR`。
  3. **`RISK_ALERT.level` 枚举越界**：前端类型定义为 `"WARN" | "CRITICAL"`，但后端 `trading_engine.py:1012,1141` 发射 `"WARNING"`，`drift_monitor.py:296` 发射 `"INFO"`。
  4. **`records_summary(mode=...)` 串用实时余额**：[rest_routes.py:554-563](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L554-L563) 当查询历史模式（如 `mode=PAPER` 而当前在 `LIVE`）时，`totalEquity`/`availableBalance` 仍取自当前 `SNAP_ACCOUNT`，造成净值与盈亏跨模式混显。
  5. **网关热重建 REST 立即关闭在途连接**：[rest_routes.py:725-727](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L725-L727) `PUT /settings` 替换 `st.rest` 后立即 `await old_rest.close()`，正在执行的行情/优化同步请求会被中途打断报 `Session is closed`。
- **潜在后果**：参数错误返回 500 掩盖根因、前端无法展示具体校验错误、告警级别渲染异常、热改设置中断并发行情拉取。
- **可直接落地的修复方案**：
  1. 在 `app.py` 的 422 处理器中将首条字段错误拼入顶层 `message`（如 `"请求参数校验失败 (quantity): Input should be greater than 0"`），同时兼容前端展示；
  2. 为 `/market/sync-s2-archive`、`/optimizer/**`、`/agent/**`、`/settings/test-llm` 补全 Pydantic 请求与 `response_model`；
  3. 统一后端所有 `PUB_RISK` 的 `level` 为 `"WARN" | "CRITICAL"`（恢复类通知走 `PUB_LOG`）；
  4. `old_rest` 采用延迟后台关闭（如等待 5s 或引用归零后关闭），`records_summary` 仅在 `snap["mode"] == eff_mode` 时使用 `SNAP_ACCOUNT`。

#### `[P1-08]` 异步事件循环阻塞与性能瓶颈：优化器同步 DuckDB 读盘、账本每单全表扫描、回测 `eval_start_ts` 未透传及 `asyncMode` 异常丢失
- **精准定位**：[orchestrator.py:424-439,776-783](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L424-L439)；[repository.py:1158-1215](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L1158-L1215)；[backtest_worker.py:372,815-827](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/backtest_worker.py#L372)；[core/backtest.py:846-880](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py#L846-L880)；[market_store.py:546-560](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/market_store.py#L546-L560)
- **实证与触发路径**：
  1. `OptimizerManager._run_session_loop`（L424）与 `unseal_holdout`（L776）在 `async def` 中循环 8~20 个币种直接同步调用 `load_klines`/`load_derivatives`（DuckDB Parquet 读盘），阻塞网关整个 FastAPI 事件循环（拖慢 `/ws` 心跳与 `/api/v1/trading/orders` 转发）。
  2. `TradingRepository.get_records_summary`（L1170-1208）在每次 `_today_pnl_dirty` 刷新时对 `closed_pnl`、`fills`、`funding_fees` 执行**无时间窗口限制的全表 `fetchall()`** 到 Python 内存求和。7×24 运行数月后将显著拉高引擎主循环延迟。
  3. `BacktestManager`（[backtest_worker.py:372](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/backtest_worker.py#L372)）为 S1 前置多拉 `warmup_bars = s1_params.warmup_bars + 5` 根 K 线，却未把 `eval_start_ts=req.get("startTs")` 传给 `simulate_s1_backtest`，评估起点提前 5 根；`simulate_s2_backtest`（[core/backtest.py:846-880](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py#L846-L880)）未传 `oi_timestamps`/`ratio_timestamps`，历史衍生品断档时会复用过期 OI 产生虚假信号。
  4. `BacktestManager.run(asyncMode=True)`（L815）的 `create_task` 无 `try/except`，异常时从不向 `PUB_BACKTEST` 推送 `status="FAILED"`。
  5. `MarketDataStore.sync_binance_vision_metrics`（L553）未捕获 `zipfile.BadZipFile`，单日损坏 ZIP 会中断整个 `asyncio.gather` 丢失 180 天已下载数据。
- **潜在后果**：优化或数据归档期间网关/WS 卡顿掉线、长期运行引擎延迟劣化、S2 历史回测出现伪信号。
- **可直接落地的修复方案**：
  1. `orchestrator.py` 将多币种 `load_klines`/`load_derivatives` 封装后经 `await asyncio.to_thread(...)` 执行；
  2. `get_records_summary` 对 `closed_pnl` 至少加 `WHERE mode = ? AND close_ts_ms >= ?`（30 天索引扫描），并在 `kv_state` 或聚合查询中按需缓存历史累计手续费/资费；
  3. `backtest_worker.py` 透传 `eval_start_ts` 至 `simulate_s1_backtest`；`simulate_s2_backtest` 同步维护 `oi_ts`/`ratio_ts` 并传入 `evaluate_s2a_entry`/`evaluate_s2b_entry`；`_execute_and_persist` 外层捕获异常并发布 `status="FAILED"`；
  4. `_download_day` 捕获 `(zipfile.BadZipFile, OSError, ValueError)` 单日跳过记录警告日志。

#### `[P1-09]` CI 三大工程门禁全面红灯（`pytest` 5 失败、`mypy` 14 错、`ruff` 40 错）
- **精准定位**：
  - `pytest`：[test_backend_integration.py:222,469,524,668](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/tests/test_backend_integration.py#L222)；[test_optimizer_guards.py:22-57](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/tests/test_optimizer_guards.py#L22-L57)
  - `mypy`：[search.py:133,208](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/search.py#L133)、[repository.py:1266,2096](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L1266)、[portfolio_sim.py:589-608](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/portfolio_sim.py#L589-L608)、[chat_agent.py:779-781](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L779-L781)
  - `ruff`：全仓 40 处（`RUF046`×18、`BLE001`×9、`I001`×5 等）
- **实证与触发路径**：如 1.1 实测表所示，`mypy` 报错由 V1 的 4 处增至 14 处，`pytest` 失败由 1 条增至 5 条，工程回归防线已经形同虚设。
- **潜在后果**：后续迭代无法及时发现签名破坏、类型错误与无未来函数回归。
- **可直接落地的修复方案**：
  1. 更新 `test_binance_broker_idempotency_and_algo_only_cancel_all` 改断言 `await repo.get_positions("TESTNET")`；更新 3 处 `_fake_load_cfg(_req=None)` 签名；修正 `test_next_open_no_lookahead` 构造合理波动曲线（使 `stretch < 8 ATR` 真实触发开仓与平仓）；
  2. 清理 `portfolio_sim.py` 同作用域 `sig` 变量复用（改为 `entry_sig`）、为 `chat_agent.py` `ordered_tcs` 加 `list[dict[str, Any]]` 注解、修复 `repository.py:1266` 显式标注 `search_cols: tuple[str, ...]` 与 L2096 `list(await cur.fetchall())[::-1]`、修正 `search.py:133,208`；
  3. 清理全部 40 处 Ruff 报错并在 `pyproject.toml` 固化 `[tool.ruff.lint]` 规则集。

---

### P2（中等隐患 / 安全加固与跨平台可靠性）

#### `[P2-01]` 日志脱敏缺失多种密钥形态且排在异常格式化之前，异常堆栈可能明文泄露凭据
- **精准定位**：[logging_setup.py:18-50,82-88](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/logging_setup.py#L18-L50)
- **实证与触发路径**：`_SENSITIVE_KEY_NAMES` 缺少 `opt_llm_api_key`、`webhook_url`、`authorization`、`access_token`；正则未覆盖 `Bearer ...`、`sk-...`、`access_token=...` 及 Telegram `/bot<id>:<token>/`；且 `redact_secrets_processor` 排在 `structlog.processors.format_exc_info` 之前，异常 `traceback` 文本中的代理 URL、HMAC 签名或 Webhook Token 会明文写入 `data/logs/*.log`。
- **潜在后果**：排查分享日志时泄露 LLM Key、Webhook 推送地址或代理账密。
- **可直接落地的修复方案**：将 `redact_secrets_processor` 移至 `format_exc_info` 之后（`JSONRenderer` 之前），并补充正则脱敏 `Bearer\s+\S+`、`sk-[A-Za-z0-9_-]{12,}`、`access_token=[^&\s]+` 与 `/bot\d+:[^/\s]+/`。

#### `[P2-02]` Windows NTFS Parquet 读写并发长查询竞态与 `BacktestManager` 内存模式闲置进程池
- **精准定位**：[market_store.py:338-375](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/market_store.py#L338-L375)；[backtest_worker.py:539,607](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/backtest_worker.py#L539)
- **实证与触发路径**：`_write_monthly_parquet` 持跨进程 `_file_lock`，但 `_query_parquet` 无锁；Windows 下 DuckDB 查询若超过 0.75s（6 次重试总时长），并发 `os.replace` 仍会报 `PermissionError: [WinError 5/32]`。此外 `BacktestManager.__init__` 在 `BUS_BACKEND=memory` 下仍初始化未使用的 `ProcessPoolExecutor(max_workers=2)`。
- **潜在后果**：并发行情同步与大区间优化/回测在 Windows 上偶发写盘失败；内存模式浪费进程池资源。
- **可直接落地的修复方案**：`_write_monthly_parquet` 的 `os.replace` 重试窗口放宽至 ~3s 或引入读写锁；`BacktestManager` 改为延迟创建 `_executor`（仅 `self.redis_url` 非空时实例化）。

#### `[P2-03]` 账本 SQLite 列仍为 `REAL`、实盘估算手续费与回测无交易所精度规则
- **精准定位**：[repository.py:173-270](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L173-L270)；[binance_broker.py:42,443](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L42)；[core/backtest.py:296,390](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/core/backtest.py#L296)
- **实证与触发路径**：`orders`/`fills`/`closed_pnl`/`funding_fees`/`transfers` 金额列仍为 `REAL`；`BinanceBroker.place_order` 仍按写死 `TAKER_EST_FEE_RATE = 0.0005` 记账而非取币安真实 `commission`；`core/backtest.py` 既无 `stepSize`/`tickSize`/`minNotional` 对齐（BTCUSDT 实盘最小名义额通常 100U 而非 10U），也在 `closed_pnls` 中剔除 `funding_trade` 导致 `summary.profit_factor` 与 `closed_trade_records` 口径不一致。
- **潜在后果**：长期账本浮点尾差、回测在低本金（500U）高价币（BTCUSDT）上出现实盘无法下单的虚假交易。
- **可直接落地的修复方案**：同步 `ORDER_TRADE_UPDATE` 的真实 `n`（commission）回填 `fills.fee`；`simulate_s1_backtest` 的 `closed_pnls` 统一按 `net_pnl_with_funding` 统计，并支持传入 `SymbolRules` 按 `stepSize`/`min_notional` 截断。

#### `[P2-04]` `optLlmBaseUrl` 缺协议/内网 SSRF 校验与未鉴权本地监听风险
- **精准定位**：[rest_routes.py:678,828](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py#L678)；[gateway/app.py:93-106](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/app.py#L93-L106)
- **实证与触发路径**：`PUT /settings` 接受任意 `optLlmBaseUrl` 字符串供服务端 `aiohttp` 发起 POST；全站交易与配置接口均无认证机制，若用户误将 `GATEWAY_HOST` 设为 `0.0.0.0` 将把实盘下单与配置接口暴露给整个局域网。
- **潜在后果**：非本地部署时局域网任意主机可直接下实盘单或探测内网端口。
- **可直接落地的修复方案**：限制 `optLlmBaseUrl` 仅允许 `http://` 或 `https://`；`gateway/app.py` 检测到 `gateway_host not in ("127.0.0.1", "localhost", "::1")` 时输出 `CRITICAL` 安全告警（或要求显式配置 `GATEWAY_API_TOKEN`）。

#### `[P2-05]` 历史优化器边角缺陷：首轮基准未尊重 `searchSpaceOverride`、`propose_optimizer_run` 未预检盲测重叠、S1/S2 资金费率未按实际结算额扣减 `closed_pnl`
- **精准定位**：[orchestrator.py:461-467](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/orchestrator.py#L461-L467)；[chat_agent.py:410-445](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/chat_agent.py#L410-L445)；[profiles.py:29-36](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/optimizer/profiles.py#L29-L36)
- **实证与触发路径**：`orchestrator.py:466` 在 Round 0 无条件插入默认参数（即使超出 `searchSpaceOverride` 或与已采样点重复）；`propose_optimizer_run` 未调用 `opt_holdout_audits` 预检重叠率，导致用户点击确认卡片后才报 400；`profiles.py` 使用无密钥 SHA256（只能防误改不能防恶意改库重写哈希）。
- **可直接落地的修复方案**：Round 0 插入 `default_p` 前校验是否落入 `current_space` 且去重；`propose_optimizer_run` 增加只读盲测重叠预检提示；参数包签名可升级为基于本地密钥或环境变量的 HMAC-SHA256。

---

### P3（规范与架构治理）

#### `[P3-01]` 超大单体文件持续膨胀与职责过度耦合
- **精准定位**：[repository.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py)（**2,148 行**，V1 仅 721 行）、[trading_engine.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py)（**1,889 行**，V1 为 1,434 行）、[rest_routes.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/rest_routes.py)（**1,139 行**，V1 为 568 行）、[binance_broker.py](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py)（**1,113 行**）。
- **可直接落地的修复方案**：将 `repository.py` 按领域拆分为 `ledger_repo.py`、`config_watchlist_repo.py`、`chat_repo.py`；将 `rest_routes.py` 拆分为 `routes/{trading,market,backtest,settings,optimizer,agent}.py`；将 `trading_engine.py` 拆分为 `command_router.py`、`position_monitor.py`、`strategy_scanner.py`。

#### `[P3-02]` `.venv` 残留旧依赖且缺失可选依赖 `optuna`；`RedisBus` 每指令重建 PubSub；`market_ws` 忽略 `SUBSCRIBE` 报错帧
- **精准定位**：[backend/pyproject.toml:21-23](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/pyproject.toml#L21-L23)；[redis_bus.py:216](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/bus/redis_bus.py#L216)；[market_ws.py:180-185,258](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/streams/market_ws.py#L180-L185)；[docker-compose.yml:7](file:///e:/Workspace/Github/Auto-Trading-Bot/docker-compose.yml#L7)
- **实证与触发路径**：`.venv` 仍残留 `Flask 3.1.3`、`Jinja2 3.1.6`、`Werkzeug 3.1.9`、`ccxt 4.5.98`、`requests 2.34.2`，而优化器依赖的 `optuna` 未安装（全部优化实际退化为拉丁超立方采样）；`market_ws.py:258` 忽略含 `"error"` 的订阅失败回执且已提前乐观更新 `active_streams`；`docker-compose.yml` 仍配置 `--maxmemory 128mb --maxmemory-policy noeviction` 且 `bot:snap:*` 无 TTL。
- **可直接落地的修复方案**：重建洁净 `.venv` 并安装 `.[optimize,dev]`；`market_ws` 捕获 `{"error": ...}` 响应并触发重连同步订阅集；`RedisBus.send_command` 复用单连接多路复用 `pubsub`；`RedisBus` 快照键加 TTL 并将 Redis 内存策略调整为 `volatile-lru`（仅淘汰带 TTL 的回复/快照键，不淘汰 Stream）。

---

## 3. 历史审计（`BACKEND_GLOBAL_AUDIT.md`）回归核查表

| 历史编号 | 历史问题摘要 | 当前状态 | 核查证据与遗留/回归说明 |
| :---: | --- | :---: | --- |
| **P0-01** | `BinanceBroker` 市价单缺 `RESULT`、跳过硬止损、私有流忽略成交 | **部分修复** | [binance_broker.py:345,406](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L345) 已补 `RESULT` 与 3×300ms 轮询；但**实盘 `LIMIT` 单成交仍无保护单、市价部分成交漏保护与漏账**（见本报告 `[P0-03]`）。 |
| **P0-02** | `PLACE_ORDER` 绕过 Kill Switch/并发上限/`_entry_lock` | **基本关闭** | [trading_engine.py:1609-1645,1178](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L1609-L1645) 已闭环手动与 S1/S2 锁；余留模拟挂单撮合绕过单日熔断/并发上限及 `reduceOnly` 受单笔限额误拦（见 `[P1-03]`、`[P1-05]`）。 |
| **P0-03** | 风控状态未按 `mode` 隔离 + 0 净值毛刺误触发全平 | **部分修复（0 净值仍存 P0）** | `risk_state:{mode}` 分键与实盘冷启动已修；但 `_zero_equity_strikes` **被 5s 缓存击穿**，单次毛刺 2 秒仍触发 Kill Switch（见 `[P0-02]`）。 |
| **P0-04** | `BUS_BACKEND=memory` 未挂载引擎、`InMemoryBus` 超时空消息 | **已关闭** | [gateway/app.py:55-76](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/gateway/app.py#L55-L76)、[launcher.py:84](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/launcher.py#L84)、[memory_bus.py:98](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/bus/memory_bus.py#L98) 实测通过（见 Smoke 1）。 |
| **P0-05** | 自选标签/分组冲突打挂 `pytest`、重启清元数据 | **业务已修 / 单测回归** | `flatten_watchlist_groups` 保留元数据已修；但 `_load_cfg(request)` 签名变动致 3 条单测失败（见 `[P1-09]`）。 |
| **P0-06** | `PaperBroker` `reduce_only` 失幂等、`takeProfit` 失效、不校 `side` | **部分修复** | 幂等、`close_position` `side` 校验与 `takeProfit` 已闭环；但 `place_order(reduce_only=True)` 仍忽略错误方向与 `LIMIT` 类型（见 `[P1-05]`）。 |
| **P0-07** | `ws_hub` 串行发送阻塞、订阅 `kline` 同步阻塞 3s | **部分修复（引入新 P0）** | 每客户端独立队列、2s 超时与异步通知已落地；但 `_enqueue_client` 满队列时**反把 `droppable=False` 关键消息直接丢弃**（见 `[P0-05]`）。 |
| **P0-08** | `RedisBus` 执行过期指令、不回收 PEL | **已关闭** | [bus/base.py:55](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/bus/base.py#L55)、[redis_bus.py:287,322](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/bus/redis_bus.py#L287) 已落地 TTL 过期拦截与启动 `XAUTOCLAIM`。 |
| **P0-09** | 缺止损方向/正则校验、`LIMIT` 缺 `price` 变市价、`UPDATE_TP_SL` 失效 | **基本关闭** | [schemas.py:194-213](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/config/schemas.py#L194-L213)、[binance_broker.py:648-755](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/binance_broker.py#L648-L755) 已修复；余留开仓仅设 `tp_price` 时漏挂交易所 TP 单（见 `[P0-03]`）。 |
| **P0-10** | `core/` 与账本全 `float`/`REAL`、`PaperBroker` 缺步进/强平 | **部分修复** | `core/risk.py` 已迁 `Decimal`，`PaperBroker` 已补强平与缓存步进；但账本 6 表仍 `REAL`、`core/backtest.py` 仍 `float`（见 `[P2-03]`）。 |
| **P1-01** | `BinanceBroker` 时钟/429/重试 ID/旧 TP/Algo 展示、对账器 3 漏洞 | **部分修复** | 大部分已落地；但固定 `clientAlgoId` 超时未反查（`[P0-04]`）、`start()` 漏传 `on_position_disappeared` 回调与对账不校止损量（`[P1-03]`）。 |
| **P1-02** | 私有流忽略自有限价成交、外部平仓账本与冷却失真、加仓覆盖 | **部分修复** | 外部止损冷却与加仓加权均价已修；自有限价成交仍无保护单且多笔部分成交丢量（见 `[P0-03]`）。 |
| **P1-03** | SQLite 无多表事务、无 `mode` 隔离、`RESET_PAPER` 误删实盘 | **已关闭** | [repository.py:118-165,1360](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L118-L165) 可重入 `BEGIN IMMEDIATE` 事务与全表 `mode` 隔离已落地并通过测试。 |
| **P1-04** | `BinanceRateLimiter` 跨分钟不重置、418 放行、90% 惊群 | **已关闭** | [rate_limiter.py:55-82](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/rate_limiter.py#L55-L82) 全部修复并通过单测。 |
| **P1-05** | `MarketDataStore` 进程内锁、中间断档、`sync_derivatives` 只查 OI | **基本关闭** | [market_store.py:139-290,564](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/market_store.py#L139-L290) 已实现跨进程文件锁、中间断档检测与三序列独立同步（余留 Windows 读无锁极窄竞态，见 `[P2-02]`）。 |
| **P1-06** | 回测 Benchmark 错位、S1 吞起期/缺资费/强平、`asyncMode`/停机 | **部分修复（引入新崩溃）** | Benchmark 首点、S1 资费/强平、异步停机已修；但 `enableDrawdownGuard=False` 必崩（`[P0-09]`）、`eval_start_ts` 未透传、`asyncMode` 丢异常（`[P1-08]`）。 |
| **P1-07** | 配置脱敏、`HTTP_PROXY`、环境变量优先级、网关 REST、切 `LIVE` | **部分修复（引入新 P0 绕过）** | 脱敏、`HTTP_PROXY` 与网关 REST 热更已修；但 `config.mode="LIVE"` 彻底绕过实盘守卫（`[P0-01]`），`.env` 反向压过 `os.environ`（`[P0-08]`）。 |
| **P1-08** | 公开流切币断连、`HealthMonitor` 首跳阻塞、无首包不告警 | **已关闭** | [market_ws.py:166-191](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/streams/market_ws.py#L166-L191) 改帧级 `SUBSCRIBE/UNSUBSCRIBE`；[health_monitor.py:42-95](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/health_monitor.py#L42-L95) 拆分独立时间同步协程。 |
| **P1-09** | 模拟资费翻页竞态、模拟限价双写单、不冻结保证金 | **已关闭** | [trading_engine.py:921-941](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/engine/trading_engine.py#L921-L941)、[paper_broker.py:265-305,434](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/execution/paper_broker.py#L265-L305) 已闭环并通过单测。 |
| **P1-10** | S2 OI 缺连续性校验、`_scan_s2_pool` 吞异常、移损忽略 `prot.ok` | **基本关闭** | 实盘引擎 3 项全修；余留 `simulate_s2_backtest` 未传衍生品时间戳（见 `[P1-08]`）。 |
| **P1-11** | S2 历史策略名、422/404 错体、`fills` 方向筛选、`"1d"`、`response_model` | **部分修复** | 旧契约已修；但 422 错体结构与前端 `http.ts` 冲突，且新增 14 个优化器/Agent 路由全无 Pydantic 校验（见 `[P1-07]`）。 |
| **P1-12** | 静态门禁全红（mypy 4 / ruff 44）与测试盲区 | **仍存在且恶化** | `mypy` 升至 **14 错**，`pytest` 升至 **5 失败**，`ruff` 仍 **40 错**（见 `[P1-09]`）。 |
| **P1-13** | 通知器 `webhook_override`/Telegram、`UserDataWS` JSON/续期/限频 | **基本关闭** | 已基本修复；仅 `TradingEngine.start()` 漏传 `rate_limiter`（见 `[P1-03]`）。 |
| **P2-01** | 超大单体文件耦合 | **恶化** | `repository.py` 膨胀至 2,148 行、`trading_engine.py` 1,889 行、`rest_routes.py` 1,139 行（见 `[P3-01]`）。 |
| **P2-02** | `launcher` 守护脆弱、`RedisBus` 启动重试、`InMemoryBus` 队列无界 | **部分修复** | `launcher` 重启清零与独立拉起网关已修，`RedisBus.connect` 已加 5 次重试；`InMemoryBus` 混用单队列有驱逐风险（`[P0-05]`）。 |
| **P2-03** | SQLite 复合索引与冷热清理 | **已关闭** | [repository.py:557-623,1375](file:///e:/Workspace/Github/Auto-Trading-Bot/backend/src/binance_bot/data/repository.py#L557-L623) 已补齐复合索引与 30 天清理/7 天按小时降采样。 |
| **P2-04** | 结构化日志脱敏 | **部分修复** | 已加 `redact_secrets_processor`，但漏脱多种凭据且排在 `format_exc_info` 之前（见 `[P2-01]`）。 |
| **P2-05** | `.venv` 残留旧依赖、`pyproject.toml` 规则固化 | **仍存在** | `.venv` 仍残留 `Flask`/`ccxt`/`requests`，缺 `optuna`（见 `[P3-02]`）。 |
| **P2-06** | `_fmt_ts` 时区、`1M` 分页、`tmp_path` 清理 | **已关闭** | 均已修复。 |

---

## 4. 修复执行路线图

### Wave 1：实盘资金安全与阻断级缺陷清零（上线硬前提）
- **覆盖编号**：`P0-01`、`P0-02`、`P0-03`、`P0-04`、`P0-05`、`P0-07`、`P0-08`、`P1-03`、`P1-05`
- **改动影响面**：
  - `gateway/rest_routes.py`（统一 `target_mode` 拦截 `config.mode="LIVE"` 绕过）；
  - `config/settings.py`（恢复 `os.environ > .env` 优先级与 `BOT_DATA_DIR` 环境文件隔离）；
  - `execution/binance_broker.py` + `engine/trading_engine.py` + `engine/reconciler.py` + `data/repository.py`（`orders` 持久化 `sl_price`/`tp_price`/`signal_price`，修复 `LIMIT` 成交与 `MARKET` 部分成交保护单闭环，按 `trade_id` 唯一索引幂等记账；`set_protection_orders` 重试前反查 `openAlgoOrders`；0 净值毛刺强制 `force=True` 二次校验防缓存击穿；`_reinit_runtime` 重建 `drift_monitor`；`start()` 先加载 SQLite 配置再建 Broker 并补齐回调与限频器；拆出 S1 持仓移损循环；`reconciler` 校验止损单数量）；
  - `execution/paper_broker.py`（`reduce_only` 校验方向与限价类型；限价撮合受单日熔断与最大持仓数约束）；
  - `gateway/ws_hub.py` + `bus/memory_bus.py`（拆分高优队列与可丢行情队列，杜绝满队列丢弃 `RISK_ALERT`/`ACCOUNT_UPDATE`/`PONG`）。
- **回归验证用例**：
  1. 新增 `test_settings_config_mode_live_blocked_without_confirm_and_empty_pos`；
  2. 新增 `test_zero_equity_single_cached_glitch_does_not_trigger_kill_switch`；
  3. 新增 `test_binance_limit_fill_and_partial_market_fill_attach_full_protection`；
  4. 新增 `test_binance_protection_retry_rechecks_open_algo_before_emergency_close`；
  5. 新增 `test_ws_hub_never_drops_risk_alert_when_market_queue_full`；
  6. 新增 `test_reinit_runtime_rescopes_drift_monitor_and_leverage`。

### Wave 2：防过拟合优化器、退化监控、AI Agent、契约与 CI 门禁全绿
- **覆盖编号**：`P0-06`、`P0-09`、`P1-01`、`P1-02`、`P1-04`、`P1-06`、`P1-07`、`P1-08`、`P1-09`
- **改动影响面**：
  - `optimizer/vault.py` + `optimizer/ledger.py` + `optimizer/orchestrator.py` + `optimizer/portfolio_sim.py`（对称最大重叠率、`unseal_holdout` 先原子置 `UNSEALING` 再仿真、DEV/HOLDOUT 与 WFA 左闭右开零重叠、原始曲线算夏普/回撤再下采样、同步 DuckDB 读盘迁入 `asyncio.to_thread`、修复邻域效用不对称）；
  - `engine/drift_monitor.py` + `optimizer/profiles.py`（`signal_price` 真滑点、动态账户净值基数、`resetAtTs` 游标、单 `ACTIVE` 包原子互斥、`ACTIVATE_PROFILE` 严禁吞篡改异常）；
  - `core/backtest.py` + `gateway/backtest_worker.py`（补 `daily_breaker_active` 初值、透传 `eval_start_ts`、补 S2 回测衍生品时间戳、`asyncMode` 错误广播）；
  - `optimizer/chat_agent.py` + `optimizer/ai_advisor.py` + `gateway/rest_routes.py` + `gateway/app.py`（增量 UTF-8 解码、全线接入 `effective_proxy`、白名单限制 `context`、为全部 `/optimizer/**` 与 `/agent/**` 补 Pydantic Schema 与 `response_model`、对齐 422 错体与 `RISK_ALERT.level` 枚举、`old_rest` 延迟关闭）；
  - `backend/tests/**` 与全部 `mypy`/`ruff` 报错点清零。
- **回归验证用例**：
  1. `ruff check .` 退出码 `0`、`mypy src/binance_bot` 退出码 `0`、`pytest -vv` 全绿；
  2. 新增 `test_holdout_overlap_symmetric_blocks_6m_to_24m_reuse` 与 `test_unseal_holdout_concurrent_atomic`；
  3. 新增 `test_wfa_sharpe_consistent_without_downsample_inflation`；
  4. 新增 `test_drift_monitor_real_slippage_dynamic_equity_and_reset_watermark`；
  5. 新增 `test_backtest_drawdown_guard_disabled_and_sse_utf8_multibyte_stream`。

### Wave 3：精度统一、安全加固、可观测性与架构拆解
- **覆盖编号**：`P2-01`–`P2-05`、`P3-01`–`P3-02`
- **改动影响面**：
  - `logging_setup.py`（脱敏处理器后置至 `format_exc_info` 之后并补全 Bearer/Token 正则）；
  - `data/repository.py`（`get_records_summary` 30 天索引裁剪、按需迁移账本精度列与拆分子仓库）；
  - `data/market_store.py`（Windows `os.replace` 退避优化与 `BadZipFile` 单日容错）；
  - `gateway/rest_routes.py` & `engine/trading_engine.py`（按领域模块化拆分、`optLlmBaseUrl` 协议校验与非回环绑定告警）；
  - `streams/market_ws.py` & `bus/redis_bus.py` & `docker-compose.yml`（处理 WS 订阅错误帧、复用回复 PubSub、调整 Redis 淘汰策略与快照 TTL、重建洁净 `.venv` 并安装 `optuna`）。
- **回归验证用例**：7×24 隔离混沌冒烟（并发回测 + 满载慢 WS 客户端 + 频繁切币 + 网关重启引擎不中断 + 日志敏感词零泄露扫描）。

Killed task Execute isolated PoC and smoke suite 2
Listed 0 tasks

已清理超时的隔离复现任务，当前无任何残留后台任务或子进程，审计报告结论不变。