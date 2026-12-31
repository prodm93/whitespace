"""Search and hint text produced from the same untrusted input."""

from _ideation_evidence_helpers import need
from _ideation_retrieval_fakes import ScriptedGraph

from whitespace.agents._private_text import safe_label
from whitespace.agents.council._idea_exploration import source_hints
from whitespace.schemas.profile import ProfessionalProfile


async def outputs(text: str) -> tuple[str, str]:
    graph = ScriptedGraph()
    needs = [need("Seal", why_unmet=text, provenance=[text])]
    await graph.retrieval().collect(needs, ProfessionalProfile())
    (query,) = graph.queries
    return query, source_hints(needs)


async def check_record(text: str, *public: str, before_clip: tuple[str, ...] = ()) -> None:
    """Keep the public values in each output and remove all three credential markers."""
    query, hint = await outputs(text)
    results = [query, hint]
    if before_clip:
        label = safe_label(text)
        results.append(label)
        for result in (query, label):
            assert all(value in result for value in before_clip)
    for result in results:
        assert all(value in result for value in public)
        assert not any(value in result.lower() for value in ("orchid", "marble", "indigo"))
