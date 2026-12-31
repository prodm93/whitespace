"""A citation names only what its author was shown, and none leaves with a rejection."""

from __future__ import annotations

from _ideation_evidence_helpers import need

from whitespace.agents.council._helpers import format_needs
from whitespace.orchestration._council_common import rejection
from whitespace.schemas.gap import CandidateGap


def test_a_rejected_gap_leaves_without_the_keys_of_its_findings_and_records() -> None:
    gap = CandidateGap(
        title="Kiln sealing [F2]",
        description="Seals fail [F2, G1.3].\n\n- in kilns [G1.4]",
        source_model="m",
    )

    assert rejection(gap, "Covered by US1234567 [F7]; see [G2.1]") == {
        "title": "Kiln sealing",
        "description": "Seals fail.\n\n- in kilns",
        "reason": "Covered by US1234567; see",
    }


def test_needs_are_shown_to_the_ideators_without_the_keys_of_the_gap_run() -> None:
    text = format_needs(
        [need("Kiln [G1.1]", description="Fails [F1]", current_state="None [G2.2]", why_unmet="X")]
    )

    assert text == "1. **Kiln**: Fails\n   Current state: None\n   Why unmet: X"
