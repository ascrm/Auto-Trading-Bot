"""异步风控告警通知器（支持飞书 / 钉钉 / Telegram / 通用 JSON Webhook）。"""

from __future__ import annotations

import aiohttp

from binance_bot.logging_setup import get_logger


class AlertNotifier:
    """非阻塞外部 Webhook 通知器，带短超时保护，绝不阻塞交易主循环。"""

    def __init__(self, webhook_url: str = "", proxy: str | None = None) -> None:
        self.webhook_url = webhook_url.strip()
        self.proxy = proxy or None
        self._session: aiohttp.ClientSession | None = None
        self._logger = get_logger("engine.notifier")

    def update_webhook(self, webhook_url: str) -> None:
        self.webhook_url = webhook_url.strip()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _build_payload(self, title: str, text: str) -> dict:
        url = self.webhook_url.lower()
        body = f"[{title}] {text}"
        if "feishu" in url or "larksuite" in url:
            return {"msg_type": "text", "content": {"text": body}}
        if "dingtalk" in url:
            return {"msgtype": "text", "text": {"content": body}}
        return {"title": title, "text": body}

    async def send(self, title: str, text: str, webhook_override: str | None = None) -> bool:
        target = (webhook_override if webhook_override is not None else self.webhook_url).strip()
        if not target:
            return False
        try:
            session = await self._get_session()
            async with session.post(
                target,
                json=self._build_payload(title, text),
                proxy=self.proxy,
            ) as resp:
                if resp.status >= 400:
                    err = await resp.text()
                    self._logger.warning("webhook_send_failed", status=resp.status, error=err[:200])
                    return False
                return True
        except Exception as exc:
            self._logger.warning("webhook_send_exception", error=str(exc))
            return False
