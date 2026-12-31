"""What the graph is asked for each selected need."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest
from pydantic import ValidationError

from whitespace.agents._ideation_briefs import build_briefs
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary

_PROFILE = ProfessionalProfile(
    hard_skills=["Sensor  Calibration", "Python"],
    methodologies=["Kalman filtering"],
    domain_knowledge=["Wearables"],
    past_projects=[ProjectSummary(name="Dexcom G7", description="d", technologies=["CUDA"])],
    publication_topics=["Graph theory"],
)


def _need(**values: Any) -> UnmetNeed:
    texts = {"title": "", "description": "", "current_state": "", "why_unmet": "", **values}
    return UnmetNeed(**texts)


def _queries(*needs: UnmetNeed) -> list[str]:
    return [brief.query for brief in build_briefs(list(needs), _PROFILE).briefs]


def test_each_field_of_a_need_is_in_its_query_in_order() -> None:
    need = _need(
        title="Glucose lag",
        why_unmet="Readings trail by 5–10 min above 180 W",
        description="Delay during exercise",
        current_state="Fixed-lag filters",
        matching_skills=["sensor calibration"],
    )

    assert _queries(need) == [
        "Glucose lag Readings trail by 5–10 min above 180 W Delay during exercise "
        "Fixed-lag filters sensor calibration"
    ]


def test_one_title_with_two_limitations_gives_two_searches() -> None:
    plan = build_briefs(
        [
            _need(title="Sensor", why_unmet="Lag in exercise"),
            _need(title="Sensor", why_unmet="Fails when wet"),
        ],
        _PROFILE,
    )

    assert [b.positions for b in plan.briefs] == [(1,), (2,)]
    assert plan.briefs[0].query != plan.briefs[1].query


def test_identical_needs_share_one_search_and_keep_every_position() -> None:
    same = _need(title="Sensor", why_unmet="Lag  in\nexercise")
    also = _need(title="Sensor", why_unmet="Lag in exercise")
    other = _need(title="Patch")

    plan = build_briefs([same, other, also], _PROFILE)

    assert [(b.positions, b.query) for b in plan.briefs] == [
        ((1, 3), "Sensor Lag in exercise"),
        ((2,), "Patch"),
    ]
    assert plan.total == 3


def test_needs_that_differ_only_past_the_limit_stay_two_searches() -> None:
    long = "word " * 400
    plan = build_briefs(
        [_need(description=long + "alpha"), _need(description=long + "beta")], _PROFILE
    )

    assert len(plan.briefs) == 2
    assert plan.briefs[0].query == plan.briefs[1].query


@pytest.mark.parametrize(
    "need",
    [
        _need(),
        _need(title=" \n\t"),
        _need(title="—", description="..."),
        _need(matching_skills=["Python"]),
        _need(description="/Users/someone/cv/resume.pdf"),
    ],
)
def test_a_need_with_no_technical_text_is_unusable_and_kept(need: UnmetNeed) -> None:
    plan = build_briefs([_need(title="Patch"), need], _PROFILE)

    assert [b.query for b in plan.briefs] == ["Patch"]
    assert plan.unusable == (2,)
    assert plan.total == 2


def test_only_skills_stated_in_both_the_need_and_the_profile_are_used() -> None:
    skills = ["PYTHON", "CUDA", "Graph theory", "Dexcom G7", "kalman  Filtering", "Python"]

    assert _queries(_need(title="T", matching_skills=skills)) == ["T PYTHON, kalman Filtering"]


def test_a_long_need_fills_the_limit_without_cutting_a_word() -> None:
    (query,) = _queries(
        _need(
            title="title " * 40,
            why_unmet="limitation " * 40,
            description="description " * 40,
            current_state="current " * 40,
            matching_skills=["Sensor Calibration", "Kalman filtering", "Wearables"],
        )
    )

    words = [w.strip(",") for w in query.split(" ")]
    allowed = {"title", "limitation", "description", "current"}
    assert set(words) <= allowed | {"Sensor", "Calibration", "Kalman", "filtering", "Wearables"}
    assert 480 <= len(query) <= 512
    assert (words.count("title"), words.count("current")) == (15, 10)


def test_unused_room_goes_to_the_limitation_and_then_the_description() -> None:
    (both,) = _queries(_need(why_unmet="a" * 400, description="b" * 400))
    (short,) = _queries(_need(why_unmet="a" * 170, description="b" * 400))

    assert (both.count("a"), both.count("b"), len(both)) == (381, 130, 512)
    assert (short.count("a"), short.count("b"), len(short)) == (170, 341, 512)


def test_no_input_gives_a_query_over_the_limit() -> None:
    rng = random.Random(7)
    pieces = ["a", "µ²", "长文本", "long-word-with-dashes", " ", "\n", "x" * 200, "5°C", "👩‍🔬"]
    for _ in range(300):
        fields = {
            name: "".join(rng.choices(pieces, k=rng.randrange(40)))
            for name in ("title", "description", "current_state", "why_unmet")
        }
        for query in _queries(_need(**fields, matching_skills=["Python", "Wearables"])):
            assert 0 < len(query) <= 512
            assert query == query.strip() and "\n" not in query


@pytest.mark.parametrize(
    "private",
    [
        "/Users/someone/private/cv.pdf",
        "~/notes/ideas.md",
        "C:\\Users\\someone\\cv.docx",
        "uploads/u1/resume.pdf",
        "someone_cv.pdf",
        "https://user:pass@host.example/a?token=1",
        "s3://bucket/u1/file",
        "sk-or-v1-0123456789abcdef0123",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_0123456789abcdefghijABCDEFGHIJ",
        "password: hunter2",
        "api_key=abcdef123456",
        "Authorization: Bearer abc.def.ghi",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl",
    ],
)
def test_paths_and_credentials_never_reach_the_query(private: str) -> None:
    (query,) = _queries(_need(title="Sensor lag", description=f"Seen in {private} during exercise"))

    assert query == "Sensor lag Seen in during exercise"


@pytest.mark.parametrize(
    "text",
    [
        "Drift of 0.5 mg/dL and 3 mL/kg/min at 10² Pa/√Hz",
        "TCP/IP and/or I/O at 5 V; C: carbon content (w/w)",
        "Radio bearer configuration per token: 4 bytes",
        "Node.js, .NET and C++20 bindings for n=3 µm films",
        "NOT AND OR ~10% ±2 °C",
    ],
)
def test_technical_notation_is_kept_exactly(text: str) -> None:
    assert _queries(_need(description=text)) == [text]


def test_unpaired_and_control_characters_do_not_reach_the_query() -> None:
    assert _queries(_need(title="Se\ud83dnsor\x00lag cafe\u0301")) == ["Sensor lag café"]


def test_other_profile_and_need_details_never_reach_the_query() -> None:
    need = _need(title="Sensor lag", matching_skills=["Python"])
    need.provenance = ["Secret source"]
    need.contributing_models = ["model-x"]
    need.critique_notes = "critic note"
    need.scores = {"novelty": 9}

    assert _queries(need) == ["Sensor lag Python"]


def test_a_plan_is_immutable_and_its_digest_follows_order_and_text() -> None:
    a, b = _need(title="A"), _need(title="B")
    plan = build_briefs([a, b], _PROFILE)

    with pytest.raises(ValidationError):
        plan.total = 5  # type: ignore[misc]
    assert plan.digest == build_briefs([a, b], _PROFILE).digest
    assert plan.digest != build_briefs([b, a], _PROFILE).digest
    assert plan.digest != build_briefs([a, b, _need()], _PROFILE).digest


@pytest.mark.parametrize("piece", ["a-", "a.", "a+", "a@", "a/", "eyJ-", "bearer "])
def test_long_text_without_spaces_is_read_in_linear_time(piece: str) -> None:
    def seconds(repeats: int) -> float:
        started = time.process_time()
        build_briefs([_need(description=piece * repeats)], _PROFILE)
        return time.process_time() - started

    short, long = (min(seconds(repeats) for _ in range(2)) for repeats in (5_000, 20_000))

    # Four times the text takes about 4 times as long; 16 times would be quadratic.
    assert long < 10 * short
