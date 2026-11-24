"""Minimal OpenRouter client: one non-streaming chat completion per rewrite,
plus ``GET /key`` for the settings dialog's "Test connection".

Runs on worker threads and never touches Qt. Uses ``requests`` (bundled with
Anki) and falls back to ``urllib`` when it is missing.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "~deepseek/deepseek-flash-latest"
APP_TITLE = "Anki Cloze Rephraser"
KEYS_URL = "https://openrouter.ai/keys"
CONNECT_TIMEOUT = 10.0

# (status, body text, headers)
Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, str, dict[str, str]]]


class ApiError(Exception):
    def __init__(self, kind: str, message: str = "", status: int | None = None) -> None:
        super().__init__(message or kind)
        self.kind = kind  # auth | credits | rate_limit | timeout | offline | model | server | bad_request | empty
        self.status = status
        self.message = message or kind

    @property
    def fatal(self) -> bool:
        """Retrying soon cannot help; the user has to change something."""
        return self.kind in ("auth", "credits", "model", "bad_request")


MESSAGES = {
    "auth": "OpenRouter did not accept this API key.",
    "credits": "Your OpenRouter credits have run out.",
    "rate_limit": "Rate limited by OpenRouter.",
    "timeout": "The model took too long to respond.",
    "offline": "Could not reach OpenRouter.",
    "model": "OpenRouter does not know this model ID, or cannot route to it.",
    "server": "The model provider had a problem.",
    "bad_request": "OpenRouter rejected the request.",
    "empty": "The model returned no text.",
}


def _classify(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 402:
        return "credits"
    if status == 404:
        return "model"
    if status == 408:
        return "timeout"
    if status == 429:
        return "rate_limit"
    if status in (400, 403, 422):
        return "bad_request"
    return "server"


def _default_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> tuple[int, str, dict[str, str]]:
    try:
        import requests
    except ImportError:
        return _urllib_transport(method, url, headers, body, timeout)
    try:
        resp = requests.request(method, url, headers=headers, data=body, timeout=(CONNECT_TIMEOUT, timeout))
    except requests.exceptions.Timeout:
        raise ApiError("timeout", MESSAGES["timeout"]) from None
    except requests.exceptions.RequestException as e:
        raise ApiError("offline", f"{MESSAGES['offline']} ({type(e).__name__})") from None
    return resp.status_code, resp.text, dict(resp.headers)


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> tuple[int, str, dict[str, str]]:
    import socket
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers or {})
    except (socket.timeout, TimeoutError):
        raise ApiError("timeout", MESSAGES["timeout"]) from None
    except (urllib.error.URLError, OSError) as e:
        raise ApiError("offline", f"{MESSAGES['offline']} ({type(e).__name__})") from None


class OpenRouterClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = BASE_URL,
        timeout: float = 20.0,
        transport: Transport | None = None,
        retry_wait: float = 1.5,
    ) -> None:
        self.api_key = api_key
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.timeout = timeout
        self._transport = transport or _default_transport
        self._retry_wait = retry_wait

    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "X-Title": APP_TITLE,
        }

    def _error(self, status: int, text: str) -> ApiError:
        detail = ""
        try:
            err = json.loads(text).get("error")
            if isinstance(err, dict):
                detail = str(err.get("message", ""))[:200]
        except (ValueError, AttributeError):
            pass
        kind = _classify(status)
        message = MESSAGES[kind] + (f" ({detail})" if detail else "")
        return ApiError(kind, message, status)

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 600,
        reasoning_effort: str = "none",
    ) -> str:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if reasoning_effort:
            # A rewrite needs no thinking; this keeps the call fast and cheap.
            body["reasoning"] = {"effort": reasoning_effort, "exclude": True}
        payload = json.dumps(body).encode("utf-8")
        url = f"{self.base_url}/chat/completions"
        for attempt in (0, 1):
            status, text, headers = self._transport("POST", url, self.headers(), payload, self.timeout)
            if status == 200:
                break
            err = self._error(status, text)
            if attempt == 0 and err.kind in ("rate_limit", "server"):
                wait = self._retry_wait
                try:
                    wait = min(max(wait, float(headers.get("Retry-After", 0))), 5.0)
                except (TypeError, ValueError):
                    pass
                time.sleep(wait)
                continue
            raise err
        try:
            data = json.loads(text)
        except ValueError:
            raise ApiError("server", "OpenRouter returned invalid JSON.") from None
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            try:
                code = int(data["error"].get("code", 500))
            except (TypeError, ValueError):
                code = 500
            raise self._error(code, text)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = None
        if not isinstance(content, str) or not content.strip():
            raise ApiError("empty", MESSAGES["empty"])
        return content

    def key_info(self) -> dict[str, Any]:
        headers = {k: v for k, v in self.headers().items() if k != "Content-Type"}
        status, text, _ = self._transport("GET", f"{self.base_url}/key", headers, None, 15.0)
        if status != 200:
            raise self._error(status, text)
        try:
            data = json.loads(text).get("data") or {}
        except (ValueError, AttributeError):
            data = {}
        return data if isinstance(data, dict) else {}


def describe_key_info(data: dict[str, Any]) -> str:
    lines = []
    if data.get("label"):
        lines.append(f"Key: {data['label']}")
    remaining, limit = data.get("limit_remaining"), data.get("limit")
    if remaining is not None:
        line = f"Credit remaining on this key: ${float(remaining):.2f}"
        if limit is not None:
            line += f" of ${float(limit):.2f}"
        lines.append(line)
    else:
        lines.append("No spending limit on this key (account credit applies).")
    if data.get("usage") is not None:
        lines.append(f"Used so far: ${float(data['usage']):.4f}")
    return "\n".join(lines)
