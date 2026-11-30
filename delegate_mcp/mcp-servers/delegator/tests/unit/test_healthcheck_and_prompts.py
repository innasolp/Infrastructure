import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import delegator_mcp as dm


@pytest.mark.asyncio
async def test_get_weak_agents_reports_unavailable_when_no_ide_clients(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        dm,
        "_ping_openai_agent",
        AsyncMock(return_value={"available": True, "latency_ms": 5, "reason": "ok"}),
    )

    # 1. Мост остановлен
    if hasattr(dm, "_bridge_running"):
        monkeypatch.setattr(dm, "_bridge_running", False)
    if hasattr(dm, "_bridge_error"):
        monkeypatch.setattr(dm, "_bridge_error", "порт занят")

    raw_down = await dm.get_weak_agents(only_available=False)
    data_down = json.loads(raw_down)
    ide_down = next(a for a in data_down["agents"] if a["id"] == "ide-mock")
    assert ide_down["available"] is False

    # 2. Мост работает, но ни одно окно VS Code ещё не прислало heartbeat
    if hasattr(dm, "_bridge_running"):
        monkeypatch.setattr(dm, "_bridge_running", True)
    if hasattr(dm, "_bridge_error"):
        monkeypatch.setattr(dm, "_bridge_error", None)

    raw_no_clients = await dm.get_weak_agents(only_available=False)
    data_no_clients = json.loads(raw_no_clients)
    ide_no_clients = next(a for a in data_no_clients["agents"] if a["id"] == "ide-mock")
    assert ide_no_clients["available"] is False


@pytest.mark.asyncio
async def test_get_ide_clients_returns_empty_list_initially(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm.asyncio, "sleep", AsyncMock())
    raw = await dm.get_ide_clients()
    data = json.loads(raw)

    clients = data if isinstance(data, list) else data.get("clients", [])
    assert clients == []


@pytest.mark.asyncio
async def test_check_agent_health_respects_cache_ttl_and_force_refresh(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = dm._load_config()
    openai_agent = dm._get_agent_cfg("openai-mock")

    ping_mock = AsyncMock(return_value={"available": True, "latency_ms": 12, "reason": "ok"})
    monkeypatch.setattr(dm, "_ping_openai_agent", ping_mock)

    first = await dm._check_agent_health(openai_agent, config, force_refresh=False)
    second = await dm._check_agent_health(openai_agent, config, force_refresh=False)
    assert first == second
    assert ping_mock.await_count == 1

    await dm._check_agent_health(openai_agent, config, force_refresh=True)
    assert ping_mock.await_count == 2


@pytest.mark.asyncio
async def test_delegate_to_weak_agent_compiles_structured_prompt(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, str] = {}

    async def fake_run_openai(agent_cfg: dict, prompt: str) -> str:
        captured["agent_id"] = agent_cfg["id"]
        captured["prompt"] = prompt
        return "DONE"

    monkeypatch.setattr(dm, "_run_via_openai", fake_run_openai)

    result = await dm.delegate_to_weak_agent(
        goal="Создать DTO",
        step_by_step_instructions=["Объявить record OrderDto", "Добавить валидацию"],
        context_and_inputs="C# .NET 9",
        expected_output_format="Только код",
        constraints=["Без сторонних библиотек"],
        agent_id="openai-mock",
    )

    assert result == "DONE"
    assert captured["agent_id"] == "openai-mock"
    assert "GOAL:\nСоздать DTO" in captured["prompt"]
    assert "CONTEXT AND INPUTS:\nC# .NET 9" in captured["prompt"]
    assert "1. Объявить record OrderDto\n2. Добавить валидацию" in captured["prompt"]
    assert "- Без сторонних библиотек" in captured["prompt"]


@pytest.mark.asyncio
async def test_expand_and_execute_orchestrates_strong_and_weak_models(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_completion(text: str) -> SimpleNamespace:
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    strong_mock = AsyncMock()
    strong_mock.chat.completions.create = AsyncMock(
        return_value=fake_completion("Шаг 1: Напиши unit-тест на xUnit.")
    )

    worker_mock = AsyncMock()
    worker_mock.chat.completions.create = AsyncMock(
        return_value=fake_completion("[Fact] public void Should_Work() { }")
    )

    monkeypatch.setattr(dm, "_get_strong_client", lambda: (strong_mock, "strong-test-model"))
    monkeypatch.setattr(dm, "_get_openai_client", lambda cfg: worker_mock)

    output = await dm.expand_and_execute(
        raw_prompt="Напиши тест",
        agent_id="openai-mock",
        context="class Calculator",
        return_expanded_prompt=True,
    )

    assert "Шаг 1: Напиши unit-тест на xUnit." in output
    assert "[Fact] public void Should_Work() { }" in output
    strong_mock.chat.completions.create.assert_awaited_once()
    worker_mock.chat.completions.create.assert_awaited_once()

    # Worker receives the strong model's output as part of its messages
    call_args = worker_mock.chat.completions.create.call_args
    messages = call_args.kwargs["messages"]
    worker_input = " ".join(m.get("content", "") for m in messages)
    assert "Шаг 1: Напиши unit-тест на xUnit." in worker_input


def test_i18n_language_switching_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    i18n = pytest.importorskip("i18n")

    monkeypatch.setenv("DELEGATOR_LANG", "en")
    assert i18n.init_i18n() == "en"
    en_msg = i18n.t("status.bridge_not_running")
    assert en_msg != "status.bridge_not_running"

    monkeypatch.setenv("DELEGATOR_LANG", "ru")
    assert i18n.init_i18n() == "ru"
    ru_msg = i18n.t("status.bridge_not_running")
    assert ru_msg != "status.bridge_not_running"
    assert ru_msg != en_msg

    assert i18n.t("nonexistent.key") == "nonexistent.key"