"""Errors of the councils' graph retrieval: those that stop a run, and those it can report."""

from __future__ import annotations

from typing import Literal


class RetrievalFatalError(Exception):
    """Retrieval cannot continue safely; the run stops.

    Its text reaches the user, so it ends with ``advice``: what to do next.
    """

    advice = ""

    def __str__(self) -> str:
        return f"{super().__str__()} {self.advice}".strip()


class RetrievalOwnershipError(RetrievalFatalError):
    """The graph returned a record outside the owner of the run."""

    advice = (
        "The run was stopped to keep users' data apart. "
        "Try again; if this happens again, report it as a fault."
    )


class CheckpointIntegrityError(RetrievalFatalError):
    """Saved retrieval progress is missing, damaged or belongs to another run."""

    advice = "The run cannot continue. Start a new run."


class CheckpointStorageError(RetrievalFatalError):
    """The storage of saved retrieval progress failed, so what it holds is unknown."""

    advice = "Wait a few minutes, then try again."


class RetrievalStalledError(RetrievalFatalError):
    """Earlier graph reads do not end, so the searches for the other needs cannot start."""

    advice = (
        "Check that the graph database can be reached, then try again. "
        "If this happens again, restart WhiteSpace."
    )

    def __init__(self, *, open_searches: int, of: int) -> None:
        super().__init__(
            f"The knowledge graph stopped answering, so {open_searches} of the {of} searches for "
            "the selected gaps could not start."
        )


class CouncilReadError(Exception):
    """A graph read failed; its result is unknown, which is not the same as empty."""


class ExplorationDispatchStopped(Exception):
    """An optional model call was not started, because too little time was left for it."""


class ModelInputTooLong(RuntimeError):
    """An optional model call was not started, because no model of its role can read it all."""


class PlaybookFormatError(Exception):
    """The retrieval playbook does not have the sections that the councils read."""


class ProjectionLimitError(Exception):
    """The owner's graph is larger than what is read for grouping."""


class GroupingFailed(Exception):
    """The entities could not be grouped; ``reason`` names why without private content."""

    def __init__(
        self, reason: Literal["worker_failed", "iteration_limit", "input_changed"]
    ) -> None:
        super().__init__(reason)
        self.reason = reason
