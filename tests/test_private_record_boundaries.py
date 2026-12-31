"""Boundaries of tables in technical text and of comments in SQL."""

import pytest
from _private_outputs import check_record


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize(
    "text",
    [
        'service,password,method\nKEEP,orchid,VISIBLE\n\nNEXT,"marble\nindigo",token\n',
        "service,password,method\nKEEP,orchid,VISIBLE\n\nNEXT,marble,password\nX,indigo,oauth",
        "service,password\nKEEP,orchid\n# comment\nVISIBLE,marble",
        "# service,password\nKEEP,orchid\nVISIBLE,marble",
        "password,host\norchid,KEEP VISIBLE\n# note\nmarble",
        "password,host\norchid,KEEP VISIBLE\n\n# note\nmarble",
        "service,password,method\nKEEP,orchid,VISIBLE\n\nNEXT,marble,token\nX,indigo,oauth",
        "service,password,method\nKEEP,orchid,VISIBLE\n\nNEXT,marble,api_key\nX,indigo,oauth",
        "password,host\norchid,KEEP VISIBLE\n\nmarble\n",
        "password,host\norchid,KEEP VISIBLE\n\nmarble\n\nindigo\n",
    ],
)
async def test_records_after_a_gap(delimiter: str, text: str) -> None:
    await check_record(text.replace(",", delimiter), "KEEP", "VISIBLE")


@pytest.mark.parametrize("fence", ["```", "~~~~", "    ````"])
@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
async def test_separate_blocks(fence: str, delimiter: str) -> None:
    first = f"{fence}csv\nhost,password\nKEEP,orchid\n{fence}"
    second = f"{fence}csv\nhost,port,password\nweb,5432,marble\n{fence}"
    await check_record(f"{first}\n{second}".replace(",", delimiter), "KEEP", "5432", "web")


@pytest.mark.parametrize("fence", ["```", "~~~", "    ````"])
async def test_paragraph_after_a_table(fence: str) -> None:
    sensor = "The MCP9700 sensor fails above 10°C. It needs active cooling."
    await check_record(f"{fence}csv\npassword,host\norchid,db\n{fence}\n{sensor}", sensor, "db")


@pytest.mark.parametrize("divider", ["---", "====", "***", "___", "- - -", "..."])
async def test_a_divider_ends_the_table(divider: str) -> None:
    text = f"service,password\nKEEP,orchid\n{divider}\npassword,service\nmarble,VISIBLE"
    await check_record(text, "KEEP", "VISIBLE")


@pytest.mark.parametrize("hashes", ["#", "##", "###", "######"])
@pytest.mark.parametrize("user", ["ann", "C##ANN"])
@pytest.mark.parametrize("start", ["GRANT SELECT ON db.* TO", "GRANT CONNECT TO", "CREATE USER"])
@pytest.mark.parametrize("before", [True, False])
async def test_sql_line_comments(hashes: str, user: str, start: str, before: bool) -> None:
    comment = f"{hashes}local; staff\n"
    recipient = f"{comment} {user}" if before else f" {user}{comment}"
    await check_record(f'{start}{recipient} IDENTIFIED BY "orchid"; KEEP', "KEEP")


@pytest.mark.parametrize("name", ["TO#ANN", "TO##GRANT", "C##ANN", "C#TO"])
@pytest.mark.parametrize("start", ["CREATE USER", "GRANT CREATE SESSION TO"])
async def test_hash_in_an_account_starting_with_a_keyword(start: str, name: str) -> None:
    await check_record(f'{start} {name} IDENTIFIED BY "orchid"; KEEP', "KEEP")


@pytest.mark.parametrize(
    "rows",
    [
        "apiKey | `orchid`\n\n"
        "API key: 'indigo', NEXTAUTH_SECRET = \"marble\" | api_key | 'my marble pass'",
        "Login: ann\n\nvalue=https://a.b/token\n- secret | 'db1'\n\n"
        'access_token | "Password123orchid" / API key | "token_live_marble"',
        "service,password,method\nKEEP,orchid,VISIBLE\n\nservice,marble,token\nNEXT,indigo,oauth",
        "service,password,method\nKEEP,orchid,VISIBLE\n\npassword,marble,token\nNEXT,indigo,oauth",
        "name,password\n\nKEEP,orchid,api_key,marble",
    ],
)
async def test_original_header_stays_separate(rows: str) -> None:
    await check_record(f"KEEP\n{rows}", "KEEP")


@pytest.mark.parametrize("first", ["method", "type", "auth_method", "mode"])
@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
async def test_method_is_a_value(first: str, delimiter: str) -> None:
    rows = f"{first},host,password\nkey,KEEP,orchid\n\npassword,db,marble\nkey,app,indigo"
    await check_record(rows.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("heading", ["## Thermal analysis", "### Thermal", "# Thermal analysis"])
async def test_a_new_section(heading: str) -> None:
    sensor = "The MCP9700 sensor fails above 10°C. It needs active cooling."
    await check_record(f"password,host\norchid,db\n\n{heading}\n{sensor}", sensor, heading)
    sentence = "At 10°C, the amplifier drifts."
    await check_record(f"password,host\norchid,db\n\n{heading}\n{sentence}", sentence, heading)


@pytest.mark.parametrize(
    "note", ["# updated columns", "# columns, adjusted", "// revised", "<!-- columns -->"]
)
@pytest.mark.parametrize("gap", ["\n", "\n\n"])
@pytest.mark.parametrize(
    "next_table",
    ["host,port,password\nweb,5432,marble", "password,host,port\nmarble,web,5432"],
)
async def test_a_comment_before_new_columns(note: str, gap: str, next_table: str) -> None:
    await check_record(
        f"host,password\nKEEP,orchid{gap}{note}\n{next_table}", "KEEP", "5432", "web"
    )


@pytest.mark.parametrize("start", ["CREATE USER", "ALTER USER", "GRANT CONNECT TO"])
@pytest.mark.parametrize("first", ["ann", "C##ANN", "TO#ANN"])
@pytest.mark.parametrize("second", ["bob", "C##BOB", "TO#BOB", "C##GRANT"])
async def test_mixed_account_names(start: str, first: str, second: str) -> None:
    await check_record(
        f'{start} {first} IDENTIFIED BY "orchid", {second} IDENTIFIED BY "marble"; KEEP',
        "KEEP",
    )


@pytest.mark.parametrize("privilege", ["CONNECT", "CREATE SESSION", "SELECT ON db.*"])
@pytest.mark.parametrize("comment", ["#local\n", "##local; staff\n", "###note\n"])
@pytest.mark.parametrize("account", ["TO#ANN", "TO##GRANT", "C##ANN", "C##GRANT"])
async def test_comment_and_hash_in_name(privilege: str, comment: str, account: str) -> None:
    await check_record(
        f"GRANT {privilege} TO{comment} {account} IDENTIFIED BY 'orchid'; KEEP", "KEEP"
    )


@pytest.mark.parametrize("note", ["# note", "## note", "// note", "<!-- note -->"])
@pytest.mark.parametrize(
    "data", ["web,marble", "web,marble in bright blue!", "web,marble and indigo."]
)
async def test_a_note_can_be_followed_by_a_record(note: str, data: str) -> None:
    await check_record(f"host,password\nKEEP,orchid\n{note}\n{data}", "KEEP", "web")


@pytest.mark.parametrize(
    "row", ["password,server,OrchidPassword!", "password,server", "password,db,MarblePassword"]
)
async def test_ambiguous_header(row: str) -> None:
    await check_record(
        f"method,host,password\nkey,KEEP,orchid\n\n{row}\nkey,app,indigo", "KEEP", "app"
    )


@pytest.mark.parametrize("note", ["# note", "// note", "<!-- note -->", "## Data"])
@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("value", ["Marble123!", "marble!", "marble and indigo."])
async def test_padded_record(note: str, delimiter: str, value: str) -> None:
    rows = f"host,password\nKEEP,orchid\n{note}\nInternal Portal, {value}\nWebServer,indigo"
    await check_record(rows.replace(",", delimiter), "KEEP", "WebServer")


@pytest.mark.parametrize("note", ["# note", "// note", "<!-- note -->"])
async def test_punctuation_inside_a_fence(note: str) -> None:
    rows = f"host,password\nKEEP,orchid\n\n{note}\nweb server, marble and indigo."
    await check_record(f"```csv\n{rows}\n```", "KEEP", "web server")


@pytest.mark.parametrize("start", ["CREATE USER", "GRANT CONNECT TO", "GRANT SELECT ON db.* TO"])
@pytest.mark.parametrize("first", ["ann", "C##ANN", "TO#ANN"])
@pytest.mark.parametrize("second", ["C##BOB", "TO#BOB", "C##GRANT"])
@pytest.mark.parametrize("comment", ["#local; staff\n", "##local; staff\n"])
async def test_independent_hashes(start: str, first: str, second: str, comment: str) -> None:
    text = (
        f'{start} {first}{comment} IDENTIFIED BY "orchid", '
        f'{second} IDENTIFIED BY "marble", {first}{comment} IDENTIFIED BY "indigo"; KEEP'
    )
    await check_record(text, "KEEP")
    pair = text.rsplit(", ", 1)[0]
    await check_record(f"{pair}; KEEP", "KEEP")


@pytest.mark.parametrize(
    "first", ["method", "auth_method", "authentication type", "scheme", "mode"]
)
@pytest.mark.parametrize("value", ["X", "server", "host", "OrchidPassword!"])
async def test_method_fields_do_not_move_passwords(first: str, value: str) -> None:
    await check_record(
        f"{first},password\nkey,orchid\n\npassword,{value}\nkey,indigo\n\n---\nKEEP", "KEEP"
    )


async def test_last_record_after_a_note() -> None:
    await check_record(
        "host,password\nKEEP,orchid\n\n# note\nweb server, marble and indigo!", "KEEP"
    )


async def test_section_without_terminal_punctuation() -> None:
    sentence = "The MCP9700 sensor fails under high heat"
    await check_record(
        f"password,host\norchid,KEEP\n\n## Thermal\n{sentence}\nCooling is required.", sentence
    )


@pytest.mark.parametrize("method", ["privatePlugin", "custom", "ldap", "x509", ""])
async def test_ambiguous_authentication_record(method: str) -> None:
    text = f"method,host,password\n{method},KEEP,orchid\n# updated columns\n"
    await check_record(f"{text}password,db,server\n{method},app,indigo", "KEEP", "app")
