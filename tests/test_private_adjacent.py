"""A new table can follow a record directly, including a quoted logical record."""

import csv
import io
from itertools import permutations

import pytest
from _private_outputs import check_record, outputs


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("order", list(permutations(["host", "port", "db_password"])))
@pytest.mark.parametrize(
    "first", ["host,password", "host,password,region", "method,password,host,region"]
)
@pytest.mark.parametrize("quote", [csv.QUOTE_MINIMAL, csv.QUOTE_ALL])
async def test_adjacent_headers(
    delimiter: str, order: tuple[str, ...], first: str, quote: int
) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, quoting=quote)
    fields = first.split(",")
    writer.writerow(fields)
    seed = {"host": "KEEP", "method": "ssh", "password": "orchid", "region": "east"}
    writer.writerow([seed[name] for name in fields])
    writer.writerow(order)
    for host, port, value in [
        ("app", "5432", "IndigoPassword!"),
        ("web", "443", "MarblePassword!"),
    ]:
        values = {"host": host, "port": port, "db_password": value}
        writer.writerow([values[name] for name in order])
    await check_record(stream.getvalue(), "KEEP", before_clip=("app", "5432", "web", "443"))


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("first", ["host,password", "host,password,region"])
@pytest.mark.parametrize(
    "new", ["password,host", "api_key,host", "db_password,server", "password,h"]
)
async def test_adjacent_without_port(delimiter: str, first: str, new: str) -> None:
    seed = "KEEP,orchid" + (",east" if "region" in first else "")
    text = f"{first}\n{seed}\n{new}\nindigo,app\nmarble,web"
    await check_record(text.replace(",", delimiter), "KEEP", "app", "web")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("value", ["orchid\nindigo", 'orchid "x"\r\nindigo|x', "orchid\n\nindigo"])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("quote", [csv.QUOTE_MINIMAL, csv.QUOTE_ALL])
async def test_quoted_values(delimiter: str, value: str, reverse: bool, quote: int) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, quoting=quote)
    for row in [["host", "password"], ["KEEP", value], ["app", "marble"]]:
        writer.writerow(row[::-1] if reverse else row)
    await check_record(stream.getvalue(), "KEEP", "app")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("gap", ["", "\n", "# note\n", "# revised header\n"])
@pytest.mark.parametrize("value", ["indigo", '"indigo\nmarble"'])
@pytest.mark.parametrize("old", ["method,password,host", "method,password,host,region"])
async def test_confirmed_fields_after_a_note(
    delimiter: str, gap: str, value: str, old: str
) -> None:
    seed = "ssh,orchid,KEEP" + (",east" if "region" in old else "")
    text = f"{old}\n{seed}\n{gap}db_password,host,port\n{value},app,5432\nmarble,web,443"
    await check_record(text.replace(",", delimiter), "KEEP", "app", "5432", "web", "443")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("host", ["host", "db", "a", "server"])
@pytest.mark.parametrize(
    "value", ["IndigoPassword!", "IndigoPassword", "IndigoToken!", "indigo_password"]
)
@pytest.mark.parametrize("previous", ["", "KEEP,orchid\n", "KEEP,orchid\n# new table\n"])
@pytest.mark.parametrize("reverse", [True, False])
async def test_header_like_values(
    delimiter: str, host: str, value: str, previous: str, reverse: bool
) -> None:
    rows = f"host,password\n{previous}{host},{value}\nweb,marble"
    order = -1 if reverse else 1
    text = "\n".join(delimiter.join(row.split(",")[::order]) for row in rows.splitlines())
    await check_record(text, "web")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("middle", ["method", "host", "port", "zone"])
@pytest.mark.parametrize("label", ["password", "db_password", "api_key"])
@pytest.mark.parametrize("header", ["host,{}", "hostname,{}", "host,{},port", "host,{},region"])
@pytest.mark.parametrize("reverse", [False, True])
async def test_returning_layout(
    delimiter: str, middle: str, label: str, header: str, reverse: bool
) -> None:
    public = {"method": "key", "host": "app", "port": "5432", "zone": "prod"}[middle]
    rows = [
        "host,password",
        "KEEP,orchid",
        f"password,{middle}",
        f"marble,{public}",
        header.format(label),
        "KEEP,orchid",
        "app,indigo",
    ]
    if reverse:
        rows = [
            ",".join([parts[1], parts[0], *parts[2:]]) for parts in (row.split(",") for row in rows)
        ]
    await check_record("\n".join(rows).replace(",", delimiter), "KEEP")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("name", ["host", "hostname", "node"])
@pytest.mark.parametrize("value", ["indigo", "indigo\norchid", 'indigo "x"\nmarble'])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("quote", [csv.QUOTE_MINIMAL, csv.QUOTE_ALL])
@pytest.mark.parametrize("short", [False, True])
async def test_returning_quoted_layout(
    delimiter: str, name: str, value: str, reverse: bool, quote: int, short: bool
) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=delimiter, quoting=quote)
    rows = [
        ["host", "password", "port"],
        ["KEEP", "orchid", "443"],
        ["password", "host", "port"],
        ["marble", "app", "5432"],
        [name, "password", "port"],
    ]
    if short:
        rows.append(["web", "orchid"])
    rows.append(["web", value, "443"])
    for row in rows:
        if reverse:
            row[0], row[1] = row[1], row[0]
        writer.writerow(row)
    await check_record(stream.getvalue(), "KEEP", before_clip=("443", "5432"))


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "label", ["password", "[password]", "**password**", "(db_password)", "`api_key`"]
)
@pytest.mark.parametrize("field", ["port", "env", "zone"])
@pytest.mark.parametrize("before", ["", "host,password,region\nKEEP,orchid,east\n"])
async def test_label_over_typed_column(delimiter: str, label: str, field: str, before: str) -> None:
    public = "443" if field == "port" else "prod"
    text = (
        f"{before}host,{field},password\nKEEP,{public},orchid\n"
        f"node,{label},region\nweb,indigo,east\napp,marble,west"
    )
    await check_record(text.replace(",", delimiter), "KEEP", public)


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("label", ["password", "[password]", "**password**", "(db_password)"])
@pytest.mark.parametrize(
    ("field", "public", "private"), [("port", "443", "123456"), ("zone", "prod", "staging")]
)
async def test_returning_numeric_credential(
    delimiter: str, label: str, field: str, public: str, private: str
) -> None:
    text = (
        f"host,password\nKEEP,orchid\nhost,{field},password\nweb,{public},indigo\n"
        f"node,{label},region\napp,{private},west"
    )
    for result in await outputs(text.replace(",", delimiter)):
        assert "KEEP" in result and public in result
        assert private not in result and "orchid" not in result and "indigo" not in result


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("notice", ["", "# updated columns\n", "# updated columns: "])
@pytest.mark.parametrize("sibling", ["api_key", "area"])
@pytest.mark.parametrize("first", ["node,dbPassword!", "node,password", "thing,dbPassword!"])
async def test_previous_fields_return(
    delimiter: str, notice: str, sibling: str, first: str
) -> None:
    text = (
        f"{first},{sibling}\nKEEP,123456,orchid\nhost,port,password\nweb,443,indigo\n"
        f"{notice}node,dbPassword!,{sibling}\nKEEP,123456,orchid"
    )
    for result in await outputs(text.replace(",", delimiter)):
        assert "KEEP" in result and "443" in result
        assert "123456" not in result and "indigo" not in result
        if sibling == "api_key":
            assert "orchid" not in result
