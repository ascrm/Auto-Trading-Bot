"""一键守护启动器：同时拉起独立 engine 与 gateway 双进程（Windows 优雅停机 + 先停网关再停引擎）。"""

from __future__ import annotations

import signal
import subprocess
import sys
import time

from binance_bot.config.settings import load_env_settings
from binance_bot.logging_setup import get_logger, setup_logging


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

    popen_kwargs: dict[str, int] = {}
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    logger.info("launcher_starting", bus_backend=env.bus_backend, redis_url=env.redis_url, host=env.gateway_host, port=env.gateway_port)
    engine_proc = subprocess.Popen(engine_cmd, **popen_kwargs)
    time.sleep(1.0)
    gateway_proc = subprocess.Popen(gateway_cmd, **popen_kwargs)

    engine_restarts = 0
    max_restarts = 5

    try:
        while not stopping:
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
                    engine_proc = subprocess.Popen(engine_cmd, **popen_kwargs)

            if gateway_proc.poll() is not None:
                logger.warning("gateway_exited", code=gateway_proc.returncode)
                break
            time.sleep(0.5)
    finally:
        logger.info("launcher_stopping")
        _terminate(gateway_proc, "gateway")
        _terminate(engine_proc, "engine")


if __name__ == "__main__":
    main()
