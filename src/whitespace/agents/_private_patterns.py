"""What credentials look like, as rules without regard to case."""

from __future__ import annotations

KEY_BLOCKS = (r"-{4,5} ?BEGIN [^-]+-{4,5}.*?(?:-{4,5} ?END [^-]+-{4,5}|$)",)
# A quoted value ends at its closing quote, or with the text when that quote is missing. A quote
# within the value has a backslash before it or stands there twice.
QUOTED = "|".join(
    (
        r'\\"(?:\\{3}"|(?!\\").)*(?:\\"|$)',
        r'"(?:\\.|""|[^"\\])*(?:"|$)',
        r"'(?:\\.|''|[^'\\])*(?:'|$)",
        r"`[^`]*(?:`|$)",
        r"“[^”]*(?:”|$)",
        r"‘[^’]*(?:’|$)",
    )
)
# A field of a connection string ends at its semicolon and can have spaces.
_FIELD = r"[^\s;\"'`“‘]+(?: [^\s;=]+){1,4};"
# What stands between a name and its value: `:`, `=`, `->`, `<-`, `|`, `"]=`, `:**`, or `",`
# before a quote.
_IS = (
    r"""(?:(?:\\?["'`”’]\]?|[*_]{1,3})?\s*(?::=|[=-]>|<-|[:=：|→])\s*(?:[*_]{1,3}\s+)?"""
    r"""(?:(?:[|>][+-]?|-)\s+)?"""
    r"""|["'`]\s*,\s*(?=["'`]))"""
)
_START_OF_NAME = r"(?:(?<![\w.-])[\w.-]{0,60}?|(?<=[\w.-]))"
_END_OF_NAME = r"(?:[ _-]?id)?(?:_\w{1,30}|\d{1,3})?"
_SECRET = (
    r"(?:passwords?|passwd|passcode|pwd|_pass"
    r"|(?:api|access|secret|private|account|signing|encryption|auth)[ _.-]?keys?"
    r"|(?:access|refresh|auth|id|session|bearer|api|client|csrf|oauth)[ _.-]?(?:token|secret)"
    r"|session[ _.-]?id)"
)
# These words also have a technical meaning, so only a longer value counts as a secret.
_MAYBE_SECRET = r"(?:secrets?|token|credentials?|auth|_key|_pat)"
# Letters and digits, but not a size such as "256-bit".
MIXED = r"(?!\d+-)(?=[^\s\d]*\d)(?=[^\sa-z]*[a-z])"
_PHRASE = r"\b(?:pass|seed|recovery|mnemonic)[ _-]?phrase"
# "The password is weak" says something about passwords; "the password is X" gives one away.
_IS_OR_WAS = (
    r"\s+(?:is|was)(?:\s*:)?\s+"
    r"(?:(?:(?:re)?set\s+to|changed\s+to|now|still|always|currently|just)\s+){0,3}"
)
_NO_ORDINARY_WORD = (
    r"(?!(?:not?|an?|the|too|very|often|never|always|only|also|then|still|just|now|currently|being"
    r"|in|on|at|of|for|to|by|from|with|weak|strong|short|long|simple|easy|hard|difficult|stored"
    r"|saved|kept|sent|hashed|encrypted|required|needed|generated|derived|created|shared|reused"
    r"|stolen|leaked|lost|known|unknown|entered|typed|used|set|reset|changed|rotated|revoked"
    r"|expired|missing|exposed|compromised|embedded|unique|valid|invalid|optional|mandatory|safe"
    r"|secure|insecure"
    r"|(?:[a-z]+ed|held|given|kept|hidden|chosen|written|built|made|found|taken|read|seen|put)"
    r"\s+(?:by|with|in|on|at|from|to|for|using|when|before|after))\b)"
)

# The name of a header whose value is a secret
_HEADER = r"(?:proxy-)?authorization|(?:set-)?cookie"
UNQUALIFIED_NAME = rf"(?:{_SECRET}|{_MAYBE_SECRET}|{_PHRASE}|{_HEADER})"
# A name without an ending such as "_old" or "2", with which a value can look like a name
PLAIN_NAME = rf"(?:{_START_OF_NAME}(?:{_SECRET}|{_MAYBE_SECRET}|{_PHRASE})|{_HEADER})"
# The name of a secret, and one that has no technical meaning
NAME = rf"{_START_OF_NAME}(?:{_SECRET}|{_MAYBE_SECRET}|{_PHRASE}){_END_OF_NAME}"
CERTAIN_NAME = rf"(?:{_START_OF_NAME}(?:{_SECRET}|{_PHRASE}){_END_OF_NAME}|{_HEADER})"
# The name of a secret and what stands between it and its value
LABEL = rf"[\w.-]{{0,60}}?(?:{_SECRET}|{_MAYBE_SECRET}|{_PHRASE}){_END_OF_NAME}{_IS}"
# A value without quotes ends at a space, or where a comma or semicolon starts the next label.
# INNER is one character within such a value.
INNER = rf"(?:[^\s,;]|[,;](?!{LABEL}))"
_VALUE = (
    rf"(?:{QUOTED}|\[[^\]]*(?:\]|$)|\{{[^}}]*(?:\}}|$)"
    rf"|\S{INNER}*)"
)
_OWNER = r"(?:my|our|your|his|her|their)"
_OPEN = r"(?:\\?[\"'])?"
_NEXT = r"[\s,;]{1,3}"
_NAMED = (
    rf"\b(?:name|key){_IS}{_OPEN}[\w.-]{{0,60}}?(?:{_SECRET}|{_MAYBE_SECRET}){_END_OF_NAME}{_OPEN}"
)
_BETWEEN = rf"(?:{_OPEN}[\w-]{{1,30}}{_IS}(?:{QUOTED}|[^\s,;]{{1,60}}){_NEXT}){{0,2}}?"

# In "my password: password: value", the second name is no value.
_NO_NAME = (
    rf"(?!--[\w-]{{0,40}}?(?:{_SECRET}|{_MAYBE_SECRET})\s"
    rf"|[<\"'{{]?{LABEL})"
)

# PostgreSQL .pgpass entries: hostname:port:database:username:password with escaped colons.
_PGPASS_HOST = (
    r"(?:\[[0-9a-fA-F:]+\]|(?:[0-9a-fA-F]*\\:){2,7}[0-9a-fA-F]*"
    r"|(?:\\:|[\w-])+?(?:\.(?:\\:|[\w-])+)+|localhost|\*)"
)
_PGPASS_FIELD = r"(?:\\.|[^\s:\\])+"

CREDENTIALS = (
    # PostgreSQL .pgpass line
    rf"(?<!\S){_PGPASS_HOST}:(?:\d{{1,5}}|\*):{_PGPASS_FIELD}:{_PGPASS_FIELD}:{_PGPASS_FIELD}(?!\S)",
    # An Authorization header; without a scheme, only a value with a digit
    rf"\b(?:proxy-)?authorization{_IS}(?:{QUOTED}|(?:(?:bearer|basic|digest|token|apikey"
    r"|negotiate|ntlm|aws4-hmac-sha256)\s+|(?=[^\s\d]*\d))[^\s,]+"
    rf"(?:,\s*[\w-]+=(?:{QUOTED}|[^\s,]+))*)",
    # A Cookie header
    rf"\b(?:set-)?cookie{_IS}(?:{QUOTED}|[^\s;]+(?:;\s*[^\s;=]+=[^\s;]+)*)",
    r"\bbearer\s+(?=\S*\d)[\w.~+/=-]{16,}",
    # --password value
    rf"(?<![\w-])--[\w-]{{0,40}}?(?:{_SECRET}|{_MAYBE_SECRET})(?!{_IS})\s+(?!(?:is|was)\s){_VALUE}",
    # password: "value", before a path or an address in it can take the closing quote
    rf"{NAME}{_IS}(?:{QUOTED})",
    # {"name": "DB_PASSWORD", "value": "..."}
    rf"{_NAMED}{_NEXT}{_BETWEEN}{_OPEN}value{_IS}{_VALUE}",
    # password(value), but not "password(s)" or "API key[12]"
    rf"{_START_OF_NAME}{_SECRET}{_END_OF_NAME}[(\[](?!s?[)\]]|\d{{1,3}}\])"
    rf"(?:{QUOTED}[)\]]?|[^()\[\]]{{1,200}}[)\]]|\S+)(?:{_IS}{_NO_NAME}{_VALUE})?",
    # -pvalue
    rf"(?<!\S)-p{MIXED}{INNER}{{6,}}",
    rf"(?<![\w-])key{_IS}{MIXED}{INNER}{{10,}}",
    r"(?<!\S)(?:-u|--user)\s+[^\s:]+:\S+",
    rf"\b(?:{_SECRET}|{_MAYBE_SECRET}|{_PHRASE})\s+(?=[^\s\d]*\d){INNER}{{16,}}",
    rf"(?:\b|(?<=_)){_SECRET}[*_]{{0,3}}\s+(?:[=-]{{3,}}\s+)?{MIXED}{INNER}{{6,}}",
    # Tokens that are known by their form alone
    r"\b(?:sk|pk|rk)[-_][\w-]{16,}",
    r"\b(?-i:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\b(?:gh[pousr]|github_pat|hf|npm|gsk|shp[a-z]{2}|lin_api|dop_v1|whsec|r8)_\w{20,}",
    r"\b(?:glpat|xai|tvly|pypi|nvapi|pplx|xox[abposr])-(?=[\w-]*\d)[\w-]{10,}",
    r"\bfc-[0-9a-f]{32}\b",
    r"\bAIza[\w-]{30,}",
    r"\b(?-i:SG|ya29)\.(?=[\w.-]*\d)[\w-]{16,}[\w.-]*",
    r"(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{5,}",
    # Any long run of capitals, small letters and digits, such as a line of a key; a list of
    # short names with slashes is none
    r"(?-i:(?<![A-Za-z0-9_+/=-])(?=[A-Z_a-z+/-]*[0-9])(?=[0-9A-Z_+/-]*[a-z])(?=[0-9a-z_+/-]*[A-Z])"
    r"(?=[A-Za-z0-9_+/-]*[A-Za-z0-9_+]{16})[A-Za-z0-9_+/-]{40,}={0,2})",
)


def _labelled(guard: str) -> tuple[str, ...]:
    """The value that a name gives away, whatever it is, unless ``guard`` stops it."""
    return (
        # {"value": "...", "name": "DB_PASSWORD"}
        rf"\bvalue{_IS}(?:{QUOTED}|[^\s,;]{{1,200}}){_NEXT}{_BETWEEN}{_OPEN}{_NAMED}(?!{_IS})",
        # A pass phrase has spaces, so it goes up to the next punctuation mark.
        rf"{_PHRASE}(?:{_IS}|{_IS_OR_WAS}{_NO_ORDINARY_WORD})(?:{QUOTED}|[^.,;]{{1,200}})",
        # password: value
        rf"{_START_OF_NAME}{_SECRET}{_END_OF_NAME}{_IS}{guard}(?:{_FIELD}|{_VALUE})",
        rf"{_START_OF_NAME}{_MAYBE_SECRET}{_END_OF_NAME}{_IS}{guard}(?=[\[{{]|\S{{8}}|[\"'`“‘]){_VALUE}",
        rf"(?<![\w-])[\"']?(?:pass|pw){_IS}(?:{QUOTED}|{MIXED}{INNER}{{6,}})",
        # the password is value
        rf"(?:\b|(?<=_)){_SECRET}{_IS_OR_WAS}{_NO_ORDINARY_WORD}{guard}{_VALUE}",
    )


LABELLED = _labelled(_NO_NAME)
# With the real labels gone, what still looks like one is a value, such as "Password123".
LABELLED_LAST = _labelled("")

# These take what stands beside them, whatever it is. They come after all other rules, so that it is
# not the start of another secret or path, of which the rest would then stay.
_NOT_A_START = r"(?!(?:-p|log-?in|logon|credentials?|creds)\b)"
LOOSE = (
    # -p value, but not a port
    rf"(?<!\S)-p\s+(?![\d.:/]+[,;)]?(?!\S)|values?\b){_NOT_A_START}(?=[\w\"'`$]){_VALUE}",
    # login name / value
    r"\b(?:log-?in|logon|credentials?|creds)(?:\s*:)?\s+[^\s/]{1,60}\s+/\s+"
    rf"{_NOT_A_START}{_VALUE}",
    # value is the password
    rf"(?:[\"'`“‘][^\"'`”’]{{1,100}}[\"'`”’]|(?<!\S){MIXED}{INNER}{{6,}})\s+(?:is|was)\s+(?:the|{_OWNER})\s+"
    rf"(?:[\w-]+\s+){{0,2}}?(?:{_SECRET}|{_PHRASE})",
    rf"(?<!\S)\S{{4,}}\s+(?:is|was)\s+{_OWNER}\s+(?:[\w-]+\s+){{0,2}}?(?:{_SECRET}|{_PHRASE})",
)
