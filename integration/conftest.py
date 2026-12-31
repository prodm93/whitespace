"""One empty Neo4j server in Docker for the integration run, removed at the end."""

from __future__ import annotations

import secrets
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from neo4j import GraphDatabase
from neo4j.exceptions import DriverError, Neo4jError
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_delay,
    wait_fixed,
)

_IMAGE = "neo4j:5"
_LABEL = "whitespace.integration"
_READY_SECONDS = 120.0


@dataclass(frozen=True)
class Neo4jServer:
    uri: str
    username: str
    password: str


def _docker(*arguments: str, seconds: float = 30.0) -> str:
    """Run one Docker command and return its output; a failure carries Docker's own message."""
    done = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, timeout=seconds, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"docker {arguments[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _require_docker() -> None:
    try:
        _docker("info", "--format", "{{.ServerVersion}}")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        pytest.fail(f"This test needs a running Docker engine. Start it and retry. ({error})")


def _containers(run: str) -> list[str]:
    return _docker("ps", "--all", "--quiet", "--filter", f"label={_LABEL}={run}").split()


def _remove(run: str) -> None:
    """Remove the container that carries this run's label, with its anonymous volumes."""
    for container in _containers(run):
        _docker("rm", "--force", "--volumes", container, seconds=60.0)
    deadline = time.monotonic() + 20.0
    while _containers(run):
        if time.monotonic() > deadline:
            raise RuntimeError(f"The container of run {run} is still there")
        time.sleep(0.5)


def _empty_server_version(server: Neo4jServer) -> str:
    """The version of a server that answers and whose graph is empty."""
    auth = (server.username, server.password)
    with GraphDatabase.driver(server.uri, auth=auth, connection_timeout=3.0) as driver:
        driver.execute_query("RETURN 1")
        nodes = driver.execute_query("MATCH (n) RETURN count(n) AS n").records[0]["n"]
        assert nodes == 0, "The new database is not empty"
        components = driver.execute_query("CALL dbms.components() YIELD versions")
        return str(components.records[0]["versions"][0])


def _wait_until_ready(server: Neo4jServer) -> str:
    """Wait for an authenticated answer, check that the graph is empty, return the version."""
    retrying = Retrying(
        retry=retry_if_exception_type((DriverError, Neo4jError, OSError)),
        stop=stop_after_delay(_READY_SECONDS),
        wait=wait_fixed(1.0),
    )
    try:
        return retrying(_empty_server_version, server)
    except RetryError as error:
        raise RuntimeError(f"Neo4j was not ready in {_READY_SECONDS:.0f} s") from error


@pytest.fixture(scope="session")
def neo4j_server(
    request: pytest.FixtureRequest, record_testsuite_property: Callable[[str, object], None]
) -> Neo4jServer:
    _require_docker()
    run = uuid.uuid4().hex
    password = secrets.token_hex(16)
    request.addfinalizer(lambda: _remove(run))
    container = _docker(
        "run",
        "--detach",
        "--rm",
        "--name",
        f"whitespace-neo4j-{run}",
        "--label",
        f"{_LABEL}={run}",
        "--publish",
        "127.0.0.1::7687",
        "--env",
        f"NEO4J_AUTH=neo4j/{password}",
        "--env",
        "NEO4J_server_memory_heap_max__size=512m",
        "--env",
        "NEO4J_server_memory_pagecache_size=128m",
        _IMAGE,
        seconds=300.0,
    )
    port = _docker("port", container, "7687/tcp").splitlines()[0].rsplit(":", 1)[1]
    server = Neo4jServer(f"bolt://127.0.0.1:{port}", "neo4j", password)
    record_testsuite_property("neo4j_version", _wait_until_ready(server))
    record_testsuite_property(
        "neo4j_image", _docker("inspect", "--format", "{{.Image}}", container)
    )
    return server
