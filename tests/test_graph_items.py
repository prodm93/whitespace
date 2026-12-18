"""Item tags, attempt marks and the rule that says which build items the graph already holds."""

from __future__ import annotations

from typing import Any

from whitespace.agents._graph_items import (
    item_tag,
    new_attempt,
    settle,
    tagged_name,
    untagged_name,
)
from whitespace.tools.graph.episodes import GraphEpisodeTools, TaggedEpisode

_A = "a" * 16
_B = "b" * 16


def _episode(uuid: str, name: str, linked: bool) -> TaggedEpisode:
    return {"uuid": uuid, "name": name, "linked": linked}


def test_a_tag_is_16_hex_characters_fixed_by_the_run_and_the_index() -> None:
    tag = item_tag("run-1", 3)

    assert tag == item_tag("run-1", 3)
    assert len(tag) == 16 and int(tag, 16) >= 0
    assert tag != item_tag("run-1", 4)
    assert tag != item_tag("run-2", 3)


def test_an_attempt_mark_is_8_hex_characters_and_new_each_time() -> None:
    first, second = new_attempt(), new_attempt()

    assert len(first) == 8 and int(first, 16) >= 0
    assert first != second


def test_names_carry_the_tag_and_the_mark_and_come_back_without_them() -> None:
    assert tagged_name("cv.pdf", _A) == f"cv.pdf #ws:{_A}"
    assert tagged_name("cv.pdf", _A, "0123abcd") == f"cv.pdf #ws:{_A}:0123abcd"
    assert untagged_name(f"cv.pdf #ws:{_A}") == "cv.pdf"
    assert untagged_name(f"cv.pdf #ws:{_A}:0123abcd") == "cv.pdf"
    assert untagged_name("plain #ws:short") == "plain #ws:short"
    assert untagged_name("cv.pdf") == "cv.pdf"


def test_an_episode_with_no_attempt_mark_makes_its_tag_complete() -> None:
    complete, delete = settle([_episode("u1", f"x #ws:{_A}", linked=False)])

    assert (complete, delete) == ({_A}, [])


def test_one_linked_episode_completes_every_tag_of_its_attempt() -> None:
    found = [
        _episode("u1", f"x #ws:{_A}:11111111", linked=True),
        _episode("u2", f"y #ws:{_B}:11111111", linked=False),
    ]

    assert settle(found) == ({_A, _B}, [])


def test_an_attempt_with_no_linked_episode_completes_nothing_and_is_deleted() -> None:
    found = [
        _episode("u1", f"x #ws:{_A}:22222222", linked=False),
        _episode("u2", f"y #ws:{_B}:22222222", linked=False),
    ]

    complete, delete = settle(found)

    assert complete == set()
    assert sorted(delete) == ["u1", "u2"]


def test_of_two_attempts_for_one_tag_only_the_incomplete_one_is_deleted() -> None:
    found = [
        _episode("u1", f"x #ws:{_A}:33333333", linked=True),
        _episode("u2", f"x #ws:{_A}:44444444", linked=False),
    ]

    assert settle(found) == ({_A}, ["u2"])


class _Session:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def run(self, _query: str, **_params: Any) -> Any:
        rows = self._rows

        class _Records:
            def __aiter__(self) -> Any:
                return self._gen()

            async def _gen(self) -> Any:
                for row in rows:
                    yield _Record(row)

        return _Records()


class _Record:
    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row

    def data(self) -> dict[str, Any]:
        return self._row


class _Neo4j:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.database = "neo4j"
        self.driver = self
        self._rows = rows

    def session(self, database: str) -> _Session:
        return _Session(self._rows)


async def test_fetched_episode_names_come_back_without_their_tag() -> None:
    tools = GraphEpisodeTools(
        _Neo4j(  # type: ignore[arg-type]
            [
                {"uuid": "u1", "name": f"cv.pdf #ws:{_A}", "content": "c"},
                {"uuid": "u2", "name": "notes.txt", "content": "d"},
            ]
        )
    )

    chunks = await tools.fetch_episode_chunks(["u1", "u2"], "g")

    assert chunks["u1"]["name"] == "cv.pdf"
    assert chunks["u2"]["name"] == "notes.txt"


async def test_cleanup_rechecks_links_when_the_driver_retries() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    session = MagicMock()
    session.__aenter__.return_value = session
    session.run = _Session([{"deleted": 2}]).run
    driver = MagicMock()
    driver.session.return_value = session
    tools = GraphEpisodeTools(SimpleNamespace(driver=driver, database="neo4j"))
    attempts = []

    async def replay(write: Any) -> int:
        for deleted in (2, 0):
            tx = MagicMock()
            tx.run = AsyncMock(
                side_effect=[
                    SimpleNamespace(single=AsyncMock(return_value={"locked": ["x", "y"]})),
                    SimpleNamespace(single=AsyncMock(return_value={"deleted": deleted})),
                ]
            )
            result = await write(tx)
            lock, check = tx.run.await_args_list
            assert "SET member.ws_cleanup_lock = true" in lock.args[0]
            assert "REMOVE member.ws_cleanup_lock" in lock.args[0]
            assert "DELETE e" in check.args[0] and "DETACH" not in check.args[0]
            assert check.kwargs == {**lock.kwargs, "locked": ["x", "y"]}
            assert "elementId(m) IN $locked" in check.args[0]
            assert "m.uuid IN $uuids" in check.args[0]
            assert "EXISTS { (m)--() }" in check.args[0]
            attempts.append((lock, result))
        return result

    session.execute_write = replay
    assert await tools.delete_unlinked("g", ["a", "b"], [_A, _B]) == 0
    assert [result for _, result in attempts] == [2, 0]
    first, second = [call for call, _ in attempts]
    assert first == second
    assert first.kwargs == {"group_id": "g", "uuids": ["a", "b"], "run_tags": [_A, _B]}
