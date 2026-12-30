"""Which model answers each of Graphiti's prompts."""

from __future__ import annotations

from graphiti_core.llm_client import LLMRuntime, LLMTransport, PromptRoutes
from graphiti_core.llm_client.client import LLMClient


def make_runtime(client: LLMClient, model: str, small_model: str) -> LLMRuntime:
    """Send every prompt through ``client``: the short ones to ``small_model``, the rest to
    ``model``.

    Graphiti marks a prompt as short with ``ModelSize.small``, but picks the model by route
    only. Each such prompt is therefore named here.
    """
    transport: LLMTransport[str] = LLMTransport(client, models=[model, small_model])
    small = transport.model(small_model)
    routes = PromptRoutes(
        extract_nodes=PromptRoutes.ExtractNodes(
            extract_attributes=small,
            extract_summaries_batch=small,
            extract_entity_summaries_from_episodes=small,
        ),
        extract_edges=PromptRoutes.ExtractEdges(
            extract_attributes=small,
            extract_timestamps=small,
            extract_timestamps_batch=small,
        ),
        dedupe_edges=PromptRoutes.DedupeEdges(resolve_edge=small),
        classify_entity_subtype=PromptRoutes.ClassifyEntitySubtype(classify=small),
        classify_edge_subtype=PromptRoutes.ClassifyEdgeSubtype(classify=small),
    )
    return LLMRuntime(model=transport.model(model), routes=routes)
