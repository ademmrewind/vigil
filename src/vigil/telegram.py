"""Minimal Telegram Bot API client on the standard library.

Only two methods are needed: ``sendMessage`` and ``getUpdates`` (long polling),
so there is no third-party bot framework. The HTTP transport is injectable,
which lets the tests run without a network.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, Any], float], dict[str, Any]]
MAX_MESSAGE = 4096


class TelegramError(RuntimeError):
    pass


def http_transport(token: str) -> Transport:
    base = f"https://api.telegram.org/bot{token}/"

    def call(method: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        request = urllib.request.Request(
            base + method,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            try:
                return json.loads(error.read())
            except ValueError:
                raise TelegramError(f"{method}: HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            # Never include the URL: it contains the token.
            raise TelegramError(f"{method}: network error ({type(error).__name__})") from None

    return call


class Telegram:
    def __init__(self, token: str, transport: Transport | None = None):
        self._call = transport or http_transport(token)
        self.offset = 0

    def _request(self, method: str, payload: dict[str, Any], timeout: float = 15) -> Any:
        data = self._call(method, payload, timeout)
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'unknown error')}")
        return data.get("result")

    def send(self, chat_id: int, text: str) -> None:
        # Long status messages are split on line boundaries.
        for chunk in split_message(text):
            self._request(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )

    def updates(self, timeout: int = 30) -> list[dict[str, Any]]:
        """Long-poll for new messages; acknowledges everything it returns."""
        result = self._request(
            "getUpdates",
            {"offset": self.offset, "timeout": timeout, "allowed_updates": ["message"]},
            timeout=timeout + 10,
        )
        if result:
            self.offset = max(u["update_id"] for u in result) + 1
        return result or []

    def me(self) -> dict[str, Any]:
        return self._request("getMe", {})


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks
