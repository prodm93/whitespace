"""Authentication rows and schema changes with more than one credential field."""

from itertools import permutations

import pytest
from _private_outputs import check_record


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("method", ["x509", "kerberos", "arbitrary-plugin.3", "webauthn"])
@pytest.mark.parametrize("field", ["server", "host", "environment", "zone", "version"])
@pytest.mark.parametrize("before", ["method", "login", "auth_method"])
async def test_unfamiliar_method(delimiter: str, method: str, field: str, before: str) -> None:
    text = (
        f"{before},host,password\nkey,KEEP,orchid\n# updated columns\n"
        f"password,db,{field}\n{method},app,MarblePassword!\nkey,web,IndigoPassword!"
    )
    await check_record(text.replace(",", delimiter), "KEEP", "app", "web")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# updated columns\n", "# updated columns: ", "# "])
@pytest.mark.parametrize("order", list(permutations(["host", "port", "password"])))
@pytest.mark.parametrize("extra", ["", "client_secret", "db_password"])
async def test_multiple_credentials(
    delimiter: str, note: str, order: tuple[str, ...], extra: str
) -> None:
    values = {"host": "app", "port": "5432", "password": "marble"}
    fields = list(order)
    if extra:
        fields.append(extra)
        values[extra] = "indigo"
    header = delimiter.join(fields)
    data = delimiter.join(values[name] for name in fields)
    first = "method,password,host,api_key\nkey,orchid,KEEP,indigo".replace(",", delimiter)
    await check_record(f"{first}\n{note}{header}\n\n{data}", "KEEP", "app", "5432")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    ("field", "value"), [("zone", "prod"), ("environment", "dev"), ("port", "5432")]
)
async def test_later_inconsistent_row(delimiter: str, field: str, value: str) -> None:
    rows = (
        "method,host,password\nkey,KEEP,orchid\n# updated columns\n"
        f"password,db,{field}\nmarble,app,{value}\nnew-plugin,web,IndigoPassword!"
    )
    await check_record(rows.replace(",", delimiter), "KEEP", "app", value, "web")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("order", list(permutations(["host", "port", "password"])))
@pytest.mark.parametrize("repeat", [1, 2, 3])
@pytest.mark.parametrize("bad_first", [False, True])
async def test_repeated_layout(
    delimiter: str, order: tuple[str, ...], repeat: int, bad_first: bool
) -> None:
    index = order.index("port")
    first = ["method", "host", "region"]
    first[index] = "password"
    seed = ["key", "KEEP", "east"]
    seed[index] = "orchid"
    good = {"host": "app", "port": "5432", "password": "marble"}
    bad = {**good, "port": "IndigoPassword!"}
    rows = [delimiter.join(first), delimiter.join(seed)]
    for _ in range(repeat):
        rows.extend(["# updated columns", delimiter.join(order)])
        for values in [bad, good] if bad_first else [good, bad]:
            rows.append(delimiter.join(values[name] for name in order))
    await check_record("\n".join(rows), "5432")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("location", ["zone", "env", "environment"])
@pytest.mark.parametrize("repeat", [1, 2])
@pytest.mark.parametrize("order", list(permutations(["port", "zone", "password"])))
async def test_displaced_columns(
    delimiter: str, location: str, repeat: int, order: tuple[str, ...]
) -> None:
    rows = ["password,api_key,db_password,host", "marble,indigo,orchid,KEEP"]
    header = ",".join(order).replace("zone", location)
    for _ in range(repeat):
        rows.extend(["# updated columns", header + ",host"])
        for port, zone in [
            ("5432", "IndigoPassword!"),
            ("MarblePassword!", "dev"),
            ("443", "prod"),
        ]:
            cells = {"port": port, "zone": zone, "password": "orchid"}
            rows.append(",".join(cells[name] for name in order) + ",app")
    text = "\n".join(rows).replace(",", delimiter)
    await check_record(text, "5432", "443", "dev", "prod", "KEEP")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("note", ["# same columns", "// columns unchanged", "## existing schema"])
@pytest.mark.parametrize("label", ["host", "token", "port", "env"])
@pytest.mark.parametrize("prefix", ["# ", "<!-- ", "# b\n// "])
async def test_continuity_with_commented_columns(
    delimiter: str, note: str, label: str, prefix: str
) -> None:
    suffix = " -->" if prefix == "<!-- " else ""
    rows = (
        f"method,host,password,zone\nkey,KEEP,orchid,prod\n{note}\n"
        f"{prefix}password,port,{label},zone{suffix}\n"
        "key,web,IndigoPassword!,prod\nkey,5432,marble,prod"
    )
    await check_record(rows.replace(",", delimiter), "KEEP", "web", "5432", "prod")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("order", list(permutations(["host", "port", "zone"])))
@pytest.mark.parametrize("prefix", ["# ", "# updated columns\n"])
async def test_conflicting_evidence(delimiter: str, order: tuple[str, ...], prefix: str) -> None:
    earlier = {"host": "password", "port": "server", "zone": "zone"}
    initial = {"host": "orchid", "port": "KEEP", "zone": "prod"}
    data = {"host": "IndigoPassword!", "port": "web", "zone": "prod"}
    good = {"host": "app", "port": "5432", "zone": "dev"}
    first = ["method," + ",".join(earlier[k] for k in order)]
    first.append("key," + ",".join(initial[k] for k in order))
    for _ in range(2):
        first.append(prefix + "password," + ",".join(order))
        for row in [good, data]:
            first.append("marble," + ",".join(row[k] for k in order))
    await check_record("\n".join(first).replace(",", delimiter), "KEEP", "app", "5432", "web")


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("label", ["token", "secret", "auth", "credentials"])
@pytest.mark.parametrize("note", ["# same columns\n", "# updated columns\n", ""])
@pytest.mark.parametrize("port", ["web", "5432"])
@pytest.mark.parametrize("value", ["indigo", "Indigo Marble!"])
async def test_weak_replacement(
    delimiter: str, label: str, note: str, port: str, value: str
) -> None:
    rows = (
        f"method,host,password\nkey,KEEP,orchid\n{note}# password,port,{label}\nkey,{port},{value}"
    )
    await check_record(rows.replace(",", delimiter), "KEEP", port)


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize(
    "note", ["# updated columns\n", "// revised header\n", "# ", "# updated columns: "]
)
@pytest.mark.parametrize("field", ["env", "environment", "zone"])
@pytest.mark.parametrize("label", ["password", "api_key"])
@pytest.mark.parametrize("valid", ["", "marble,app,5432,prod\n"])
async def test_original_row_returns(
    delimiter: str, note: str, field: str, label: str, valid: str
) -> None:
    rows = (
        f"method,{label},host,{field}\nkey,orchid,KEEP,dev\n{note}"
        f"password,host,port,{field}\n{valid}key,orchid,KEEP,dev"
    )
    public = ["KEEP", "dev"]
    if valid:
        public.extend(["app", "5432"])
    await check_record(rows.replace(",", delimiter), *public)


@pytest.mark.parametrize("delimiter", [",", "|", ";", "\t"])
@pytest.mark.parametrize("label", ["password", "token", "auth", "secret", "credentials"])
@pytest.mark.parametrize("note", ["# updated columns\n", "# updated columns: "])
@pytest.mark.parametrize("continued", ["", "# same columns\n# password,port,host\n"])
async def test_change_after_continuation(
    delimiter: str, label: str, note: str, continued: str
) -> None:
    text = (
        f"method,host,{label}\nssh,KEEP,OrchidPassword!\n{continued}{note}"
        "password,host,port\nmarble,app,5432\nkey,web,IndigoPassword!"
    )
    await check_record(text.replace(",", delimiter), "KEEP", before_clip=("5432", "app", "web"))
