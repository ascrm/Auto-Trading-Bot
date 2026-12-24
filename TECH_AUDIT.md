# 全栈架构与性能技术审计报告（TECH_AUDIT）

> **审计基准规格**：`docs/前端方案.md`（`FRONTEND_SPEC`）、`docs/后端方案.md`（`BACKEND_SPEC`）  
> **审计范围**：`frontend/`、`backend/`、根目录配置与文档（零代码修改，纯实测 + 源码逐行审计）  
> **审计结论**：**未通过发布门禁**。前端生产构建直接失败，后端三大质量门禁（`ruff` / `mypy` / `pytest`）全部失败；实盘执行层、断线保护锁、并发风控护栏与进程停机清理均存在 P0 级硬伤。

---

## 客观门禁总览

| 维度 | 门禁命令 | 实际退出码 | 结论 | 关键实测事实 |
| --- | --- | --- | --- | --- |
| 前端类型检查 | `npx tsc --noEmit`（`frontend/`） | `0` | **假绿（无效门禁）** | `frontend/tsconfig.json:2` 为 `"files": []`，裸跑 `tsc --noEmit` 实际扫描 0 文件；拆跑 `tsc -p tsconfig.app.json --noEmit` 通过（exit 0），但 `tsc -p tsconfig.node.json --noEmit` **失败（exit 2）** |
| 前端生产构建 | `npm run build`（`frontend/`） | `2` | **FAIL** | `tsc -b` 报 `vite.config.ts(1,18) TS2307` 与 `vite.config.ts(9,25) TS2304`，缺少 `@types/node` |
| 后端静态检查 | `ruff check .`（`backend/`） | `1` | **FAIL** | 72 处告警（含 1 处 `S110` 裸 `except Exception: pass`、22 处 `BLE001`、1 处 `PLR0124`） |
| 后端类型检查 | `mypy src/binance_bot`（`backend/`） | `1` | **FAIL** | 5 个文件共 27 处报错（含 2 处实际运行时/契约隐患） |
| 后端单元测试 | `pytest -v`（`backend/`） | `1` | **FAIL** | `1 failed, 9 passed`：`test_s2b_trailing_requires_partial_close` 断言失败 |

---

## 一、客观门禁实测记录（真实终端输出）

### 1.1 前端：`npx tsc --noEmit` 与 `npm run build`

执行目录：`e:\Workspace\Github\Auto-Trading-Bot\frontend`

```text
=== tsc --noEmit ===
EXIT_TSC=0
=== npm run build ===

> quant-trading-terminal-frontend@1.0.0 build
> tsc -b && vite build

vite.config.ts(1,18): error TS2307: Cannot find module 'node:path' or its corresponding type declarations.
vite.config.ts(9,25): error TS2304: Cannot find name '__dirname'.
EXIT_BUILD=2
```

补充复核拆分配置（证实 `tsc --noEmit` 假绿原因）：

```text
=== tsc -p tsconfig.app.json --noEmit ===
EXIT_APP_TSC=0
=== tsc -p tsconfig.node.json --noEmit ===
vite.config.ts(1,18): error TS2307: Cannot find module 'node:path' or its corresponding type declarations.
vite.config.ts(9,25): error TS2304: Cannot find name '__dirname'.
EXIT_NODE_TSC=2
```

### 1.2 后端：`ruff check .`

执行目录：`e:\Workspace\Github\Auto-Trading-Bot\backend`（`.venv\Scripts\ruff.exe`）

```text
=== ruff check . --statistics ===
22	BLE001 	[ ] catch-exception-or-base-exception
20	FURB157	[*] verbose-decimal-constructor
 8	PLR1730	[*] if-stmt-min-max
 5	UP041  	[*] timeout-error-alias
 4	I001   	[*] unsorted-imports
 3	UP017  	[*] datetime-timezone-utc
 3	TRY004 	[ ] type-check-without-type-error
 2	SIM102 	[ ] collapsible-if
 2	SIM114 	[*] if-with-identical-branches
 1	PLR0124	[ ] comparison-with-itself
 1	PYI063 	[ ] pep484-style-positional-only-parameter
 1	S110   	[ ] try-except-pass
Found 72 errors.
[*] 42 fixable with `--fix` (1 unsafe fix available with `--fix --unsafe-fixes`).
EXIT_RUFF=1
```

高危条目原文摘录（完整 72 条中涉及静默吞异常、宽泛捕获与自比较的关键项）：

```text
src\binance_bot\execution\binance_rest.py:32:8: PLR0124 Name compared with itself, consider replacing `num != num`
src\binance_bot\gateway\backtest_worker.py:37:12: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\rest_routes.py:357:5: S110 `try`-`except`-`pass` detected, consider logging the exception
src\binance_bot\gateway\rest_routes.py:357:12: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\ws_hub.py:60:20: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\ws_hub.py:68:16: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\ws_hub.py:96:24: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\ws_hub.py:131:28: BLE001 Do not catch blind exception: `Exception`
src\binance_bot\gateway\ws_hub.py:193:16: BLE001 Do not catch blind exception: `Exception`
```

### 1.3 后端：`mypy src/binance_bot`

执行目录：`e:\Workspace\Github\Auto-Trading-Bot\backend`（`.venv\Scripts\mypy.exe`）

```text
In E:\Workspace\Github\Auto-Trading-Bot\.venv\Lib\site-packages\__editable__.binance_ema_bot-0.1.0.pth: E:\Workspace\Github\Auto-Trading-Bot\src does not exist; skipping sys.path append
src\binance_bot\core\strategy.py:123: error: Argument 1 to "sum" has incompatible type "list[float | None]"; expected "Iterable[bool]"  [arg-type]
src\binance_bot\bus\redis_bus.py:139: error: Invalid index type "bytes | str" for "dict[str, dict[str, Any]]"; expected type "str"  [index]
src\binance_bot\bus\redis_bus.py:170: error: Argument 2 to "_parse_reply" of "RedisBus" has incompatible type "bytes | str"; expected "str"  [arg-type]
src\binance_bot\bus\redis_bus.py:182: error: Argument 2 to "_parse_reply" of "RedisBus" has incompatible type "bytes | str"; expected "str"  [arg-type]
src\binance_bot\bus\redis_bus.py:226: error: Unpacking a string is disallowed  [str-unpack]
src\binance_bot\bus\redis_bus.py:227: error: Unpacking a string is disallowed  [str-unpack]
src\binance_bot\bus\redis_bus.py:227: error: Item "int" of "Any | int | str" has no attribute "__iter__" (not iterable)  [union-attr]
src\binance_bot\bus\redis_bus.py:228: error: Item "str" of "Any | str" has no attribute "get"  [union-attr]
src\binance_bot\bus\redis_bus.py:229: error: Item "str" of "Any | str" has no attribute "get"  [union-attr]
src\binance_bot\bus\redis_bus.py:230: error: Item "str" of "Any | str" has no attribute "get"  [union-attr]
src\binance_bot\bus\redis_bus.py:231: error: Item "str" of "Any | str" has no attribute "get"  [union-attr]
src\binance_bot\data\market_store.py:232: error: Unsupported operand types for + ("None" and "int")  [operator]
src\binance_bot\data\market_store.py:232: note: Left operand is of type "int | None"
src\binance_bot\data\market_store.py:233: error: Argument 2 to "fetch_derivatives_range" of "BinanceRestClient" has incompatible type "int | None"; expected "int"  [arg-type]
src\binance_bot\engine\trading_engine.py:452: error: Argument "on_alert" to "PositionReconciler" has incompatible type "Callable[[str, str, str], Coroutine[Any, Any, bool]]"; expected "Callable[[str, str, str], Awaitable[None]] | None"  [arg-type]
src\binance_bot\engine\trading_engine.py:452: error: Incompatible return value type (got "Coroutine[Any, Any, bool]", expected "Awaitable[None]")  [return-value]
src\binance_bot\engine\trading_engine.py:477: error: Argument "on_alert" to "HealthMonitor" has incompatible type "Callable[[str, str, str], Coroutine[Any, Any, bool]]"; expected "Callable[[str, str, str], Awaitable[None]] | None"  [arg-type]
src\binance_bot\engine\trading_engine.py:477: error: Incompatible return value type (got "Coroutine[Any, Any, bool]", expected "Awaitable[None]")  [return-value]
src\binance_bot\engine\trading_engine.py:734: error: Incompatible types in assignment (expression has type "tuple[str, list[dict[str, Any]]] | BaseException", variable has type "dict[str, str]")  [assignment]
src\binance_bot\engine\trading_engine.py:739: error: Argument 1 to "_closed_bar_idx" of "TradingEngine" has incompatible type "str"; expected "list[dict[str, Any]]"  [arg-type]
src\binance_bot\engine\trading_engine.py:745: error: Invalid index type "str" for "str"; expected type "SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]"  [index]
src\binance_bot\engine\trading_engine.py:747: error: Invalid index type "str" for "str"; expected type "SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]"  [index]
src\binance_bot\engine\trading_engine.py:748: error: Invalid index type "str" for "str"; expected type "SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]"  [index]
src\binance_bot\engine\trading_engine.py:749: error: Argument 2 to "evaluate_s1_trailing_sl" has incompatible type "str"; expected "list[dict[Any, Any]]"  [arg-type]
src\binance_bot\engine\trading_engine.py:760: error: Argument 2 to "evaluate_s1_entry" has incompatible type "str"; expected "list[dict[Any, Any]]"  [arg-type]
src\binance_bot\engine\trading_engine.py:1129: error: Incompatible types in assignment (expression has type "dict[str, Any]", variable has type "ExecutionResult")  [assignment]
src\binance_bot\engine\trading_engine.py:1130: error: Argument "data" to "BusReply" has incompatible type "ExecutionResult"; expected "dict[str, Any]"  [arg-type]
src\binance_bot\gateway\ws_hub.py:49: error: Incompatible types in assignment (expression has type "Task[Any] | None", variable has type "Task[Any]")  [assignment]
Found 27 errors in 5 files (checked 36 source files)
EXIT_MYPY=1
```

### 1.4 后端：`pytest -v`

执行目录：`e:\Workspace\Github\Auto-Trading-Bot\backend`（`.venv\Scripts\pytest.exe`）

```text
In E:\Workspace\Github\Auto-Trading-Bot\.venv\Lib\site-packages\__editable__.binance_ema_bot-0.1.0.pth: E:\Workspace\Github\Auto-Trading-Bot\src does not exist; skipping sys.path append
E:\Workspace\Github\Auto-Trading-Bot\.venv\Lib\site-packages\pytest_asyncio\plugin.py:306: PytestDeprecationWarning: The configuration option "asyncio_default_fixture_loop_scope" is unset.
============================= test session starts =============================
platform win32 -- Python 3.15.3, pytest-9.2.0, pluggy-1.7.0 -- E:\Workspace\Github\Auto-Trading-Bot\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: E:\Workspace\Github\Auto-Trading-Bot\backend
configfile: pyproject.toml
testpaths: tests
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 10 items

tests/test_backend_integration.py::test_decimal_step_and_tick_rounding PASSED [ 10%]
tests/test_backend_integration.py::test_paper_broker_idempotency_and_kill_switch_close PASSED [ 20%]
tests/test_backend_integration.py::test_binance_broker_emergency_close_when_sl_fails PASSED [ 30%]
tests/test_backend_integration.py::test_bus_command_reply_format PASSED  [ 40%]
tests/test_core_regression.py::test_core_indicators_alignment PASSED     [ 50%]
tests/test_core_regression.py::test_position_sizing_accounts_for_fee_and_cap PASSED [ 60%]
tests/test_core_regression.py::test_funding_rate_and_concurrency_guards PASSED [ 70%]
tests/test_core_regression.py::test_drawdown_breakers PASSED             [ 80%]
tests/test_core_regression.py::test_s2b_trailing_requires_partial_close FAILED [ 90%]
tests/test_core_regression.py::test_s1_entry_and_backtest_deterministic PASSED [100%]

================================== FAILURES ===================================
__________________ test_s2b_trailing_requires_partial_close ___________________

    def test_s2b_trailing_requires_partial_close() -> None:
        pos = {
            "strategy": "s2b_exhaustion_short",
            "side": "SHORT",
            "entry_price": 100.0,
            "stop_loss": 104.0,
            "init_stop_loss": 104.0,
            "trough_price": 93.0,
            "trailing_activation": 94.0,
            "trailing_callback_pct": 2.5,
            "trailing_activated": False,
            "partial_closed": False,
            "opened_at_ms": 1_700_000_000_000,
        }
        dec = evaluate_position_exit(pos, 96.0, 1_700_000_060_000, bar_high=96.5, bar_low=92.5)
>       assert dec.action == "PARTIAL_CLOSE_50"
E       AssertionError: assert 'NONE' == 'PARTIAL_CLOSE_50'
E         
E         - PARTIAL_CLOSE_50
E         + NONE

tests\test_core_regression.py:141: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_core_regression.py::test_s2b_trailing_requires_partial_close
========================= 1 failed, 9 passed in 1.02s =========================
EXIT_PYTEST=1
```

---

## 二、分级问题总清单（P0 / P1 / P2）

### 【P0】必然报错、资金/风控失效、构建阻断或资源泄漏

#### P0-01｜前端生产构建必然失败，且 `tsc --noEmit` 为假绿门禁
- **证据**：`frontend/vite.config.ts:1`、`frontend/vite.config.ts:9`、`frontend/package.json:37-49`、`frontend/tsconfig.json:1-7`
- **问题详情**：
  1. `vite.config.ts` 引入了 `node:path` 并使用 `__dirname`，但 `frontend/package.json` 的 `devDependencies` 未安装 `@types/node`，导致 `npm run build`（`tsc -b && vite build`）必然在类型构建阶段退出（exit 2），无法产出构建产物。
  2. `frontend/tsconfig.json` 采用 solution 风格（`"files": []` + `"references"`），直接执行 `npm run typecheck`（`tsc --noEmit`）实际检查 **0 个文件**，制造“零报错”假象，掩盖了 `tsconfig.node.json` 报错。

#### P0-02｜后端回归单元测试必挂，CI 门禁未通过
- **证据**：`backend/tests/test_core_regression.py:125-141`、`backend/src/binance_bot/core/strategy.py:631`
- **问题详情**：用例 `test_s2b_trailing_requires_partial_close` 设置 `entry_price=100.0`、`init_stop_loss=104.0`（`init_r=4.0`，2R 目标价为 `92.0`），却传入 `bar_low=92.5`（仅盈利 `7.5 < 8.0`），断言 `PARTIAL_CLOSE_50` 必然失败。该失败直接说明交付前未执行（或无视了）`pytest` 门禁。

#### P0-03｜`TESTNET` / `LIVE` 实盘执行链路存在 6 处致命缺陷（策略出场全失效、绕过限频、幂等崩溃、漏撤保护单、账本空白）
- **证据**：
  - `backend/src/binance_bot/execution/binance_broker.py:509-568`
  - `backend/src/binance_bot/engine/trading_engine.py:424-430, 547, 623-656, 751`
  - `backend/src/binance_bot/execution/rate_limiter.py:61-62`
  - `backend/src/binance_bot/execution/binance_broker.py:226-241, 327, 437-449`
- **问题详情**：
  1. **实盘所有策略软防线出场逻辑完全失效**：`BinanceBroker.fetch_account_snapshot()`（`binance_broker.py:551, 564`）将所有持仓硬编码为 `"strategy": "live"`、`"stop_loss": 0.0`、`"init_stop_loss": 0.0`，丢弃了 `peak_price`、`trough_price`、`trailing_activation`、`trailing_activated`、`partial_closed`、`peak_oi`；而 `trading_engine.py:623` 仅对 `("s1_donchian", "s2a_squeeze_long", "s2b_exhaustion_short", "manual")` 调用 `evaluate_position_exit`，且第 649/653/655 行仅对 `PaperBroker` 持久化状态更新。结果：**实盘下 S1 移损、2A 追踪止盈/OI 撤退/时间止损、2B 2R 分批止盈/保本/追踪止盈全部形同虚设**。
  2. **每秒高频私有 REST 且彻底绕过限频器**：`_monitor_loop` 每 1 秒执行一次 `_monitor_once`（`trading_engine.py:547, 689`），`BinanceBroker.fetch_account_snapshot` 每次并发/串行打 3 个私有接口（`/fapi/v2/account` 权重 5 + `/fapi/v2/positionRisk` 权重 5 + `/fapi/v1/openOrders` 权重 1 = **11 权重/秒 = 660 权重/分**），全部标记 `priority="high"`；而 `rate_limiter.py:61` 对 `priority == "high"` 直接 `return`，完全不检查令牌桶、不检查 75%/90% 权重阈值、甚至**不检查 418 IP 封禁状态**。
  3. **实盘幂等下单重试必然崩溃**：`BinanceBroker.place_order`（`binance_broker.py:226`）在写入 `orders` 表前未检查 `get_order_by_client_id`，同一 `clientOrderId` 重试直接触发 SQLite `UNIQUE constraint failed: orders.client_order_id`。
  4. **实盘移损堆积重复止损单、Kill Switch 漏撤孤儿保护单**：`set_protection_orders` 虽接收 `old_stop_order_id`（`binance_broker.py:327`），但 `trading_engine.py:642, 751` 从未记录也从未传入旧 `algoId`，每次移损都叠加新止损单；`BinanceBroker.cancel_all_orders(None)`（`binance_broker.py:437-449`）只查普通 `openOrders` 来收集 `targets`，当仓位仅有 Algo `STOP_MARKET` 单而无普通限价单时，**Kill Switch 调用 `cancel_all_orders(None)` 会彻底漏撤全部 Algo 条件单**。
  5. **实盘账本与今日盈亏永久为空**：`BinanceBroker.place_order` 与 `_on_user_event`（`trading_engine.py:424-430`）从未写入 `fills`、`closed_pnl`、`funding_fees` 表，导致 `/records` 与 `balance.todayPnl` 在实盘/测试网模式下永远为 0/空。

#### P0-04｜引擎崩溃、Redis 断开或币安行情断流时，前端断线保护锁完全失灵，且「反手」按钮永不锁定
- **证据**：
  - `backend/src/binance_bot/gateway/ws_hub.py:174-182`
  - `frontend/src/services/wsClient.ts:185-196, 218-221`
  - `frontend/src/components/layout/AppShell.tsx:73-84, 127`
  - `frontend/src/pages/TerminalPage.tsx:148-153, 206, 348-360`
- **问题详情**：
  1. **心跳假活穿透**：当交易引擎崩溃、Redis 断连或币安行情 WS 断流时，浏览器到 FastAPI 网关的 `/ws` 连接仍存活。`ws_hub.py:174` 收到客户端 `PING` 后**无条件回 `PONG`**，不校验引擎心跳与上游行情状态；`wsClient.ts:218` 收到 `PONG` 后每 5 秒重置 `lastMessageTs` 并将 `wsStatus` 强制写回 `"CONNECTED"`。
  2. **健康探针与风控告警脱节**：`AppShell.tsx:81-84` 每 15 秒轮询 `/api/v1/system/health` 仅存入 `health` 状态，**`AppShell.tsx:127`（`isDegraded`）与 `TerminalPage.tsx:206`（`isLocked`）完全不读取 `health.status` / `health.engineAlive`**；后端发出的 `RISK_ALERT`（`MARKET_STALE` / `WS_DISCONNECTED`）在 `AppShell.tsx:73` 也只弹 Toast，不锁定下单。结果：上游已彻底失联，顶栏仍显示绿灯 `WS 12ms`，用户可盲目下单。
  3. **反手开仓未受断线锁约束**：`TerminalPage.tsx:148-153, 348-360` 中「反手」操作会先平仓再**市价开立反向新仓**，但按钮既未传 `disabled={isLocked}`，确认执行中也未校验 `isLocked`。

#### P0-05｜Redis 断线或重启导致网关健康检查 500、WS 客户端被踢下线、引擎指令消费永久死循环
- **证据**：
  - `backend/src/binance_bot/bus/redis_bus.py:52, 119-125, 216-265`
  - `backend/src/binance_bot/gateway/rest_routes.py:59, 102`
  - `backend/src/binance_bot/gateway/ws_hub.py:110`
- **问题详情**：
  1. `RedisBus.get_snapshot()`（`redis_bus.py:119`）未兜底 `RedisError`。Redis 一旦断开，`GET /api/v1/system/health`（`rest_routes.py:59`）与 `GET /api/v1/trading/snapshot`（`rest_routes.py:102`）直接抛未捕获异常返回 HTTP 500 `INTERNAL_ERROR`，而非按契约返回 `DISCONNECTED`；`ws_hub.py:110` 在新连接订阅 `account` 时直接抛异常断开前端 WS。
  2. `RedisBus.connect()` 仅在启动时调用一次 `xgroup_create(CMD_STREAM, CMD_GROUP, ...)`（`redis_bus.py:52`）。若 Redis 重启后数据丢失或因 `maxmemory-policy allkeys-lru`（见 `docker-compose.yml:7`！）将 `bot:cmd:stream` 淘汰，引擎 `consume_commands`（`redis_bus.py:216`）将**永久陷入 `NOGROUP` 报错重试死循环**，前端所有下单/平仓/熔断指令全部 504 超时。
  3. `docker-compose.yml:7` 使用 `allkeys-lru` 淘汰策略，还会随机驱逐 `bot:snap:account`、`bot:snap:health` 与 `bot:cmd:stream` 关键键。

#### P0-06｜策略二并发扫池存在竞态漏洞，多信号同 Bar 触发时直接突破 3 仓并发上限与保证金风控
- **证据**：`backend/src/binance_bot/engine/trading_engine.py:839-966`
- **问题详情**：`_scan_s2_pool` 通过 `await asyncio.gather(*[_check_candidate(s) for s in candidates])`（第 965 行）并发扫描 30 个候选合约。所有协程共享同一份外层 `snap` 与 `pos_map`（第 839-840 行）；当多个币种在同一 15m 收盘同时满足 2A/2B 条件时，在 `await self.broker.place_order(...)`（第 956 行）挂起期间，其他协程仍读到旧的 `len(pos_map) < 3` 与未扣减的 `available_balance`，导致**并发超额开仓突破 `max_concurrent_positions=3` 与保证金上限**。

#### P0-07｜设置页“留空保留原值”实际清空密钥、后端裸 `except Exception: pass` 吞错、运行中引擎无法热切模式/密钥/代理
- **证据**：
  - `frontend/src/pages/SettingsPage.tsx:139, 327-332, 365`
  - `backend/src/binance_bot/gateway/rest_routes.py:330-359`
  - `backend/src/binance_bot/engine/trading_engine.py:1134-1153`
- **问题详情**：
  1. **误清空密钥**：`SettingsPage.tsx:139` 与各输入框 placeholder 明确告知用户“留空或未修改时保存将保留原值”，但提交时直接发送 `apiKey: values.apiKey.trim()`（`""`）。后端 `rest_routes.py:330` 仅判断 `body.apiKey is not None and not is_masked_secret(body.apiKey)`，对空字符串判定为非掩码，**直接把 `.env` 中已保存的 API Key/Secret/Webhook 覆写清空**。且保存明文新密钥后，`SettingsPage.tsx:365` 执行 `form.reset(values)`（而非使用后端返回的脱敏 `saved`），将明文密钥留在表单内存中。
  2. **违反规范的裸 `except Exception: pass`**：`rest_routes.py:357-359` 吞掉 `bus.send_command("UPDATE_SETTINGS")` 的全部异常（包括 Redis 断连、引擎拒绝、超时），仍返回 HTTP 200，前端提示“配置已保存并下发”，实质未生效。
  3. **热切换模式完全失效**：`trading_engine.py:1134-1153` 收到 `UPDATE_SETTINGS` 后仅替换 `self.config` 并更新 `PaperBroker` 参数，**既不修改 `self.mode`、`health_monitor.mode`，也不重建 `broker` / `rest` / `market_ws` / `user_data_ws` / `reconciler`**。用户在 UI 从 `PAPER` 切到 `TESTNET`/`LIVE` 或改代理后，引擎仍继续在旧模式下运行直到手工重启进程。

#### P0-08｜后端启动中途异常必泄漏资源，Windows 下 `launcher.py` 强杀跳过全部停机钩子
- **证据**：
  - `backend/src/binance_bot/engine/trading_engine.py:431-497`
  - `backend/src/binance_bot/gateway/app.py:45-62`
  - `backend/src/binance_bot/launcher.py:13-25`
  - `backend/src/binance_bot/engine/runner.py:38`
  - `backend/src/binance_bot/gateway/backtest_worker.py:303`
- **问题详情**：
  1. `TradingEngine.run_forever()`（`trading_engine.py:492-497`）将 `await self.start()` 放在 `try ... finally: await self.shutdown()` **之前**；`gateway/app.py:45-56` 将 `repo.connect()` / `bus.connect()` / `ws_hub.start()` 放在 `try: yield finally:` **之前**。只要 Redis 未起或建连异常，已打开的 `aiosqlite` 后台线程、`aiohttp.ClientSession` 与任务全部泄漏（触发 `Unclosed client session` 甚至进程挂死不退出）。
  2. `launcher.py:18` 调用 `proc.terminate()`。在 Windows 平台上，`Popen.terminate()` 等价于 Win32 `TerminateProcess`（硬杀 `SIGKILL`），`engine` 与 `gateway` 根本收不到优雅信号，**`engine.shutdown()`、`repo.close()`、`delete_listen_key()`、`ws_hub.stop()` 永远不会执行**，直接违背 `BACKEND_SPEC` 第 7.3 节要求。
  3. `runner.py:38` 在 Windows 降级信号回调中直接调用 `engine.request_stop()`（操作 `asyncio.Event.set()`），未通过 `loop.call_soon_threadsafe` 投递，存在线程/信号不安全与事件循环不唤醒风险。
  4. `backtest_worker.py:303` 使用 `self._executor.shutdown(wait=False, cancel_futures=True)`，网关停机时正在跑回测的子进程可能成为孤儿进程残留。

#### P0-09｜`KLineChart` 实时 Tick 写入无防乱序保护易抛未捕获异常，且十字光标图例存在永久陈旧闭包
- **证据**：`frontend/src/components/charts/KLineChart.tsx:89-97, 179-186, 414-440`
- **问题详情**：
  1. `KLineChart.tsx:423` 在 `eventBus.on("kline:update")` 回调中直接执行 `candleSeries.update(...)`，未校验 `t >= latestBarSec` 且未包 `try/catch`。切换交易对/周期期间（或历史 REST 与 WS 竞态、重连补包时），若收到早于当前最新柱时间戳的 Tick，Lightweight Charts v5 直接抛出 `Cannot update oldest data` 未捕获异常，阻断同一事件后续所有订阅者执行。
  2. `KLineChart.tsx:179` 在空依赖 `useEffect(..., [])` 内注册 `subscribeCrosshairMove`，内部调用的 `renderLegend` 永久闭包首次挂载时的 `symbol` 与 `interval`。用户切换至其他币种或周期后，只要鼠标划过图表，左上角 OHLCV 图例瞬间错误显示为初始的 `ETHUSDT · 1h`。

#### P0-10｜后端 `asyncio` 事件循环中混入同步阻塞 Redis/文件 IO，且原子写临时文件名存在并发覆盖竞态
- **证据**：
  - `backend/src/binance_bot/gateway/backtest_worker.py:27-38, 312, 350, 357`
  - `backend/src/binance_bot/gateway/rest_routes.py:107, 222, 258, 294, 312, 367`
  - `backend/src/binance_bot/engine/trading_engine.py:1092, 1099, 1102, 1105`
  - `backend/src/binance_bot/data/market_store.py:105`
  - `backend/src/binance_bot/config/settings.py:346, 372`
- **问题详情**：
  1. **FastAPI 网关事件循环内同步建连并发布 Redis**：`backtest_worker.py:27-38` 定义 `_publish_progress_sync`，每次调用都新建一个**同步 `redis.from_url(..., socket_timeout=2.0)` TCP 连接**并同步 `publish()`（且第 37 行裸 `except Exception: return` 吞错）。该函数不仅在子进程里高频反复建连/断连，更在网关协程 `BacktestManager.run()`（第 350、357 行）和同步路由 `cancel()`（第 312 行）中**直接于主事件循环调用**——Redis 卡顿或断开时整个网关（含全部 WS 心跳）阻塞长达 2 秒。
  2. **协程内同步磁盘读写**：`rest_routes.py` 6 处 `async def` 端点直接调用同步 `load_config()`（内部读盘甚至写默认 JSON）和 `load_env_settings()`；`trading_engine.py:1092/1099/1102/1105` 在指令处理协程里直接同步调用 `save_config()`（写盘 + `os.replace`），未放入 `asyncio.to_thread`。
  3. **固定临时文件名并发竞态**：`market_store.py:105` 统一写入固定路径 `{YYYY-MM}.parquet.tmp` 且无文件锁；两个并发 `/api/v1/market/klines` 或回测同步同时写同一月份分区时，在 Windows 下 `os.replace` 必然触发 `PermissionError` / `FileNotFoundError`（`settings.py:346, 372` 的 `.json.tmp`/`.env.tmp` 同病）。

---

### 【P1】性能隐患、契约偏差与容错漏洞

#### P1-01｜`market` 维度在前后端 WS 订阅、Ticker 缓存与手动下单链路中缺失，导致现货/永续数据串台与误开杠杆单
- **证据**：
  - `frontend/src/pages/TerminalPage.tsx:218, 317-335`
  - `backend/src/binance_bot/gateway/ws_hub.py:92, 127`
  - `backend/src/binance_bot/engine/trading_engine.py:335-369, 998-1003`
- **问题详情**：
  1. WS 频道协议 `kline:{symbol}:{interval}`、`ticker:{symbol}` 不含 `market`，`ws_hub.py:92, 127` 通知引擎订阅/退订时**硬编码 `"market": "futures"`**，而 `trading_engine.py:364` 直接丢弃 `market` 参数（`_ = (market, is_closed, event_ts)`）。当用户在盘面查看默认自选 `BTC/USDT (spot)` 时，REST 拉的是现货 K 线，WS 推过来的是永续合约 K 线，价格基差错位直接画歪图表。
  2. `trading_engine.py:336` 将所有行情按 `raw_sym` 混存在同一个 `self.tickers` 字典里，现货与永续同币种互相覆盖；且 `_on_ws_trade` 在首条 `24hrTicker` 到达前发出缺少 `bid/ask/changePct/high/low/volume` 的半成品 `TICKER_UPDATE`（前端 `types/market.ts:14-28` 声明为必填 `number`）。
  3. `TerminalPage.tsx:317-335` 在 `activeMarket === "spot"` 时仍允许下单且不传 `market`，后端 `trading_engine.py:998-1003` 强制按永续合约 3x 杠杆下单，存在严重误操作风险。

#### P1-02｜`POST /api/v1/strategy/control` 对 `SCAN_ONCE` 的返回结构违背前端契约
- **证据**：`backend/src/binance_bot/engine/trading_engine.py:1128-1130`、`frontend/src/api/endpoints.ts:149-182`
- **问题详情**：前端 `controlStrategy()` 声明所有 action 统一返回 `Promise<TradingSnapshot>`，后端对 `START`/`PAUSE`/`KILL_ALL`/`RESUME_HALT` 返回 `TradingSnapshot`，但对 `SCAN_ONCE` 返回 `{"s1Pool": int, "s2Pool": int}`（也是 mypy 报 `trading_engine.py:1129-1130` 错误的原因）。当前仅因 `TerminalPage.tsx:838` 丢弃了返回值才未立刻报错。

#### P1-03｜回测 K 线截断 1500 根导致双图联动与交易定位断裂；取消回测接口名存实亡
- **证据**：
  - `backend/src/binance_bot/gateway/backtest_worker.py:264, 305-313, 365`
  - `backend/src/binance_bot/config/schemas.py:183`
  - `frontend/src/pages/BacktestPage.tsx:309-321, 1106-1115`
- **问题详情**：
  1. `backtest_worker.py:264` 将 `klines` 截断为 `candles[-1500:]`，但 `equityCurve`、`drawdownCurve`、`markers`、`trades` 最多覆盖 5000 根（S1 `limit=5000` 或 S2 `28天=2688根`）；且 `klines` 含前 200 根预热柱与末根未收盘柱，而 `equityCurve` 区间为 `[200, len-2]`。结果：大周期回测时点击早期成交行 `klineHandle.focusRange()` 目标时间不在 K 线数据内，双图时间轴缩放同步频繁静默失败。
  2. `BacktestManager.cancel()`（`backtest_worker.py:305-313`）对已投入 `ProcessPoolExecutor` 运行的 `Future` 调用 `fut.cancel()`，Python 规范下运行中任务 `cancel()` **恒返回 `False`**，取消按钮对真实计算中的回测完全无效；且 `BacktestRunRequest.asyncMode`（`schemas.py:183`）从未实现。
  3. `backtest_worker.py:365` 传给子进程的 `market_dir` 硬编码了全局常量 `MARKET_DIR`，忽略实例化传入的 `self.store.market_dir`。

#### P1-04｜账本、回测、盘面存在多项契约/时区/枚举/硬编码偏差
- **证据**：
  - `frontend/src/pages/RecordsPage.tsx:52, 632` vs `backend/src/binance_bot/data/repository.py:20-24, 642`
  - `frontend/src/pages/BacktestPage.tsx:82, 604, 725` vs `backend/src/binance_bot/gateway/rest_routes.py:173`
  - `frontend/src/pages/TerminalPage.tsx:178, 283, 294, 764`
  - `frontend/src/types/ws.ts:13` vs `docs/前端方案.md` 7.2 节
- **问题详情**：
  1. **时区口径冲突**：`RecordsPage.tsx:52`「今日」筛选按浏览器本地零点计算，而后端 `repository.py:20-24` 计算 `todayPnl` 按 UTC 零点。UTC+8 用户在 00:00–08:00 看到的「今日盈亏」KPI 与「今日」明细必然矛盾。
  2. **重复 Key / 重复 SelectItem Value**：当自选包含同币种的现货与永续（如 `BTC/USDT spot` + `BTC/USDT futures`）时，`BacktestPage.tsx:604` 使用 `key={sym}` 导致 React Key 重复，`RecordsPage.tsx:632` 渲染两个相同 `value="BTCUSDT"` 的 `<SelectItem>` 破坏下拉选中态。
  3. **策略表单未按 Schema 动态渲染且枚举不一致**：后端 `rest_routes.py:173` S1 周期枚举为 `["15m", "1h", "4h"]`，前端 `BacktestPage.tsx:82, 725` 硬编码写入了 `"1d"`，且完全忽略后端下发的 `paramsSchema`，也未提供 `FRONTEND_SPEC` 6.2 要求的回测起止时间选择器（`startTs`/`endTs`）。
  4. **盘面风控/费率参数硬编码脱节**：`TerminalPage.tsx:283, 294` 硬编码费率 `"0.0005"`、`TerminalPage.tsx:764` 硬编码回撤上限 `20%`、`TerminalPage.tsx:178` 读取 localStorage 中的 `fatFingerUsd`（从不自动同步 `/api/v1/settings` 返回的 `fat_finger_confirm_usdt`）。
  5. **协议与命名偏离规格**：`ACCOUNT_UPDATE` 前后端均改为 `openOrders`（`FRONTEND_SPEC` 7.2 规定为 `orders`）；`records/list` 数据行用 `snake_case` 而其余 DTO 用 `camelCase`；`repository.py:642` 用 `side LIKE '%LONG%'` 在 `fills` 下混淆 `LONG`/`OPEN_LONG`/`CLOSE_LONG`，且实盘 `BUY`/`SELL` 与模拟盘 `OPEN_LONG`/`CLOSE_LONG` 枚举割裂。

#### P1-05｜`TerminalPage` 顶层高频订阅叠加 1 秒定时器，引发 1087 行主页面高频整页重绘
- **证据**：`frontend/src/pages/TerminalPage.tsx:167-179, 238-243`
- **问题详情**：虽然 K 线 Tick 已通过 `eventBus` 直通 `KLineChart` 未进入 React State，但 `TerminalPage` 顶层组件直接订阅了最高 10Hz 刷新的 `tickers[activeSymbol]`（第 167 行）以及 `balance`/`positions`/`openOrders`/`strategies`/`killSwitch`/`logs`（第 170-175 行），并额外挂了一个每秒 `setCountdown` 的 `setInterval`（第 238-243 行）。行情活跃时整个 1087 行组件（含 6 处 `form.watch`、Decimal 计算、价格线 `useMemo`、表格与策略面板）每秒重绘可达 **11 次以上**，未将顶部行情栏、倒计时、仓位台账、下单表单拆分为独立订阅子组件。

#### P1-06｜`SyncedEquityChart` 存在双重 `ResizeObserver` 冲突，且 60fps 回放动画级联抖动上方 K 线图
- **证据**：`frontend/src/components/charts/SyncedEquityChart.tsx:171-172, 190, 291-301`、`frontend/src/pages/BacktestPage.tsx:309-321, 357-358`
- **问题详情**：
  1. `SyncedEquityChart.tsx:190` 开启了 Lightweight Charts v5 内置的 `autoSize: true`（内部自动建 `ResizeObserver`），第 291 行又手写第二个 `ResizeObserver` 反复调用 `chart.applyOptions({ width, height })`，产生冗余重排与尺寸竞争。
  2. 回放动画的 `requestAnimationFrame` 每帧调用 `setReplayPct(...)`（触发 60fps React 重渲染）并调用 `chart.timeScale().fitContent()`（第 171-172 行）；`fitContent()` 又立刻触发 `BacktestPage.tsx:358` 的 `onERange` 回调，每帧强行调用上方 `kChart.timeScale().setVisibleRange(range)`，导致约 1.8 秒内 K 线图疯狂逐帧缩放闪烁约 100 次。

#### P1-07｜前端手动重连与 STALE 恢复不拉快照、STALE 判定超标两倍、Mock 切换漏清定时器
- **证据**：
  - `frontend/src/services/wsClient.ts:32-48, 64-68, 126, 135, 193`
  - `backend/src/binance_bot/gateway/ws_hub.py:135`
  - `frontend/src/components/layout/CommandMenu.tsx:125`
- **问题详情**：
  1. `wsClient.reconnectNow()`（第 64-67 行）在重连前将 `this.backoffMs` 重置为 `1000`，导致 `onopen` 中 `const wasReconnect = this.backoffMs > 1000`（第 126 行）恒为 `false`——点击顶部告警条「立即重连」或修改网关地址重连后，**不会触发 `onReconnectCallback` 拉取快照对齐**。
  2. 连接进入 `STALE` 但未断开、随后恢复收到消息时，因不走 `onopen`，同样**不拉快照对齐**。
  3. `startStaleWatcher`（第 193 行）使用 `> 6000ms` 且 1500ms 轮询（最慢 7.5 秒判定），违背 `FRONTEND_SPEC` 5.2.2 要求的 **3 秒**超时判定；且切换至 Mock 模式（`wsClient.ts:37-42`）时未清理已存在的 `staleTimer`（后台空转）；`new WebSocket(url)`（第 122 行）未捕获非法 URL 同步异常。
  4. `ws_hub.py:135` 收到 `SUBSCRIBE ticker:{symbol}` 后直接 `return`，未从 Redis `SNAP_TICKERS` 推送初始快照；`CommandMenu.tsx:125` 调用 `controlStrategy({ action: "PAUSE" })` 缺少 `.catch()`，后端不可用时产生未处理 Promise 拒绝。

#### P1-08｜币安行情/私有 WS、数据湖与模拟盘边界条件失真
- **证据**：
  - `backend/src/binance_bot/streams/market_ws.py:195, 199-206`
  - `backend/src/binance_bot/streams/user_data_ws.py:113-120`
  - `backend/src/binance_bot/data/market_store.py:201`
  - `backend/src/binance_bot/execution/paper_broker.py:114-126, 210`
  - `backend/src/binance_bot/engine/trading_engine.py:735`
- **问题详情**：
  1. `market_ws.py:195` 的 `_last_msg_ts_ms` 由现货与永续共享：若永续流僵死但现货仍有成交推送，`HealthMonitor` 误判为 `OK`，实盘 `!markPrice@arr@1s` 止损监控悄无声息停摆；此外第 199-201 行服务端正常发 `CLOSE` 帧断开时未置 `_states[market] = "disconnected"`。
  2. `user_data_ws.py:113-120` `listenKey` 续期失败仅记 warning 并继续 sleep 30 分钟，不主动触发 WS 重连重建新 `listenKey`。
  3. `market_store.py:201` `sync_klines` 将当前未收盘 K 线写入 Parquet 后，只有 `end_ms > max_ts + step_ms` 才补拉，导致用户刷新页面时当前周期 K 线最高滞后一整根周期。
  4. `paper_broker.py:114-126` 幂等命中 `FAILED` 或 `CANCELED` 订单时错返 `ExecutionResult(ok=True, ...)`；第 210 行立即成交的限价单按委托限价叠滑点成交而非按市价/标记价成交。
  5. `trading_engine.py:735` 处理 `asyncio.gather(..., return_exceptions=True)` 结果时仅判断 `isinstance(item, Exception)`，任务被取消时 `CancelledError`（Python 3.8+ 继承自 `BaseException`）会穿透判断并在 `sym, candles = item` 触发 `TypeError`。

#### P1-09｜缺失规格明确要求的 `InMemoryBus` 与零 Redis 模式，集成测试未覆盖网关与总线
- **证据**：`backend/src/binance_bot/bus/`、`backend/src/binance_bot/gateway/app.py:33`、`backend/src/binance_bot/engine/runner.py:20`、`.env.example:1-12`、`backend/tests/test_backend_integration.py:1-111`
- **问题详情**：`BACKEND_SPEC` 第 2、3、4、7 节均强制要求提供 `bus/memory_bus.py`（`InMemoryBus`）与 `BUS_BACKEND=redis|memory` 兜底模式，并严禁业务入口耦合具体 Redis 实现。当前仓库中 `memory_bus.py` 完全缺失，`app.py:33` 与 `runner.py:20` 直接硬编码 `RedisBus`，`.env.example` 也缺失 `BUS_BACKEND`。直接后果是 `test_backend_integration.py` 名为集成测试却未测试任何 FastAPI 路由、WS Hub、RedisBus 或 TradingEngine（第 111 行甚至残留 `assert pytest.approx(1.0) == 1.0` 凑数断言）。

---

### 【P2】代码整洁度、死代码、规范债务与历史残留

#### P2-01｜旧版 Flask / CCXT 架构文件与虚拟环境元数据残留未清理
- **证据**：
  - `pyproject.toml:1-37`（根目录）
  - `README.md:1-91`（根目录）
  - `.venv/Lib/site-packages/__editable__.binance_ema_bot-0.1.0.pth`
  - `backend/pyproject.toml:16`、`backend/src/binance_bot/execution/binance_rest.py:63-87`
- **问题详情**：
  1. 根目录 `pyproject.toml` 仍是旧版 `binance-ema-bot`，声明 `flask>=3.1.0`、`ccxt>=4.4.0`、`web/templates/*.html` 与已删除的 `src/` 目录；根目录 `README.md` 仍是旧版 Flask 现货双均线文档。
  2. `.venv` 中残留指向已删除 `src/` 的 `__editable__.binance_ema_bot-0.1.0.pth`，每次运行 `mypy`/`pytest` 均输出路径不存在告警。
  3. 后端实际已全面使用 `aiohttp` 直连币安，`binance_rest.py:63-87` 的 `get_ccxt()` 全局零调用，`backend/pyproject.toml:16` 的 `ccxt>=4.4.0` 为冗余重依赖。

#### P2-02｜前后端存在大量死代码、未生效 DTO 与空壳功能
- **证据**：
  - 后端响应 DTO：`backend/src/binance_bot/config/schemas.py:16-123, 148-315`（21 个 Pydantic 模型中仅 5 个请求模型在 `rest_routes.py:12-18` 被导入，全部 16 个响应 DTO 从未作为 `response_model` 使用，导致字段契约漂移无法在网关层被 Pydantic 拦住）。
  - 后端死函数/死指令：`config/settings.py:85-105`（`symbol_key`/`format_display_symbol`/`order_symbol_label`）、`bus/redis_bus.py:131`（`get_all_hash`）、`data/repository.py:332, 549`（`get_open_orders`/`get_logs`）、`engine/trading_engine.py:1167`（`RESET_PAPER` 无任何 REST 入口调用）。
  - 前端死代码与空壳功能：`components/ui/tooltip.tsx`（整文件未引用）；`stores/useSystemStore.ts:12, 16`（`soundEnabled` 与 `lastRiskAlert` 只写不读，设置页“浏览器提示音”无任何音频实现）；`stores/useMarketStore.ts:19, 27`（`lastMessageTs`/`markMessageReceived` 只写不读）；`stores/useTradingStore.ts:25`（`clearLogs` 未使用）；`utils/math.ts:20`（`safeNumber` 未使用）；`services/eventBus.ts:9`（`ws:reconnected` 无任何监听者）；`pages/TerminalPage.tsx:255`（非 Mock 模式 `terminalMarkers` 恒为 `[]`）；`pages/TerminalPage.tsx:100-156`（缺失 `FRONTEND_SPEC` 6.1 要求的持仓「修改止盈止损」快捷操作）。

#### P2-03｜静态检查与运行环境规范债务
- **证据**：
  - `ruff check .` 72 处违规（含 `binance_rest.py:32` 使用 `num != num` 代替 `math.isnan(num)`、`settings.py:140/170/324` 类型校验抛 `ValueError` 而非 `TypeError` 等）；
  - `mypy src/binance_bot` 27 处错误（`core/strategy.py:123`、`bus/redis_bus.py:139,170,182,226-231`、`data/market_store.py:232-233`、`engine/trading_engine.py:452,477,734-760,1129-1130`、`gateway/ws_hub.py:49`）；
  - `backend/src/binance_bot/engine/runner.py:45` 调用已弃用的 `asyncio.WindowsSelectorEventLoopPolicy()`（当前 `.venv` 为 Python 3.15.3）；`backend/pyproject.toml` 缺 `asyncio_default_fixture_loop_scope` 导致 pytest 弃用警告；`frontend/src/pages/SettingsPage.tsx:304` 的 30ms `setTimeout` 未在卸载时清理。

#### P2-04｜规格文件存放路径偏移
- **证据**：`docs/前端方案.md`、`docs/后端方案.md`
- **问题详情**：规格书未按原方案置于项目根目录的 `FRONTEND_SPEC.md` / `BACKEND_SPEC.md`，而是保留原始方案稿在 `docs/` 下。

---

## 三、五类高危隐患定向深挖核查矩阵

### 1. 前后端契约对齐核查表

| 接口 / WS 消息 | 后端位置 | 前端位置 | 审计结果与偏差证据 |
| --- | --- | --- | --- |
| `GET /api/v1/system/health` | `rest_routes.py:51-72` | `types/market.ts:47-58` | 字段一致；**P0**：Redis 断连抛 500 而非 `DISCONNECTED`；前端不联动断线锁 |
| `GET /api/v1/market/klines` | `rest_routes.py:75-92` | `endpoints.ts:55-70` | 字段与毫秒时间戳一致；**P1**：`market_store.py:201` 缓存未收盘柱导致滞后 1 根周期 |
| `GET /api/v1/trading/snapshot` | `rest_routes.py:95-128` | `types/trading.ts:66-76` | **P1**：`watchlist[].symbol` 后端含 `/` 前端不含；偏离规格 `orders` → `openOrders` |
| `POST /api/v1/trading/orders` | `rest_routes.py:140-142` | `types/trading.ts:78-88` | **P1**：缺 `market` 字段，现货页面下单被后端强制按 3x 永续执行 |
| `DELETE /api/v1/trading/orders/{id}` | `rest_routes.py:145-149` | `endpoints.ts:95-113` | 路径/Query 对齐；后端返回 `{}`，前端未依赖返回体 |
| `DELETE /api/v1/trading/orders` | `rest_routes.py:152-154` | `endpoints.ts:115-129` | 对齐；**P0**：实盘 `BinanceBroker.cancel_all_orders(None)` 漏撤纯 Algo 止损单 |
| `POST /api/v1/trading/positions/close` | `rest_routes.py:157-159` | `types/trading.ts:90-94` | 对齐；`trading_engine.py:1055` 未校验 `closeAll=false` 且 `symbol=None` |
| `POST /api/v1/strategy/control` | `rest_routes.py:162-165` | `endpoints.ts:149-182` | **P1**：`SCAN_ONCE` 返回 `{"s1Pool","s2Pool"}`，违背前端 `Promise<TradingSnapshot>` |
| `GET /api/v1/backtest/strategies` | `rest_routes.py:168-206` | `BacktestPage.tsx:82, 725` | **P1**：前端硬编码 `1d` 周期且忽略后端 `paramsSchema` |
| `POST /api/v1/backtest/run` | `rest_routes.py:209-218` | `types/backtest.ts:26-128` | **P1**：`klines` 截断 1500 根与 `equityCurve`/`trades` 错位；`asyncMode` 死参数 |
| `POST /api/v1/backtest/cancel/{jobId}` | `rest_routes.py:221-224` | `endpoints.ts:212-217` | **P1**：`ProcessPoolExecutor` 运行中任务 `Future.cancel()` 恒返 `False` |
| `GET /api/v1/backtest/history[/{id}]` | `rest_routes.py:227-236` | `types/backtest.ts:130-139` | 基本对齐；库中 `strategy` 存 `s2_both` 等细分子类而请求配置为 `s2_oi_funding` |
| `GET /api/v1/records/summary` | `rest_routes.py:239-251` | `types/ledger.ts:56-64` | 字段一致；**P1**：`todayPnl` 为 UTC 零点，与前端本地零点筛选冲突 |
| `GET /api/v1/records/list` | `rest_routes.py:254-277` | `types/ledger.ts:6-52` | 字段对齐但为 `snake_case`；**P1**：`side LIKE` 语义模糊且实盘/模拟盘方向枚举割裂 |
| `GET/PUT /api/v1/settings` | `rest_routes.py:280-360` | `SettingsPage.tsx:311-370` | **P0**：传 `""` 清空密钥、裸 `except: pass` 吞错、引擎不热切模式/代理 |
| `POST /api/v1/settings/test-connection` | `rest_routes.py:363-417` | `types/ledger.ts:136-144` | 字段一致 |
| WS `PING` / `PONG` | `ws_hub.py:174-182` | `wsClient.ts:178, 218` | **P0**：网关盲回 `PONG` 掩盖引擎/Redis/币安断流 |
| WS `KLINE_UPDATE` | `ws_hub.py:220-224` | `wsClient.ts:223-229` | 时间单位 ms→s 转换一致；**P1**：无 `market` 维度导致现货/合约串流 |
| WS `TICKER_UPDATE` | `ws_hub.py:207-214` | `wsClient.ts:230-232` | **P1**：`_on_ws_trade` 发残缺字段对象；无 `market` 互相覆盖；订阅无初始快照 |
| WS `ACCOUNT_UPDATE` | `ws_hub.py:114, 229` | `wsClient.ts:233-235` | 前后端一致（均用 `openOrders`），偏离 `FRONTEND_SPEC` 7.2（`orders`） |
| WS `STRATEGY_LOG` / `RISK_ALERT` / `BACKTEST_PROGRESS` | `ws_hub.py:230-240` | `wsClient.ts:236-246` | 字段对齐；`RISK_ALERT` 断流/超时告警未驱动前端锁单 |

### 2. 前端高频性能与内存泄漏核查表

| 模块 | 位置 | 高频渲染隔离 | 资源清理状态 | 发现的问题 |
| --- | --- | --- | --- | --- |
| `KLineChart` | `components/charts/KLineChart.tsx` | 合格：Tick 走 `eventBus` 直调 `series.update()` | 合格：`chart.remove()` + `cancelAnimationFrame` + `eventBus` 退订 | **P0**：`update()` 无防乱序 `try/catch`；十字光标 `renderLegend` 闭包旧 `symbol/interval` |
| `SyncedEquityChart` | `components/charts/SyncedEquityChart.tsx` | **不合格**：回放 `rAF` 每帧 `setReplayPct` + `fitContent` | 合格：`stopRaf()` + `observer.disconnect()` + `chart.remove()` | **P1**：`autoSize: true` 与手写 `ResizeObserver` 双重冲突；回放级联抖动 K 线图 |
| `BacktestCharts` | `components/charts/BacktestCharts.tsx` | 合格（静态统计图） | 合格：`observer.disconnect()` + `chart.dispose()` | 无泄漏 |
| `TerminalPage` | `pages/TerminalPage.tsx` | **不合格**：顶层订阅 `tickers[activeSymbol]` + 1s `setCountdown` | 合格：闪烁定时器与倒计时定时器均已清理 | **P1**：每秒整页重绘 1–11 次 |
| `TradingWsClient` | `services/wsClient.ts` | 合格：100ms 缓冲批量提交 Zustand | **瑕疵**：切 Mock 模式未停 `staleTimer` | **P0/P1**：`reconnectNow()` 跳过快照对齐、STALE 6s 超标、PONG 假活 |
| `SettingsPage` | `pages/SettingsPage.tsx` | 合格 | **瑕疵**：`beforeunload` 已清理，第 304 行 30ms `setTimeout` 未清理 | **P2**：微弱卸载竞态 |

### 3. 后端异步阻塞与资源生命周期核查表

| 检查项 | 位置 | 判定 | 说明 |
| --- | --- | --- | --- |
| `requests` / 同步 `ccxt` / `sqlite3` | `backend/src/` 全仓 | 通过 | 未引入同步 `requests`、`sqlite3` 或同步 `ccxt`（异步 `ccxt` 为死代码） |
| 同步 `redis` 阻塞事件循环 | `gateway/backtest_worker.py:27, 312, 350, 357` | **FAIL (P0)** | 网关主事件循环内直接同步连 Redis（最长阻塞 2s） |
| 同步磁盘 IO 阻塞事件循环 | `rest_routes.py` 6 处、`trading_engine.py` 4 处 | **FAIL (P0)** | 协程内直接同步 `load_config()` / `save_config()` |
| `time.sleep` | `launcher.py:57, 73, 80` | 可接受 | `launcher.py` 为同步父进程守护脚本，非 `asyncio` 循环 |
| 停机连接关闭（正常路径） | `trading_engine.py:505-524`、`gateway/app.py:55-62` | 部分通过 | 正常退出会关 `ws`/`broker`/`rest`/`notifier`/`bus`/`repo` |
| 启动异常泄漏与 Windows 强杀 | `trading_engine.py:492`、`app.py:45`、`launcher.py:18` | **FAIL (P0)** | 启动中途异常跳过 `finally` 泄漏连接；Windows `Popen.terminate()` 硬杀跳过全部关闭钩子 |

### 4. 断线与异常边界推演矩阵

| 故障场景 | 预期行为（规格） | 实际行为（源码实测推演） | 评级 |
| --- | --- | --- | --- |
| 网关断开（后端停服） | 前端切 `DISCONNECTED`、锁下单、退避重连后拉快照 | 自动重连可触发锁单与拉快照；但点击「立即重连」会因 `backoffMs` 归 1000 跳过拉快照；「反手」未锁定 | **P0/P1** |
| Redis 断开 / 重启 | 降级告警、恢复后自愈 | 健康检查 500、WS 订阅 `account` 掉线、网关 `PING/PONG` 掩盖故障不锁单；Redis 重启丢组后引擎 `NOGROUP` 永久死锁 | **P0** |
| 币安 WS 断流 | 超过 3–5 秒切 `STALE`、锁下单并告警 | 永续断流若现货有流则误报 `OK`；即便引擎发出 `MARKET_STALE` 告警，前端只弹 Toast 不锁下单 | **P0** |
| 裸 `except Exception: pass` | 严禁静默吞异常 | 实测命中 2 处：`rest_routes.py:357-359`（`except Exception: pass`）、`backtest_worker.py:37-38`（`except Exception: return`），另含 20 处宽泛 `BLE001` | **P0** |

### 5. 架构分层与死代码核查摘要

- **`core/` 纯度**：`core/strategy.py`、`core/risk.py`、`core/backtest.py` 保持纯 Python 零网络/文件 IO（`core/risk.py` 与 `core/backtest.py` 仅引用 `BotConfig` 类型），基本符合核心分层隔离；但 `core/backtest.py` 仍使用 `float` 累加计算资金，未按 `BACKEND_SPEC` 全面 `Decimal` 化（属历史算法保留范围）。
- **三角色进程隔离**：已拆出 `engine/runner.py`、`gateway/app.py`、`gateway/backtest_worker.py`（`ProcessPoolExecutor`），但未落实 `BusAdapter` 的 `InMemoryBus` 抽象兜底，且 `backtest_worker.py` 同步 Redis 调用破坏了网关非阻塞隔离原则。
- **旧版 Flask/SSE 残留**：`src/binance_bot/web/` 与旧版 `src/` 代码已在工作区删除，但根目录 `pyproject.toml`、`README.md` 与 `.venv` editable `.pth` 仍残留旧版 Flask/CCXT 元数据。

---

## 四、优先修复顺序建议（仅作指引，本次未改动代码）

1. **立即修复门禁与实盘致命缺陷（P0）**：补 `@types/node` 并修正前端 `typecheck` 脚本为 `tsc -b --noEmit`；修复 `test_core_regression.py` 断言与 `mypy`/`ruff` 全部报错；补齐 `BinanceBroker` 持仓策略元数据持久化、限频保护、幂等前置查库、全量 Algo 撤单与实盘成交流水落账。
2. **修复安全锁与故障自愈（P0）**：将 `/api/v1/system/health` 状态与 `RISK_ALERT` 纳入前端 `isDegraded`/`isLocked` 并锁定「反手」；网关 `/ws` 心跳携带引擎健康态或按需降级；`RedisBus` 在 `NOGROUP` 时自动重建消费组，`docker-compose.yml` 改用 `noeviction`；移除 `rest_routes.py:357` 裸吞异常与密钥空串覆写漏洞；修复 `engine` 启动失败清理、S2 并发开仓锁与 Windows `launcher` 优雅停机。
3. **修复契约与高频性能（P1）**：全链路为 `kline`/`ticker`/下单补齐 `market` 维度；消除 `backtest_worker.py` 同步 Redis 与 1500 根 K 线截断错位；拆分 `TerminalPage` 高频订阅组件；移除 `SyncedEquityChart` 双重 `ResizeObserver` 与 60fps 级联重绘；补全 `InMemoryBus` 与真实端到端集成测试。
4. **清理遗留与死代码（P2）**：清理根目录旧 Flask `pyproject.toml`/`README.md`、`.venv` 残留 `.pth`、死代码 `get_ccxt()` 及前端未用组件/空壳状态；为全部 FastAPI 路由绑定 `schemas.py` `response_model`。
