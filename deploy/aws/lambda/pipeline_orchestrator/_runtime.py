"""The event loop, kept clients, and per-run pipeline of the warm Lambda container."""

from __future__ import annotations

import asyncio
import functools
import logging
import os
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import _connection
import _teardown
from _connection import CONNECTION_ERRORS, build_checked, discard, with_attempts
from _session_store import _build_session_store
from _settings import load_config
from _teardown import cancel_tasks, close_loop

from whitespace.config import Config
from whitespace.orchestration._wiring import build_shared
from whitespace.orchestration.pipeline import Pipeline
from whitespace.tenant import require_tenant_id

if TYPE_CHECKING:
    from whitespace.orchestration._shared_clients import SharedClients
    from whitespace.store.base import SessionStore

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_loop: asyncio.AbstractEventLoop | None = None
_shared: SharedClients | None = None
_shared_config: Config | None = None
_run: Pipeline | None = None
_store: SessionStore | None = None
_owner: str | None = None
_kept_tasks: set[asyncio.Task[Any]] = set()
_reopen_for: str | None = None
_pending_opener: Callable[[str], Awaitable[None]] | None = None


def prepare_run(user_id: str, *, opener: Callable[[str], Awaitable[None]] | None = None) -> None:
    """Register the tenant for lazy opening on the first step that needs the runtime."""
    global _reopen_for, _pending_opener
    _clear_run()
    _reopen_for = require_tenant_id(user_id)
    _pending_opener = opener


def run(coro: Coroutine[Any, Any, _T], *, reopen_seconds: float | None = None) -> _T:
    """Run a coroutine on the kept event loop, opening a pending or retired run first."""
    global _reopen_for, _pending_opener
    owner, _reopen_for = _reopen_for, None
    opener = _pending_opener or open_run
    if owner is not None:
        try:
            _run_on_kept_loop(_connection.reopening(opener(owner), reopen_seconds))
        except BaseException as error:
            coro.close()
            if isinstance(error, _connection.ReopenTimeout):
                _reopen_for = owner
                _pending_opener = opener if opener is not open_run else None
            else:
                _pending_opener = None
            raise
        _pending_opener = None
    return _run_on_kept_loop(coro)


def _run_on_kept_loop(coro: Coroutine[Any, Any, _T]) -> _T:
    """Drive ``coro`` on the kept loop, cancelling leftover tasks and retiring on failure."""
    global _loop
    if _loop is None:
        _loop = asyncio.new_event_loop()
    loop = _loop
    before = asyncio.all_tasks(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            left = cancel_tasks(loop, before | _kept_tasks, _teardown.CANCEL_WAIT)
        except Exception:
            logger.exception("Cancelling the tasks left by a call failed")
            _retire(loop)
        except BaseException:
            _retire(loop)
            raise
        else:
            if left:
                _retire(loop)


def _clear_run() -> None:
    """Forget the run pipeline, store, tenant, and any pending open."""
    global _run, _store, _owner, _reopen_for, _pending_opener
    _run = None
    _store = None
    _owner = None
    _reopen_for = None
    _pending_opener = None


def _take_kept() -> tuple[asyncio.AbstractEventLoop | None, SharedClients | None]:
    """Hand over the kept loop and clients, and forget them and their background tasks."""
    global _loop, _shared, _shared_config, _kept_tasks
    loop, shared = _loop, _shared
    _loop = None
    _shared = None
    _shared_config = None
    _kept_tasks = set()
    return loop, shared


def _retire(loop: asyncio.AbstractEventLoop) -> None:
    """Drop the loop and the kept clients, then close them; the next call builds anew."""
    global _reopen_for
    reopen = _owner if _run is not None else None
    _clear_run()
    _reopen_for = reopen
    _, shared = _take_kept()
    logger.warning("Work left by a call did not end; the loop and the kept clients are retired")
    close_loop(loop, shared)


async def _connect_once(config: Config) -> SharedClients:
    """Return healthy kept clients for ``config``, rebuilding on config change or check failure."""
    global _shared, _shared_config, _kept_tasks
    if _shared is not None and config != _shared_config:
        logger.warning("The secrets changed; the kept clients are built again")
        stale = _shared
        _shared = None
        _kept_tasks = set()
        await discard(stale)
    if _shared is None:
        _shared, _kept_tasks = await build_checked(lambda: build_shared(config))
        _shared_config = config
        return _shared
    try:
        await _shared.check()
    except CONNECTION_ERRORS:
        logger.exception("The kept graph connection failed its check; it is rebuilt")
        stale = _shared
        _shared = None
        _kept_tasks = set()
        await discard(stale)
        raise
    return _shared


async def open_run(user_id: str) -> None:
    """Build the run pipeline and session store for one tenant on the kept clients."""
    global _run, _store, _owner
    _clear_run()
    owner = require_tenant_id(user_id)
    loaded = await load_config()
    shared = await with_attempts(functools.partial(_connect_once, loaded))
    config = loaded.model_copy(update={"graphiti_namespace": owner})
    _store = _build_session_store(config, owner)
    sibling = Path(__file__).resolve().parent / "model_registry.yaml"
    if not os.environ.get("MODEL_REGISTRY_PATH") and sibling.is_file():
        _run = Pipeline.from_shared(shared, config, registry_path=sibling, session_store=_store)
    else:
        _run = Pipeline.from_shared(shared, config, session_store=_store)
    _owner = owner


def finish_run() -> None:
    """Drop tenant-scoped state; close kept clients unless ``PIPELINE_REUSE`` is ``container``."""
    _clear_run()
    reuse = os.environ.get("PIPELINE_REUSE", "container")
    if reuse == "container" or _loop is None:
        return
    if reuse != "invocation":
        logger.warning("PIPELINE_REUSE=%r is not known; the kept clients are closed", reuse)
    loop, shared = _take_kept()
    if loop is not None:
        close_loop(loop, shared)


def current_owner() -> str:
    """Return the tenant ID that the open run was built for."""
    if _owner is None:
        raise RuntimeError("No run is open; call open_run first")
    return _owner


def get_pipeline() -> Pipeline:
    """Return the pipeline of the open run."""
    if _run is None:
        raise RuntimeError("No run is open; call open_run first")
    return _run


def get_store() -> SessionStore:
    """Return the session store of the open run."""
    if _store is None:
        raise RuntimeError("No run is open; call open_run first")
    return _store
