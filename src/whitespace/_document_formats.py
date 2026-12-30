"""Upload formats supported by profile extraction and graph ingestion, and why one is refused."""

from pathlib import Path

PROFILE_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".csv", ".xlsx"})
DOMAIN_EXTENSIONS = PROFILE_EXTENSIONS | {".json"}
FOREIGN_UPLOAD = "A file of this run is not one of your uploads. Upload the documents again."
UNSUPPORTED_DOCUMENT = (
    "Unsupported document format. Choose PDF, DOCX, TXT, CSV or XLSX. "
    "JSON is for domain documents only."
)


def clean_filename(name: object) -> str:
    """Keep only the part after the last ``/`` or ``\\``; an unusable name becomes ``upload``."""
    if not isinstance(name, str):
        return "upload"
    last = name.replace("\\", "/").rsplit("/", 1)[-1]
    return "upload" if last in ("", ".", "..") else last


def supported_document(name: str, kind: object) -> bool:
    """Only explicitly identified domain documents can use the native JSON reader."""
    if kind not in ("profile", "domain"):
        return False
    extensions = DOMAIN_EXTENSIONS if kind == "domain" else PROFILE_EXTENSIONS
    return Path(clean_filename(name)).suffix.lower() in extensions
