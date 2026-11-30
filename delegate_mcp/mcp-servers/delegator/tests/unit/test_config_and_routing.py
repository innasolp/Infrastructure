import json
from pathlib import Path

import pytest

import delegator_mcp as dm


def test_load_config_raises_when_file_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "missing_agents.json"
    monkeypatch.setattr(dm, "CONFIG_PATH", missing)

    with pytest.raises(FileNotFoundError, match="missing_agents.json"):
        dm._load_config()


def test_load_config_raises_when_agents_list_empty(isolated_env: Path) -> None:
    isolated_env.write_text(json.dumps({"agents": []}), encoding="utf-8")

    with pytest.raises(ValueError, match="agents"):
        dm._load_config()


def test_get_agent_cfg_resolves_default_and_explicit(isolated_env: Path) -> None:
    default_agent = dm._get_agent_cfg(None)
    assert default_agent["id"] == "ide-mock"

    explicit_agent = dm._get_agent_cfg("cli-echo")
    assert explicit_agent["transport"] == "cli"
    
def test_get_agent_cfg_raises_on_unknown_id(isolated_env: Path) -> None:
    with pytest.raises(ValueError, match="non-existent"):
        dm._get_agent_cfg("non-existent")