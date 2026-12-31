"""Header recognition across comments and repeated declarations."""

import csv
import io

import pytest
from _private_outputs import check_record, outputs


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("preamble", ["# export, December", "team,host", "2018,entries"])
@pytest.mark.parametrize(
    "note", ["# same columns as yesterday", "// unchanged fields", "## existing schema"]
)
@pytest.mark.parametrize("header", ["host,password", "# host,password", "host,api_key"])
async def test_first_credentials(delimiter: str, preamble: str, note: str, header: str) -> None:
    text = f"{preamble}\n{note}\n{header}\nKEEP,IndigoPassword!\napp,marble"
    await check_record(text.replace(",", delimiter), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("first", ["method", "login", "auth_method", "region"])
@pytest.mark.parametrize(
    "repeat",
    [
        "PASSWORD,HOST,ENV",
        "password,host,zone",
        "password,host,environment",
        'password,"host","env"',
        "password, host , env",
        "db_password,server,zone",
        "env,host,password",
    ],
)
@pytest.mark.parametrize("note", ["# updated columns\n", "# revised header: "])
async def test_relabelled_fields(delimiter: str, first: str, repeat: str, note: str) -> None:
    text = (
        f"{first},password,host\nkey,orchid,KEEP\n# updated columns\n"
        f"password,host,env\nmarble,app,dev\n{note}{repeat}\nkey,orchid,KEEP"
    )
    await check_record(text.replace(",", delimiter), "KEEP", "app", "dev")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "note", ["# same columns", "// existing fields", "## unchanged layout", "# columns unchanged"]
)
@pytest.mark.parametrize("label", ["password", "api_key", "db_password"])
@pytest.mark.parametrize("section", ["", "## Accounts\n"])
async def test_public_table(delimiter: str, note: str, label: str, section: str) -> None:
    text = f"host,port\nKEEP,5432\n{note}\nweb,443\n\n{section}host,{label}\napp,orchid"
    await check_record(text.replace(",", delimiter), "KEEP", "5432", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# same columns\n", "# notes\n", ""])
@pytest.mark.parametrize("label", ["api_key", "password", "token"])
@pytest.mark.parametrize("field", ["port", "zone", "environment"])
async def test_ambiguous_extra_label(delimiter: str, note: str, label: str, field: str) -> None:
    value = "443" if field == "port" else "prod"
    text = (
        f"method,password,host\nkey,orchid,KEEP\n# new table\n"
        f"password,host,{field}\nmarble,app,{value}\n"
        f"{note}# unknown,host,{label}\nkey,indigo,KEEP"
    )
    await check_record(text.replace(",", delimiter), "KEEP", "app", value)


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("field", ["env", "environment", "zone"])
@pytest.mark.parametrize("first", ["method", "login", "auth_method"])
@pytest.mark.parametrize("prior", ["", "# new table\npassword,host,zone\nmarble,app,dev\n"])
async def test_wider_method_change(delimiter: str, field: str, first: str, prior: str) -> None:
    text = (
        f"{first},password,host\nkey,orchid,KEEP\n{prior}# updated columns\n"
        f"password,host,server,{field}\nmarble,app,db,prod\nkey,indigo,KEEP,unknown"
    )
    await check_record(text.replace(",", delimiter), "KEEP", before_clip=("app", "prod"))


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "pattern", ["**{}**:", "[{}]:", "({}):", "“{}”:", " «[{}]» ：", "**“[{}:]”**:", "『{}』:"]
)
@pytest.mark.parametrize("name", ["password", "db_password", "api_key"])
@pytest.mark.parametrize(
    ("field", "public", "private"), [("port", "443", "123456"), ("zone", "prod", "staging")]
)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("quote", [csv.QUOTE_MINIMAL, csv.QUOTE_ALL])
async def test_formatted_return(
    delimiter: str,
    pattern: str,
    name: str,
    field: str,
    public: str,
    private: str,
    reverse: bool,
    quote: int,
) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, quoting=quote)
    for row in [
        ["host", "password"],
        ["KEEP", private],
        ["host", field, "password"],
        ["web", public, "indigo"],
        ["node", pattern.format(name), "region"],
        ["app", private, "west"],
    ]:
        if reverse:
            row[0], row[1] = row[1], row[0]
        writer.writerow(row)
    for result in await outputs(stream.getvalue()):
        assert private not in result and "indigo" not in result
        assert "KEEP" in result and public in result


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "label", ["password!", "PASSWORD?", "apiKey!!", "accessToken?", "dbPassword!"]
)
@pytest.mark.parametrize("other", ["region", "server"])
@pytest.mark.parametrize("reverse", [False, True])
async def test_punctuated_return(delimiter: str, label: str, other: str, reverse: bool) -> None:
    text = (
        f"host,password\nKEEP,orchid\nhost,port,password\nweb,443,indigo\n"
        f"node,{label},{other}\napp,123456,west"
    )
    rows = [line.split(",") for line in text.splitlines()]
    if reverse:
        for row in rows:
            row[0], row[1] = row[1], row[0]
    for result in await outputs("\n".join(delimiter.join(row) for row in rows)):
        assert "KEEP" in result and "443" in result
        assert not any(value in result for value in ("orchid", "indigo", "123456"))


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    ("field", "public", "private"), [("port", "443", "123456"), ("zone", "prod", "staging")]
)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("sibling", ["area", "api_key", "user", "token"])
@pytest.mark.parametrize(
    "notice",
    [
        "# updated columns:\n",
        "// new table\n",
        "## revised header\n\n",
        "# updated columns: ",
        "# new table\n# more\n",
    ],
)
async def test_return_signals(
    delimiter: str, field: str, public: str, private: str, reverse: bool, sibling: str, notice: str
) -> None:
    def line(a: str, b: str, *tail: str) -> str:
        cells = (b, a) if reverse else (a, b)
        return delimiter.join([*cells, *tail])

    rows = [
        line("host", "password"),
        line("KEEP", private),
        line("host", field, "password"),
        line("web", public, "indigo"),
        notice + line("node", "dbPassword!", sibling),
        line("app", private, "west"),
    ]
    for result in await outputs("\n".join(rows)):
        assert private not in result and "indigo" not in result
        assert "KEEP" in result and public in result


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("sibling", ["api_key", "password", "db_password", "token"])
async def test_sibling_label(delimiter: str, sibling: str) -> None:
    text = (
        "host,password\nKEEP,123456\nhost,port,password\nweb,443,indigo\n"
        f"node,dbPassword!,{sibling}\napp,123456,west"
    )
    for result in await outputs(text.replace(",", delimiter)):
        assert "KEEP" in result and "123456" not in result
