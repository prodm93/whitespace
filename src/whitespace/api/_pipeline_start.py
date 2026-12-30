"""Build and start a pipeline from the credentials in the environment."""

from __future__ import annotations

import logging

from whitespace.closing import close_all
from whitespace.config import Config
from whitespace.orchestration.pipeline import Pipeline
from whitespace.store.base import SessionStore

logger = logging.getLogger(__name__)


class CredentialsNotSet(RuntimeError):
    pass


async def start_pipeline(store: SessionStore | None) -> Pipeline:
    """A pipeline that has started; one that does not start is closed before the error leaves."""
    config = Config()
    if not config.openrouter_api_key:
        raise CredentialsNotSet("OpenRouter API key is not set")
    if not config.neo4j_uri:
        raise CredentialsNotSet("Neo4j URI is not set")
    logger.info("Building a pipeline from the current environment")
    pipeline = Pipeline.from_config(config, session_store=store)
    try:
        await pipeline.initialise()
    except BaseException:
        await close_all([("pipeline that did not start", pipeline.close)], seconds=None)
        raise
    return pipeline
