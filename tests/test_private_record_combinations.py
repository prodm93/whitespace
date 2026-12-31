"""Interactions between account lists, record separators and authentication fields."""

import pytest
from _private_outputs import check_record


async def _check(text: str) -> None:
    await check_record(text, "KEEP")


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
@pytest.mark.parametrize(
    "method", ["method", "login", "scheme", "authentication type", "auth_method"]
)
@pytest.mark.parametrize(
    "blocks",
    [
        "FIELD|host|password\nkey|KEEP|orchid\n\npassword|db|marble\nkey|app|indigo",
        "FIELD|password\nKEEP|orchid\n\npassword|server\nkey|indigo",
        "FIELD|host|password\nkey|KEEP|orchid\n\npassword|server\nkey|app|indigo",
    ],
)
async def test_authentication_methods(separator: str, method: str, blocks: str) -> None:
    await _check(blocks.replace("FIELD", method).replace("|", separator))


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
@pytest.mark.parametrize("heading", ["## Data", "# Raw data", "### Results"])
@pytest.mark.parametrize("value", ["marble and indigo!", "Marble and Indigo.", "Orchid Server?"])
async def test_padded_terminal_record(separator: str, heading: str, value: str) -> None:
    rows = f"host,password\nKEEP,orchid\n\n{heading}\nweb server, {value}"
    await _check(rows.replace(",", separator))


@pytest.mark.parametrize("privilege", ["CONNECT", "CREATE SESSION", "SELECT ON app.*"])
@pytest.mark.parametrize("who", ["C##BOB", "TO#ANN", "C##GRANT"])
@pytest.mark.parametrize("gap", ["", " /* account */ ", "\n", " -- name\n"])
async def test_grant_recipients(privilege: str, who: str, gap: str) -> None:
    await _check(
        f"GRANT {privilege} TO ann#local; staff\n , {who}{gap}, C##ANN IDENTIFIED BY 'orchid'; KEEP"
    )


@pytest.mark.parametrize("start", ["CREATE USER", "ALTER USER", "GRANT CONNECT TO"])
@pytest.mark.parametrize("who", ["C##BOB", "TO#ANN", "C##GRANT"])
@pytest.mark.parametrize("gap", [" /* account */ ", "\n", " -- name\n"])
async def test_account_comments(start: str, who: str, gap: str) -> None:
    await _check(
        f'{start} ann#local; staff\n IDENTIFIED BY "orchid", '
        f'{who}{gap}@{gap}localhost IDENTIFIED BY "marble"; KEEP'
    )


@pytest.mark.parametrize("host", ["Server 1A", "Server 1 west", "Server 1 East", "Server 10 GHz"])
@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
async def test_numeric_hosts(host: str, delimiter: str) -> None:
    text = f"host,password\nKEEP,orchid\n\n## Data\n{host}, Marble and Indigo."
    await _check(text.replace(",", delimiter))


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("first", ["method", "login", "auth_method"])
@pytest.mark.parametrize("note", ["# updated columns", "# new table", "<!-- revised header -->"])
async def test_changed_columns(delimiter: str, first: str, note: str) -> None:
    rows = f"{first},host,password\nkey,KEEP,orchid\n{note}\npassword,host,port\nmarble,app,5432"
    text = rows.replace(",", delimiter)
    await check_record(text, "KEEP", "5432")


@pytest.mark.parametrize(
    "sentence",
    [
        "Under continuous load, the MCP9700 fails at 10°C.",
        "At 10°C, the MCP9700 fails under continuous load.",
        "In steady state, the output voltage reaches 3.3 V.",
    ],
)
async def test_technical_sentence(sentence: str) -> None:
    text = f"host,password\nKEEP,orchid\n\n## Thermal analysis\n{sentence}"
    await check_record(text, "KEEP", sentence)


@pytest.mark.parametrize("start", ["GRANT CONNECT TO", "CREATE USER", "GRANT SELECT ON app.* TO"])
@pytest.mark.parametrize(
    "note", ["#local, team A", "#local, staff; reviewed", "##team@office; note"]
)
async def test_comment_punctuation(start: str, note: str) -> None:
    first = f'{start} ann{note}\n IDENTIFIED BY "orchid"'
    await _check(f"{first}; KEEP")
    await _check(f'{first}, C##BOB IDENTIFIED BY "marble"; KEEP')


@pytest.mark.parametrize("start", ["GRANT CONNECT TO", "CREATE USER"])
@pytest.mark.parametrize(
    "note", ["#local, team A", "#local, staff; reviewed", "##team@office; note"]
)
@pytest.mark.parametrize(
    "who", ["C##ANN @localhost", "C##ANN /* who */ @localhost", "C##BOB, TO#ANN"]
)
async def test_comment_before_compound_account(start: str, note: str, who: str) -> None:
    await _check(f"{start} ann{note}\n, {who} IDENTIFIED BY 'orchid'; KEEP")
    await _check(f"{start} ann{note}\n IDENTIFIED BY 'marble', {who} IDENTIFIED BY 'orchid'; KEEP")


@pytest.mark.parametrize(
    "value", ['"orchid\nmarble"', '"orchid" REPLACE\n"marble"', '"orchid" REPLACE "marble\nindigo"']
)
async def test_account_clause_spans_multiple_lines(value: str) -> None:
    await _check(
        "GRANT CONNECT TO ann#local, staff; reviewed\n, "
        f"C##BOB /* account */ @localhost IDENTIFIED BY {value}; KEEP"
    )


@pytest.mark.parametrize("host", ["In West", "At Home", "Under continuous load", "On Server 1A"])
async def test_host_starts_with_a_preposition(host: str) -> None:
    await _check(f"host,password\nKEEP,orchid\n\n## Data\n{host}, Marble and Indigo.")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "note", ["# updated columns", "# new table", "# revised header", "## Data"]
)
@pytest.mark.parametrize("first", ["method", "login", "auth_method", "region"])
async def test_narrower_header(delimiter: str, note: str, first: str) -> None:
    rows = f"{first},host,password\nkey,KEEP,orchid\n{note}\npassword,host\nmarble,app"
    await check_record(rows.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# same columns", "# columns unchanged", "# existing schema"])
@pytest.mark.parametrize("password", ["OrchidPassword!", "marble", "server", "host"])
async def test_continuation(delimiter: str, note: str, password: str) -> None:
    rows = (
        f"method,host,password\nkey,KEEP,orchid\n{note}\npassword,server,{password}\nkey,app,indigo"
    )
    await check_record(rows.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# updated columns", "# new table", "# revised header"])
@pytest.mark.parametrize(
    ("header", "data"),
    [
        ("password,host,environment", "marble,app,prod"),
        ("host,password", "prod,marble"),
        ("host,password,custom field", "app,marble,prod"),
        ("cluster name,password,version,zone", "east,marble,prod,blue"),
        ("password,host,api_key,location", "marble,app,indigo,prod"),
    ],
)
async def test_custom_header(delimiter: str, note: str, header: str, data: str) -> None:
    rows = f"method,host,password\nkey,KEEP,orchid\n{note}\n{header}\n{data}"
    await check_record(rows.replace(",", delimiter), "KEEP", "prod")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("weak", ["token", "secret", "auth_method"])
@pytest.mark.parametrize("reverse", [False, True])
async def test_stronger_header(delimiter: str, weak: str, reverse: bool) -> None:
    before, after = ("password", weak) if reverse else (weak, "password")
    rows = f"{before},host,password\nkey,KEEP,orchid\n\n{after},host\nmarble,app"
    await check_record(rows.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "note",
    [
        "# updated field values",
        "# updated table data, same columns",
        "# updated column values only",
    ],
)
@pytest.mark.parametrize("value", ["marble", "MarblePassword!", "server"])
async def test_data_updates(delimiter: str, note: str, value: str) -> None:
    text = "method,host,password\nkey,KEEP,orchid\n".replace(",", delimiter)
    rows = f"password,server,{value}\nkey,app,indigo".replace(",", delimiter)
    await check_record(f"{text}{note}\n{rows}", "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("prefix", ["# ", "# updated columns: ", "// ", "-- "])
@pytest.mark.parametrize("header", ["host,password\napp,marble", "password,host\nmarble,app"])
async def test_inline_headers(delimiter: str, prefix: str, header: str) -> None:
    text = f"method,host,password\nkey,KEEP,orchid\n{prefix}{header}"
    await check_record(text.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "prefix", ["# ", "# updated columns: ", "# new table\n", "# updated columns\n"]
)
@pytest.mark.parametrize("tail", ["", "\nkey,app,indigo"])
@pytest.mark.parametrize("secret", ["marble", "MarblePassword!"])
async def test_data_after_heading(delimiter: str, prefix: str, tail: str, secret: str) -> None:
    rows = f"method,host,password\nkey,KEEP,orchid\n{prefix}password,server,{secret}{tail}"
    await _check(rows.replace(",", delimiter))
