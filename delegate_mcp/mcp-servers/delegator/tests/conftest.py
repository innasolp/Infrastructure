import asyncio
import json
import sys
from pathlib import Path

import pytest

import delegator_mcp as dm
import i18n


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        parts = Path(str(item.fspath)).parts
        if "unit" in parts:
            item.add_marker(pytest.mark.unit)
        elif "integration" in parts:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True)
def english_test_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    # Existing prompt and error assertions use English.
    monkeypatch.setattr(i18n, "_active_lang", "en")


@pytest.fixture
def sample_config() -> dict:
    return {
        "default_agent_id": "ide-mock",
        "bridge": {
            "host": "127.0.0.1",
            "port": 8765,
            "heartbeat_ttl_sec": 10,
        },
        "healthcheck": {
            "cache_ttl_sec": 30,
            "openai_timeout_sec": 2.0,
        },
        "agents": [
            {
                "id": "ide-mock",
                "name": "IDE Mock Agent",
                "description": "Тестовый IDE-агент",
                "transport": "ide_bridge",
                "extension_id": "local.test-ext",
                "vscode_focus_command": "test.focus",
                "timeout_sec": 2,
            },
            {
                "id": "openai-mock",
                "name": "OpenAI Mock Agent",
                "description": "Тестовый API-агент",
                "transport": "openai",
                "base_url": "http://localhost:11434/v1",
                "default_api_key": "test-key",
                "model": "test-model",
            },
            {
                "id": "cli-echo",
                "name": "CLI Python Echo",
                "description": "Локальный CLI-процесс",
                "transport": "cli",
                "command": sys.executable,
                "args": ["-X", "utf8", "-c", "import sys; print(sys.stdin.read().strip().upper())"],
                "input_mode": "stdin",
                "timeout_sec": 5,
            }
        ],
    }


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_config: dict) -> Path:
    cfg_file = tmp_path / "agents.json"
    cfg_file.write_text(json.dumps(sample_config, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(dm, "CONFIG_PATH", cfg_file)
    monkeypatch.delenv("MCP_BRIDGE_TOKEN", raising=False)

    for flag, default_val in (
        ("_bridge_running", True),
        ("_bridge_error", None),
        ("_strong_client", None),
    ):
        if hasattr(dm, flag):
            monkeypatch.setattr(dm, flag, default_val)

    # Очищаем все словари состояния модульного уровня в V2
    for value in vars(dm).values():
        if isinstance(value, dict) and value is not vars(dm):
            # Не трогаем системные дандеры и маппинги констант
            if all(isinstance(k, str) and not k.startswith("__") for k in value.keys()):
                value.clear()
        elif isinstance(value, asyncio.Queue):
            while not value.empty():
                value.get_nowait()

    return cfg_file