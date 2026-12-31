"""The evidence that each step after the drafts reads, made anew from the saved records."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence

from whitespace.agents._citations import cited_keys, entry_keys, shown_keys, with_known_keys
from whitespace.agents._evidence_view import render_pack
from whitespace.orchestration._council_common import writing_roles
from whitespace.orchestration._ideation_council_state import IdeationCouncilState
from whitespace.orchestration._saved_records import saved_records
from whitespace.schemas.critique import CriticReport
from whitespace.schemas.idea import CandidateIdea

_CRITIC_TEXTS = (
    "objections",
    "feedback_for_originator",
    "developed_description",
    "merged_description",
)


def council_context(
    state: IdeationCouncilState, roles: Collection[str], texts: Iterable[str]
) -> str:
    """The evidence for the needs, what ``roles`` saw themselves, and the ideas not to repeat.

    The records that ``texts`` cite come first. A state without saved evidence gives the
    context that the run started from.
    """
    pack = state.get("initial_evidence")
    if pack is None:
        return state["graph_context"]
    saved = saved_records(state.get("evidence_by_role", {}))
    members = [evidence for role, evidence in saved.items() if role in roles]
    cited = entry_keys(texts, {key for member in members for key in member.keys})
    return render_pack(pack, members, cited) + state.get("negative_context", "")


def own_context(state: IdeationCouncilState, role: str) -> str:
    """What ``role`` works from when it changes its own ideas."""
    own = [idea.description for idea in state["candidates"] if idea.source_role == role]
    return council_context(state, {role}, own)


def writing_context(state: IdeationCouncilState, report: CriticReport) -> str:
    """The evidence behind the surviving ideas and behind those they were merged with."""
    return council_context(
        state, writing_roles(report, state["candidates"]), _final_texts(state, report)
    )


def with_shown_keys(
    ideas: Sequence[CandidateIdea],
    state: IdeationCouncilState,
    contexts: Mapping[str, str] | None = None,
) -> list[CandidateIdea]:
    """The reworked ideas without citation keys that their own ideators were not shown.

    ``contexts`` has the evidence each role was given for the rework. The records it found
    itself and the keys its ideas had before count as shown.
    """
    if state.get("initial_evidence") is None:
        return list(ideas)
    saved = saved_records(state.get("evidence_by_role", {}))
    known = {
        role: shown_keys(context) | (saved[role].keys if role in saved else frozenset())
        for role, context in _by_role(ideas, contexts or {}).items()
    }
    for idea in state["candidates"]:
        if idea.source_role in known:
            known[idea.source_role] |= cited_keys(idea.description)
    return [
        idea.model_copy(
            update={"description": with_known_keys(idea.description, known[idea.source_role])}
        )
        for idea in ideas
    ]


def with_checked_keys(
    report: CriticReport, state: IdeationCouncilState, context: str
) -> CriticReport:
    """The critic's report without citation keys that neither its evidence nor an idea has."""
    if state.get("initial_evidence") is None:
        return report
    known = shown_keys(context)
    known |= {key for idea in state["candidates"] for key in cited_keys(idea.description)}
    checked = [
        assessment.model_copy(
            update={
                name: with_known_keys(text, known)
                for name in _CRITIC_TEXTS
                if (text := getattr(assessment, name))
            }
        )
        for assessment in report.assessments
    ]
    return report.model_copy(update={"assessments": checked})


def keys_for_writing(
    state: IdeationCouncilState, report: CriticReport, context: str
) -> dict[str, frozenset[str]]:
    """The keys that the write-up may name for an idea of each role.

    They are those that ``context`` shows and those that the surviving texts name, as far as
    they belong to a fact that every ideator was given or to the role itself.
    """
    named = shown_keys(context)
    named |= {key for text in _final_texts(state, report) for key in cited_keys(text)}
    saved = saved_records(state.get("evidence_by_role", {}))
    codes = {role: ("S", evidence.code) for role, evidence in saved.items()}
    return {
        role: frozenset(key for key in named if key.split(".")[0] in codes.get(role, ("S",)))
        for role in {idea.source_role for idea in state["candidates"]}
    }


def _final_texts(state: IdeationCouncilState, report: CriticReport) -> list[str]:
    surviving = set(report.ranking)
    texts = [idea.description for idea in state["candidates"] if idea.candidate_id in surviving]
    for assessment in report.assessments:
        if assessment.candidate_id in surviving:
            texts += filter(None, (assessment.merged_description, assessment.developed_description))
            merged = set(assessment.merge_with)
            texts += [i.description for i in state["candidates"] if i.candidate_id in merged]
    return texts


def _by_role(ideas: Iterable[CandidateIdea], contexts: Mapping[str, str]) -> dict[str, str]:
    return {idea.source_role: contexts.get(idea.source_role, "") for idea in ideas}
