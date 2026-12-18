"""Interpret model selections only when the entire argument matches the tool schema."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")

SAVED_RUN_CHANGED = "The saved gap run changed. Reload the latest results and select again."


def requested_titles(arguments: object) -> set[str]:
    if not isinstance(arguments, dict):
        return set()
    titles = arguments.get("selected_titles")
    if not isinstance(titles, list) or not all(isinstance(title, str) for title in titles):
        return set()
    return set(titles)


@dataclass(frozen=True)
class SelectionRefusal:
    reason: str
    blocked: bool = False


def choose_needs(
    confirmed: list[str],
    requested: set[str],
    needs: list[T],
    *,
    title: Callable[[T], str | None],
    has_profile: bool,
) -> list[T] | SelectionRefusal:
    """Intersect tool input with user consent, preserving the saved result order."""
    if not confirmed:
        return SelectionRefusal(
            "Cannot run: gap selection must come from the user's confirmed "
            "checkbox state. No sidecar was provided."
        )
    allowed = requested.intersection(confirmed)
    if not allowed:
        return SelectionRefusal(
            "None of the requested titles are in the user's confirmed selection. Check get_status."
        )
    if not has_profile:
        return SelectionRefusal("Cannot run: no profile.", blocked=True)
    if not needs:
        return SelectionRefusal(
            "Cannot run: no gap results yet. Run gap analysis first.", blocked=True
        )
    chosen = [need for need in needs if title(need) in allowed]
    if not chosen:
        return SelectionRefusal("None of the allowed titles match gap results. Check get_status.")
    return chosen
