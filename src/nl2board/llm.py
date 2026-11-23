"""DeepSeek chat client: JSON mode, on-disk cache, usage log, vision support."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import CACHE_DIR, llm_config


class LLMError(RuntimeError):
    pass


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str


def _key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:8]


class LLMClient:
    def __init__(
        self,
        cfg: LLMConfig | None = None,
        cache_dir: Path | None = None,
        *,
        use_cache: bool = True,
        log_path: Path | None = None,
    ) -> None:
        self.cfg = cfg or LLMConfig(**llm_config())
        self.cache_dir = Path(cache_dir or CACHE_DIR) / _key(self.cfg.api_key)
        self.use_cache = use_cache
        self.log_path = log_path
        self.calls = 0

    # ----------------------------------------------------------------- public
    def chat(
        self,
        messages: list[dict],
        *,
        json_mode: bool = True,
        temperature: float = 0.0,
        max_tokens: int = 16000,
        model: str | None = None,
    ) -> str:
        model = model or self.cfg.model
        url = self.cfg.base_url.rstrip("/") + "/chat/completions"
        limit = max_tokens
        last_error: Exception | None = None
        for attempt in range(4):
            payload = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": limit,
                "stream": False,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            digest = hashlib.sha256(body + self.cfg.base_url.encode()).hexdigest()
            cached = self.cache_dir / f"{digest}.json"
            if self.use_cache and cached.exists():
                data = json.loads(cached.read_text(encoding="utf-8"))
                self._log(data, model, cached=True)
                return data["content"]

            request = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {self.cfg.api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    raw = response.read().decode("utf-8")
                data = json.loads(raw)
                choice = data["choices"][0]
                content = choice["message"].get("content") or ""
                finish = choice.get("finish_reason")
                usage = data.get("usage", {})
                if not content.strip():
                    # Reasoning models may spend the whole budget on hidden
                    # reasoning and return an empty content with finish_reason
                    # "length" - give them a bigger budget instead of failing.
                    self._log(
                        {"usage": usage, "finish_reason": finish, "model": data.get("model", model)},
                        model,
                        cached=False,
                    )
                    if finish == "length" and limit < 64000:
                        limit = min(limit * 2, 64000)
                        last_error = LLMError("output truncated before content")
                        continue
                    last_error = LLMError("empty completion")
                    time.sleep(1.5 * (attempt + 1))
                    continue
                record = {
                    "content": content,
                    "usage": usage,
                    "model": data.get("model", model),
                    "finish_reason": finish,
                }
                if finish != "length":
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    cached.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                self._log(record, model, cached=False)
                return content
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:800]
                last_error = LLMError(f"HTTP {exc.code}: {detail}")
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    raise last_error from exc
            except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
                last_error = LLMError(f"{type(exc).__name__}: {exc}")
            time.sleep(1.5 * (attempt + 1))
        raise last_error or LLMError("unknown LLM failure")

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        text = self.chat(messages, json_mode=True, **kwargs)
        return parse_json_text(text)

    # ---------------------------------------------------------------- helpers
    def _log(self, record: dict, model: str, *, cached: bool) -> None:
        self.calls += 1
        if not self.log_path:
            return
        entry = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": record.get("model", model),
            "cached": cached,
            "usage": record.get("usage", {}),
            "finish_reason": record.get("finish_reason"),
        }
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def parse_json_text(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


def image_message(path: Path, text: str) -> dict:
    payload = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{payload}"}},
        ],
    }
