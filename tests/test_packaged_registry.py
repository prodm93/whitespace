"""Packaged runtime discovery of model_registry.yaml outside editable installs."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from whitespace.config import Config
from whitespace.orchestration import _wiring
from whitespace.orchestration.pipeline import Pipeline

_ROOT = Path(__file__).resolve().parents[1]
_REGISTRY = _ROOT / "model_registry.yaml"
_DOCKERFILE = _ROOT / "deploy" / "aws" / "Dockerfile"


def _fake_shared() -> Any:
    shared = MagicMock()
    shared.neo4j = MagicMock()
    shared.graphiti = MagicMock()
    shared.provider_factory = MagicMock()
    return shared


def test_default_registry_falls_back_to_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site_pkg = tmp_path / "site-packages" / "whitespace" / "orchestration" / "_wiring.py"
    fake_site_pkg.parent.mkdir(parents=True)
    fake_site_pkg.write_text("")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    copied = app_dir / "model_registry.yaml"
    copied.write_text(_REGISTRY.read_text())

    monkeypatch.delenv("MODEL_REGISTRY_PATH", raising=False)
    monkeypatch.setattr(_wiring, "__file__", str(fake_site_pkg))
    monkeypatch.chdir(app_dir)

    config = Config(mode="saas", graphiti_namespace="user_a")
    pipeline = Pipeline.from_shared(_fake_shared(), config)

    assert isinstance(pipeline, Pipeline)


def test_env_model_registry_path_takes_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site_pkg = tmp_path / "site-packages" / "whitespace" / "orchestration" / "_wiring.py"
    fake_site_pkg.parent.mkdir(parents=True)
    fake_site_pkg.write_text("")
    custom = tmp_path / "custom" / "model_registry.yaml"
    custom.parent.mkdir()
    custom.write_text(_REGISTRY.read_text())
    other_cwd = tmp_path / "empty_cwd"
    other_cwd.mkdir()

    monkeypatch.setenv("MODEL_REGISTRY_PATH", str(custom))
    monkeypatch.setattr(_wiring, "__file__", str(fake_site_pkg))
    monkeypatch.chdir(other_cwd)

    config = Config(mode="saas", graphiti_namespace="user_a")
    pipeline = Pipeline.from_shared(_fake_shared(), config)

    assert isinstance(pipeline, Pipeline)


def test_runtime_open_run_constructs_real_pipeline_with_sibling_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: Any
) -> None:
    from _runtime_helpers import FakeShared

    fake_site_pkg = tmp_path / "site-packages" / "whitespace" / "orchestration" / "_wiring.py"
    fake_site_pkg.parent.mkdir(parents=True)
    fake_site_pkg.write_text("")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "model_registry.yaml").write_text(_REGISTRY.read_text())
    empty_cwd = tmp_path / "elsewhere"
    empty_cwd.mkdir()

    monkeypatch.delenv("MODEL_REGISTRY_PATH", raising=False)
    monkeypatch.setattr(_wiring, "__file__", str(fake_site_pkg))
    monkeypatch.setattr(runtime, "__file__", str(app_dir / "_runtime.py"))
    monkeypatch.chdir(empty_cwd)

    shared = FakeShared()
    shared.neo4j = MagicMock()
    shared.graphiti = MagicMock()
    shared.provider_factory = MagicMock()
    monkeypatch.setattr(runtime, "build_shared", lambda _cfg: shared)
    monkeypatch.setattr(runtime, "Pipeline", Pipeline)

    runtime.run(runtime.open_run("user_a"))

    assert isinstance(runtime.get_pipeline(), Pipeline)


def test_pipeline_dockerfile_sets_model_registry_path() -> None:
    text = _DOCKERFILE.read_text()
    assert "COPY model_registry.yaml ." in text
    assert "MODEL_REGISTRY_PATH=/app/model_registry.yaml" in text
