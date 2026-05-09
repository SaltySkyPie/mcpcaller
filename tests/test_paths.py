"""Tests for ``mcpcaller.paths`` — the filesystem-layout helpers."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from mcpcaller import paths


def test_override_root_via_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    assert paths.config_dir() == tmp_path / "config"
    assert paths.cache_dir() == tmp_path / "cache"
    assert paths.schemas_dir() == tmp_path / "cache" / "schemas"
    assert paths.tokens_dir() == tmp_path / "config" / "tokens"


def test_schema_path_includes_server_name(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    assert paths.schema_path("foo").name == "foo.json"
    assert paths.schema_lock_path("foo").name == "foo.lock"
    assert paths.token_file_path("foo").name == "foo.json"


def test_config_path_override(tmp_path: Path) -> None:
    explicit = tmp_path / "alt.json"
    assert paths.config_path(explicit) == explicit


def test_ensure_dir_creates_with_mode(tmp_path: Path) -> None:
    new = tmp_path / "deep" / "nested"
    paths.ensure_dir(new, mode=0o700)
    assert new.is_dir()
    if os.name != "nt":
        mode = stat.S_IMODE(new.stat().st_mode)
        assert mode == 0o700


def test_default_paths_use_platformdirs(monkeypatch) -> None:
    """When MCPCALLER_HOME isn't set, paths come from platformdirs."""
    monkeypatch.delenv("MCPCALLER_HOME", raising=False)
    cd = paths.config_dir()
    cdir = paths.cache_dir()
    assert "mcpcaller" in str(cd).lower()
    assert "mcpcaller" in str(cdir).lower()
