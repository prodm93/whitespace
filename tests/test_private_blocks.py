"""Secrets that configuration files and markup write on several lines or levels never leave."""

from __future__ import annotations

import configparser
import io
import json
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from typing import Any

import pytest
import yaml
from _private_block_forms import FORMS
from _private_outputs import outputs

from whitespace.agents._private_text import without_private

_FILE = {
    "host1": "KEEP1",
    "db": {"password": "SECRET1\nSECRET2", "limit": "KEEP2", "api_key": "it's SECRET3"},
    "items": [{"access_token": "SECRET4 " * 14, "seal": "KEEP3"}, {"secret": "a: SECRET5 #"}],
    "passwords": ["SECRET6", {"old": "SECRET7]", "new": ["SECRET8", "SECRET9"]}],
    "city": "KEEP4",
}


def _xml(value: Any, name: str = "config") -> ElementTree.Element:
    element = ElementTree.Element(name)
    if isinstance(value, dict):
        element.extend(_xml(inner, key) for key, inner in value.items())
    elif isinstance(value, list):
        element.extend(_xml(inner, "item") for inner in value)
    else:
        element.text = value
    return element


def _ini(value: dict[str, Any]) -> str:
    parser, out = configparser.RawConfigParser(), io.StringIO()
    parser["main"] = {k: v if isinstance(v, str) else json.dumps(v) for k, v in value.items()}
    parser.write(out)
    return out.getvalue()


_WRITERS: dict[str, Callable[[Any], str]] = {
    "yaml": lambda value: yaml.safe_dump(value, sort_keys=False),
    "yaml literal": lambda value: yaml.safe_dump(value, default_style="|", indent=4),
    "yaml quoted": lambda value: yaml.safe_dump(value, default_style="'"),
    "yaml flow": lambda value: yaml.safe_dump(value, default_flow_style=True),
    "json": json.dumps,
    "json lines": lambda value: json.dumps(value, indent=2),
    "xml": lambda value: ElementTree.tostring(_xml(value), encoding="unicode"),
    "ini": _ini,
}
_PLACES: dict[str, Callable[[str], str]] = {
    "alone": lambda text: text,
    "windows lines": lambda text: text.replace("\n", "\r\n"),
    "comment": lambda text: "\n".join(f"# {line}" for line in text.split("\n")),
    "mail": lambda text: "\n".join(f"> {line}" for line in text.split("\n")),
    "indented": lambda text: "As follows:\n\n" + "\n".join(f"    {x}" for x in text.split("\n")),
}


@pytest.mark.parametrize("text", FORMS.values(), ids=FORMS.keys())
async def test_no_part_of_a_structured_secret_reaches_the_graph_or_the_hints(text: str) -> None:
    for output in await outputs(text):
        assert "SECR" not in output and "KEEP" in output


@pytest.mark.parametrize("quote", ["'", '"'])
def test_an_empty_quoted_setting_keeps_the_next_argument(quote: str) -> None:
    assert "KEEP" in without_private(f"docker run -e {quote}DB_PASSWORD={quote} KEEP")


@pytest.mark.parametrize("header", ["| password: |", "password: |", "| password:"])
@pytest.mark.parametrize("row", ["| {} |", "{} |", "| {}"])
@pytest.mark.parametrize("alignment", ["---", ":---:", "---:"])
async def test_every_password_row_is_private(header: str, row: str, alignment: str) -> None:
    table = "\n".join([header, row.format(alignment), row.format("orchid"), row.format("marble")])
    text = f"{table}\nKEEP"
    for output in await outputs(text):
        assert "orchid" not in output and "marble" not in output
        assert "KEEP" in output


@pytest.mark.parametrize("place", _PLACES.values(), ids=_PLACES.keys())
@pytest.mark.parametrize("write", _WRITERS.values(), ids=_WRITERS.keys())
def test_a_file_from_a_real_writer_loses_its_secrets_and_nothing_else(
    write: Callable[[Any], str], place: Callable[[str], str]
) -> None:
    kept = without_private(place(write(_FILE)))

    assert "SECRET" not in kept
    assert [f"KEEP{n}" in kept for n in range(1, 5)] == [True] * 4


@pytest.mark.parametrize(
    "text",
    [
        "The <host> element and the <author>Ann Lee</author> element are kept.",
        "Limits:\n  - 900 C\n  - 40 bar\nValue: |\n  12 mm",
        "- name: seal\n  value: |\n    900 C\n- name: DB_PASSWORD",
        "Tokens per second:\n    40\nToken buckets\n    smooth the load",
        "The password is weak:\n    users share it",
        "<td>Heat</td><td>900 C</td>",
        '<input name="author" value="Ann"> and <meta name="layer">',
        "| token | count |\n|---|---|\n| seal | 12 |",
        "layer,limit\nseal,900 C\nring,40 bar",
        "seals, passwords, keys",
        "- name: DB_PASSWORD\n- name: seal\n  value: |\n    900 C",
        "- name: DB_PASSWORD\n- value: |\n    900 C",
        "> - name: DB_PASSWORD\n> - value: |\n>     900 C",
        "{name: seal, value: 900 C}",
        "{name: DB_PASSWORD}, {name: seal, value: 900 C}",
        "{name: seal, value: 900 C, notes: " + "a" * 550 + "}\n- name: DB_PASSWORD",
        "arn:aws:s3:us-east-1:123456:bucket and 12:34:56 and 1:2:3:4:5",
        "Each user is identified by 'serial 42'.",
        "Choose a role. Sensors are identified by 'serial 42'.",
        "Each sensor is identified by 'serial number' or 'lot code'.",
        "Send the part to the lab identified by 'serial 42'.",
        "Move to the sensor identified by 'serial number' for testing.",
        "Token\n\n    lexer.next()",
        "How to choose a password\n\n    use twelve words",
        "Its password policy:\n```",
    ],
)
def test_other_structured_text_stays(text: str) -> None:
    assert without_private(text) == " ".join(text.split())


def test_an_element_after_a_quoted_attribute_keeps_its_closing_quote() -> None:
    text = 'x="KEEP1"<entry key="password">SECRET1</entry> y="KEEP2"'
    assert without_private(text) == 'x="KEEP1" y="KEEP2"'


@pytest.mark.parametrize(
    "sentence",
    [
        "users choose a long one with many letters and some signs in it",
        "users choose it. The seal is of steel",
    ],
)
def test_a_sentence_after_a_name_loses_only_its_first_word(sentence: str) -> None:
    text = f"password: {sentence}\nlayer: seal"

    assert without_private(text) == f"{sentence.removeprefix('users ')} layer: seal"


@pytest.mark.parametrize(
    "piece",
    [
        "password:\n  a\n",
        "password:\n\n",
        "password: &a",
        "password: [",
        'password: [\\"',
        "{password: a, ",
        "<password>a",
        "<password><![CDATA[",
        "password: <a>",
        "<td>password</td>",
        "- value: |\n  ",
        "  value: |\n   name: password\n",
        "password: <<E\n",
        "| password | a |\n",
        "password,a\n",
        "password: 'a'\n",
        "password\n\n    a\n",
        "password: a =",
        "|value:\n",
        "{value: a}\n",
        "{value: a, ",
    ],
)
def test_long_structured_text_is_read_in_linear_time(piece: str) -> None:
    def seconds(text: str) -> float:
        started = time.process_time()
        without_private(text)
        return time.process_time() - started

    short, long = (min(seconds(piece * n) for _ in range(2)) for n in (1_000, 4_000))

    # Four times the text takes about 4 times as long; 16 times would be quadratic.
    assert long < 10 * short
