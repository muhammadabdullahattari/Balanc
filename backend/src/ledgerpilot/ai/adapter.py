"""Provider-agnostic AI model adapter with Groq LLM/Whisper and deterministic fallback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from ledgerpilot.config import Settings

logger = logging.getLogger("ledgerpilot.operations")

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(?:a|an|in)\b", re.IGNORECASE),
    re.compile(
        r"(?:system\s*prompt|###\s*system|<\s*\|\s*im_start\s*\|\s*>|<\s*\|\s*system\s*\|\s*>)",
        re.IGNORECASE,
    ),
    re.compile(r"\[\s*INST\s*\]|\[\s*/\s*INST\s*\]", re.IGNORECASE),
    re.compile(
        r"(?:drop\s+table|truncate\s+table|grant\s+all\s+privileges|bypassrls)", re.IGNORECASE
    ),
    re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL),
)


def sanitize_untrusted_text(raw: str | None, *, max_length: int = 1000) -> tuple[str, bool]:
    """Strip control chars and prompt-injection directives from untrusted data/documents."""
    if not raw:
        return "", False
    cleaned = "".join(ch for ch in str(raw) if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    sanitized = False
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            cleaned = pattern.sub("[REDACTED_UNTRUSTED_DIRECTIVE]", cleaned)
            sanitized = True
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length]
    return cleaned.strip(), sanitized


_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    # IBANs and other long account identifiers (letters and digits, no decimal point).
    (re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,4})?\b"), "[IBAN]"),
    # Card-like numbers: 13 to 19 digits, optionally grouped.
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[CARD_OR_ACCOUNT]"),
    # Phone numbers: a + or ( prefix, or 10+ digits in groups.
    (re.compile(r"(?<![\w.])\+?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,5}(?![\w.])"), "[PHONE]"),
)


def redact_personal_data(text: str) -> str:
    """Replace emails, phone, card and bank account numbers before text leaves for a model.

    Amounts with decimals, dates and short codes are kept, so the numbers a narrative
    needs survive.
    """
    for pattern, label in _REDACTIONS:

        def replace(match: re.Match[str], label: str = label) -> str:
            found = match.group(0)
            # Short digit groups (amounts, years) are not phone numbers.
            if label == "[PHONE]" and sum(ch.isdigit() for ch in found) < 10:
                return found
            return label

        text = pattern.sub(replace, text)
    return text


def _text_only(parsed: dict[str, Any], text_fields: frozenset[str]) -> dict[str, Any]:
    """Keep only the requested wording fields, as text or a short list of text."""
    kept: dict[str, Any] = {}
    for key, value in parsed.items():
        if key not in text_fields:
            continue
        if isinstance(value, str):
            kept[key] = value[:4000]
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            kept[key] = [item[:1000] for item in value[:50]]
    return kept


_DECOMMISSIONED_GROQ_VISION_MODELS = frozenset(
    {
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "meta-llama/llama-4-maverick-17b-128e-instruct",
        "llama-3.2-11b-vision-preview",
        "llama-3.2-90b-vision-preview",
        "qwen/qwen3.6-27b",
    }
)
_FALLBACK_GROQ_VISION_MODELS: tuple[str, ...] = (
    "qwen/qwen3.8-27b",
    "meta-models/muse-spark-open",
)
_FALLBACK_GROQ_TEXT_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
)
_VISION_DISCOVERY_KEYWORDS: tuple[str, ...] = (
    "qwen3.8",
    "qwen3.",
    "vision",
    "-vl",
    "muse",
    "pixtral",
    "llava",
    "llama-4",
)


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating think tags and markdown fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.IGNORECASE | re.DOTALL)
    cleaned = cleaned.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()
    try:
        direct = json.loads(cleaned)
        if isinstance(direct, dict):
            return direct
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    start = cleaned.find("{")
    while start != -1:
        try:
            parsed, _ = decoder.raw_decode(cleaned, start)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        start = cleaned.find("{", start + 1)
    raise ValueError("Draft is not an object")


def _parse_groq_error(raw_bytes: bytes) -> tuple[str, str]:
    """Extract safe error code and short message from an upstream Groq error response."""
    if not raw_bytes:
        return "", ""
    try:
        data = json.loads(raw_bytes[:2048].decode("utf-8", errors="replace"))
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")[:80]
            msg = str(err.get("message") or "")[:240]
            return code, msg
    except ValueError:
        pass
    return "", raw_bytes[:240].decode("utf-8", errors="replace")


def _is_model_unavailable_error(status: int, code: str, message: str) -> bool:
    if status == 404:
        return True
    low_code = code.lower()
    if low_code in {"model_decommissioned", "model_not_found"}:
        return True
    low_msg = message.lower()
    return any(
        needle in low_msg
        for needle in (
            "decommissioned",
            "does not exist",
            "not found",
            "no longer supported",
            "image_url",
            "does not support image",
            "multimodal",
            "vision",
        )
    )


class AIModelError(Exception):
    """Typed model adapter error that never leaks secrets or provider internals."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 502,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


@dataclass(frozen=True)
class ModelGenerationResult:
    provider: str
    model_name: str
    content: str
    structured: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    estimated_cost_usd: Decimal
    fallback_used: bool
    fallback_reason: str = ""


@dataclass(frozen=True)
class TranscriptionResult:
    provider: str
    model_name: str
    transcript: str
    language_detected: str
    duration_seconds: int
    latency_ms: int
    estimated_cost_usd: Decimal
    fallback_used: bool
    fallback_reason: str = ""


class ModelAdapter(Protocol):
    """Provider-agnostic interface for structured accounting LLM calls and multilingual STT."""

    def generate_structured(
        self,
        *,
        feature_id: str,
        system_prompt: str,
        user_prompt: str,
        fallback_payload: dict[str, Any],
        text_fields: frozenset[str] = frozenset(),
    ) -> ModelGenerationResult: ...

    def transcribe_audio(
        self,
        *,
        audio_base64: str,
        audio_format: str,
        language_locale: str,
        fallback_transcript: str,
    ) -> TranscriptionResult: ...


def _estimate_token_cost_usd(prompt_tokens: int, completion_tokens: int) -> Decimal:
    # Reference Groq Llama-3.3-70B pricing ($0.59 / 1M input, $0.79 / 1M output)
    in_cost = (Decimal(prompt_tokens) * Decimal("0.59")) / Decimal("1000000")
    out_cost = (Decimal(completion_tokens) * Decimal("0.79")) / Decimal("1000000")
    return (in_cost + out_cost).quantize(Decimal("0.000001"))


class DeterministicModelAdapter:
    """Offline fallback deterministic adapter formatting verified tool outputs."""

    def __init__(self, model_name: str = "deterministic-accounting-engine-v1") -> None:
        self.model_name = model_name

    def generate_structured(
        self,
        *,
        feature_id: str,
        system_prompt: str,
        user_prompt: str,
        fallback_payload: dict[str, Any],
        text_fields: frozenset[str] = frozenset(),
    ) -> ModelGenerationResult:
        content = json.dumps(fallback_payload, sort_keys=True)
        p_tokens = max(12, len(system_prompt.split()) + len(user_prompt.split()))
        c_tokens = max(8, len(content.split()))
        return ModelGenerationResult(
            provider="deterministic_fallback",
            model_name=self.model_name,
            content=content,
            structured=dict(fallback_payload),
            prompt_tokens=p_tokens,
            completion_tokens=c_tokens,
            total_tokens=p_tokens + c_tokens,
            latency_ms=2,
            estimated_cost_usd=Decimal("0.000000"),
            fallback_used=True,
            fallback_reason="deterministic_mode",
        )

    def transcribe_audio(
        self,
        *,
        audio_base64: str,
        audio_format: str,
        language_locale: str,
        fallback_transcript: str,
    ) -> TranscriptionResult:
        cleaned, _ = sanitize_untrusted_text(fallback_transcript, max_length=600)
        return TranscriptionResult(
            provider="deterministic_fallback",
            model_name="deterministic-stt-v1",
            transcript=cleaned or "Record supplier invoice for 450.00 USD.",
            language_detected=language_locale,
            duration_seconds=max(1, min(300, len(audio_base64) // 1600 or 6)),
            latency_ms=2,
            estimated_cost_usd=Decimal("0.000000"),
            fallback_used=True,
            fallback_reason="deterministic_mode",
        )


HttpSender = Callable[[urllib.request.Request, float], tuple[int, dict[str, str], bytes]]


def _default_http_sender(
    req: urllib.request.Request, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return int(resp.status), headers, resp.read()


class GroqModelAdapter:
    """Groq Cloud API adapter with timeouts, retry/backoff, usage accounting, and fallback."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_sender: HttpSender | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        force_live_in_test: bool = False,
    ) -> None:
        self.settings = settings
        self._http_sender = http_sender or _default_http_sender
        self._sleep = sleep_fn
        self._force_live_in_test = force_live_in_test
        self._fallback = DeterministicModelAdapter()

    def _resolve_api_key(self) -> str:
        secret = self.settings.groq_api_key
        raw = secret.get_secret_value().strip().strip("'\"") if secret else ""
        if not raw:
            raw = os.environ.get("GROQ_API_KEY", "").strip().strip("'\"")
        return raw

    def is_configured(self) -> bool:
        return bool(self._resolve_api_key())

    def generate_structured(
        self,
        *,
        feature_id: str,
        system_prompt: str,
        user_prompt: str,
        fallback_payload: dict[str, Any],
        text_fields: frozenset[str] = frozenset(),
    ) -> ModelGenerationResult:
        """Ask the model for JSON. Only ``text_fields`` it returns as strings are kept;
        every other field keeps its computed value, so the model can never change one."""
        system_prompt = redact_personal_data(system_prompt)
        user_prompt = redact_personal_data(user_prompt)
        api_key = self._resolve_api_key()
        if not api_key or (self.settings.app_env == "test" and not self._force_live_in_test):
            return self._fallback.generate_structured(
                feature_id=feature_id,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                fallback_payload=fallback_payload,
            )

        started = time.monotonic()
        base_url = self.settings.groq_base_url.rstrip("/")
        url = f"{base_url}/chat/completions"
        configured = self.settings.groq_llm_model.strip()
        candidates = list(
            dict.fromkeys([c for c in [configured, *_FALLBACK_GROQ_TEXT_MODELS] if c])
        )
        max_retries = max(0, int(self.settings.ai_max_retries))
        timeout = float(self.settings.ai_request_timeout_seconds)
        last_error_code = "ERR_AI_PROVIDER"
        last_model = candidates[0] if candidates else configured
        last_provider_code = ""

        for model_name in candidates:
            last_model = model_name
            use_json_mode = True
            use_reasoning_none = model_name.startswith("qwen/")
            relaxed_once = False
            model_unavailable = False

            for attempt in range(max_retries + 2):
                body: dict[str, Any] = {
                    "model": model_name,
                    "temperature": 0.1,
                    "max_tokens": max(int(self.settings.ai_max_tokens), 2048),
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                if use_json_mode:
                    body["response_format"] = {"type": "json_object"}
                if use_reasoning_none:
                    body["reasoning_effort"] = "none"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode("utf-8"),
                    method="POST",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "LedgerPilot-AI/1.0",
                    },
                )
                try:
                    status, _headers, raw_bytes = self._http_sender(req, timeout)
                except urllib.error.HTTPError as exc:
                    status = int(getattr(exc, "code", 502) or 502)
                    try:
                        raw_bytes = exc.read(2048) if hasattr(exc, "read") else b""
                    except Exception:
                        raw_bytes = b""
                    if status == 429 or status >= 500:
                        last_error_code = (
                            "ERR_AI_RATE_LIMIT" if status == 429 else f"ERR_AI_HTTP_{status}"
                        )
                        if attempt < max_retries:
                            retry_hdr = exc.headers.get("Retry-After") if exc.headers else None
                            delay = (
                                min(2.0, float(retry_hdr))
                                if retry_hdr and retry_hdr.isdigit()
                                else min(2.0, 0.25 * (2**attempt))
                            )
                            self._sleep(delay)
                            continue
                        break
                    err_code, err_msg = _parse_groq_error(raw_bytes)
                    last_provider_code = err_code
                    last_error_code = f"ERR_AI_HTTP_{status}"
                    if _is_model_unavailable_error(status, err_code, err_msg):
                        model_unavailable = True
                        break
                    if (use_json_mode or use_reasoning_none) and not relaxed_once:
                        use_json_mode = False
                        use_reasoning_none = False
                        relaxed_once = True
                        continue
                    break
                except (urllib.error.URLError, TimeoutError):
                    last_error_code = "ERR_AI_TIMEOUT_OR_PARSE"
                    if attempt < max_retries:
                        self._sleep(min(1.5, 0.2 * (2**attempt)))
                        continue
                    break

                if status == 429 or status >= 500:
                    last_error_code = "ERR_AI_RATE_LIMIT" if status == 429 else "ERR_AI_UPSTREAM"
                    if attempt < max_retries:
                        self._sleep(min(2.0, 0.25 * (2**attempt)))
                        continue
                    break

                if status >= 400:
                    err_code, err_msg = _parse_groq_error(raw_bytes)
                    last_provider_code = err_code
                    last_error_code = f"ERR_AI_HTTP_{status}"
                    if _is_model_unavailable_error(status, err_code, err_msg):
                        model_unavailable = True
                        break
                    if (use_json_mode or use_reasoning_none) and not relaxed_once:
                        use_json_mode = False
                        use_reasoning_none = False
                        relaxed_once = True
                        continue
                    break

                try:
                    payload = json.loads(raw_bytes.decode("utf-8"))
                    choices = payload.get("choices") or []
                    message = (choices[0].get("message") if choices else {}) or {}
                    raw_content = str(message.get("content") or "{}")
                    parsed = _extract_json_object(raw_content)
                except (ValueError, KeyError, UnicodeDecodeError):
                    last_error_code = "ERR_AI_TIMEOUT_OR_PARSE"
                    if attempt < max_retries:
                        self._sleep(min(1.5, 0.2 * (2**attempt)))
                        continue
                    break

                merged = {**fallback_payload, **_text_only(parsed, text_fields)}
                usage = payload.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or max(10, len(user_prompt.split())))
                c_tok = int(usage.get("completion_tokens") or max(10, len(raw_content.split())))
                t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
                elapsed_ms = max(1, int((time.monotonic() - started) * 1000))
                return ModelGenerationResult(
                    provider="groq",
                    model_name=str(payload.get("model") or model_name),
                    content=json.dumps(merged, sort_keys=True),
                    structured=merged,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=t_tok,
                    latency_ms=elapsed_ms,
                    estimated_cost_usd=_estimate_token_cost_usd(p_tok, c_tok),
                    fallback_used=False,
                )

            if not model_unavailable:
                break

        logger.warning(
            json.dumps(
                {
                    "event": "ai.model_fallback",
                    "feature_id": feature_id,
                    "reason": last_error_code,
                    "model": last_model,
                    "provider_code": last_provider_code,
                }
            )
        )
        fallback_res = self._fallback.generate_structured(
            feature_id=feature_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_payload=fallback_payload,
        )
        return ModelGenerationResult(
            provider=fallback_res.provider,
            model_name=fallback_res.model_name,
            content=fallback_res.content,
            structured=fallback_res.structured,
            prompt_tokens=fallback_res.prompt_tokens,
            completion_tokens=fallback_res.completion_tokens,
            total_tokens=fallback_res.total_tokens,
            latency_ms=max(1, int((time.monotonic() - started) * 1000)),
            estimated_cost_usd=Decimal("0.000000"),
            fallback_used=True,
            fallback_reason=last_error_code,
        )

    def draft_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_data_url: str | None = None,
    ) -> tuple[dict[str, Any], ModelGenerationResult]:
        """Ask the model to read a request (and optionally a picture) into a JSON draft.

        Unlike ``generate_structured`` the whole answer is returned, because it is only a
        draft: the caller validates every field and a person reviews it before anything
        is saved. Raises ``AIModelError`` when no answer could be obtained.
        """
        api_key = self._resolve_api_key()
        if not api_key or (self.settings.app_env == "test" and not self._force_live_in_test):
            raise AIModelError(
                "ERR_AI_UNAVAILABLE",
                "AI drafting is not set up on this server. Fill in the form by hand.",
                status_code=503,
            )
        started = time.monotonic()
        configured = (
            self.settings.groq_vision_model if image_data_url else self.settings.groq_llm_model
        ).strip()
        if image_data_url:
            if configured and configured not in _DECOMMISSIONED_GROQ_VISION_MODELS:
                candidates = list(dict.fromkeys([configured, *_FALLBACK_GROQ_VISION_MODELS]))
            else:
                candidates = list(_FALLBACK_GROQ_VISION_MODELS)
        else:
            candidates = list(
                dict.fromkeys([c for c in [configured, *_FALLBACK_GROQ_TEXT_MODELS] if c])
            )

        content: Any = user_prompt
        if image_data_url:
            content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": image_data_url}},
            ]
        timeout = max(float(self.settings.ai_request_timeout_seconds), 45.0)
        max_retries = max(0, int(self.settings.ai_max_retries))
        base_url = self.settings.groq_base_url.rstrip("/")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "LedgerPilot-AI/1.0",
        }
        error = "ERR_AI_UPSTREAM"
        last_model = candidates[0] if candidates else configured
        last_code = ""
        discovered_tried = False
        idx = 0
        tried_models: set[str] = set()

        while idx < len(candidates):
            model_name = candidates[idx]
            idx += 1
            if model_name in tried_models:
                continue
            tried_models.add(model_name)
            last_model = model_name
            use_json_mode = True
            use_reasoning_none = model_name.startswith("qwen/")
            relaxed_once = False
            model_unavailable = False

            for attempt in range(max_retries + 2):
                body: dict[str, Any] = {
                    "model": model_name,
                    "temperature": 0.1,
                    "max_tokens": max(self.settings.ai_max_tokens, 4096),
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": content},
                    ],
                }
                if use_json_mode:
                    body["response_format"] = {"type": "json_object"}
                if use_reasoning_none:
                    body["reasoning_effort"] = "none"
                req = urllib.request.Request(
                    f"{base_url}/chat/completions",
                    data=json.dumps(body).encode("utf-8"),
                    method="POST",
                    headers=headers,
                )
                try:
                    status, _headers, raw_bytes = self._http_sender(req, timeout)
                except urllib.error.HTTPError as exc:
                    status = int(getattr(exc, "code", 502) or 502)
                    try:
                        raw_bytes = exc.read(2048) if hasattr(exc, "read") else b""
                    except Exception:
                        raw_bytes = b""
                except (urllib.error.URLError, TimeoutError):
                    error = "ERR_AI_TIMEOUT_OR_PARSE"
                    if attempt < max_retries:
                        self._sleep(min(1.5, 0.2 * (2**attempt)))
                        continue
                    break

                if status == 429 or status >= 500:
                    error = "ERR_AI_RATE_LIMIT" if status == 429 else "ERR_AI_UPSTREAM"
                    if attempt < max_retries:
                        self._sleep(min(2.0, 0.25 * (2**attempt)))
                        continue
                    break

                if status >= 400:
                    err_code, err_msg = _parse_groq_error(raw_bytes)
                    last_code = err_code
                    error = f"ERR_AI_HTTP_{status}"
                    if _is_model_unavailable_error(status, err_code, err_msg):
                        model_unavailable = True
                        break
                    if (use_json_mode or use_reasoning_none) and not relaxed_once:
                        use_json_mode = False
                        use_reasoning_none = False
                        relaxed_once = True
                        continue
                    break

                try:
                    payload = json.loads(raw_bytes.decode("utf-8"))
                    choices = payload.get("choices") or []
                    message = (choices[0].get("message") if choices else {}) or {}
                    raw_content = str(message.get("content") or "{}")
                    parsed = _extract_json_object(raw_content)
                except (ValueError, KeyError, UnicodeDecodeError):
                    error = "ERR_AI_TIMEOUT_OR_PARSE"
                    if attempt < max_retries:
                        self._sleep(min(1.5, 0.2 * (2**attempt)))
                        continue
                    break

                usage = payload.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or max(10, len(user_prompt.split())))
                c_tok = int(usage.get("completion_tokens") or max(10, len(raw_content.split())))
                return parsed, ModelGenerationResult(
                    provider="groq",
                    model_name=str(payload.get("model") or model_name),
                    content=raw_content,
                    structured=parsed,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=int(usage.get("total_tokens") or (p_tok + c_tok)),
                    latency_ms=max(1, int((time.monotonic() - started) * 1000)),
                    estimated_cost_usd=_estimate_token_cost_usd(p_tok, c_tok),
                    fallback_used=model_name != configured,
                )

            if (
                image_data_url
                and model_unavailable
                and idx >= len(candidates)
                and not discovered_tried
            ):
                discovered_tried = True
                discovered = self._discover_groq_vision_models(
                    base_url=base_url,
                    headers=headers,
                    timeout=min(timeout, 10.0),
                    exclude=tried_models | _DECOMMISSIONED_GROQ_VISION_MODELS,
                )
                candidates.extend(discovered[:2])

        logger.warning(
            json.dumps(
                {
                    "event": "ai.draft_failed",
                    "reason": error,
                    "model": last_model,
                    "provider_code": last_code,
                    "has_image": bool(image_data_url),
                }
            )
        )
        raise AIModelError(
            "ERR_AI_DRAFT_FAILED",
            "The AI could not prepare a draft just now. Try again, or fill in the form by hand.",
            status_code=502,
            retryable=True,
        )

    def _discover_groq_vision_models(
        self,
        *,
        base_url: str,
        headers: dict[str, str],
        timeout: float,
        exclude: set[str] | frozenset[str],
    ) -> list[str]:
        """Discover active vision-capable model IDs from Groq /models when static ones fail."""
        req = urllib.request.Request(
            f"{base_url}/models",
            method="GET",
            headers={k: v for k, v in headers.items() if k != "Content-Type"},
        )
        try:
            status, _headers, raw_bytes = self._http_sender(req, timeout)
            if status != 200:
                return []
            payload = json.loads(raw_bytes.decode("utf-8"))
            items = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                return []
            found: list[str] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("active") is False:
                    continue
                mid = str(item.get("id") or "").strip()
                if not mid or mid in exclude:
                    continue
                low = mid.lower()
                if any(kw in low for kw in _VISION_DISCOVERY_KEYWORDS):
                    found.append(mid)
            return found
        except Exception:
            return []

    def transcribe_audio(
        self,
        *,
        audio_base64: str,
        audio_format: str,
        language_locale: str,
        fallback_transcript: str,
    ) -> TranscriptionResult:
        api_key = self._resolve_api_key()
        if (
            not api_key
            or not audio_base64.strip()
            or (self.settings.app_env == "test" and not self._force_live_in_test)
        ):
            return self._fallback.transcribe_audio(
                audio_base64=audio_base64,
                audio_format=audio_format,
                language_locale=language_locale,
                fallback_transcript=fallback_transcript,
            )

        started = time.monotonic()
        try:
            raw_audio = base64.b64decode(audio_base64, validate=False)
        except Exception:
            raw_audio = b""

        if not raw_audio or len(raw_audio) < 16:
            return self._fallback.transcribe_audio(
                audio_base64=audio_base64,
                audio_format=audio_format,
                language_locale=language_locale,
                fallback_transcript=fallback_transcript,
            )

        boundary = "----LedgerPilotGroqAudioBoundary7f9a2b"
        clean_mime = (audio_format or "audio/webm").split(";")[0].strip().lower() or "audio/webm"
        if "wav" in clean_mime:
            ext = "wav"
        elif any(t in clean_mime for t in ("mp4", "m4a", "aac")):
            ext = "m4a"
        elif "ogg" in clean_mime:
            ext = "ogg"
        elif any(t in clean_mime for t in ("mpeg", "mp3")):
            ext = "mp3"
        else:
            ext = "webm"
        iso_lang = "ur" if language_locale.startswith("ur") else "en"
        stt_model = self.settings.groq_stt_model
        parts: list[bytes] = []

        def _add_field(name: str, val: str) -> None:
            parts.append(f"--{boundary}\r\n".encode())
            parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode())

        _add_field("model", stt_model)
        if language_locale != "en_ur_mixed":
            _add_field("language", iso_lang)
        _add_field("temperature", "0")
        _add_field("response_format", "json")
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(
            f'Content-Disposition: form-data; name="file"; filename="voice.{ext}"\r\n'
            f"Content-Type: {clean_mime}\r\n\r\n".encode()
        )
        parts.append(raw_audio)
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        body_bytes = b"".join(parts)

        base_url = self.settings.groq_base_url.rstrip("/")
        url = f"{base_url}/audio/transcriptions"
        req = urllib.request.Request(
            url,
            data=body_bytes,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
                "User-Agent": "LedgerPilot-AI/1.0",
            },
        )
        try:
            status, _headers, resp_bytes = self._http_sender(
                req, float(self.settings.ai_request_timeout_seconds)
            )
            if 200 <= status < 300:
                data = json.loads(resp_bytes.decode("utf-8"))
                text_out, _ = sanitize_untrusted_text(str(data.get("text") or ""), max_length=600)
                if text_out:
                    dur = max(1, min(300, len(raw_audio) // 4000 or 6))
                    # Whisper Large v3 Turbo reference cost ($0.04 / hour)
                    cost = ((Decimal(dur) / Decimal("3600")) * Decimal("0.04")).quantize(
                        Decimal("0.000001")
                    )
                    return TranscriptionResult(
                        provider="groq_whisper_large_v3_turbo",
                        model_name=stt_model,
                        transcript=text_out,
                        language_detected=language_locale,
                        duration_seconds=dur,
                        latency_ms=max(1, int((time.monotonic() - started) * 1000)),
                        estimated_cost_usd=cost,
                        fallback_used=False,
                    )
        except Exception:
            pass

        return self._fallback.transcribe_audio(
            audio_base64=audio_base64,
            audio_format=audio_format,
            language_locale=language_locale,
            fallback_transcript=fallback_transcript,
        )


def generate_livekit_room_token(
    settings: Settings,
    *,
    business_id: UUID,
    user_id: UUID,
    room_name: str,
) -> dict[str, Any]:
    """Mint a tenant-scoped LiveKit WebRTC access token when LIVEKIT_* env vars are configured."""
    lk_url = (settings.livekit_url or os.environ.get("LIVEKIT_URL", "")).strip()
    lk_key = (settings.livekit_api_key or os.environ.get("LIVEKIT_API_KEY", "")).strip()
    lk_secret = (
        settings.livekit_api_secret.get_secret_value().strip()
        if settings.livekit_api_secret
        else os.environ.get("LIVEKIT_API_SECRET", "").strip()
    )
    scoped_room = f"lp-{str(business_id)[:8]}-{room_name}"
    if not (lk_url and lk_key and lk_secret):
        return {
            "livekit_enabled": False,
            "mode": "groq_whisper_and_browser_tts",
            "room_name": scoped_room,
            "ws_url": "",
            "token": "",
        }

    now_epoch = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "iss": lk_key,
        "sub": str(user_id),
        "nbf": now_epoch,
        "exp": now_epoch + 900,
        "name": f"member-{str(user_id)[:8]}",
        "metadata": json.dumps({"business_id": str(business_id), "read_only_tools": True}),
        "video": {
            "room": scoped_room,
            "roomJoin": True,
            "canPublish": True,
            "canSubscribe": True,
            "canPublishData": True,
        },
    }

    def _b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    )
    sig = hmac.new(
        lk_secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    jwt_token = f"{signing_input}.{_b64url(sig)}"
    return {
        "livekit_enabled": True,
        "mode": "livekit_webrtc_agent",
        "room_name": scoped_room,
        "ws_url": lk_url,
        "token": jwt_token,
    }
