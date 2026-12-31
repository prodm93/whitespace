"""Public field names and the values that can confirm a change of columns."""

from __future__ import annotations

import re

_DEPLOYMENT = re.compile(
    r"(?:local|dev(?:elopment)?|test(?:ing)?|qa|stage|staging|prod(?:uction)?|sandbox)"
)
COMMON_COLUMNS = frozenset(
    [
        "id",
        "name",
        "user",
        "username",
        "login",
        "service",
        "server",
        "host",
        "port",
        "address",
        "database",
        "db",
        "account",
        "url",
        "endpoint",
        "method",
        "type",
        "region",
        "environment",
        "env",
        "version",
        "zone",
        "location",
        "cluster",
        "field",
        "cluster name",
        "custom field",
        "custom name",
        "notes",
        "description",
    ]
)


def field_name(cell: str) -> str:
    return cell.strip().strip('"').strip().casefold()


_DEPLOYMENT_FIELDS = {"env", "environment", "zone"}
TYPED_FIELDS = _DEPLOYMENT_FIELDS | {"port"}


def _public_value(name: str, cell: str) -> bool:
    value = field_name(cell)
    if name == "port":
        return value.isdecimal()
    return name in _DEPLOYMENT_FIELDS and bool(_DEPLOYMENT.fullmatch(value))


def public_positions(header: list[str], cells: list[str], validation_width: int) -> set[int]:
    """A matching typed value can confirm itself even if another column conflicts."""
    typed = {
        i: _public_value(name, cell)
        for i, (label, cell) in enumerate(zip(header, cells, strict=False))
        if (name := field_name(label)) in TYPED_FIELDS
    }
    # An appended deployment tag can be unrelated to the old record.
    # A port must be numeric wherever it occurs.
    coherent = len(cells) == len(header) and all(
        matches or (i >= validation_width and field_name(header[i]) in _DEPLOYMENT_FIELDS)
        for i, matches in typed.items()
    )
    return {i for i in range(len(cells)) if typed.get(i, coherent)}
