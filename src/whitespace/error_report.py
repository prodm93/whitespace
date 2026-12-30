"""What a log can say about an error without the error's text, which can repeat what the failed
call was given or words that the user saved."""

from __future__ import annotations

import traceback


def error_name(error: BaseException | None) -> str:
    """The type of an error, with the code that a provider gave it or its cause."""
    for source in (error, getattr(error, "__cause__", None)):
        code = getattr(source, "status_code", None)
        answer = getattr(source, "response", None)
        if code is None and isinstance(answer, dict):
            code = answer.get("Error", {}).get("Code")
        if code is not None:
            return f"{type(error).__name__} {code}"
    return type(error).__name__


def error_place(error: BaseException) -> str:
    """``error_name`` with the lines that raised it."""
    return f"{error_name(error)}\n{''.join(traceback.format_tb(error.__traceback__))}"
