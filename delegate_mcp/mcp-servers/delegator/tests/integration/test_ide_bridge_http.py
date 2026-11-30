import asyncio
import json
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import delegator_mcp as dm


def _build_v2_bridge_app() -> web.Application:
    app = web.Application(middlewares=[dm._auth_middleware])
    app.router.add_get("/ide-agents", dm._handle_ide_agents_spec)
    app.router.add_post("/heartbeat", dm._handle_heartbeat)
    app.router.add_get("/next-task", dm._handle_next_task)
    app.router.add_post("/task-status", dm._handle_task_status)
    app.router.add_post("/task-result", dm._handle_task_result)
    app.router.add_post("/cancel-task", dm._handle_cancel_task)
    return app


def _auth_headers(token: str, client_id: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Bridge-Token": token,
    }
    if client_id:
        headers["X-Client-Id"] = client_id
    return headers


def _discover_port(runner: web.AppRunner) -> int:
    """Extract the OS-assigned port from a started TCPSite inside the runner."""
    for site in runner._sites:
        return site._server.sockets[0].getsockname()[1]
    raise RuntimeError("No TCP sites found on runner")


@pytest.mark.asyncio
async def test_auth_middleware_enforces_bridge_token(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "super-secret-v2-token"
    monkeypatch.setenv("MCP_BRIDGE_TOKEN", token)

    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        # Запрос без токена отклоняется с 401
        unauth_resp = await client.get("/ide-agents")
        assert unauth_resp.status == 401

        # Запрос с неверным токеном отклоняется с 401
        wrong_resp = await client.get("/ide-agents", headers=_auth_headers("wrong-token"))
        assert wrong_resp.status == 401

        # Запрос с валидным токеном проходит
        ok_resp = await client.get("/ide-agents", headers=_auth_headers(token))
        assert ok_resp.status == 200
        spec = await ok_resp.json()
        assert [a["id"] for a in spec["agents"]] == ["ide-mock"]


@pytest.mark.asyncio
async def test_multi_window_routing_and_sync_delegation(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "test-bridge-secret"
    monkeypatch.setenv("MCP_BRIDGE_TOKEN", token)

    # Увеличиваем таймаут агента: /next-task для win-1 блокируется ~20s (внутренний poll)
    cfg = json.loads(isolated_env.read_text(encoding="utf-8"))
    for a in cfg["agents"]:
        if a["id"] == "ide-mock":
            a["timeout_sec"] = 60
            break
    isolated_env.write_text(json.dumps(cfg), encoding="utf-8")

    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        # 1. Два окна VS Code регистрируются через /heartbeat
        for cid, wid in (("win-1", "ws-111"), ("win-2", "ws-222")):
            hb = await client.post(
                "/heartbeat",
                headers=_auth_headers(token, cid),
                json={
                    "client_id": cid,
                    "workspace_id": wid,
                    "workspace_name": f"Project-{cid}",
                    "agents": {"ide-mock": {"available": True, "latency_ms": 1, "reason": "ok"}},
                },
            )
            assert hb.status == 200

        # 2. get_ide_clients видит оба активных окна
        clients_raw = await dm.get_ide_clients(agent_id="ide-mock")
        clients_data = json.loads(clients_raw)
        clients_list = clients_data if isinstance(clients_data, list) else clients_data.get("clients", [])
        assert {c["client_id"] for c in clients_list} == {"win-1", "win-2"}

        # 3. Делегируем задачу точечно во второе окно (win-2)
        delegate_task = asyncio.create_task(
            dm.delegate_to_weak_agent(
                goal="Сгенерировать DTO",
                step_by_step_instructions=["Создать record OrderDto"],
                context_and_inputs="C# .NET 9",
                expected_output_format="Только код",
                agent_id="ide-mock",
                client_id="win-2",
            )
        )

        # 4. win-1 не должен получить задачу (маршрутизация только в win-2)
        #    /next-task внутренне опрашивает очередь до 20s; задача для win-2,
        #    поэтому win-1 вернёт has_task=False после таймаута опроса.
        next_win1 = await client.get(
            "/next-task",
            params={"client_id": "win-1"},
            headers=_auth_headers(token, "win-1"),
        )
        assert next_win1.status == 200
        assert (await next_win1.json())["has_task"] is False

        # 5. Окно win-2 забирает задачу через /next-task
        next_resp = await client.get(
            "/next-task",
            params={"client_id": "win-2"},
            headers=_auth_headers(token, "win-2"),
        )
        assert next_resp.status == 200
        next_json = await next_resp.json()
        assert next_json["has_task"] is True
        task_payload = next_json["task"]
        assert task_payload["agent_id"] == "ide-mock"

        # 6. Расширение отмечает переход в running (Ctrl+Alt+R)
        status_resp = await client.post(
            "/task-status",
            headers=_auth_headers(token, "win-2"),
            json={"task_id": task_payload["task_id"], "client_id": "win-2", "status": "running"},
        )
        assert status_resp.status == 200

        # 7. Расширение возвращает результат из буфера обмена (Ctrl+Alt+M)
        res_resp = await client.post(
            "/task-result",
            headers=_auth_headers(token, "win-2"),
            json={
                "task_id": task_payload["task_id"],
                "client_id": "win-2",
                "result": "public sealed record OrderDto(Guid Id);",
            },
        )
        assert res_resp.status == 200

        final_output = await delegate_task
        assert final_output == "public sealed record OrderDto(Guid Id);"


@pytest.mark.asyncio
async def test_async_submit_task_lifecycle_and_cancellation(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "async-test-token"
    monkeypatch.setenv("MCP_BRIDGE_TOKEN", token)

    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        await client.post(
            "/heartbeat",
            headers=_auth_headers(token, "win-async"),
            json={
                "client_id": "win-async",
                "workspace_id": "ws-async",
                "agents": {"ide-mock": {"available": True, "latency_ms": 1, "reason": "ok"}},
            },
        )

        # --- Сценарий A: submit_task -> status -> result ---
        submit_raw = await dm.submit_task(
            goal="Написать тест",
            step_by_step_instructions=["Шаг 1"],
            context_and_inputs="ctx",
            expected_output_format="code",
            agent_id="ide-mock",
            client_id="win-async",
        )
        submit_data = json.loads(submit_raw)
        task_id = submit_data["task_id"]

        next_json = await (
            await client.get(
                "/next-task",
                params={"client_id": "win-async"},
                headers=_auth_headers(token, "win-async"),
            )
        ).json()
        assert next_json["has_task"] is True
        assert next_json["task"]["task_id"] == task_id

        await client.post(
            "/task-status",
            headers=_auth_headers(token, "win-async"),
            json={"task_id": task_id, "client_id": "win-async", "status": "running"},
        )
        status_data = json.loads(await dm.get_task_status(task_id))
        assert status_data["status"] == "running"

        await client.post(
            "/task-result",
            headers=_auth_headers(token, "win-async"),
            json={"task_id": task_id, "client_id": "win-async", "result": "OK_RESULT"},
        )
        res_raw = await dm.get_task_result(task_id)
        res_parsed = json.loads(res_raw) if res_raw.strip().startswith("{") else {"result": res_raw}
        assert res_parsed["result"] == "OK_RESULT"

        # --- Сценарий B: отмена задачи через cancel_task ---
        cancel_submit = json.loads(
            await dm.submit_task(
                goal="Задача для отмены",
                step_by_step_instructions=["Шаг 1"],
                context_and_inputs="ctx",
                expected_output_format="text",
                agent_id="ide-mock",
                client_id="win-async",
            )
        )
        cancel_id = cancel_submit["task_id"]

        cancel_resp = json.loads(await dm.cancel_task(cancel_id))
        assert cancel_resp["status"] == "cancelled"

        cancelled_status = json.loads(await dm.get_task_status(cancel_id))
        assert cancelled_status["status"] == "cancelled"


@pytest.mark.asyncio
async def test_start_ide_bridge_binds_real_tcp_socket_and_handles_port_conflict(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = json.loads(isolated_env.read_text(encoding="utf-8"))
    cfg["bridge"] = {"host": "127.0.0.1", "port": 0, "heartbeat_ttl_sec": 10}
    isolated_env.write_text(json.dumps(cfg), encoding="utf-8")

    monkeypatch.setattr(dm, "_bridge_running", False)
    runner = await dm._start_ide_bridge()
    assert runner is not None
    assert dm._bridge_running is True

    try:
        bound_port = _discover_port(runner)

        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{bound_port}/ide-agents") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert len(body["agents"]) == 1

        # Повторный запуск на уже занятом порту должен корректно вернуть None без падения
        cfg["bridge"]["port"] = bound_port
        isolated_env.write_text(json.dumps(cfg), encoding="utf-8")
        second_runner = await dm._start_ide_bridge()
        assert second_runner is None
        assert dm._bridge_running is False
        assert dm._bridge_error is not None
    finally:
        await runner.cleanup()

@pytest.mark.asyncio
@pytest.mark.parametrize("wait_for_result", [True, False])
async def test_failed_status_preserves_message_and_wakes_waiting_caller(
    isolated_env: Path, wait_for_result: bool
) -> None:
    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        heartbeat = {"client_id": "win", "agents": {"ide-mock": {"available": True}}}
        assert (await client.post("/heartbeat", json=heartbeat)).status == 200

        waiting = None
        if wait_for_result:
            waiting = asyncio.create_task(dm._run_via_ide_bridge(dm._get_agent_cfg("ide-mock"), "prompt"))
        else:
            await dm.submit_task("goal", [], "context", "text")

        try:
            response = await client.get("/next-task", params={"client_id": "win"})
            task_id = (await response.json())["task"]["task_id"]
            payload = {"task_id": task_id, "client_id": "win", "status": "running"}
            assert (await client.post("/task-status", json=payload)).status == 200
            if waiting is not None:
                assert not waiting.done()

            payload.update(status="failed", message="Worker stopped")
            assert (await client.post("/task-status", json=payload)).status == 200
            if waiting is not None:
                with pytest.raises(RuntimeError, match="Worker stopped"):
                    await asyncio.wait_for(waiting, timeout=0.5)
            assert json.loads(await dm.get_task_result(task_id)) == {
                "task_id": task_id, "status": "failed", "message": "Worker stopped",
            }
        finally:
            if waiting is not None and not waiting.done():
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_task_history_expires_only_terminal_tasks(isolated_env: Path) -> None:
    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        await client.post("/heartbeat", json={"client_id": "win", "agents": {"ide-mock": {"available": True}}})
        completed_id = json.loads(await dm.submit_task("finish", [], "context", "text"))["task_id"]
        queued_id = json.loads(await dm.submit_task("wait", [], "context", "text"))["task_id"]

        await client.get("/next-task", params={"client_id": "win"})
        response = await client.post("/task-result", json={
            "task_id": completed_id, "client_id": "win", "result": "finished",
        })
        assert response.status == 200
        assert json.loads(await dm.get_task_status(completed_id))["status"] == "completed"
        assert await dm.get_task_result(completed_id) == "finished"

        for task_id in (completed_id, queued_id):
            dm._ide_tasks[task_id]["updated_at"] -= dm._TASK_RETENTION_SEC + 1
        assert json.loads(await dm.get_task_result(completed_id))["error"] == "task_not_found"
        assert completed_id not in dm._ide_tasks
        assert json.loads(await dm.get_task_status(queued_id))["status"] == "queued"


@pytest.mark.asyncio
async def test_both_submission_paths_reject_full_queue(isolated_env: Path) -> None:
    async with TestClient(TestServer(_build_v2_bridge_app())) as client:
        await client.post("/heartbeat", json={"client_id": "win", "agents": {"ide-mock": {"available": True}}})
        for _ in range(100):
            await dm.submit_task("goal", [], "context", "text")

        with pytest.raises(RuntimeError) as async_error:
            await dm.submit_task("goal", [], "context", "text")
        with pytest.raises(RuntimeError) as sync_error:
            await dm._run_via_ide_bridge(dm._get_agent_cfg("ide-mock"), "prompt")

        assert str(sync_error.value) == str(async_error.value)
        assert "100" in str(sync_error.value)
        assert len(dm._ide_tasks) == dm._ide_queues["win"].qsize() == 100
        assert not dm._ide_pending_futures
