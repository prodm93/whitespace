"""Groups the entities of one graph with Graphiti's own algorithm, in a process of its own.

Standard input holds one JSON object: the neighbours of each entity with their weights, and
the highest number of sweeps or null. Standard output receives the groups, and whether the
algorithm came to rest. The process has no credentials and opens no connection.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def _algorithm() -> ModuleType:
    """The module that holds the algorithm, loaded by its path.

    An import of the package would load its database and model clients as well.
    """
    package = importlib.util.find_spec("graphiti_core")
    if package is None or package.origin is None:
        raise ImportError(
            "graphiti_core is not installed; install the dependencies in pyproject.toml"
        )
    path = Path(package.origin).parent / "driver" / "operations" / "graph_utils.py"
    spec = importlib.util.spec_from_file_location("graph_utils", path)
    if spec is None or spec.loader is None:
        raise ImportError(
            "graphiti_core has no grouping module; install the version in pyproject.toml"
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Warnings(logging.Handler):
    """Counts warnings; the algorithm gives one when it stops before it came to rest."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


def group(neighbours: dict[str, dict[str, int]], max_sweeps: int | None) -> dict[str, Any]:
    algorithm = _algorithm()
    warnings = _Warnings()
    algorithm.logger.addHandler(warnings)
    algorithm.logger.propagate = False
    graph = {
        uuid: [algorithm.Neighbor(node_uuid=other, edge_count=n) for other, n in linked.items()]
        for uuid, linked in neighbours.items()
    }
    groups = algorithm.label_propagation(graph, max_sweeps)
    return {"groups": groups, "at_rest": warnings.count == 0}


if __name__ == "__main__":
    request = json.load(sys.stdin.buffer)
    answer = group(request["neighbours"], request["max_sweeps"])
    sys.stdout.buffer.write(json.dumps(answer).encode("utf-8"))
