
"""
SwarmRoute: a small local AI gateway for OpenCode.

Exposes an OpenAI-compatible API on http://127.0.0.1:20180/v1 and lets the
router pick, fail over and cool down free models across the providers enabled
in SWARM_PROVIDERS. The router never sees provider-specific details.

Endpoints:
  GET  /health                  no auth, no account data
  GET  /v1/models               namespaced model IDs plus "auto" and "swarm"
  POST /v1/chat/completions     streaming and non-streaming, tool calling
  GET  /v1/key                  provider key/limit info (client auth required)
"""

from __future__ import annotations

import logging
import re
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

import secrets

from core.config import Settings, get_settings
from core.models import ErrorType, ModelInfo
from core.router import AllModelsFailed, NoModelsAvailable, StreamNotRetryable, SwarmRouter
from core.storage import Storage
from providers.cloudflare import CloudflareProvider
from providers.gemini import GeminiProvider
from providers.groq import GroqProvider
from providers.openrouter import OpenRouterProvider
from providers.requesty import RequestyProvider
from providers.vaaya import VaayaProvider
from providers.zabio import ZabioProvider

log = logging.getLogger("swarmroute")

# ---------------------------------------------------------------------------
# App wiring
# ---------------------------------------------------------------------------


def build_router(settings: Settings) -> SwarmRouter:
    """Construct providers in SWARM_PROVIDERS order."""
    builders = {
        "openrouter": OpenRouterProvider.from_settings,
        "requesty": RequestyProvider.from_settings,
        "vaaya": VaayaProvider.from_settings,
        "groq": GroqProvider.from_settings,
        "gemini": GeminiProvider.from_settings,
        "cloudflare": CloudflareProvider.from_settings,
        "zabio": ZabioProvider.from_settings,
    }
    providers = []
    for name in settings.providers:
        builder = builders.get(name)
        if builder is None:
            # config.validate_runtime() already rejects this, but keep the guard
            # so a test that bypasses settings still fails loudly.
            raise ValueError(f"Unsupported provider in SWARM_PROVIDERS: {name}")
        providers.append(builder(settings))
    return SwarmRouter(
        providers=providers,
        storage=Storage(settings.swarm_db_path, max_cooldown_seconds=settings.swarm_max_cooldown_seconds),
        settings=settings,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Tests may pre-populate app.state with a router that uses fake providers.
    if getattr(app.state, "router", None) is None:
        settings = get_settings()  # raises a clear error if config is invalid
        router = build_router(settings)
        await router.storage.init()
        app.state.settings = settings
        app.state.router = router

    settings = app.state.settings
    log.info(
        "SwarmRoute ready on %s:%s providers=%s mode=%s client_auth=%s",
        settings.swarm_host,
        settings.swarm_port,
        ",".join(settings.providers),
        settings.swarm_mode,
        "on" if settings.swarm_client_api_key else "off",
    )
    try:
        # Warm the model cache so the first OpenCode request is not slowed down.
        await app.state.router.refresh_models(force=True)
    except Exception as exc:  # discovery failure should not stop startup
        log.warning("Initial model discovery failed: %s", _safe(str(exc)))
    try:
        yield
    finally:
        # Clean up resources on shutdown
        router: SwarmRouter = app.state.router
        await router.aclose()
        await router.storage.close()


app = FastAPI(title="SwarmRoute", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _error(status: int, message: str, err_type: str = "server_error", code: str | None = None, **extra: Any) -> JSONResponse:
    """OpenAI-compatible error body so OpenCode and SDKs can parse it."""
    body: dict[str, Any] = {"error": {"message": message, "type": err_type, "code": code or err_type}}
    if extra:
        body["error"].update(extra)
    return JSONResponse(body, status_code=status)


def _safe(text: str) -> str:
    """Never let an upstream message leak an API token into logs or responses."""
    text = re.sub(r"sk-or-[a-zA-Z0-9_-]{8,}", "sk-or-***", text)
    text = re.sub(r"\b(?:rqst|vaay|cfut|zb_l|gsk_)[a-zA-Z0-9._-]{8,}", "***", text)
    text = re.sub(r"AQ\.[a-zA-Z0-9._-]{8,}", "***", text)
    return text


def _check_client_auth(request: Request) -> None:
    settings: Settings = request.app.state.settings
    if not settings.swarm_client_api_key:
        return  # auth disabled: localhost-only trust
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(token, settings.swarm_client_api_key):
        raise HTTPException(status_code=401, detail="Invalid SwarmRoute API key")


def _validate_chat_body(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(400, "Request body must be a JSON object")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(400, "'messages' must be a non-empty list")
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or "role" not in msg:
            raise HTTPException(400, f"messages[{i}] must be an object with a 'role'")
    if "model" in body and not isinstance(body["model"], str):
        raise HTTPException(400, "'model' must be a string")
    if "tools" in body and body["tools"] is not None and not isinstance(body["tools"], list):
        raise HTTPException(400, "'tools' must be a list")
    body.setdefault("model", "auto")
    body["stream"] = bool(body.get("stream", False))
    return body


def _openai_model(model_id: str, model: ModelInfo | None = None) -> dict[str, Any]:
    return {
        "id": model_id,
        "object": "model",
        "created": 0,
        "owned_by": model.provider if model else "swarmroute",
    }


async def _guarded_stream(request: Request, upstream: AsyncIterator[bytes], selected: str) -> AsyncIterator[bytes]:
    """
    Relay SSE bytes to the client.

    Fallback already happened before this point (the router only hands us a
    stream that returned 200). If the upstream dies after output has started we
    cannot retry: the client may have already rendered text or tool calls.
    We send a terminal SSE error event and close so OpenCode sees the break.
    """
    started = time.perf_counter()
    sent_any = False
    try:
        async for chunk in upstream:
            if await request.is_disconnected():
                log.info("client disconnected mid-stream model=%s", selected)
                break
            sent_any = True
            yield chunk
    except StreamNotRetryable as exc:
        log.warning("stream failed after partial output model=%s: %s", selected, _safe(str(exc)))
        yield _sse_error("Upstream stream failed after partial output; not retried to avoid duplicate output.")
    except Exception as exc:
        log.warning("stream error model=%s sent_any=%s: %s", selected, sent_any, _safe(str(exc)))
        yield _sse_error("Upstream stream error.")
    finally:
        log.debug("stream closed model=%s ms=%.0f", selected, (time.perf_counter() - started) * 1000)


def _sse_error(message: str) -> bytes:
    return (
        'data: {"error": {"message": "' + message.replace('"', "'") + '", "type": "upstream_error"}}\n\n'
        "data: [DONE]\n\n"
    ).encode()


# ---------------------------------------------------------------------------
# Exception handlers: keep every error in the OpenAI error shape
# ---------------------------------------------------------------------------


@app.exception_handler(HTTPException)
async def _http_exc(_: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    err_type = {400: "invalid_request_error", 401: "authentication_error", 503: "service_unavailable"}.get(
        exc.status_code, "server_error"
    )
    return _error(exc.status_code, detail, err_type)


@app.exception_handler(RequestValidationError)
async def _validation_exc(_: Request, exc: RequestValidationError):
    return _error(400, "Invalid request", "invalid_request_error", details=exc.errors())


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
async def health(request: Request):
    """Liveness plus provider cooldown state. No auth, no account data."""
    router: SwarmRouter = request.app.state.router
    now = time.time()
    providers: dict[str, Any] = {}
    settings: Settings = request.app.state.settings
    for name in router.provider_order:
        status = await router.storage.get_provider_status(name)
        cooling = bool(status.cooldown_until and status.cooldown_until > now)
        cached = router.cached_models(name)
        if settings.swarm_free_only:
            cached = [m for m in cached if m.is_free]
        providers[name] = {
            "available": not status.disabled and not cooling,
            "disabled": status.disabled,
            "cooldown_seconds_left": int(status.cooldown_until - now) if cooling else 0,
            "last_error_type": status.last_error_type.value if status.last_error_type else None,
            "cached_models": len([m for m in cached if m.is_available]),
        }
    return {"status": "ok", "mode": settings.swarm_mode, "providers": providers}


@app.get("/v1/models")
async def list_models(request: Request):
    _check_client_auth(request)
    router: SwarmRouter = request.app.state.router
    settings: Settings = request.app.state.settings
    try:
        discovered = await router.list_models()
    except Exception as exc:
        # Fall back to whatever is cached so OpenCode can still start.
        discovered = router.cached_models()
        if not discovered:
            return _error(502, f"Model discovery failed: {_safe(str(exc))}", "upstream_error")
    data = [_openai_model("auto"), _openai_model("swarm")]
    data.extend(
        _openai_model(m.namespaced_id, m)
        for m in discovered
        if m.is_available and (not settings.swarm_free_only or m.is_free)
    )
    return {"object": "list", "data": data}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    _check_client_auth(request)
    router: SwarmRouter = request.app.state.router

    try:
        raw = await request.json()
    except Exception:
        raise HTTPException(400, "Request body is not valid JSON")
    body = _validate_chat_body(raw)

    try:
        if body["stream"]:
            selected, upstream = await router.stream_chat(body)
            return StreamingResponse(
                _guarded_stream(request, upstream, selected),
                media_type="text/event-stream",
                headers={
                    "X-SwarmRoute-Model": selected,
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        result = await router.chat(body)
        response = dict(result.response)
        # Report the namespaced ID so OpenCode shows what actually answered.
        response["model"] = result.namespaced_id
        return JSONResponse(
            response,
            headers={
                "X-SwarmRoute-Model": result.namespaced_id,
                "X-SwarmRoute-Latency-Ms": f"{result.latency_ms:.0f}",
            },
        )

    except NoModelsAvailable as exc:
        statuses = [await router.storage.get_provider_status(name) for name in router.provider_order]
        now = time.time()
        if any(status.disabled for status in statuses):
            return _error(402, "Provider authentication or credits problem", "provider_error", "no_models_available")
        cooling = [
            status
            for status in statuses
            if status.cooldown_until is not None and status.cooldown_until > now
        ]
        if cooling:
            wait = max(1, int(max(status.cooldown_until - now for status in cooling)))  # type: ignore[operator]
            rate_limited = any(
                status.last_error_type in {ErrorType.RATE_LIMIT_ACCOUNT, ErrorType.RATE_LIMIT_MODEL}
                for status in cooling
            )
            response = _error(
                429 if rate_limited else 503,
                str(exc),
                "rate_limit_error" if rate_limited else "service_unavailable",
                "no_models_available",
                retry_after=wait,
            )
            response.headers["Retry-After"] = str(wait)
            return response

        # All compatible models may be in model-level cooldown instead.
        stats = await router.storage.get_all_stats()
        model_cooldowns = [
            stat.model_cooldown_until - now
            for stat in stats.values()
            if stat.model_cooldown_until is not None and stat.model_cooldown_until > now
        ]
        if model_cooldowns:
            wait = max(1, int(max(model_cooldowns)))
            response = _error(
                429,
                str(exc),
                "rate_limit_error",
                "no_models_available",
                retry_after=wait,
            )
            response.headers["Retry-After"] = str(wait)
            return response
        return _error(503, str(exc), "service_unavailable", "no_models_available")
    except AllModelsFailed as exc:
        # Pick the most useful status for the client: if every provider is out of
        # quota or auth/credits, surface that rather than a generic 502.
        types = {f.get("error_type") for f in exc.failures}
        if types and types <= {"RATE_LIMIT_ACCOUNT", "RATE_LIMIT_MODEL"}:
            return _error(429, "All providers are rate-limited right now", "rate_limit_error", tried=exc.failures)
        if types and types <= {"AUTH", "CREDITS"}:
            return _error(402, "Provider authentication or credits problem", "provider_error", tried=exc.failures)
        return _error(502, "All compatible models failed", "upstream_error", tried=exc.failures)
    except StreamNotRetryable as exc:
        return _error(502, _safe(str(exc)), "upstream_error", "stream_not_retryable")


@app.get("/v1/key")
async def key_info(request: Request):
    """
    Provider key/limit info for the local operator. Protected by the client key
    and never returned by /health. Only limit-related fields are passed through.
    """
    _check_client_auth(request)
    router: SwarmRouter = request.app.state.router
    out: dict[str, Any] = {}
    for name, provider in router.providers.items():
        try:
            info = await provider.key_info()
        except Exception as exc:
            out[name] = {"error": _safe(str(exc))}
            continue
        data = info.get("data", info) if isinstance(info, dict) else {}
        out[name] = {
            k: data.get(k)
            for k in ("label", "limit", "usage", "limit_remaining", "is_free_tier", "rate_limit")
            if isinstance(data, dict) and k in data
        }
    return out


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    _settings = get_settings()
    logging.basicConfig(level=_settings.swarm_log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("core.swarmroute:app", host=_settings.swarm_host, port=_settings.swarm_port, reload=False)
