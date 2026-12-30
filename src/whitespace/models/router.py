import logging
from typing import Any

from whitespace.models._input_limits import most_tokens, takes
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.providers import TRANSIENT_EXCEPTIONS, ProviderFactory
from whitespace.models.registry import ModelEntry, ModelRegistry
from whitespace.observability.cost_tracker import CostTracker
from whitespace.retrieval_errors import ExplorationDispatchStopped, ModelInputTooLong
from whitespace.tools.retry import transient_retry

logger = logging.getLogger(__name__)


class ModelRouter:
    """Routes LLM calls through fallback chains with retry and metrics."""

    def __init__(
        self,
        registry: ModelRegistry,
        provider_factory: ProviderFactory,
        cost_tracker: CostTracker,
    ) -> None:
        self._registry = registry
        self._provider_factory = provider_factory
        self._cost_tracker = cost_tracker

    async def call(
        self,
        *,
        role: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        guard: DispatchGuard | None = None,
    ) -> dict[str, Any]:
        """Call the preferred model for *role*, falling back on failure.

        ``tools`` takes normalised definitions (``name``, ``description``,
        ``parameters`` JSON schema); ``tool_choice`` is ``"auto"``,
        ``"required"``, or a tool name. Translation to the provider's
        format (Bedrock Converse or OpenAI-style) happens in the provider
        modules. With a ``guard``, each attempt of each model is started only
        while the guard allows it; its refusal is raised at once. Such a call
        also goes only to models that can read the whole request, and raises
        ``ModelInputTooLong`` when there is none.

        Returns a dict with keys: ``content``, ``model_id``,
        ``input_tokens``, ``output_tokens``, ``tool_calls`` (normalised:
        ``id``, ``name``, ``arguments`` dict), and ``stop_reason``
        (``"tool_use"`` or ``"end"``).
        """
        chain = self._registry.get_chain(role)
        if guard is not None:
            needed = most_tokens(messages, tools)
            chain = [entry for entry in chain if takes(entry.model_id, needed)]
            if not chain:
                raise ModelInputTooLong(f"No model for role={role} can read the whole request")
        last_error: Exception | None = None
        for entry in chain:
            try:
                result = await self._try_model(
                    entry, messages, temperature, response_format, tools, tool_choice, guard
                )
                await self._cost_tracker.record(entry, result)
                return result
            except ExplorationDispatchStopped:
                raise
            except Exception as exc:
                logger.warning(
                    "ModelRouter: %s failed for role=%s: %s",
                    entry.model_id,
                    role,
                    exc,
                )
                last_error = exc
        raise RuntimeError(f"All models in chain for role={role} failed") from last_error

    async def _try_model(
        self,
        entry: ModelEntry,
        messages: list[dict[str, Any]],
        temperature: float,
        response_format: dict[str, Any] | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: str | None,
        guard: DispatchGuard | None,
    ) -> dict[str, Any]:
        policy = transient_retry(
            attempts=entry.retries + 1,
            first_wait=1.0,
            max_wait=30.0,
            retry_on=TRANSIENT_EXCEPTIONS,
        )

        async def attempt() -> dict[str, Any]:
            if guard is not None:
                guard.check()
            return await self._provider_factory.call(
                entry, messages, temperature, response_format, tools, tool_choice, guard=guard
            )

        return await policy(attempt)
