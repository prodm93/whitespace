"""Security topics and credential values in graph searches."""

import pytest
from _ideation_evidence_helpers import need
from _private_outputs import outputs

from whitespace.agents._ideation_briefs import build_briefs
from whitespace.schemas.profile import ProfessionalProfile


@pytest.mark.parametrize(
    "text",
    [
        "Password: users choose memorable quotes",
        "API keys: clients rotate keys monthly.",
        "Access token: servers reject expired credentials.",
        "Passwords: people reuse the same words",
    ],
)
async def test_search_keeps_a_security_topic_and_its_subject(text: str) -> None:
    query, _ = await outputs(text)
    assert text in query


@pytest.mark.parametrize(
    ("text", "private"),
    [
        ('Password: "users choose memorable quotes"', "memorable"),
        ("DB_PASSWORD: users choose memorable quotes", "users"),
        ("Password = users choose memorable quotes", "users"),
        ("Password: orchid marble indigo", "orchid"),
        ("Password: users choose memorable quotes; port=443", "users"),
        ("Password:\n  users choose memorable quotes", "memorable"),
        ("Password:\u2028users choose memorable quotes", "memorable"),
        ("Password: |\n  users choose memorable quotes", "memorable"),
        ("Password: users choose memorable quotes. API_KEY=orchid", "orchid"),
        ("Password: users choose memorable quotes. See /tmp/orchid.txt", "orchid"),
        ("Password: users choose the password is orchid", "orchid"),
    ],
)
async def test_topic_words_do_not_exempt_credentials(text: str, private: str) -> None:
    query, hint = await outputs(text)
    assert private not in query
    assert private not in hint


@pytest.mark.parametrize("space", [" ", "  ", "\t", "\u00a0", "\u2003"])
def test_topic_search_does_not_depend_on_the_order_of_equivalent_needs(space: str) -> None:
    text = "Password: users choose memorable quotes"
    for variant in (text + space, space + text, text.replace(" ", space)):
        needs = [need("Seal", why_unmet=value) for value in (text, variant)]
        for ordered in (needs, needs[::-1]):
            (brief,) = build_briefs(ordered, ProfessionalProfile()).briefs
            assert brief.positions == (1, 2)
            assert brief.query == "Seal " + text
