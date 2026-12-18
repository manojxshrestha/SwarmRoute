"""
SwarmRoute router: model selection, failover, cooldown and streaming.

The router knows nothing about OpenRouter. It works with Provider instances,
normalized ModelInfo records, provider-aware stats and normalized ProviderError
types. Adding a provider later changes nothing in this file.

Failover rules:
  model-level errors   -> cool down that model, try the next compatible model
  provider-level errors-> cool down (or disable) the provider, skip all of its
                          models, continue with the next provider
  BAD_REQUEST          -> stop, the request itself is wrong
  streaming            -> may only fail over before the first byte reaches the
                          client; after that, retrying would duplicate output
"""

from __future__ import annotations

import asyncio
import logging
import time
from enum import StrEnum
from typing import Any, AsyncIterator, Iterable

from core.config import Settings
from core.models import (
    ChatResult,
    CompletionFailure,
    ErrorType,
    ModelInfo,
    ModelStats,
    ProviderError,
    RankedModel,
    RequestRequirements,
    infer_model_quality,
    request_requirements,
)
from providers.base import (
    Provider,
    ProviderResponse,
    ProviderStream,
    ProviderTransportError,
)
from core.storage import Storage

log = logging.getLogger("swarmroute.router")


class RouterError(Exception):
    """Base class for routing failures."""


class NoModelsAvailable(RouterError):
    """Nothing compatible to try: everything is cooling down, filtered or absent."""


class AllModelsFailed(RouterError):
    def __init__(self, failures: list[dict[str, Any]]) -> None:
        self.failures = failures
        summary = ", ".join(f"{f['namespaced_id']}={f['error_type']}" for f in failures[:5]) or "none"
        super().__init__(f"All compatible models failed ({summary})")


class StreamNotRetryable(RouterError):
    """Upstream died after bytes already reached the client. Never retried."""


class ErrorAction(StrEnum):
    """What the attempt loop should do after handling an upstream error."""

    NEXT = "next"
    RETRY_SAME_MODEL = "retry_same_model"


class SwarmRouter:
    def __init__(self, providers: list[Provider], storage: Storage, settings: Settings) -> None:
        if not providers:
            raise ValueError("SwarmRouter requires at least one provider")
        self.providers: dict[str, Provider] = {p.name: p for p in providers}
        self.provider_order: list[str] = [p.name for p in providers]
        self.storage = storage
        self.settings = settings

        self._models: dict[str, list[ModelInfo]] = {}
        self._fetched_at: dict[str, float] = {}
        self._refresh_lock = asyncio.Lock()
        # Capability corrections learned at runtime, e.g. a model that claims
        # tool support in metadata but rejects tools at request time.
        self._no_tools: set[str] = set()

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    async def refresh_models(self, force: bool = False) -> list[ModelInfo]:
        now = time.time()
        async with self._refresh_lock:
            for name in self.provider_order:
                age = now - self._fetched_at.get(name, 0.0)
                if not force and name in self._models and age < self.settings.swarm_model_refresh_seconds:
                    continue

                provider = self.providers[name]
                try:
                    models = await provider.list_models()
                except Exception as exc:
                    # Discovery failure must not take the gateway down. Fall back
                    # to memory, then to the SQLite cache from a previous run.
                    log.warning("model discovery failed for %s: %s", name, exc)
                    if name not in self._models:
                        cached = await self.storage.get_models(provider=name)
                        if cached:
                            self._models[name] = cached
                            log.info("using %d cached models for %s", len(cached), name)
                    continue

                models = [m for m in models if m.provider == name]
                self._models[name] = models
                self._fetched_at[name] = now
                await self.storage.upsert_models(models)
                await self.storage.mark_models_unavailable(name, [m.model_id for m in models])
                log.info("discovered %d models for %s", len(models), name)

        return self.cached_models()

    async def list_models(self) -> list[ModelInfo]:
        return await self.refresh_models(force=False)

    def cached_models(self, provider: str | None = None) -> list[ModelInfo]:
        """In-memory snapshot. Never hits the network; used by /health and fallbacks."""
        if provider is not None:
            return list(self._models.get(provider, []))
        out: list[ModelInfo] = []
        for name in self.provider_order:
            out.extend(self._models.get(name, []))
        return out

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    async def select_models(
        self,
        body: dict[str, Any],
        requested_model: str | None = None,
        exclude: Iterable[str] = (),
        min_context_tokens: int | None = None,
        require_tools: bool | None = None,
    ) -> list[RankedModel]:
        """Ranked, compatible candidates. Best first. Empty list means nothing to try."""
        requested = (requested_model or body.get("model") or "auto").strip()
        reqs = request_requirements(body)
        if require_tools is not None:
            reqs = reqs.model_copy(update={"requires_tools": require_tools})
        if min_context_tokens is not None:
            reqs = reqs.model_copy(update={"required_context_tokens": min_context_tokens})

        await self.refresh_models(force=False)
        candidates = self._candidate_pool(requested)
        if not candidates:
            return []

        stats = await self.storage.get_all_stats()
        available_providers = await self._available_providers()
        excluded = set(exclude)
        now = time.time()

        ranked: list[RankedModel] = []
        for model in candidates:
            ns = model.namespaced_id
            if ns in excluded:
                continue
            if model.provider not in self.providers or model.provider not in available_providers:
                continue
            if not model.is_available:
                continue
            if self.settings.swarm_free_only and not model.is_free:
                continue
            if reqs.requires_tools and (not model.supports_tools or ns in self._no_tools):
                continue
            if reqs.requires_streaming and not model.supports_streaming:
                continue
            if reqs.required_context_tokens and model.context_length and model.context_length < reqs.required_context_tokens:
                continue

            stat = stats.get((model.provider, model.model_id)) or ModelStats(
                provider=model.provider, model_id=model.model_id
            )
            if stat.is_cooling_down(now):
                continue

            ranked.append(RankedModel(model=model, stats=stat, score=self._score(model, stat)))

        ranked.sort(key=lambda r: r.score, reverse=True)
        return ranked

    def _candidate_pool(self, requested: str) -> list[ModelInfo]:
        """Resolve the requested model reference to a starting set of models."""
        everything = self.cached_models()

        if requested in {"auto", "swarm"}:
            if self.settings.swarm_mode == "pinned" and self.settings.preferred_models:
                return self._pinned_pool(everything)
            return everything

        # Explicit model. Accept the namespaced form and the legacy raw form
        # (e.g. "qwen/qwen3-coder:free" -> "openrouter/qwen/qwen3-coder:free").
        exact = [m for m in everything if m.namespaced_id == requested]
        if exact:
            return exact
        legacy = [m for m in everything if m.model_id == requested]
        if legacy:
            # Prefer the first enabled provider that offers this raw ID.
            legacy.sort(key=lambda m: self.provider_order.index(m.provider))
            return legacy
        return []

    def _pinned_pool(self, everything: list[ModelInfo]) -> list[ModelInfo]:
        """PINNED mode: only the configured models, in the configured order."""
        by_ns = {m.namespaced_id: m for m in everything}
        by_raw: dict[str, ModelInfo] = {}
        for m in everything:
            by_raw.setdefault(m.model_id, m)

        pool: list[ModelInfo] = []
        for ref in self.settings.preferred_models:
            model = by_ns.get(ref) or by_raw.get(ref)
            if model and model not in pool:
                pool.append(model)
            elif not model:
                log.debug("preferred model not found in discovery: %s", ref)
        return pool

    async def _available_providers(self) -> set[str]:
        available: set[str] = set()
        for name in self.provider_order:
            status = await self.storage.get_provider_status(name)
            if status.cooldown_until and not status.is_cooling_down():
                await self.storage.clear_provider_cooldown(name)
                status = await self.storage.get_provider_status(name)
            if status.available:
                available.add(name)
        return available

    def _score(self, model: ModelInfo, stats: ModelStats) -> float:
        """Reliability first, then latency, then preference bonuses."""
        reliability = stats.success_rate_smoothed

        latency = stats.average_latency_ms if stats.average_latency_ms is not None else 4000.0
        latency_score = max(0.0, 1.0 - min(latency, 30000.0) / 30000.0)

        # Penalise models that failed very recently even after cooldown expiry.
        recency_penalty = 0.0
        if stats.last_failure_at:
            since = time.time() - stats.last_failure_at
            if since < 300:
                recency_penalty = 0.15 * (1 - since / 300)

        # Prefer the provider's explicit quality hint; fall back to model-family
        # inference for providers that do not set one.
        quality = model.quality_score or infer_model_quality(model.model_id)
        quality_score = max(0.0, min(1.0, quality)) * 0.35

        free_bonus = 0.06 if model.is_free else 0.0
        tools_bonus = 0.04 if model.supports_tools else 0.0
        context_bonus = min(0.05, (model.context_length or 0) / 1_000_000)

        # Earlier providers in SWARM_PROVIDERS win close ties.
        position = self.provider_order.index(model.provider)
        priority_bonus = 0.01 * (len(self.provider_order) - position) / max(1, len(self.provider_order))

        return (
            reliability * 0.40
            + latency_score * 0.15
            + quality_score
            + free_bonus
            + tools_bonus
            + context_bonus
            + priority_bonus
            - recency_penalty
        )

    # ------------------------------------------------------------------
    # Non-streaming chat
    # ------------------------------------------------------------------

    async def chat(self, body: dict[str, Any]) -> ChatResult:
        requested = str(body.get("model") or "auto")
        if requested == "swarm" or (requested == "auto" and self.settings.swarm_mode == "swarm"):
            return await self._swarm_chat(body)

        tried: set[str] = set()
        failures: list[CompletionFailure] = []
        min_context: int | None = None
        require_tools: bool | None = None
        attempts = 0

        while attempts < self.settings.swarm_max_retries:
            ranked = await self.select_models(
                body,
                requested_model=requested,
                exclude=tried,
                min_context_tokens=min_context,
                require_tools=require_tools,
            )
            if not ranked:
                break

            choice = ranked[0].model
            tried.add(choice.namespaced_id)
            attempts += 1

            outcome = await self._attempt(choice, body)
            if isinstance(outcome, ChatResult):
                if failures:
                    log.info(
                        "recovered on %s after %d failure(s)", choice.namespaced_id, len(failures)
                    )
                return outcome

            failures.append(
                CompletionFailure(
                    provider=choice.provider,
                    model_id=choice.model_id,
                    error_type=outcome.type,
                    message=outcome.message[:300],
                    status_code=None,
                )
            )

            if outcome.type == ErrorType.BAD_REQUEST:
                break
            if outcome.type == ErrorType.CONTEXT_LENGTH:
                # Only retry models strictly larger than the one that just failed.
                floor = (choice.context_length or 0) + 1
                min_context = max(min_context or 0, floor)
            if outcome.type == ErrorType.TOOLS_UNSUPPORTED:
                self._no_tools.add(choice.namespaced_id)
                require_tools = True

        if not failures:
            raise NoModelsAvailable(self._nothing_available_message(requested))
        raise AllModelsFailed([f.model_dump(mode="json") for f in failures])

    async def _attempt(self, model: ModelInfo, body: dict[str, Any]) -> ChatResult | ProviderError:
        provider = self.providers[model.provider]
        payload = self._payload_for(body, model, stream=False)
        rotation_limit = getattr(provider, "key_rotation_limit", 0)
        rotations = 0

        while True:
            started = time.perf_counter()
            key_index = getattr(provider, "current_key_index", None)

            try:
                response = await provider.chat(payload, stream=False)
            except ProviderTransportError as exc:
                err = exc.to_error()
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return err
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = ProviderError(type=ErrorType.UNKNOWN, message=str(exc)[:300])
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return err

            if not isinstance(response, ProviderResponse):
                err = ProviderError(type=ErrorType.UNKNOWN, message="provider returned a stream for a non-stream request")
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return err

            if response.ok:
                latency_ms = (time.perf_counter() - started) * 1000
                await self.storage.record_success(model.provider, model.model_id, latency_ms)
                return ChatResult(
                    provider=model.provider,
                    model_id=model.model_id,
                    response=response.body or {},
                    latency_ms=latency_ms,
                )

            err = provider.classify_error(response.status_code, response.headers, response.error_payload())
            log.info("attempt failed %s: %s %s", model.namespaced_id, err.type, err.message[:160])
            retry, rotations = await self._handle_attempt_error(
                model, err, key_index, rotations, rotation_limit
            )
            if retry:
                continue
            return err

    # ------------------------------------------------------------------
    # Streaming chat
    # ------------------------------------------------------------------

    async def stream_chat(self, body: dict[str, Any]) -> tuple[str, AsyncIterator[bytes]]:
        """
        Pick a model and return (namespaced_id, byte iterator).

        Fallback happens here, before the caller sends anything to the client.
        Once the iterator yields its first chunk, no retry is possible.
        """
        requested = str(body.get("model") or "auto")
        tried: set[str] = set()
        failures: list[CompletionFailure] = []
        min_context: int | None = None
        require_tools: bool | None = None
        attempts = 0

        while attempts < self.settings.swarm_max_retries:
            ranked = await self.select_models(
                body,
                requested_model=requested,
                exclude=tried,
                min_context_tokens=min_context,
                require_tools=require_tools,
            )
            if not ranked:
                break

            choice = ranked[0].model
            tried.add(choice.namespaced_id)
            attempts += 1

            stream, err, started = await self._open_stream(choice, body)
            if stream is not None:
                return choice.namespaced_id, self._relay(stream, choice, started)

            assert err is not None
            failures.append(self._failure(choice, err))

            if err.type == ErrorType.BAD_REQUEST:
                break
            if err.type == ErrorType.CONTEXT_LENGTH:
                min_context = max(min_context or 0, (choice.context_length or 0) + 1)
            if err.type == ErrorType.TOOLS_UNSUPPORTED:
                self._no_tools.add(choice.namespaced_id)
                require_tools = True

        if not failures:
            raise NoModelsAvailable(self._nothing_available_message(requested))
        raise AllModelsFailed([f.model_dump(mode="json") for f in failures])

    async def _open_stream(
        self, model: ModelInfo, body: dict[str, Any]
    ) -> tuple[ProviderStream | None, ProviderError | None, float]:
        """
        Open an upstream stream for one model, retrying the same model after
        key rotation. Returns (stream, None, started) on success or
        (None, error, started) after a terminal failure.
        """
        provider = self.providers[model.provider]
        payload = self._payload_for(body, model, stream=True)
        rotation_limit = getattr(provider, "key_rotation_limit", 0)
        rotations = 0

        while True:
            started = time.perf_counter()
            key_index = getattr(provider, "current_key_index", None)

            try:
                stream = await provider.chat(payload, stream=True)
            except ProviderTransportError as exc:
                err = exc.to_error()
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return None, err, started
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = ProviderError(type=ErrorType.UNKNOWN, message=str(exc)[:300])
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return None, err, started

            if not isinstance(stream, ProviderStream):
                err = ProviderError(type=ErrorType.UNKNOWN, message="provider returned a non-stream for a stream request")
                retry, rotations = await self._handle_attempt_error(
                    model, err, key_index, rotations, rotation_limit
                )
                if retry:
                    continue
                return None, err, started

            if stream.ok:
                return stream, None, started

            err = provider.classify_error(stream.status_code, stream.headers, stream.error_payload())
            await stream.aclose()
            retry, rotations = await self._handle_attempt_error(
                model, err, key_index, rotations, rotation_limit
            )
            if retry:
                continue
            return None, err, started

    def _relay(self, stream: ProviderStream, model: ModelInfo, started: float) -> AsyncIterator[bytes]:
        """Yield upstream SSE bytes untouched, with an idle-gap timeout."""
        idle_timeout = self.settings.swarm_stream_idle_timeout_seconds
        storage = self.storage

        async def iterator() -> AsyncIterator[bytes]:
            emitted = False
            try:
                assert stream.chunks is not None
                source = stream.chunks.__aiter__()
                while True:
                    try:
                        chunk = await asyncio.wait_for(source.__anext__(), timeout=idle_timeout)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError as exc:
                        if emitted:
                            raise StreamNotRetryable(
                                f"{model.namespaced_id} stalled for {idle_timeout:.0f}s mid-stream"
                            ) from exc
                        raise
                    emitted = True
                    yield chunk

                latency_ms = (time.perf_counter() - started) * 1000
                await storage.record_success(model.provider, model.model_id, latency_ms)

            except asyncio.CancelledError:
                # Client disconnected or server shutdown: close upstream promptly.
                raise
            except StreamNotRetryable:
                await storage.record_failure(
                    model.provider,
                    model.model_id,
                    ErrorType.TIMEOUT,
                    cooldown_seconds=self.settings.swarm_model_cooldown_seconds,
                )
                raise
            except Exception as exc:
                await storage.record_failure(
                    model.provider,
                    model.model_id,
                    ErrorType.UPSTREAM,
                    cooldown_seconds=self.settings.swarm_model_cooldown_seconds,
                )
                if emitted:
                    raise StreamNotRetryable(
                        f"{model.namespaced_id} failed after partial output: {exc}"
                    ) from exc
                raise
            finally:
                await stream.aclose()

        return iterator()

    # ------------------------------------------------------------------
    # SWARM mode
    # ------------------------------------------------------------------

    async def _swarm_chat(self, body: dict[str, Any]) -> ChatResult:
        """Race the top N candidates, return the first valid completion."""
        ranked = await self.select_models(body, requested_model="auto")
        if not ranked:
            raise NoModelsAvailable(self._nothing_available_message("swarm"))

        chosen = ranked[: max(1, self.settings.swarm_swarm_size)]
        log.info("swarm mode: racing %s", ", ".join(r.model.namespaced_id for r in chosen))

        tasks = [asyncio.create_task(self._attempt(r.model, body)) for r in chosen]
        failures: list[CompletionFailure] = []

        try:
            for completed in asyncio.as_completed(tasks):
                try:
                    outcome = await completed
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failures.append(
                        CompletionFailure(
                            provider="swarmroute",
                            model_id="race",
                            error_type=ErrorType.UNKNOWN,
                            message=str(exc)[:300],
                        )
                    )
                    continue

                if isinstance(outcome, ChatResult):
                    return outcome
                failures.append(
                    CompletionFailure(
                        provider="swarmroute",
                        model_id="race",
                        error_type=outcome.type,
                        message=outcome.message[:300],
                    )
                )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        raise AllModelsFailed([f.model_dump(mode="json") for f in failures])

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    async def _handle_attempt_error(
        self,
        model: ModelInfo,
        err: ProviderError,
        key_index: int | None,
        rotations: int,
        rotation_limit: int,
    ) -> tuple[bool, int]:
        """
        Apply an error and decide whether to retry the same model on a new key.

        Returns (retry_same_model, updated_rotation_count). The rotation count
        is bounded by the provider's key count so a misbehaving implementation
        cannot cause an infinite retry loop.
        """
        action = await self._apply_error(model, err, key_index)
        if action is not ErrorAction.RETRY_SAME_MODEL:
            return False, rotations
        if rotations >= rotation_limit:
            log.warning(
                "Key rotation limit (%d) reached for %s; not retrying",
                rotation_limit,
                model.namespaced_id,
            )
            return False, rotations
        return True, rotations + 1

    async def _apply_error(
        self, model: ModelInfo, err: ProviderError, key_index: int | None = None
    ) -> ErrorAction:
        """Translate a normalized error into model, key, or provider cooldown.

        `key_index` is the key that was actually used for the failed call, so
        concurrent requests cool the right key. Returns RETRY_SAME_MODEL when
        the provider rotated to another key; the caller should retry the same
        model. Otherwise returns NEXT.
        """
        provider = self.providers.get(model.provider)

        # Account-level errors: cool the failed key and try the next one.
        if err.type in {ErrorType.RATE_LIMIT_ACCOUNT, ErrorType.AUTH, ErrorType.CREDITS}:
            provider_cooldown_seconds: float = (
                err.retry_after_seconds or self.settings.swarm_provider_cooldown_seconds
            )
            if provider is not None and getattr(provider, "key_rotation_limit", 0) > 0:
                failed_key = (
                    key_index
                    if key_index is not None
                    else getattr(provider, "current_key_index", None)
                )
                seconds = err.retry_after_seconds or self.settings.swarm_provider_cooldown_seconds
                set_key_cooldown = getattr(provider, "set_key_cooldown", None)
                if failed_key is not None and callable(set_key_cooldown):
                    set_key_cooldown(failed_key, seconds)

                rotate_key = getattr(provider, "rotate_key", None)
                if callable(rotate_key) and rotate_key(failed_key):
                    log.info("Rotated to next key after %s on %s", err.type, model.namespaced_id)
                    return ErrorAction.RETRY_SAME_MODEL

                log.warning("All keys exhausted after %s on %s", err.type, model.namespaced_id)
                wait_for_key = getattr(provider, "key_rotation_wait_seconds", None)
                if callable(wait_for_key):
                    try:
                        wait = wait_for_key()
                    except Exception:
                        wait = None
                    if wait and wait > 0:
                        provider_cooldown_seconds = wait

            # No more keys to rotate, fall through to provider cooldown/disable
            await self.storage.set_provider_status(
                provider=model.provider,
                cooldown_seconds=provider_cooldown_seconds,
                disabled=(err.type in {ErrorType.AUTH, ErrorType.CREDITS}),
                error_type=err.type,
                message=err.message,
            )
            await self.storage.record_failure(model.provider, model.model_id, err.type)
            log.error("provider %s disabled/cooled down: %s %s", model.provider, err.type, err.message[:160])
            return ErrorAction.NEXT

        if err.provider_wide:
            seconds = err.retry_after_seconds or self.settings.swarm_provider_cooldown_seconds
            await self.storage.set_provider_status(
                provider=model.provider,
                cooldown_seconds=seconds,
                disabled=False,
                error_type=err.type,
                message=err.message,
            )
            await self.storage.record_failure(model.provider, model.model_id, err.type)
            log.warning("provider %s cooling down %ss: %s", model.provider, seconds, err.type)
            return ErrorAction.NEXT

        if err.type == ErrorType.BAD_REQUEST:
            # The request is wrong, not the model. No cooldown.
            await self.storage.record_failure(model.provider, model.model_id, err.type)
            return ErrorAction.NEXT

        seconds = err.retry_after_seconds or self.settings.swarm_model_cooldown_seconds
        if err.type == ErrorType.MODEL_NOT_FOUND:
            # Gone models deserve a long rest until the next discovery refresh.
            seconds = max(seconds, self.settings.swarm_model_refresh_seconds)
            self._mark_unavailable(model)
        await self.storage.record_failure(model.provider, model.model_id, err.type, cooldown_seconds=seconds)
        return ErrorAction.NEXT

    def _mark_unavailable(self, model: ModelInfo) -> None:
        for cached in self._models.get(model.provider, []):
            if cached.model_id == model.model_id:
                cached.is_available = False

    def _failure(self, model: ModelInfo, err: ProviderError) -> CompletionFailure:
        return CompletionFailure(
            provider=model.provider,
            model_id=model.model_id,
            error_type=err.type,
            message=err.message[:300],
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _payload_for(self, body: dict[str, Any], model: ModelInfo, stream: bool) -> dict[str, Any]:
        """Pass the client payload through, swapping in the provider-native model ID."""
        payload = {k: v for k, v in body.items() if v is not None}
        payload["model"] = model.model_id
        payload["stream"] = stream
        return payload

    def _nothing_available_message(self, requested: str) -> str:
        # Detail comes from /health; keep the client message short
        pass

        if requested not in {"auto", "swarm"} and not self._candidate_pool(requested):
            return (
                f"Model '{requested}' is not available. Call GET /v1/models for current IDs."
            )
        if self.settings.swarm_mode == "pinned":
            return (
                "No pinned model is currently usable. All preferred models are cooling down, "
                "incompatible with this request, or their provider is unavailable."
            )
        return (
            "No compatible model is available right now. Every candidate is cooling down, "
            "incompatible with this request, or its provider is rate-limited. "
            "Check GET /health for cooldown state."
        )

    async def aclose(self) -> None:
        for provider in self.providers.values():
            await provider.aclose()
