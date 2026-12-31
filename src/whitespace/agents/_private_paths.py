"""What file paths and addresses look like, as rules without regard to case."""

from __future__ import annotations

from whitespace.agents._private_patterns import INNER, LABEL

_DOCUMENT = r"(?:pdf|docx?|xlsx?|pptx?|csv|txt|md|rtf|odt)\b"
_ANY_FILE = (
    r"(?:pdf|docx?|pptx?|txt|csv|xlsx?|rtf|odt|json|md|html?|xml|ya?ml|toml|ini|cfg|conf|env|pem"
    r"|key|log|py|ipynb|js|ts|sh|zip|gz|db|sqlite)\b"
)
_ROOTS = (
    r"Users|home|usr|etc|var|tmp|opt|mnt|srv|root|app|data|private|Volumes|Library|System"
    r"|Applications|scratch|workspace|work|projects?|nfs|afs|nas|net|media|shared?|exports?"
    r"|storage|backup|cluster|lustre|gpfs"
)


_WORD = rf'(?:\\ |[^\s/\\"<>|,;]|[,;](?!{LABEL}))+'
_FOLDER = rf"{_WORD}(?: (?!\d){_WORD}){{0,9}}"
_FILE = rf"{_WORD}(?: {_WORD}){{0,7}}?\.{_ANY_FILE}"
# A last name without a file type: one word, and the words after it that start with a capital, up
# to the name of a secret.
_LAST = rf"(?:{_WORD}(?: (?!{LABEL})(?-i:[A-Z(&])(?:{_WORD})?)*)?"


def _path(start: str, slash: str) -> str:
    """A path from ``start`` to its file name, or else to the last name that it can have."""
    return rf"{start}(?:(?:{_FOLDER}{slash}){{0,20}}?{_FILE}|(?:{_FOLDER}{slash}){{0,20}}{_LAST})"


# The start of a local path: "file://", "~/", "$NAME/", a known top folder, "./" or "../", a
# folder of a cloud drive or a user, or any three names in a row of which one has a word in it.
# "5 mg /kg/min" and "OneDrive/SharePoint" are none.
_ROOT = (
    rf"(?:(?<![\w/.])(?:file://[\w.-]*/|~[\w.-]*/|\$\{{?\w+\}}?/|/(?-i:{_ROOTS})/)"
    r"|(?<![^\s(\[])\.{1,2}/"
    r"|(?<![\w/.-])(?-i:(?:OneDrive|Dropbox|Google Drive|iCloud Drive)(?: - [\w .&-]{1,60})?"
    r"|(?:Desktop|Documents|Downloads)(?=/[^\s/]+/))/(?=\S)(?!(?:SharePoint|OneDrive|Dropbox"
    r"|Google Drive|iCloud|Box|Teams|mobile|laptop|tablet|phone|web|server|cloud)\b)"
    r"|(?<![\w/.+-])/(?=(?:[\w.@+-]+/){2}[\w.@+-])(?=[\w.@+/-]*[^\W\d_]{4}))"
)
_DRIVE = (
    r"(?:\b[a-z]:[\\/]{1,2}(?=[^\s\\/])|\\\\{1,2}(?=[\w.$-]+\\)|%\w+%[\\/]"
    r"|(?<![\w\\/])(?:OneDrive|Dropbox|Google Drive|iCloud Drive|Desktop|Documents|Downloads"
    r"|My Documents|AppData)(?: - [\w .&-]{1,60})?\\{1,2}(?=\S))"
)

# These come before ``PATHS``, because a path with slashes could take their first word.
CLEAR_PATHS = (
    # Quoted, so that the end is known
    r"[\"`“](?:~|\.{0,2}/|[a-z]:[\\/]|\\\\)[^\"`“”]{1,400}[\"`”]",
    rf"[\"`“][^\"`“”]{{1,200}}\.{_DOCUMENT}[\"`”]",
    _path(_DRIVE, r"[\\/]{1,2}"),
)
PATHS = (
    _path(_ROOT, "(?<!:)/"),
    # Addresses, also user:password@host
    rf"(?<![\w+.-])[a-z][\w+.-]*://(?:(?![\"'`](?:[\s,;)\]}}]|$)){INNER})+",
    r"(?<!\S)[^\s:@/]+:[^\s@]+@[\w-]+\.[\w.-]+\S*",
    # Relative paths to a file, and a document's name alone
    rf"(?<![\w.@+/-])/?(?:[\w.@+-]+/)+[\w.@+-]*\.{_ANY_FILE}",
    rf"(?<![\w.@+/-])/?(?:[\w.@+-]+/)+{_WORD}(?: {_WORD}){{1,3}}?\.{_DOCUMENT}",
    r"(?<![\w.\\-])[\w.-]+\\{1,2}(?:[\w .-]{1,60}\\{1,2}){0,20}[\w .-]{1,60}?"
    rf"\.{_ANY_FILE}",
    rf"(?<![\w-])[\w-]+\.{_DOCUMENT}",
)

LOCAL_PATH = f"{_ROOT}|{_DRIVE}"
