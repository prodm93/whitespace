"""Capabilities the orchestrator can invoke, exposed as tools.

Each action executes a pipeline stage and returns a compact summary;
full payloads stay in the session object, never in the model's context.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from whitespace.agents._orchestrator_question_actions import (
    guard_new_run,
    run_gap_stage,
    run_ideation_stage,
    submit_answers,
)
from whitespace.agents._orchestrator_session import (
    AnalysisSession,
    _VersionedStateWriter,
)
from whitespace.agents._orchestrator_tool_defs import TOOL_DEFINITIONS
from whitespace.agents._selection import SelectionRefusal, choose_needs, requested_titles
from whitespace.agents._tool_loop import TerminalToolError

if TYPE_CHECKING:
    from whitespace.agents._orchestrator_session import _StateWriter
    from whitespace.orchestration.pipeline import Pipeline

logger = logging.getLogger(__name__)


class OrchestratorActions:
    """Tool surface over the analysis pipeline."""

    def __init__(
        self,
        pipeline: Pipeline,
        session: AnalysisSession,
        state_writer: _StateWriter | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._session = session
        self._state_writer = state_writer

    @property
    def session(self) -> AnalysisSession:
        return self._session

    def tool_definitions(self) -> list[dict[str, Any]]:
        return TOOL_DEFINITIONS

    async def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        if name == "get_status":
            return self._session.format_status()
        if name == "extract_profile":
            return await self._extract_profile()
        if name == "stage":
            return await self._stage(
                str(arguments.get("domain", "")),
                arguments.get("keep_findings") is True,
            )
        if name == "run_gap_analysis":
            return await self._gap_analysis()
        if name == "run_ideation":
            return await self._ideation(requested_titles(arguments))
        if name == "submit_question_answers":
            return await submit_answers(self._pipeline, self._session)
        if name == "query_knowledge_graph":
            question = str(arguments.get("question", ""))
            if not question:
                return "No question given."
            answer = await self._pipeline.query(question)
            self._session.query_answered = True
            return answer
        return f"Unknown tool: {name}"

    async def _extract_profile(self) -> str:
        s = self._session
        if refusal := s.mode_refusal():
            return refusal
        if not s.profile_paths:
            msg = "No profile paths staged. Upload profile documents via /api/ingest first."
            s.blocked_reason = msg
            return msg
        try:
            s.profile = await self._pipeline.extract_profile(s.profile_paths)
        except Exception as exc:
            logger.exception("extract_profile: profile extraction failed")
            raise TerminalToolError(str(exc)) from exc
        writer = self._state_writer
        if writer is not None and (
            not isinstance(writer, _VersionedStateWriter)
            or s.profile_generation == writer.profile_generation
        ):
            writer.set_profile(s.profile)
        s.blocked_reason = None
        skills = len(s.profile.hard_skills)
        domains = len(s.profile.domain_knowledge)
        return f"Profile extracted: {skills} hard skills, {domains} domain areas."

    async def _stage(self, domain: str, keep_findings: bool) -> str:
        s = self._session
        if refusal := s.mode_refusal():
            return refusal
        if not domain:
            return "domain is required. Provide a patent domain string."
        s.domain = domain
        if s.retention_confirmed:
            keep_findings = s.keep_findings
        s.keep_findings = keep_findings
        s.gap_requested = True
        if self._state_writer is not None:
            if s.ingest_generation is not None and isinstance(
                self._state_writer, _VersionedStateWriter
            ):
                updated = self._state_writer.stage_if_current(
                    domain, s.doc_paths, keep_findings, s.ingest_generation
                )
                if updated is not None:
                    s.ingest_generation = updated
            else:
                self._state_writer.set_pending_ingest(domain, s.doc_paths, keep_findings)
        s.blocked_reason = None
        return f"Staged: domain={domain!r}, keep_findings={keep_findings}."

    async def _gap_analysis(self) -> str:
        s = self._session
        if refusal := s.mode_refusal():
            return refusal
        try:
            refusal = await guard_new_run(self._pipeline, s)
        except Exception as exc:
            logger.exception("run_gap_analysis: pause guard failed")
            raise TerminalToolError(str(exc)) from exc
        if refusal is not None:
            return refusal
        if s.gap_analysis_ran:
            titles = "; ".join(n.title for n in s.needs)
            return f"Gap analysis already ran this job. {len(s.needs)} gaps: {titles}"
        if s.profile is None:
            msg = "Cannot run: no profile. Call extract_profile first."
            s.blocked_reason = msg
            return msg
        if not s.domain:
            msg = "Cannot run: no domain. Call stage(domain=...) first."
            s.blocked_reason = msg
            return msg
        try:
            s.analysed_generation = s.ingest_generation
            stopped = await run_gap_stage(self._pipeline, s)
        except Exception as exc:
            logger.exception("run_gap_analysis: gap stage failed")
            raise TerminalToolError(str(exc)) from exc
        if stopped is not None:
            if s.pending_questions:
                s.gap_analysis_ran = True
            return stopped
        s.gap_analysis_ran = True
        s.gap_run_id = s.run_id
        s.needs_rehydrated = False
        s.blocked_reason = None
        titles = "; ".join(n.title for n in s.needs)
        return f"Gap analysis complete. {len(s.needs)} gaps found: {titles}"

    async def _ideation(self, selected_titles: set[str]) -> str:
        s = self._session
        if refusal := s.mode_refusal(allow_selection=True):
            return refusal
        try:
            refusal = await guard_new_run(self._pipeline, s)
        except Exception as exc:
            logger.exception("run_ideation: pause guard failed")
            raise TerminalToolError(str(exc)) from exc
        if refusal is not None:
            return refusal
        chosen = choose_needs(
            s.user_selected_titles,
            selected_titles,
            s.needs,
            title=lambda need: need.title,
            has_profile=s.profile is not None,
        )
        if isinstance(chosen, SelectionRefusal):
            if chosen.blocked:
                s.blocked_reason = chosen.reason
            return chosen.reason
        try:
            stopped = await run_ideation_stage(self._pipeline, s, chosen)
        except Exception as exc:
            logger.exception("run_ideation: ideation stage failed")
            raise TerminalToolError(str(exc)) from exc
        if stopped is not None:
            return stopped
        s.ideation_ran = True
        s.blocked_reason = None
        titles = "; ".join(p.title for p in s.proposals)
        return f"Ideation complete. {len(s.proposals)} proposals: {titles}"
