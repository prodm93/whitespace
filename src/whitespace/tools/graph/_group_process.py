"""Runs the grouping in another process, which is ended when its time is up."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Mapping
from pathlib import Path

from whitespace.retrieval_errors import GroupingFailed
from whitespace.timebox import within

logger = logging.getLogger(__name__)

Groups = tuple[tuple[str, ...], ...]

_WORKER = Path(__file__).with_name("_group_worker.py")
_END_SECONDS = 1.0


async def group_bounded(
    neighbours: Mapping[str, Mapping[str, int]],
    seconds: float,
    *,
    max_sweeps: int | None = None,
    worker: Path = _WORKER,
) -> Groups:
    """Every entity in exactly one group, in a fixed order.

    Raises ``TimeBoxExceeded`` past ``seconds`` and ``GroupingFailed`` when the process gives
    no complete answer. The process has ended before either is raised.
    """
    if not neighbours:
        return ()
    ordered = {uuid: dict(sorted(neighbours[uuid].items())) for uuid in sorted(neighbours)}
    request = json.dumps({"neighbours": ordered, "max_sweeps": max_sweeps}).encode("utf-8")
    text = await within(_run(worker, request), seconds, grace=3 * _END_SECONDS)
    try:
        answer = json.loads(text)
        groups = tuple(sorted(tuple(sorted(members)) for members in answer["groups"]))
        at_rest = answer["at_rest"] is True
    except (ValueError, KeyError, TypeError):
        raise GroupingFailed("worker_failed") from None
    if not at_rest:
        raise GroupingFailed("iteration_limit")
    if sorted(uuid for members in groups for uuid in members) != list(ordered):
        raise GroupingFailed("worker_failed")
    return groups


async def _run(worker: Path, request: bytes) -> bytes:
    """What the process wrote, when it ended well and wrote no more than it can need."""
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(worker),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={},
        )
    except (OSError, NotImplementedError) as error:
        logger.warning("The grouping process did not start (%s)", type(error).__name__)
        raise GroupingFailed("worker_failed") from None
    sending = asyncio.ensure_future(_send(process, request))
    try:
        answer = await _receive(process, 2 * len(request) + 1024)
        await sending
        if await process.wait() != 0:
            raise GroupingFailed("worker_failed")
        return answer
    finally:
        sending.cancel()
        await _end(process)


async def _send(process: asyncio.subprocess.Process, request: bytes) -> None:
    assert process.stdin is not None
    try:
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        logger.warning("The grouping process ended before it read its input")


async def _receive(process: asyncio.subprocess.Process, most: int) -> bytes:
    assert process.stdout is not None
    answer = bytearray()
    while chunk := await process.stdout.read(65_536):
        answer += chunk
        if len(answer) > most:
            raise GroupingFailed("worker_failed")
    return bytes(answer)


async def _end(process: asyncio.subprocess.Process) -> None:
    """Ask the process to end, then force it, and collect its exit status."""
    for stop in (process.terminate, process.kill):
        if process.returncode is not None:
            break
        try:
            stop()
        except ProcessLookupError:
            break
        await asyncio.wait({asyncio.ensure_future(process.wait())}, timeout=_END_SECONDS)
    if process.stdin is not None:
        process.stdin.close()
