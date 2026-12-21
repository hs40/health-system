"""LLM 适配器：通用 OpenAI 兼容客户端（默认 DeepSeek），支持自适应 JSON 模式与推理模型降级。"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from app.config import Settings
from app.errors import AppError
from app.schemas.enums import ErrorCode

logger = logging.getLogger("hs.adapters.llm")

DEFAULT_SCOPE = "aggregated_daily_metrics"
_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_REASONING_MIN_MAX_TOKENS = 8192


@dataclass(frozen=True, slots=True)
class LlmRuntimeConfig:
    """运行时生效的 LLM 连接配置（来自数据库覆盖或 Settings 默认）。"""

    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str | None = None
    model_daily: str = "deepseek-chat"
    model_reasoning: str = "deepseek-reasoner"
    timeout_sec: float = 90.0


def _is_reasoning_model(model: str) -> bool:
    low = model.lower()
    return any(tok in low for tok in ("reasoner", "o1-", "o3-", "o4-", "r1"))


class LlmAdapter:
    """通用 OpenAI 兼容 LLM 客户端。"""

    def __init__(self, settings: Settings, *, runtime: LlmRuntimeConfig | None = None) -> None:
        self.settings = settings
        raw_key = getattr(settings, "llm_api_key", None)
        self.runtime = runtime or LlmRuntimeConfig(
            provider=getattr(settings, "llm_provider", "deepseek"),
            base_url=getattr(settings, "llm_base_url", "https://api.deepseek.com/v1"),
            api_key=(raw_key.get_secret_value().strip() if raw_key is not None else None) or None,
            model_daily=getattr(settings, "llm_model_daily", "deepseek-chat"),
            model_reasoning=getattr(settings, "llm_model_reasoning", "deepseek-reasoner"),
            timeout_sec=float(getattr(settings, "llm_timeout_sec", 90.0)),
        )
        self._client: Any | None = None

    @property
    def ready(self) -> bool:
        return bool(self.runtime.api_key and self.runtime.api_key.strip())

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.ready:
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, "未配置 LLM API Key")
        from openai import OpenAI

        self._client = OpenAI(
            api_key=self.runtime.api_key,
            base_url=self.runtime.base_url,
            timeout=self.runtime.timeout_sec,
            max_retries=1,
        )
        return self._client

    def _build_kwargs(
        self,
        used_model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        for_json: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        is_reasoning = _is_reasoning_model(used_model)
        eff_tokens = (
            max(max_tokens, _REASONING_MIN_MAX_TOKENS)
            if (for_json and is_reasoning)
            else max_tokens
        )
        kwargs: dict[str, Any] = {
            "model": used_model, "messages": messages, "max_tokens": eff_tokens,
        }
        if not is_reasoning:
            kwargs["temperature"] = temperature
        return kwargs, is_reasoning

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 1200,
    ) -> str:
        """普通对话，返回文本。"""
        used_model = model or self.runtime.model_daily
        kwargs, _ = self._build_kwargs(
            used_model, messages, temperature=temperature, max_tokens=max_tokens
        )
        try:
            resp = self._get_client().chat.completions.create(**kwargs)
        except Exception as e:  # noqa: BLE001
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, f"LLM 调用失败：{e}") from e
        if not getattr(resp, "choices", None):
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, "LLM 返回空 choices")
        return resp.choices[0].message.content or ""

    def _create_json_completion(
        self,
        client: Any,
        used_model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
    ) -> Any:
        base_kwargs, is_reasoning = self._build_kwargs(
            used_model, messages, temperature=temperature, max_tokens=max_tokens, for_json=True
        )
        if is_reasoning:
            return client.chat.completions.create(**base_kwargs)
        try:
            return client.chat.completions.create(
                **base_kwargs, response_format={"type": "json_object"}
            )
        except Exception as first_exc:  # noqa: BLE001
            msg = str(first_exc).lower()
            is_400 = getattr(first_exc, "status_code", None) == 400 or "400" in msg
            format_hints = ("response_format", "json_object", "not supported", "unsupported")
            if is_400 and any(k in msg for k in format_hints):
                logger.info(
                    "模型 %s 不支持 response_format=json_object，降级纯文本提取", used_model
                )
                return client.chat.completions.create(**base_kwargs)
            raise

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2000,
        required_keys: tuple[str, ...] = (),
    ) -> dict:
        """要求 JSON 输出并严格校验；不合规抛 ``E_LLM_INVALID_OUTPUT``。"""
        client = self._get_client()
        used_model = model or self.runtime.model_daily
        started = time.time()
        try:
            resp = self._create_json_completion(
                client, used_model, messages, temperature=temperature, max_tokens=max_tokens
            )
        except Exception as e:  # noqa: BLE001
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, f"LLM 调用失败：{e}") from e
        latency_ms = int((time.time() - started) * 1000)
        if not getattr(resp, "choices", None):
            raise AppError(ErrorCode.EXTERNAL_UNKNOWN, "LLM 返回空 choices")
        choice = resp.choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        content = choice.message.content or ""

        data = _parse_json(content)
        if data is None:
            if finish_reason == "length":
                logger.warning(
                    "LLM JSON 解析失败：输出因达到 max_tokens 上限被截断 model=%s latency=%dms",
                    used_model,
                    latency_ms,
                )
            raise AppError(
                ErrorCode.LLM_INVALID_OUTPUT,
                "LLM 输出不是合法 JSON",
                {
                    "raw_preview": content[:300],
                    "model": used_model,
                    "latency_ms": latency_ms,
                    "finish_reason": finish_reason,
                },
            )
        missing = [k for k in required_keys if k not in data]
        if missing:
            raise AppError(
                ErrorCode.LLM_INVALID_OUTPUT,
                f"LLM 输出缺少必需字段：{'、'.join(missing)}",
                {"model": used_model, "latency_ms": latency_ms, "keys": list(data.keys())},
            )
        logger.info("LLM 调用成功 model=%s latency=%dms", used_model, latency_ms)
        return data

    def test_connection(self, model: str | None = None) -> dict[str, Any]:
        """测试通用大模型 API 连通性与 JSON 输出。"""
        used_model = model or self.runtime.model_daily
        started = time.time()
        try:
            out = self.chat_json(
                [
                    {"role": "system", "content": 'Reply with a JSON object: {"ok": true}.'},
                    {"role": "user", "content": "ping"},
                ],
                model=used_model,
                temperature=0.0,
                max_tokens=120,
                required_keys=(),
            )
            return {
                "ok": True,
                "provider": self.runtime.provider,
                "model": used_model,
                "latency_ms": int((time.time() - started) * 1000),
                "reply_keys": list(out.keys()),
                "error": None,
            }
        except AppError as exc:
            return {
                "ok": False,
                "provider": self.runtime.provider,
                "model": used_model,
                "latency_ms": int((time.time() - started) * 1000),
                "reply_keys": [],
                "error": exc.message,
            }


def _parse_json(content: str) -> dict | None:
    """容错解析：剥离 <think> 块与代码围栏后解析，失败则截取首个 ``{...}`` 块。"""
    text = _THINK_RE.sub("", content).strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    brace = text[text.find("{") : text.rfind("}") + 1] if "{" in text and "}" in text else ""
    for candidate in (text, brace):
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None
