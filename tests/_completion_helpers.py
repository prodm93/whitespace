"""Shared DynamoDB size-bounded table and state builders for completion/blob tests."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from _fake_sessions_table import FakeSessionsTable

from whitespace.orchestration._gap_council_state import build_initial_gap_state, dump_mid_state
from whitespace.orchestration._ideation_council_state import (
    build_initial_ideation_state,
    dump_ideation_state,
)
from whitespace.orchestration._research_stage import RunMemory
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.dynamo_store import DynamoSessionStore


class SizeBoundedTable(FakeSessionsTable):
    """Fake DynamoDB table enforcing DynamoDB's 400 KiB per-item byte limit."""

    MAX_ITEM_BYTES = 400 * 1024

    def put_item(self, *, Item: dict[str, Any], ConditionExpression: str | None = None) -> None:
        encoded = json.dumps(Item, ensure_ascii=False).encode("utf-8")
        if len(encoded) > self.MAX_ITEM_BYTES:
            raise ValueError(f"Item size {len(encoded)} exceeds DynamoDB 400 KiB limit")
        super().put_item(Item=Item, ConditionExpression=ConditionExpression)


def install_bounded_dynamo(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[DynamoSessionStore, SizeBoundedTable]:
    import boto3

    table = SizeBoundedTable()
    resource = MagicMock()
    resource.Table.return_value = table
    monkeypatch.setattr(boto3, "resource", lambda *_a, **_kw: resource)
    return DynamoSessionStore("sessions", "us-east-1", owner="u1"), table


def sample_profile() -> ProfessionalProfile:
    return ProfessionalProfile(hard_skills=["Python"], domain_knowledge=["energy"])


def gap_state(run_id: str, domain: str = "solar") -> dict[str, Any]:
    return dump_mid_state(
        build_initial_gap_state(
            sample_profile(),
            domain,
            [],
            keep_findings=False,
            run_id=run_id,
            run_memory=RunMemory(),
            questions_enabled=False,
        )
    )


def idea_state() -> dict[str, Any]:
    need = UnmetNeed(title="Gap A", description="d", current_state="c", why_unmet="w")
    return dump_ideation_state(
        build_initial_ideation_state(
            [need],
            sample_profile(),
            "ctx",
            run_id="",
            gap_run_id="",
            domain="",
            questions_enabled=False,
            prior_idea_texts=[],
        )
    )
