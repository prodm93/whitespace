"""Credentials inside fields of a record and across incomplete records."""

import csv
import io

import pytest
from _private_outputs import check_record


def _written(rows: list[list[str]], delimiter: str = ",") -> str:
    stream = io.StringIO()
    csv.writer(stream, delimiter=delimiter).writerows(rows)
    return stream.getvalue()


async def _check(text: str) -> None:
    await check_record(text, "KEEP", "VISIBLE")


@pytest.mark.parametrize(
    "command",
    [
        "docker login --password",
        "docker login --username ann --password",
        "app --api-key",
        "mysql -p",
    ],
)
@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("position", [0, 1, 2])
async def test_command_options_in_fields(command: str, delimiter: str, position: int) -> None:
    row = ["KEEP", "VISIBLE"]
    row.insert(position, f'{command} "orchid marble"')
    await _check(_written([row], delimiter))


@pytest.mark.parametrize("header", ["password", "api_key"])
@pytest.mark.parametrize(
    "value", ["OrchidPassword!", "orchid\nMarblePassword!", "OrchidApi_Key!", "orchid"]
)
@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("middle", [[], ["db", "marble"], ["db", "marble", "h", "x"]])
async def test_the_header_survives_irregular_rows(
    header: str, value: str, delimiter: str, middle: list[str]
) -> None:
    rows = [["service", header, "host"], ["KEEP", value, "VISIBLE"], middle, ["b", "indigo", "h"]]
    await _check(_written(rows, delimiter))


@pytest.mark.parametrize(
    "start",
    ["CREATE USER", "GRANT CREATE SESSION TO", "GRANT SELECT ON db.* TO", "GRANT CONNECT TO"],
)
@pytest.mark.parametrize(
    "comment", ["#local\n ann", " ann#local; staff\n", " C##ANN#local; staff\n", " ann#local\n"]
)
@pytest.mark.parametrize("wrapped", [False, True])
async def test_a_hash_can_start_a_comment(start: str, comment: str, wrapped: bool) -> None:
    sql = f'{start}{comment} IDENTIFIED BY "orchid";'
    await _check(_written([["KEEP", sql, "VISIBLE"]]) if wrapped else f"KEEP {sql} VISIBLE")


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize(
    "rows",
    [
        [["password", "orchid"], ["API key", "marble"], ["host", "KEEP VISIBLE"]],
        [
            ["name", "version"],
            ["a", "2"],
            [],
            ["id", "password", "h"],
            ["KEEP", "orchid", "VISIBLE"],
        ],
        [["id", "password"], ["KEEP", "orchid"], [], ["password", "h"], ["marble", "VISIBLE"]],
        [["id", "password"], ["KEEP", "orchid"], ["a"], ["VISIBLE", "marble"]],
        [["password", "h"], ["orchid"], ["marble", "KEEP"], ["indigo", "VISIBLE"]],
        [["host", "KEEP VISIBLE"], ["API key", "marble"]],
        [["> password", "orchid"], ["API key", "marble"], ["host", "KEEP VISIBLE"]],
        [["id", "password"], ["KEEP", "orchid"], [], ["VISIBLE", "MarblePassword"]],
        [["password", "h"], ["orchid", "KEEP VISIBLE"], ["marble"]],
        [["password", "h"], ["orchid", "KEEP VISIBLE"], [], ["marble"], ["indigo", "a"]],
        [["id", "password"], ["KEEP", "orchid"], [], ["a"], ["VISIBLE", "marble"]],
        [["password", "h"], ["OrchidPassword!", "KEEP"], ["marble", "VISIBLE"]],
    ],
)
async def test_table_boundaries(rows: list[list[str]], delimiter: str) -> None:
    await _check(_written(rows, delimiter))


@pytest.mark.parametrize(
    "rows",
    [
        'password | "orchid"\nSSH_KEY | "marble indigo"',
        'password | "orchid"\nauth | "marble indigo" and other words',
        'api_key: "orchid" | API key | "indigo"\nAuthorization | a / client_secret | "marble"',
        'password = "orchid" | DB_PASSWORD | "indigo"\n- | note,access_token | marble123',
        "apiKey | token_live_orchid\n"
        "key_file: 'https://a.b/token' | DB_PASSWORD | 'my marble pass'",
        "password | secret | orchid marble and the seal fails",
        "password | token | orchid marble and the seal fails",
        'api_key | "orchid"\n- access_token | "marble"',
        'api_key | "orchid"\nname: fred / password | "marble"',
    ],
)
async def test_successive_pipe_labels(rows: str) -> None:
    await _check(f"KEEP\n{rows}\nVISIBLE")


@pytest.mark.parametrize(
    "password", ["OrchidPassword!", "MarblePassword", "orchid", "orchid MarblePassword!"]
)
async def test_pipe_columns_hide_the_entire_value(password: str) -> None:
    await _check(f"service|password|host\nKEEP|{password}|VISIBLE")


async def test_a_trailing_tab_is_not_a_column() -> None:
    await _check("password:\t\norchid123\nhost: KEEP VISIBLE")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("prefix", ["# ", "// ", "-- ", "<!-- "])
@pytest.mark.parametrize("note", ["", "# same columns\n", "# updated columns\n"])
@pytest.mark.parametrize(
    "row", ["password,server", "password,server,server", "password,db-01.example,server"]
)
async def test_commented_authentication_records(
    delimiter: str, prefix: str, note: str, row: str
) -> None:
    comment = prefix + row + (" -->" if prefix == "<!-- " else "")
    text = f"method,host,password\nkey,KEEP,orchid\n{note}{comment}\nkey,app,indigo"
    await check_record(text.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("host", ["db-01.example", "server", "192.0.2.1", "app-01"])
@pytest.mark.parametrize("note", ["# updated columns\n", "# new table\n", "# updated columns: "])
async def test_data_host(delimiter: str, host: str, note: str) -> None:
    text = f"method,host,password\nkey,KEEP,orchid\n{note}password,{host},server\nkey,app,indigo"
    await check_record(text.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# updated columns\n", "# updated columns: ", "# ", "// "])
@pytest.mark.parametrize(
    ("header", "row"),
    [("password,port,host", "marble,5432,app"), ("host,port,password", "app,5432,marble")],
)
async def test_public_port(delimiter: str, note: str, header: str, row: str) -> None:
    first = "method,password,host,region\nkey,orchid,KEEP,east"
    text = f"{first}\n{note}{header}\n{row}"
    await check_record(text.replace(",", delimiter), "KEEP", "5432", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# updated columns", "# new table", "// updated fields"])
@pytest.mark.parametrize(
    ("host", "value", "method"),
    [
        ("db", "Marble!72 Server", "key"),
        ("server", '"MarblePassword! host"', "key"),
        ("db", "server", "key"),
        ("db", "server", "oauth"),
        ("db", "port", "key"),
        ("db", '"marble field"', "new-plugin"),
        ("db", "Marble zone", "new-plugin"),
    ],
)
async def test_method_and_field_names(
    delimiter: str, note: str, host: str, value: str, method: str
) -> None:
    first = "method,host,password\nkey,KEEP,orchid"
    text = f"{first}\n{note}\npassword,{host},{value}\n\n{method},app,indigo"
    await check_record(text.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# updated columns\n", "# updated columns: ", "# ", "<!-- "])
@pytest.mark.parametrize("gap", ["", "\n", "\n# batch two\n\n"])
@pytest.mark.parametrize(
    ("header", "data"),
    [
        ("password,port,host", "marble,5432,app"),
        ("password,host,port", "marble,app,5432"),
        ("port,password,host", "5432,marble,app"),
        ("host,password,port", "app,marble,5432"),
        ("port,host,password", "5432,app,marble"),
        ("host,port,password", "app,5432,marble"),
    ],
)
async def test_logical_row(delimiter: str, note: str, gap: str, header: str, data: str) -> None:
    first = "method,password,host,region\nkey,orchid,KEEP,east"
    suffix = " -->" if note == "<!-- " else ""
    text = f"{first}\n{note}{header}{suffix}\n{gap}{data}"
    await check_record(text.replace(",", delimiter), "KEEP", "app", "5432")
