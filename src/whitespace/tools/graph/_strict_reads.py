"""Graph reads whose failures reach the caller as typed errors, never as an empty result.

Failures are logged by their type only. A query, a parameter or the text of an error can
hold the user's own words.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from neo4j import Query
from neo4j.exceptions import AuthError, DriverError, Forbidden, Neo4jError

from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.retrieval_errors import (
    CouncilReadError,
    RetrievalFatalError,
    RetrievalOwnershipError,
)
from whitespace.timebox import TimeBoxExceeded

logger = logging.getLogger(__name__)

READ_SECONDS = 15.0
_REFUSED = (
    "The knowledge graph refused the login or did not allow the search. If you use your own "
    "Neo4j database, check its credentials and enter them again; otherwise, try again later."
)
_DATABASE_ERRORS: tuple[type[Exception], ...] = (Neo4jError, DriverError, OSError)


def foreign_record() -> RetrievalOwnershipError:
    """The error for a record that does not belong to the owner of the run."""
    return RetrievalOwnershipError(
        "The knowledge graph returned a record that is not part of your data."
    )


@contextmanager
def read_errors(
    operation: str, *, failures: tuple[type[Exception], ...] = _DATABASE_ERRORS
) -> Iterator[None]:
    """Raise ``failures`` as ``CouncilReadError``; a refused login or permission is fatal.

    A timeout is raised unchanged, so the caller can tell it from a failure.
    """
    try:
        yield
    except (TimeoutError, TimeBoxExceeded):
        raise
    except (AuthError, Forbidden) as error:
        logger.error("%s was refused (%s)", operation, type(error).__name__)
        raise RetrievalFatalError(_REFUSED) from None
    except failures as error:
        logger.warning("%s failed (%s)", operation, type(error).__name__)
        raise CouncilReadError(f"{operation} failed") from None


async def read_rows(
    neo4j: Neo4jClient, operation: str, query: str, **params: Any
) -> list[dict[str, Any]]:
    """Run one read query with a server-side time limit and return its rows."""
    driver = neo4j.driver
    with read_errors(operation):
        async with driver.session(database=neo4j.database) as session:
            records = await session.run(Query(query, timeout=READ_SECONDS), **params)
            return [record.data() async for record in records]
