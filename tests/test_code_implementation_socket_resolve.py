from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from eimemory.adapters.hermes import code_implementation as provider


def test_resolve_socket_prefers_hermes_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "run" / "hermes-code-implementation.v2.sock"
    monkeypatch.delenv("EIMEMORY_CODE_IMPLEMENTATION_SOCKET", raising=False)
    monkeypatch.setenv("EIMEMORY_HERMES_CODE_IMPLEMENTATION_SOCKET", str(target))
    monkeypatch.delenv("EIMEMORY_ROOT", raising=False)
    assert provider.resolve_code_implementation_socket_path() == target


def test_resolve_socket_uses_settings_json_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "prod-root"
    (root / "run").mkdir(parents=True)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"root": str(root)}), encoding="utf-8")
    monkeypatch.delenv("EIMEMORY_CODE_IMPLEMENTATION_SOCKET", raising=False)
    monkeypatch.delenv("EIMEMORY_HERMES_CODE_IMPLEMENTATION_SOCKET", raising=False)
    monkeypatch.delenv("EIMEMORY_ROOT", raising=False)
    monkeypatch.delenv("EIMEMORY_CONFIG_DIR", raising=False)
    monkeypatch.delenv("EIMEMORY_CONFIG_PATH", raising=False)
    monkeypatch.setenv("EIMEMORY_SYSTEM_SETTINGS_PATH", str(settings))
    assert provider.resolve_code_implementation_socket_path() == root / "run" / "hermes-code-implementation.v2.sock"


def test_socket_client_defaults_to_resolved_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "custom.sock"
    monkeypatch.setenv("EIMEMORY_CODE_IMPLEMENTATION_SOCKET", str(target))
    client = provider.CodeImplementationSocketClient()
    assert client.socket_path == target
