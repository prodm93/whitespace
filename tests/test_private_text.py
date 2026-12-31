"""Credentials and file paths leave neither in a graph query nor in a source hint."""

from __future__ import annotations

import time

import pytest

from whitespace.agents._ideation_briefs import build_briefs
from whitespace.agents._private_text import without_private
from whitespace.agents.council._idea_exploration import source_hints
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

_CREDENTIALS = [
    "Password: my-PRIVATE",
    "password(ann): PRIVATE",
    "api_key(prod) = PRIVATE",
    "mysql -pPRIVATE1x9",
    "PRIVATE is my password",
    '"api_key": "abc PRIVATE 123"',
    "'api_key': 'PRIVATE'",
    '{"api_key":"PRIVATE"}',
    '\\"api_key\\": \\"abc PRIVATE\\"',
    '"apiKey" : "PRIVATE"',
    '"credentials": {"user": "PRIVATE", "pass": "PRIVATE"}',
    '"api_keys": ["PRIVATE", "PRIVATE"]',
    "access_token=PRIVATE",
    "refresh_token: PRIVATE",
    "client_secret = 'a PRIVATE b'",
    "accessToken=PRIVATE",
    "AWS_SECRET_ACCESS_KEY=PRIVATE",
    "OPENROUTER_API_KEY_PROD=PRIVATE",
    "x-api-key: PRIVATE",
    "DB_PASS=PRIVATE",
    f"{'long_' * 30}password=PRIVATE",
    'password: "correct PRIVATE battery staple"',
    "password = 'it\\'s PRIVATE'",
    "password: \u201ccorrect PRIVATE battery\u201d",
    'password: "never closed PRIVATE',
    "the password is PRIVATE",
    '--password "correct PRIVATE"',
    "--api-key PRIVATE",
    "API key 9f8e7d6cPRIVATE5b4a",
    "<api_key>abc PRIVATE</api_key>",
    '"Authorization": "Bearer PRIVATE"',
    "Authorization: Basic PRIVATE",
    'Authorization: Digest username="PRIVATE", response="PRIVATE"',
    "Cookie: session=PRIVATE; other=PRIVATE",
    "Server=db;Password=my PRIVATE pass;Encrypt=yes",
    "OPENAI_KEY=PRIVATE-0123",
    '<password type="text">PRIVATE</password>',
    "api_key: | PRIVATE",
    "the API key is PRIVATE",
    "admin:PRIVATE@db.example.test:5432/main",
    "PRIVATE_KEY=-----BEGIN PRIVATE KEY----- PRIVATE PRI/VATE+PRIVATE== -----END PRIVATE KEY-----",
    "private_key: -----BEGIN RSA PRIVATE KEY----- PRIVATE PRIVATE -----END RSA PRIVATE KEY-----",
    "private_key: | -----BEGIN PRIVATE KEY----- PRIVATE PRIVATE -----END PRIVATE KEY-----",
    "my private key is -----BEGIN EC PRIVATE KEY----- PRIVATE A -----END EC PRIVATE KEY-----",
    "--key -----BEGIN PRIVATE KEY----- PRIVATE PRIVATE -----END PRIVATE KEY-----",
    "secret: -----BEGIN PRIVATE KEY-----\\nPRIVATE\\nPRIVATE\\n-----END PRIVATE KEY-----",
    'PRIVATE_KEY = b"-----BEGIN PRIVATE KEY----- PRIVATE PRIVATE -----END PRIVATE KEY-----"',
    'private_key = ("-----BEGIN PRIVATE KEY----- PRIVATE A -----END PRIVATE KEY-----")',
    "Authorization: Bearer -----BEGIN PRIVATE KEY----- PRIVATE A -----END PRIVATE KEY-----",
    "see ~/.ssh/id_rsa: -----BEGIN RSA PRIVATE KEY----- PRIVATE A -----END RSA PRIVATE KEY-----",
    '{"name":"DB_PASSWORD","value":"PRIVATE 2024"}',
    '{"Key": "client-secret", "Value": "PRIVATE"}',
    "- name: API_KEY value: PRIVATE",
    '{"value":"PRIVATE 2024","name":"DB_PASSWORD"}',
    "value: PRIVATE name: API_KEY",
    '{"name":"DB_PASSWORD","type":"env","value":"PRIVATE 2024"}',
    "password(PRIVATE)",
    "password[PRIVATE]",
    "api_key('a PRIVATE b')",
    "password (PRIVATE12)",
    "mysql -u root -p PRIVATE",
    "sshpass -p 'a PRIVATE b'",
    "login a / PRIVATE",
    "credentials: a / PRIVATE",
    "PRIVATE12 is the password",
    "'a PRIVATE b' is my new password",
    "passphrase: correct PRIVATE battery staple.",
    "the seed phrase is correct PRIVATE battery staple;",
    "**Password:** PRIVATE",
    "**Password**: PRIVATE",
    "**API key:** `abc PRIVATE`",
    "pass: PRIVATE1",
    '"pass": "PRIVATE"',
    'os.environ["API_KEY"] = "PRIVATE"',
    "config['password'] = 'my PRIVATE pass'",
    '("api_key", "PRIVATE")',
    "the password is set to PRIVATE",
    "the password is still PRIVATE",
    "my password was PRIVATE",
    "the password was changed to PRIVATE",
    "the password is currently PRIVATE",
    "login password PRIVATE1",
    "password -> PRIVATE",
    "password\uff1aPRIVATE",
    "| password | PRIVATE |",
    "password: - PRIVATE",
    "pw: PRIVATE1",
    "OpenRouter key: PRIVATE-0123",
    "session_id=PRIVATE",
    "curl -u admin:PRIVATE",
    "passphrase PRIVATE0123456789",
    "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ---- PRIVATE A ---- END SSH2 ENCRYPTED PRIVATE KEY ----",
]
_PATHS = [
    "/Users/someone/My PRIVATE Documents/patent PRIVATE draft 2.pdf",
    "/Users/someone/my PRIVATE folder/drafts",
    "/Users/someone/Documents/Patent PRIVATE",
    "/Users/someone/My\\ PRIVATE\\ Documents/notes",
    '"/home/someone/my PRIVATE notes"',
    "~/Library/Application Support/PRIVATE app/state.db",
    "/Applications/My PRIVATE App/notes",
    "$HOME/my PRIVATE files/a.txt",
    "file:///Users/someone/My PRIVATE Documents/a PRIVATE b.pdf",
    "./my PRIVATE files/a b.csv",
    "C:\\Users\\someone\\My PRIVATE Files\\a PRIVATE b.docx",
    "C:\\\\Users\\\\someone\\\\My PRIVATE Files\\\\a.docx",
    "C:/Users/someone/My PRIVATE Files/a PRIVATE b.docx",
    "\\\\server\\share\\My PRIVATE Files\\a PRIVATE b.docx",
    "uploads/u1/my PRIVATE resume.pdf",
    '"Someone PRIVATE CV.pdf"',
    "/nfs/projects/PRIVATE/plan",
    "/nfs/My PRIVATE Projects/plan",
    "/scans/2026/PRIVATE/plan",
    "OneDrive\\Ann PRIVATE Smith\\my PRIVATE plan.docx",
    "OneDrive - Some Company\\PRIVATE\\PRIVATE",
    "drafts\\PRIVATE files\\a PRIVATE b.docx",
    "Dropbox/PRIVATE/notes",
    "OneDrive/My PRIVATE plans/notes",
    "Documents/PRIVATE/notes",
    "/Users/someone/one two three four five six seven PRIVATE/plan",
]
_TOKENS = [
    "glpat-" + "aB3d" * 5,
    "hf_" + "aB" * 17,
    "npm_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "gsk_a1B2c3D4e5F6g7H8i9J0k1L2",
    "xai-a1B2c3D4e5F6g7H8i9J0k1L2",
    "tvly-a1B2c3D4e5F6g7H8i9J0",
    "fc-0123456789abcdef0123456789abcdef",
    "SG.a1B2c3D4e5F6g7H8i9J0k1.a1B2c3D4e5F6",
    "ya29.a0AfH6SMBx1y2z3a4b5c6d7e8f9",
    "shpat_" + "0123456789abcdef" * 2,
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7",
]


def _kept(text: str) -> str:
    return without_private(text)


def _need(**fields: object) -> UnmetNeed:
    values = {"title": "", "description": "", "current_state": "", "why_unmet": "", **fields}
    return UnmetNeed(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize("private", [*_CREDENTIALS, *_PATHS])
def test_nothing_private_is_searched_for_or_given_as_a_hint(private: str) -> None:
    text = f"Drift seen in {private} during exercise"
    need = _need(title="Sensor lag", description=text)
    need.provenance = [private, f"Study 7: {private}"]

    (brief,) = build_briefs([need], ProfessionalProfile()).briefs
    hints = source_hints([need])

    for sent in (brief.query, hints):
        assert "PRIVATE" not in sent and "someone" not in sent.casefold()
    assert brief.query.startswith("Sensor lag Drift seen in")
    if "never closed" not in private:
        assert brief.query.endswith("during exercise")


@pytest.mark.parametrize("token", _TOKENS)
def test_a_token_is_known_by_its_form_alone(token: str) -> None:
    assert _kept(f"Drift seen in {token} during exercise") == "Drift seen in during exercise"


def test_a_key_that_is_cut_off_goes_with_all_that_follows() -> None:
    text = "Drift. private_key: -----BEGIN PRIVATE KEY----- MIIEvQIBADANBg AAAA"

    assert _kept(text) == "Drift."


@pytest.mark.parametrize(
    "text",
    [
        "Token bucket filters; a token: 4 bytes, max_tokens=4096",
        "Secretion: 5 mL/h at the electrode/skin interface",
        'The "wet lab" and/or "dry" state, TCP/IP stacks in Node.js',
        "Key: lower noise. High-pass: frequencies above 10 Hz",
        "A public key scheme with secret sharing among 5 parties",
        "Ratio C:N of 12:1 at 25 C; w/w and v/v",
        "Password entry needs two hands",
        "It's the user's choice: 'fast' or 'slow'",
        "Authorization: role-based policies do not scale",
        "Users say the password is weak, or the password is too long",
        "The private key is generated on the device; an access token is required",
        "5 mg /kg /day, 3 mL /kg/min/m2 and a second pass: 12 samples",
        "IL-6/STAT3/JAK2/SOCS3/NFkB/TNFa/IL-1b/MAPK and AES-256-GCM/ChaCha20-Poly1305/AES-128-CCM",
        "Private key 2048-bit RSA; the key: 4 cells; PCT/US2021/012345; mol/L/s and J/kg/K",
        "Desktop/laptop use, downloads/uploads and x\\in\\mathbb{R}",
        "The API key is checked by the gateway; the private key was extracted by an attacker",
        "Each sensor has a name: token ring, value: 3 mg",
        "The encryption key is held by the vendor and the password was given to a guest",
        "Tokens (e.g. JWT), password(s), get_access_token() and an API key (optional)",
        "Map -p 8080:80 and -p 22; value: 5, name: flow",
        "The -p value is below 0.05, and API key[12] is described in a paper",
        "OneDrive/SharePoint storage limits and Desktop/mobile/tablet use",
        "documents/drawings/claims of the patent",
        "BSYNRYMUTXBXSQ-UHFFFAOYSA-N binds MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSG",
    ],
)
def test_technical_text_is_kept(text: str) -> None:
    assert _kept(text) == text


@pytest.mark.parametrize("path", ["/Users/someone/my patent ideas", "D:\\\\my patent ideas"])
def test_a_hint_ends_where_a_local_path_starts(path: str) -> None:
    need = _need(title="Sensor lag")
    need.provenance = [f"Study 7, {path}", "US1234567"]

    assert source_hints([need]) == '- Need 1: "Study 7,"; "US1234567"'


@pytest.mark.parametrize(
    "before",
    [
        "Login: ann@x.org / ",
        "login ann / ",
        "credentials: ann / ",
        "mysql -u root -p ",
        "'a b' is the ",
        "value: 5, ",
        "password(a) ",
        "(",
        "Files are in Dropbox/Thermal and ",
        "Files are in /Users/someone/Thermal and ",
        "/Users/someone/Thermal/notes ",
        "/Users/someone/Plan ",
        "Dropbox/Ann/Plan ",
        "Key=HOST,Value=db ",
        "name: HOST value: db ",
        "This is our ",
    ],
)
def test_nothing_that_stands_before_a_secret_protects_it(before: str) -> None:
    left = [text for text in (*_CREDENTIALS, *_PATHS) if "PRIVATE" in _kept(before + text)]

    assert left == []


@pytest.mark.parametrize(
    "before", ["This is my password: ", "The password is ", "Credentials: ", "DB_KEY="]
)
def test_a_label_is_not_taken_for_the_value_of_another_label(before: str) -> None:
    labelled = [
        "password: PRIVATE",
        "password: 'a PRIVATE b'",
        "--password PRIVATE",
        "DB_PASSWORD=PRIVATE",
        "passphrase: correct PRIVATE battery",
        "Authorization: Bearer PRIVATE1234567890",
    ]

    assert [text for text in labelled if "PRIVATE" in _kept(before + text)] == []


@pytest.mark.parametrize(
    "text",
    [
        "db1 | password | PRIVATEPassword123 | prod",
        "system | password | token_live_PRIVATE | note",
        "api_key | secret-PRIVATE | eu",
        "password: PRIVATEPassword | token: PRIVATE1x9",
        "password = auth_PRIVATE -> next",
        "The password is PRIVATEsecret: next",
        "credentials: my-token-PRIVATE | prod",
        "login ann / DB_PASSWORD: token_live_PRIVATE | note",
        '{"--password = PRIVATE, port: 5',
        "The option --api-key is PRIVATE1x9",
        "DB_PASSWORD is PRIVATEword",
        "DB_PASSWORD PRIVATE1x9",
    ],
)
def test_a_value_that_looks_like_a_label_goes_too(text: str) -> None:
    assert "PRIVATE" not in _kept(text)


@pytest.mark.parametrize(
    "text",
    [
        'NEXTAUTH_URL="http://localhost:3000" NEXTAUTH_SECRET="PRIVATE1"',
        "token_url: 'https://a.b/token', client_secret: 'PRIVATE1'",
        "SSH_KEY='~/.ssh/id_rsa' DB_PASSWORD='PRIVATE1'",
        "api_key='/opt/keys/a b' password='PRIVATE1'",
        "passphrase='/opt/keys/a' pass='my PRIVATE word'",
        "value: x name: password = PRIVATE1",
        "passphrase: `https://a.b/c`,passphrase: `PRIVATE1`",
        "path=Dropbox/Ann/Plan,secret = PRIVATE1x9",
        "url: C:\\Users\\ann\\x,secret: PRIVATE1x9",
        "DB_PASSWORD=a.b.c,token: PRIVATE1x9",
        "API key:a1b2c3d4e5f6g7,token = 'PRIVATE1x9'",
        'url: "https://a.b/c",token: PRIVATE1x9',
        'region: "https://a.b/c" | password = PRIVATE1x9 | note',
        "token=a1b2c3d4;auth -> PRIVATE1x9",
        "password: /Users/someone/My PRIVATE Documents/notes",
        "mysql -ph4nter2x,password: PRIVATE1x9",
        "secret h4nter2xh4nter2xh4,password: PRIVATE1x9",
        "password h4nter2x,password: PRIVATE1x9",
        "pw: h4nter2x,password: PRIVATE1x9",
    ],
)
def test_an_address_or_a_path_as_a_value_does_not_hide_the_next_secret(text: str) -> None:
    assert "PRIVATE" not in _kept(text)


def test_the_text_after_a_quoted_address_is_kept() -> None:
    kept = _kept('The token: "https://a.b/c" fails. Seals crack at 900 C.')

    assert kept == "The fails. Seals crack at 900 C."
    assert _kept('The page "https://a.b/c" is down') == 'The page " " is down'


def test_the_words_after_a_labelled_login_are_kept() -> None:
    assert _kept("Login: ann / password: a1b2c3d4 Heat is lost") == "Heat is lost"


def test_the_words_after_a_private_key_are_kept() -> None:
    key = "-----BEGIN PRIVATE KEY----- MIIE AAAA -----END PRIVATE KEY-----"

    assert _kept(f"Drift. private_key: {key} Heat is lost") == "Drift. Heat is lost"
    assert _kept(f"Drift. secret: {key} Heat is lost") == "Drift. Heat is lost"
    assert _kept(f"Drift {key} is slow") == "Drift is slow"


@pytest.mark.parametrize("length", range(180, 210))
def test_nothing_stands_in_for_a_key_after_a_long_pass_phrase(length: int) -> None:
    text = f"passphrase: {'a' * length} -----BEGIN PRIVATE KEY----- MIIE -----END PRIVATE KEY-----"

    assert _kept(text).isprintable()
    assert "MIIE" not in _kept(text)


def test_only_the_path_is_removed_from_the_words_around_it() -> None:
    text = "Data in /Users/someone/My Files/run 3.csv show 5 m/s and I/O limits"

    assert _kept(text) == "Data in show 5 m/s and I/O limits"
    assert _kept("Read /data/sensors at 5 m/s") == "Read at 5 m/s"


@pytest.mark.parametrize(
    "piece",
    [
        "a ",
        '"',
        '\\"',
        "'a ",
        "\u201c",
        "password",
        "password ",
        "token: ",
        "api_key=",
        "/Users/a ",
        "/Users/a/",
        "~/a b/",
        "C:\\a ",
        "\\\\a\\b ",
        "a:a@",
        "a/b c.",
        "<token",
        "--key ",
        "cookie: a; ",
        "authorization: digest a, ",
        "-----BEGIN A-----",
        "passphrase: a ",
        "password is still ",
        "pass: a",
        "a\\a ",
        "a\\",
        "/a/aaaa",
        "-/a/aaaa/a",
        "aA1/",
        "OneDrive - a",
        "name: a_key ",
        "-----BEGIN ",
        "value: a ",
        "name: a_key a: b ",
        "'a' is the ",
        "aB3dE5fG is my ",
        "api_key(a ",
        "-p a ",
        "login a / ",
        "Dropbox/a ",
        "Documents/a/",
    ],
)
def test_long_text_is_read_in_linear_time(piece: str) -> None:
    def seconds(text: str) -> float:
        started = time.process_time()
        _kept(text)
        return time.process_time() - started

    short, long = (min(seconds(piece * n) for _ in range(2)) for n in (2_500, 10_000))

    # Four times the text takes about 4 times as long; 16 times would be quadratic.
    assert long < 10 * short
