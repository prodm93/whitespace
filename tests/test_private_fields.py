"""Boundaries that belong to a complete CSV field or SQL identifier."""

import csv
import io

import pytest
from _private_outputs import outputs

from whitespace.agents._private_text import without_private


@pytest.mark.parametrize(
    "name",
    [
        "C##ANN",
        "C##ANN_2",
        '"ann#2"',
        '"ann--2"',
        '"ann/*x*/"',
        '"ann""#team"',
        "'ann#2'@'db'",
        "ann, C##BOB",
    ],
)
@pytest.mark.parametrize(
    "statement",
    ["GRANT CREATE SESSION TO", "GRANT CONNECT, RESOURCE TO", "CREATE USER", "ALTER USER"],
)
async def test_comment_characters_are_part_of_a_user_name(name: str, statement: str) -> None:
    text = f'{statement} /* comment */ {name} IDENTIFIED BY "orchid"; KEEP'
    for result in await outputs(text):
        assert "orchid" not in result and "KEEP" in result


@pytest.mark.parametrize("subject", ["sensors", "thermistors", "the thermistor", "devices"])
@pytest.mark.parametrize(
    "verb", ["Grant access", "Grant read access", "Grant permission", "Grant temporary access"]
)
def test_granting_access_is_not_sql(verb: str, subject: str) -> None:
    text = f'{verb} to {subject} identified by "MCP9700". KEEP'
    assert without_private(text) == text


@pytest.mark.parametrize(
    "suffix",
    [
        "salt=indigo API_KEY=",
        "indigo password:",
        "salt=marble\nindigo",
        "marble\nindigo\norchid",
        'indigo\nsalt="marble"',
        'salt="marble"\nindigo API_KEY=',
    ],
)
@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize("position", [0, 1, 2])
async def test_a_complete_field_owns_its_last_label(
    suffix: str, delimiter: str, position: int
) -> None:
    row = ["KEEP", "VISIBLE"]
    row.insert(position, f'DB_PASSWORD=orchid "marble" {suffix}')
    stream = io.StringIO()
    csv.writer(stream, delimiter=delimiter).writerow(row)
    for result in await outputs(stream.getvalue()):
        assert "KEEP" in result and "VISIBLE" in result
        assert not any(word in result for word in ("orchid", "marble", "indigo"))


@pytest.mark.parametrize("table", ["access", "permissions", "rights"])
async def test_named_relations_are_not_requests(table: str) -> None:
    for result in await outputs(f"GRANT SELECT ON db.{table} TO ann IDENTIFIED BY 'orchid'; KEEP"):
        assert "orchid" not in result and "KEEP" in result


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE USER C##GRANT",
        "ALTER USER C##TO",
        "GRANT CONNECT, C##ACCESS TO C##ANN",
        "GRANT CONNECT, permissions TO ann",
        'GRANT CREATE SESSION TO ann, "session_id=1", bob',
        "GRANT DBA TO C##TO",
        "GRANT DBA TO ann# comment\n",
        "GRANT DBA TO C##GRANT",
        "GRANT CONNECT TO C##ON",
        "GRANT SELECT ON db.access TO C##ACCESS",
    ],
)
@pytest.mark.parametrize("gap", [" ", "#local\n", "/* x */", "-- team\n"])
async def test_account_tokens_stay_whole(statement: str, gap: str) -> None:
    for result in await outputs(f'{statement} IDENTIFIED BY{gap}"orchid"; KEEP'):
        assert "orchid" not in result and "KEEP" in result


@pytest.mark.parametrize(
    "statement",
    [
        'CREATE USER C##ANN IDENTIFIED BY "orchid";',
        'GRANT CONNECT TO "ann#2" IDENTIFIED BY "orchid";',
        'export DB_PASSWORD="orchid marble"',
        'docker run -e "DB_PASSWORD=orchid marble"',
        'CREATE USER C##GRANT IDENTIFIED BY "orchid";',
        'env API_KEY="orchid marble"',
    ],
)
@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
async def test_a_statement_in_a_field_is_decoded(
    statement: str, position: int, delimiter: str
) -> None:
    row = ["KEEP", "VISIBLE"]
    row.insert(position, statement)
    stream = io.StringIO()
    csv.writer(stream, delimiter=delimiter).writerow(row)
    for result in await outputs(stream.getvalue()):
        assert "KEEP" in result and "VISIBLE" in result
        assert "orchid" not in result and "marble" not in result


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize("quoting", [csv.QUOTE_ALL, csv.QUOTE_MINIMAL])
@pytest.mark.parametrize(
    "value", ["orchid\nindigo", 'orchid "x"\r\nindigo,extra', "orchid\n\nindigo"]
)
@pytest.mark.parametrize("header", ["password", "password:"])
async def test_a_header_covers_logical_records(
    position: int, delimiter: str, quoting: int, value: str, header: str
) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, quoting=quoting)
    for secret, row in [
        (header, ["service", "host"]),
        (value, ["KEEP", "VISIBLE"]),
        ("marble", ["NEXT", "PUBLIC"]),
    ]:
        row.insert(position, secret)
        writer.writerow(row)
    for result in await outputs(stream.getvalue()):
        assert all(word in result for word in ("KEEP", "VISIBLE", "NEXT", "PUBLIC"))
        assert not any(word in result for word in ("orchid", "indigo", "marble"))


@pytest.mark.parametrize(
    "name",
    [
        "GRANT$TEAM",
        "GRANT##TEAM",
        "GRANT#TEAM",
        "TO$USER",
        "C##ANN#local comment\n",
        "ann#local comment\n",
    ],
)
async def test_an_account_name_can_start_with_a_keyword(name: str) -> None:
    for result in await outputs(f"GRANT CREATE SESSION TO {name} IDENTIFIED BY 'orchid'; KEEP"):
        assert "orchid" not in result and "KEEP" in result
