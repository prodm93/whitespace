"""Leaves credentials, file paths and addresses out of text that is sent to a search or a model.

The rules prefer to remove a few words too many over leaving a part of a secret: a quoted value
goes as a whole, and a path keeps its folders and file name together when they have spaces.
"""

from __future__ import annotations

import re
import unicodedata

from whitespace.agents._private_blocks import without_blocks
from whitespace.agents._private_paths import CLEAR_PATHS, LOCAL_PATH, PATHS
from whitespace.agents._private_patterns import (
    CREDENTIALS,
    KEY_BLOCKS,
    LABELLED,
    LABELLED_LAST,
    LOOSE,
)

# What stands in for each part that is removed, until all rules have run, so that a later rule does
# not take the words around it. It has eight characters, because some names only count before a
# value of that length; the character has no meaning of its own and is left out of the text first.
_GONE_CHARACTER = "\ue000"
_GONE = _GONE_CHARACTER * 8
_FLAGS = re.IGNORECASE | re.DOTALL
# Possible line breaks within a word, which text from a PDF file can have
_INVISIBLE = re.compile("[\u00ad\u200b\u2060\ufeff]")
# The rules run in this order. A private key goes first, so that no other rule can take only its
# first word.
_KEY_BLOCK = re.compile("|".join(KEY_BLOCKS), _FLAGS)
_PRIVATE = [
    re.compile("|".join(rules), _FLAGS)
    for rules in (KEY_BLOCKS, CREDENTIALS, CLEAR_PATHS, PATHS, LABELLED, LABELLED_LAST, LOOSE)
]
_LOCAL = re.compile(LOCAL_PATH, re.IGNORECASE)
# A topic heading can introduce a sentence about how people or systems handle credentials.
# Only recognise a whole plain sentence. Assignments, quotes and multiline values stay private.
_TOPIC = re.compile(
    r"((?:passwords?|passcodes?|api keys?|access tokens?|credentials?):) "
    r"(?:users|people|customers|operators|clients|servers|applications|systems) "
    r"(?:choose|reuse|forget|reset|change|rotate|store|share|send|reject|require|use|need)"
    r"(?: [a-z]+)+[.!?]?",
    re.IGNORECASE | re.ASCII,
)


def normalised(text: str) -> str:
    """One line of composed characters; control and unpaired characters are left out.

    NFC keeps units and exponents as written; NFKC would turn 10² into 102.
    """
    paired = text.encode("utf-8", "ignore").decode("utf-8")
    composed = unicodedata.normalize("NFC", paired)
    return " ".join(
        "".join(" " if unicodedata.category(c) == "Cc" else c for c in composed).split()
    )


def without_private(text: str) -> str:
    """The text, ``normalised``, without credentials, file paths and addresses.

    ``text`` is as it was written: its lines show where a value of several lines ends.
    """
    line = _marked(text)
    if topic := _TOPIC.fullmatch(line):
        return topic[1] + " " + _without(line[topic.end(1) :])
    return _without(line)


def safe_label(text: str) -> str:
    """A short label without private text, which is cut off where a local path starts.

    A last name with spaces and no file type has no visible end, so what follows goes too.
    """
    return _without(_LOCAL.split(_marked(text), maxsplit=1)[0])


def _marked(text: str) -> str:
    """One line, with a mark for each secret that took several lines or levels."""
    text = _KEY_BLOCK.sub(_GONE, _INVISIBLE.sub("", text).replace(_GONE_CHARACTER, " "))
    return normalised(without_blocks(text, _GONE, _mask_line))


def _mask_line(text: str) -> str:
    line = normalised(text)
    for rules in _PRIVATE:
        line = rules.sub(_GONE, line)
    return line


def _without(line: str) -> str:
    return " ".join(_mask_line(line).replace(_GONE_CHARACTER, " ").split())
