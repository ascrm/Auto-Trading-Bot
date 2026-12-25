"""一键守护启动器：同时拉起独立 engine 与 gateway 双进程（Windows 优雅停机 + 先停网关再停引擎）。"""

from __future__ import annotations

import signal
import subprocess
import sys
import time

from binance_bot.config.settings import load_env_settings, mask_url_credentials
from binance_bot.logging_setup import get_logger, setup_logging


def _spawn(cmd: list[str]) -> subprocess.Popen[bytes]:
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        return subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    return subprocess.Popen(cmd)


def _terminate(proc: subprocess.Popen[bytes] | None, name: str, timeout: float = 8.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32" and hasattr(signal, "CTRL_BREAK_EVENT"):
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                proc.wait(timeout=timeout)
                get_logger("launcher").info("process_stopped_gracefully", name=name)
                return
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3.0)
    except OSError:
        return
    get_logger("launcher").info("process_stopped", name=name)


def main() -> None:
    setup_logging("launcher")
    logger = get_logger("launcher")
    env = load_env_settings()
    stopping = False

    def _on_signal(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _on_signal)

    py = sys.executable
    engine_cmd = [py, "-m", "binance_bot.engine.runner"]
    gateway_cmd = [
        py,
        "-m",
        "uvicorn",
        "binance_bot.gateway.app:create_app",
        "--factory",
        "--host",
        env.gateway_host,
        "--port",
        str(env.gateway_port),
    ]

    logger.info(
        "launcher_starting",
        bus_backend=env.bus_backend,
        redis_url=mask_url_credentials(env.redis_url),
        host=env.gateway_host,
        port=env.gateway_port,
    )

    engine_proc: subprocess.Popen[bytes] | None = None
    gateway_proc: subprocess.Popen[bytes] | None = None
    max_restarts = 5
    stable_reset_sec = 600.0
    engine_restarts = 0
    gateway_restarts = 0
    engine_started_at = time.monotonic()
    gateway_started_at = time.monotonic()

    if env.bus_backend == "memory":
        # 内存总线模式由网关进程内嵌挂载 TradingEngine，避免双进程隔离失效
        gateway_proc = _spawn(gateway_cmd)
    else:
        engine_proc = _spawn(engine_cmd)
        engine_started_at = time.monotonic()
        time.sleep(1.0)
        gateway_proc = _spawn(gateway_cmd)
        gateway_started_at = time.monotonic()

    try:
        while not stopping:
            now = time.monotonic()
            if engine_proc is not None:
                if engine_proc.poll() is not None:
                    code = engine_proc.returncode
                    if engine_restarts >= max_restarts:
                        logger.error("engine_max_restarts_reached", code=code)
                        break
                    engine_restarts += 1
                    backoff = min(15, 2 ** engine_restarts)
                    logger.warning("engine_exited_restarting", code=code, attempt=engine_restarts, backoff=backoff)
                    time.sleep(backoff)
                    if not stopping:
                        engine_proc = _spawn(engine_cmd)
                        engine_started_at = time.monotonic()
                elif engine_restarts > 0 and (now - engine_started_at) >= stable_reset_sec:
                    engine_restarts = 0

            if gateway_proc is not None:
                if gateway_proc.poll() is not None:
                    code = gateway_proc.returncode
                    if env.bus_backend == "memory":
                        logger.warning("gateway_exited", code=code)
                        break
                    # Redis 双进程模式下独立拉起网关，不牵连仍在护盘的交易引擎
                    if gateway_restarts >= max_restarts:
                        logger.error("gateway_max_restarts_reached", code=code)
                        break
                    gateway_restarts += 1
                    backoff = min(15, 2 ** gateway_restarts)
                    logger.warning("gateway_exited_restarting", code=code, attempt=gateway_restarts, backoff=backoff)
                    time.sleep(backoff)
                    if not stopping:
                        gateway_proc = _spawn(gateway_cmd)
                        gateway_started_at = time.monotonic()
                elif gateway_restarts > 0 and (now - gateway_started_at) >= stable_reset_sec:
                    gateway_restarts = 0
            time.sleep(0.5)
    finally:
        logger.info("launcher_stopping")
        _terminate(gateway_proc, "gateway")
        _terminate(engine_proc, "engine")


if __name__ == "__main__":
    main()
