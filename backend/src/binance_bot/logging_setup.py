"""基于 structlog + RotatingFileHandler 的结构化日志配置。"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog

from binance_bot.config.settings import LOG_DIR

_CONFIGURED = False
_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "api_secret",
        "secret",
        "signature",
        "listen_key",
        "listenkey",
        "password",
        "token",
        "opt_llm_api_key",
        "webhook_url",
        "notify_webhook_url",
        "authorization",
        "access_token",
        "api_token",
    }
)
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s]+@")
_PARAM_SECRET_RE = re.compile(
    r"(signature|listenKey|listen_key|api_secret|password|access_token|token)=([^&\s]+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_SK_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}")
_TG_BOT_RE = re.compile(r"(/bot)\d+:[^/\s'\"\\]+")


def redact_text(text: str) -> str:
    """脱敏文本中的 URL 凭据、查询密钥参数、Bearer/sk- Token 与 Telegram Bot Token。"""
    masked = _URL_CRED_RE.sub(r"\1***@", text)
    masked = _PARAM_SECRET_RE.sub(r"\1=***", masked)
    masked = _BEARER_RE.sub("Bearer ***", masked)
    masked = _SK_KEY_RE.sub("sk-***", masked)
    return _TG_BOT_RE.sub(r"\1***", masked)


def _redact_text(text: str) -> str:
    return redact_text(text)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {
            k: ("***" if str(k).lower() in _SENSITIVE_KEY_NAMES and v else _redact_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def redact_secrets_processor(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """全局日志脱敏处理器：掩码密钥字段、URL 凭据与签名参数。"""
    for key in list(event_dict.keys()):
        if key.lower() in _SENSITIVE_KEY_NAMES and event_dict[key]:
            event_dict[key] = "***"
        else:
            event_dict[key] = _redact_value(event_dict[key])
    return event_dict


def setup_logging(service_name: str = "backend", log_dir: Path | None = None) -> None:
    """初始化 JSON 文件轮转日志与控制台可读日志。"""
    global _CONFIGURED
    if _CONFIGURED:
        return

    target_dir = Path(log_dir) if log_dir is not None else LOG_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / f"{service_name}.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(logging.Formatter("%(message)s"))

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(logging.Formatter("%(message)s"))

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        redact_secrets_processor,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True


def get_logger(name: str = "binance_bot") -> structlog.stdlib.BoundLogger:
    """返回绑定模块名的 structlog 日志器。"""
    return structlog.get_logger(name)
