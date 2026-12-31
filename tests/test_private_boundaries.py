"""A value stays private when its contents resemble the surrounding format."""

import pytest
import yaml
from _private_outputs import outputs

from whitespace.agents._private_text import without_private


async def _check(text: str) -> None:
    for output in await outputs(text):
        assert "KEEP" in output
        for word in ("orchid", "marble", "moss", "indigo"):
            assert word not in output


@pytest.mark.parametrize("sign", ["|", "|-", ">", ">+"])
@pytest.mark.parametrize("first", ["|orchid", "orchid|", "|---|", "| password |", "| a | b |"])
@pytest.mark.parametrize("indent", ["", "  "])
async def test_an_indented_scalar_stays_private(first: str, sign: str, indent: str) -> None:
    text = f"{indent}password: {sign}\n    {first}\n    marble\n{indent}host: KEEP"
    assert "marble" in yaml.safe_load(text)["password"]
    await _check(text)


@pytest.mark.parametrize("header", ["password:", "password"])
@pytest.mark.parametrize(
    ("edge", "multi"),
    [(edge, multi) for edge in ("| {} |", "| {}", "{} |") for multi in (True, False)]
    + [("{}", True)],
)
async def test_a_table_keeps_its_columns(header: str, edge: str, multi: bool) -> None:
    first = f"| host | {header} |\n|---|---:|" if multi else f"| {header} |\n|---|"
    rows = [edge.format(("db | " if multi else "") + s) for s in (r"orchid\|moss", "marble")]
    await _check("\n".join([first, *rows, "KEEP"]))


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("body", ["orchid ''marble'' indigo", "'orchid'' marble", "orchid"])
@pytest.mark.parametrize("end", ["',KEEP", "'' KEEP"])
async def test_the_whole_quoted_argument_stays_private(quote: str, body: str, end: str) -> None:
    await _check(f"'password: '{body}{end}".replace("'", quote))


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE USER ann -- note; keep reading\n IDENTIFIED BY 'orchid'",
        "CREATE USER ann -- local\n IDENTIFIED BY 'orchid'",
        "CREATE USER /* local */ ann IDENTIFIED BY 'orchid'",
        "ALTER USER USER() IDENTIFIED BY 'orchid marble'",
        "CREATE USER ann IDENTIFIED BY 'orchid', /* local */ bob IDENTIFIED BY 'marble'",
        "CREATE USER ann IDENTIFIED /* local */ BY /* example */ 'orchid'",
        "ALTER USER 'ann'@'db.site' IDENTIFIED WITH /* note */ plugin BY 'orchid'",
        "GRANT USAGE ON app.* TO /* owner */ ann IDENTIFIED BY 'orchid'",
    ],
)
async def test_every_identified_account_stays_private(sql: str) -> None:
    await _check(f"{sql}; KEEP")


def test_identification_in_prose_is_not_an_account() -> None:
    text = "The user interface identified by 'serial 42' is slow."
    assert without_private(text) == text


@pytest.mark.parametrize("sign", ["|", ">-"])
@pytest.mark.parametrize("column", ["", "host | "])
async def test_a_table_in_a_scalar_keeps_its_indent(sign: str, column: str) -> None:
    divider, name = ("---|", "db | ") if column else ("", "")
    text = (
        f"password: {sign}\n  |{column}password|\n  |{divider}---|\n"
        f"  |{name}orchid|\n  marble\nhost: KEEP"
    )
    assert "marble" in yaml.safe_load(text)["password"]
    await _check(text)


@pytest.mark.parametrize("row", ["| a |", "| a | orchid |", "a | orchid", "| a | orchid | h | x |"])
async def test_a_short_row_does_not_end_the_column(row: str) -> None:
    await _check(f"| host | password | hint |\n|---|---|---|\n{row}\n| b | marble | h |\nKEEP")


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize(
    "first",
    [
        '"DB_PASSWORD="',
        '"password: "orchid marble""',
        '"password: ""orchid"" marble"',
        '"DB_PASSWORD=orchid""',
    ],
)
@pytest.mark.parametrize(
    "next_value",
    [
        '-e API_KEY="moss indigo"',
        'password="moss indigo"',
        '-e "DB_PASSWORD=moss indigo"',
        'KEEP="public" API_KEY="moss indigo"',
    ],
)
async def test_each_setting_has_its_own_boundary(quote: str, first: str, next_value: str) -> None:
    await _check(f"docker run -e {first} {next_value} KEEP".replace('"', quote))


@pytest.mark.parametrize("resource", ["app.\n*", "app. *", "app. /* part */ t", "app.\n`t`"])
async def test_a_resource_name_can_wrap(resource: str) -> None:
    await _check(f"GRANT ALL ON {resource} TO 'ann'@'10.0.0.1' IDENTIFIED BY 'orchid'; KEEP")


@pytest.mark.parametrize(
    "verb", ["Grant access to", "Grant a licence for", "Grant permission to use"]
)
def test_an_access_request_keeps_its_technical_name(verb: str) -> None:
    text = f"{verb} the thermistor identified by 'MCP9700'. KEEP"
    assert without_private(text) == text


@pytest.mark.parametrize(
    "first",
    [
        '"DB_PASSWORD="',
        '"DB_PASSWORD="""',
        '"DB_PASSWORD=" orchid""',
        '"DB_PASSWORD=orchid ""marble"" indigo "',
    ],
)
@pytest.mark.parametrize("separator", [", ", "; ", " -e "])
async def test_quoted_whitespace_is_part_of_the_setting(first: str, separator: str) -> None:
    await _check(f'{first}{separator}API_KEY="moss indigo" KEEP')


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("between", ["--rm", "--name test", "-p 80:80", 'tag="x"', "--x foo bar"])
@pytest.mark.parametrize(
    "first", ['"DB_PASSWORD="', '"password: "indigo""', '"DB_PASSWORD=indigo""']
)
@pytest.mark.parametrize("second", ['API_KEY="orchid marble"', '"API_KEY=orchid marble"'])
async def test_an_unrelated_option_cannot_hide_the_next_setting(
    quote: str, between: str, first: str, second: str
) -> None:
    await _check(f"docker run -e {first} {between} -e {second} KEEP".replace('"', quote))


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize(
    "tail",
    [
        "test=marble",
        "test: marble",
        "other=marble ",
        "foo=marble indigo",
        'x=""marble"" indigo',
        "--env marble",
        "API_KEY=marble indigo",
    ],
)
async def test_assignment_text_inside_a_quoted_value_is_private(quote: str, tail: str) -> None:
    await _check(f'"password: ""orchid"" {tail}",KEEP'.replace('"', quote))


@pytest.mark.parametrize(
    "grant", ["CREATE SESSION", "DBA", "CONNECT, RESOURCE", "ALTER SYSTEM", "CREATE ANY TABLE"]
)
@pytest.mark.parametrize("user", ["ann", '"ann"', "/* team */ ann", "ann, bob", "'ann'@'db.local'"])
async def test_privileges_without_an_object(grant: str, user: str) -> None:
    await _check(f'GRANT {grant} TO {user} IDENTIFIED BY "orchid"; KEEP')


@pytest.mark.parametrize(
    "suffix",
    [
        "salt=indigo",
        "test=marble other=indigo",
        'salt="indigo"',
        "API_KEY=indigo",
        "run --env indigo",
        "salt=indigo=",
    ],
)
async def test_settings_in_one_csv_field(suffix: str) -> None:
    import csv
    import io

    stream = io.StringIO()
    csv.writer(stream).writerow([f'DB_PASSWORD=orchid "marble" {suffix}', "KEEP"])
    await _check(stream.getvalue())


@pytest.mark.parametrize("prefix", [" ", ",", ";"])
async def test_the_next_password_may_start_with_punctuation(prefix: str) -> None:
    await _check(f'"DB_PASSWORD=" --rm -e API_KEY="{prefix}orchid marble" KEEP')
