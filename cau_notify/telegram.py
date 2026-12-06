"""Telegram Bot API sender (stdlib only)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, token: str | None, chat_id: str | None, dry_run: bool = False):
        # Secrets pasted from a phone often carry a trailing newline or spaces.
        token = "".join((token or "").split()) or None
        chat_id = "".join((chat_id or "").split()) or None
        if not dry_run and not (token and chat_id):
            raise TelegramError(
                "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 가 설정되지 않았어요. "
                "GitHub 저장소 Settings → Secrets and variables → Actions 에 등록하세요."
            )
        self.dry_run = dry_run
        self.token = token
        self.chat_id = chat_id
        self._last = 0.0

    def send(self, text: str, silent: bool = False) -> None:
        if self.dry_run:
            print("─" * 60)
            print(("[무음] " if silent else "") + text)
            return
        # Telegram asks bots to stay under ~1 message/second per chat.
        wait = 1.1 - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_notification": silent,
            "link_preview_options": {"is_disabled": True},
        }
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        for attempt in range(5):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    json.load(resp)
                self._last = time.monotonic()
                return
            except urllib.error.HTTPError as e:
                try:
                    info = json.load(e)
                except ValueError:
                    info = {}
                if e.code == 429:
                    time.sleep(int(info.get("parameters", {}).get("retry_after", 5)) + 1)
                    continue
                if e.code >= 500:
                    time.sleep(3 * (attempt + 1))
                    continue
                # Never echo the URL: it contains the bot token.
                raise TelegramError(f"Telegram HTTP {e.code}: {info.get('description', '')}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                time.sleep(3 * (attempt + 1))
        raise TelegramError("Telegram send failed after retries")
