import asyncio
import json
import logging
import os
import shutil
import sys
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs

import aiohttp
from aiohttp import web
from mcp.server.fastmcp import FastMCP
from openai import AsyncOpenAI

from i18n import init_i18n, t

logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                    format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("delegator-mcp")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "agents.json"
_raw_cfg_path = os.environ.get("AGENTS_CONFIG_PATH")
CONFIG_PATH = (Path(os.path.expanduser(os.path.expandvars(_raw_cfg_path)))
               if _raw_cfg_path else DEFAULT_CONFIG_PATH)


def _bootstrap_locale() -> None:
    cfg_lang = None
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                cfg_lang = json.load(f).get("language")
        except Exception:
            pass
    init_i18n(cfg_lang)


_bootstrap_locale()

ARCHITECT_SYSTEM_PROMPT = t("prompts.architect_system")

DEFAULT_WORKER_SYSTEM_PROMPT = t("prompts.worker_system_default")

_strong_client: Optional[AsyncOpenAI] = None
_openai_clients_cache: dict[tuple[str, str, str], AsyncOpenAI] = {}
_ping_cache: dict[str, tuple[float, dict[str, Any]]] = {}

# Задачи и клиенты живут в памяти процесса MCP. При перезапуске сервера они сбрасываются.
_ide_clients: dict[str, dict[str, Any]] = {}
_ide_queues: dict[str, asyncio.Queue[str]] = {}
_ide_tasks: dict[str, dict[str, Any]] = {}
_ide_pending_futures: dict[str, asyncio.Future[str]] = {}
_TERMINAL_TASK_STATUSES = frozenset(("completed", "failed", "cancelled", "timeout"))
_TASK_RETENTION_SEC = 60 * 60
_IDE_QUEUE_LIMIT = 100
_bridge_runner: Optional[web.AppRunner] = None
_bridge_running = False
_bridge_error: Optional[str] = None


def _task_expired(task: dict[str, Any], now: float) -> bool:
    return (task["status"] in _TERMINAL_TASK_STATUSES
            and now - task["updated_at"] >= _TASK_RETENTION_SEC)


def _get_ide_task(task_id: str) -> Optional[dict[str, Any]]:
    task = _ide_tasks.get(task_id)
    if task is not None and _task_expired(task, time.time()):
        del _ide_tasks[task_id]
        return None
    return task


async def _expire_task_history() -> None:
    while True:
        await asyncio.sleep(60)
        now = time.time()
        expired = [task_id for task_id, task in _ide_tasks.items() if _task_expired(task, now)]
        for task_id in expired:
            del _ide_tasks[task_id]


def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(t("errors.config_not_found", path=CONFIG_PATH))
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data.get("agents"), list) or not data["agents"]:
        raise ValueError(t("errors.config_invalid_agents", path=CONFIG_PATH.name))
    ids = [a.get("id") for a in data["agents"]]
    if any(not x for x in ids) or len(ids) != len(set(ids)):
        raise ValueError(t("errors.config_duplicate_ids"))
    return data


def _get_agent_cfg(agent_id: Optional[str]) -> dict[str, Any]:
    config = _load_config()
    by_id = {a["id"]: a for a in config["agents"]}
    target_id = agent_id or config.get("default_agent_id") or config["agents"][0]["id"]
    if target_id not in by_id:
        raise ValueError(t("errors.agent_not_found", target_id=target_id, available=", ".join(by_id)))
    return by_id[target_id]


def _get_strong_client() -> tuple[AsyncOpenAI, str]:
    global _strong_client
    api_key, base_url, model = (os.environ.get("STRONG_API_KEY"),
                                os.environ.get("STRONG_BASE_URL"),
                                os.environ.get("STRONG_MODEL"))
    if not api_key or not base_url or not model:
        raise ValueError(t("errors.strong_env_missing"))
    if _strong_client is None:
        _strong_client = AsyncOpenAI(api_key=api_key, base_url=base_url)
    return _strong_client, model


def _get_openai_client(agent_cfg: dict[str, Any]) -> AsyncOpenAI:
    base_url = agent_cfg["base_url"]
    api_key_env = agent_cfg.get("api_key_env", "")
    folder_env = agent_cfg.get("folder_id_env", "")
    api_key = (os.environ.get(api_key_env) if api_key_env else None) or agent_cfg.get("default_api_key", "")
    project = os.environ.get(folder_env) if folder_env else None
    if not api_key:
        raise ValueError(t("errors.api_key_missing", api_key_env=api_key_env, agent_id=agent_cfg['id']))
    key = (base_url, api_key, project or "")
    if key not in _openai_clients_cache:
        _openai_clients_cache[key] = AsyncOpenAI(api_key=api_key, base_url=base_url, project=project)
    return _openai_clients_cache[key]


def _bridge_token() -> str:
    return os.environ.get("MCP_BRIDGE_TOKEN", "").strip()


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    # Для совместимости допускается работа без токена только на loopback.
    # Для постоянного использования обязательно задайте MCP_BRIDGE_TOKEN и тот же секрет в настройках расширения.
    token = _bridge_token()
    if token:
        supplied = request.headers.get("Authorization", "")
        if supplied != f"Bearer {token}":
            return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


def _json_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": message}, status=status)


async def _read_json(request: web.Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, aiohttp.ContentTypeError):
        raise web.HTTPBadRequest(text=t("errors.invalid_json"))
    if not isinstance(value, dict):
        raise web.HTTPBadRequest(text=t("errors.json_body_object"))
    return value


async def _handle_ide_agents_spec(request: web.Request) -> web.Response:
    try:
        config = _load_config()
    except Exception as exc:
        return web.json_response({"agents": [], "error": str(exc)}, status=500)
    agents = [{"id": a["id"], "name": a.get("name", a["id"]),
               "extension_id": a.get("extension_id", ""),
               "vscode_focus_command": a.get("vscode_focus_command", "")}
              for a in config["agents"] if a.get("transport", "ide_bridge") == "ide_bridge"]
    return web.json_response({"agents": agents})


async def _handle_heartbeat(request: web.Request) -> web.Response:
    data = await _read_json(request)
    client_id = str(data.get("client_id", "")).strip()
    if not client_id or len(client_id) > 128:
        return _json_error(t("errors.client_id_required", max_len=128))
    agents = data.get("agents", {})
    if not isinstance(agents, dict):
        return _json_error(t("errors.agents_must_be_object"))
    _ide_clients[client_id] = {
        "client_id": client_id,
        "workspace_id": str(data.get("workspace_id", ""))[:128],
        "workspace_name": str(data.get("workspace_name", t("status.default_workspace_name")))[:200],
        "last_seen": time.monotonic(),
        "agents": agents,
    }
    _ide_queues.setdefault(client_id, asyncio.Queue())
    return web.json_response({"ok": True, "client_id": client_id})


async def _handle_next_task(request: web.Request) -> web.Response:
    client_id = request.query.get("client_id", "").strip()
    if not client_id or client_id not in _ide_clients:
        return _json_error(t("errors.unknown_client_id"), 404)
    queue = _ide_queues.setdefault(client_id, asyncio.Queue())
    try:
        while True:
            task_id = await asyncio.wait_for(queue.get(), timeout=20.0)
            task = _get_ide_task(task_id)
            if not task or task["status"] != "queued":
                continue  # отменённая или уже обработанная задача
            task["status"] = "claimed"
            task["claimed_at"] = time.time()
            task["updated_at"] = time.time()
            return web.json_response({"has_task": True, "task": {
                "task_id": task["task_id"], "agent_id": task["agent_id"],
                "agent_name": task["agent_name"], "prompt": task["prompt"],
                "vscode_focus_command": task.get("vscode_focus_command", "")
            }})
    except asyncio.TimeoutError:
        return web.json_response({"has_task": False})


async def _handle_task_status(request: web.Request) -> web.Response:
    data = await _read_json(request)
    task_id = str(data.get("task_id", ""))
    client_id = str(data.get("client_id", ""))
    new_status = str(data.get("status", ""))
    task = _get_ide_task(task_id)
    if not task:
        return _json_error(t("errors.unknown_task_id"), 404)
    if task["client_id"] != client_id:
        return _json_error(t("errors.task_other_client"), 403)
    allowed = {"claimed": {"running", "failed"}, "running": {"failed"}}
    if new_status not in allowed.get(task["status"], set()):
        return _json_error(t("errors.invalid_status_transition", from_status=task['status'], to_status=new_status), 409)
    task["status"] = new_status
    task["updated_at"] = time.time()
    if data.get("message"):
        task["message"] = str(data["message"])[:1000]
    if new_status == "failed":
        future = _ide_pending_futures.get(task_id)
        if future and not future.done():
            future.set_exception(RuntimeError(task.get("message") or t("errors.ide_task_failed", task_id=task_id)))
    return web.json_response({"ok": True, "status": new_status})


async def _handle_task_result(request: web.Request) -> web.Response:
    data = await _read_json(request)
    task_id = str(data.get("task_id", ""))
    client_id = str(data.get("client_id", ""))
    task = _get_ide_task(task_id)
    if not task:
        return _json_error(t("errors.unknown_or_expired_task_id"), 404)
    if task["client_id"] != client_id:
        return _json_error(t("errors.task_other_client"), 403)
    if task["status"] not in ("claimed", "running"):
        return _json_error(t("errors.task_not_accepting_result", status=task['status']), 409)
    result = str(data.get("result", ""))
    error = data.get("error")
    task["updated_at"] = task["completed_at"] = time.time()
    task["status"] = "failed" if error else "completed"
    task["result"] = result
    task["message"] = str(error)[:1000] if error else ""
    future = _ide_pending_futures.get(task_id)
    if future and not future.done():
        if error:
            future.set_exception(RuntimeError(str(error)))
        else:
            future.set_result(result)
    return web.json_response({"ok": True, "status": task["status"]})


async def _handle_cancel_task(request: web.Request) -> web.Response:
    data = await _read_json(request)
    task_id = str(data.get("task_id", ""))
    task = _get_ide_task(task_id)
    if not task:
        return _json_error(t("errors.unknown_task_id"), 404)
    if task["status"] in _TERMINAL_TASK_STATUSES:
        return web.json_response({"ok": True, "status": task["status"]})
    task["status"] = "cancelled"
    task["updated_at"] = time.time()
    future = _ide_pending_futures.get(task_id)
    if future and not future.done():
        future.set_exception(asyncio.CancelledError())
    return web.json_response({"ok": True, "status": "cancelled"})


async def _start_ide_bridge() -> Optional[web.AppRunner]:
    global _bridge_running, _bridge_error
    host, port = "127.0.0.1", 8765
    try:
        bridge_cfg = _load_config().get("bridge", {})
        host = bridge_cfg.get("host", host)
        port = int(bridge_cfg.get("port", port))
    except Exception as exc:
        logger.warning(t("status.log_bridge_config_read_failed", exc=exc))
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError(t("errors.bridge_not_loopback"))
    app = web.Application(middlewares=[_auth_middleware], client_max_size=2 * 1024 * 1024)
    app.router.add_get("/ide-agents", _handle_ide_agents_spec)
    app.router.add_post("/heartbeat", _handle_heartbeat)
    app.router.add_get("/next-task", _handle_next_task)
    app.router.add_post("/task-status", _handle_task_status)
    app.router.add_post("/task-result", _handle_task_result)
    app.router.add_post("/cancel-task", _handle_cancel_task)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, host=host, port=port).start()
        _bridge_running, _bridge_error = True, None
        if not _bridge_token():
            logger.warning(t("status.log_bridge_no_token"))
        logger.info(t("status.log_bridge_started", host=host, port=port))
        return runner
    except OSError as exc:
        _bridge_running = False
        _bridge_error = t("status.bridge_port_busy", host=host, port=port, exc=exc)
        logger.error(_bridge_error)
        await runner.cleanup()
        return None


@asynccontextmanager
async def app_lifespan(server: FastMCP):
    global _bridge_runner
    _bridge_runner = await _start_ide_bridge()
    history_cleanup = asyncio.create_task(_expire_task_history())
    try:
        yield
    finally:
        history_cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await history_cleanup
        if _bridge_runner:
            await _bridge_runner.cleanup()
        for future in list(_ide_pending_futures.values()):
            if not future.done():
                future.cancel()


mcp = FastMCP("ModelDelegator", lifespan=app_lifespan)


def _live_clients(agent_id: Optional[str] = None, workspace_id: Optional[str] = None) -> list[dict[str, Any]]:
    ttl = float(_load_config().get("bridge", {}).get("heartbeat_ttl_sec", 25))
    now = time.monotonic()
    found = []
    for client in _ide_clients.values():
        if now - client["last_seen"] > ttl:
            continue
        if workspace_id and client.get("workspace_id") != workspace_id:
            continue
        if agent_id:
            status = client.get("agents", {}).get(agent_id, {})
            if not status.get("available", status.get("installed", False)):
                continue
        found.append(client)
    return found


def _select_client(agent_id: str, client_id: Optional[str] = None,
                   workspace_id: Optional[str] = None) -> dict[str, Any]:
    clients = _live_clients(agent_id, workspace_id)
    if client_id:
        match = next((c for c in clients if c["client_id"] == client_id), None)
        if not match:
            raise RuntimeError(t("errors.client_not_connected", client_id=client_id, agent_id=agent_id))
        return match
    if len(clients) == 1:
        return clients[0]
    if not clients:
        raise RuntimeError(t("errors.no_ide_client", agent_id=agent_id))
    choices = [{"client_id": c["client_id"], "workspace_name": c["workspace_name"],
                "workspace_id": c["workspace_id"]} for c in clients]
    raise RuntimeError(t("errors.multiple_clients", choices=json.dumps(choices, ensure_ascii=False)))


async def _run_via_ide_bridge(agent_cfg: dict[str, Any], prompt: str,
                              client_id: Optional[str] = None,
                              workspace_id: Optional[str] = None) -> str:
    if not _bridge_running:
        raise RuntimeError(t("errors.bridge_unavailable", reason=_bridge_error or t("status.bridge_not_running")))
    client = _select_client(agent_cfg["id"], client_id, workspace_id)
    queue = _ide_queues.setdefault(client["client_id"], asyncio.Queue())
    if queue.qsize() >= _IDE_QUEUE_LIMIT:
        raise RuntimeError(t("errors.queue_full", limit=_IDE_QUEUE_LIMIT))
    task_id = str(uuid.uuid4())
    timeout = float(agent_cfg.get("timeout_sec", 600))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()
    _ide_pending_futures[task_id] = future
    task = {
        "task_id": task_id, "agent_id": agent_cfg["id"],
        "agent_name": agent_cfg.get("name", agent_cfg["id"]),
        "client_id": client["client_id"], "workspace_id": client["workspace_id"],
        "prompt": prompt, "status": "queued", "created_at": time.time(),
        "updated_at": time.time(), "result": None, "message": "",
        "vscode_focus_command": agent_cfg.get("vscode_focus_command", "")
    }
    _ide_tasks[task_id] = task
    await queue.put(task_id)
    logger.info(t("status.log_task_queued", task_id=task_id, agent_id=agent_cfg["id"], client_id=client["client_id"]))
    try:
        return await asyncio.wait_for(future, timeout=timeout)
    except asyncio.TimeoutError:
        if task["status"] not in ("completed", "failed"):
            task["status"] = "timeout"
            task["updated_at"] = time.time()
        raise TimeoutError(t("errors.ide_timeout_task", agent_id=agent_cfg['id'], timeout=timeout, task_id=task_id))
    finally:
        _ide_pending_futures.pop(task_id, None)


async def _run_via_openai(agent_cfg: dict[str, Any], prompt: str) -> str:
    client = _get_openai_client(agent_cfg)
    model_name = agent_cfg["model"]
    folder_env = agent_cfg.get("folder_id_env", "")
    if folder_env and "<FOLDER_ID>" in model_name:
        folder_id = os.environ.get(folder_env, "")
        if folder_id:
            model_name = model_name.replace("<FOLDER_ID>", folder_id)
    response = await client.chat.completions.create(
        model=model_name, temperature=float(agent_cfg.get("temperature", 0.1)),
        messages=[{"role": "system", "content": agent_cfg.get("system_prompt", DEFAULT_WORKER_SYSTEM_PROMPT)},
                  {"role": "user", "content": prompt}])
    return response.choices[0].message.content or ""


async def _run_via_cli(agent_cfg: dict[str, Any], prompt: str) -> str:
    command = agent_cfg["command"]
    raw_args = agent_cfg.get("args", [])
    input_mode = agent_cfg.get("input_mode", "stdin")
    timeout = float(agent_cfg.get("timeout_sec", 180))
    env = {**os.environ, **agent_cfg.get("env", {})}
    if input_mode == "arg":
        args, stdin_bytes = [arg.replace("{prompt}", prompt) for arg in raw_args], None
    else:
        args, stdin_bytes = raw_args, prompt.encode("utf-8")
    proc = await asyncio.create_subprocess_exec(
        command, *args,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(input=stdin_bytes), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise TimeoutError(t("errors.cli_timeout", agent_id=agent_cfg['id'], timeout=timeout)) from exc
    out = stdout.decode("utf-8", errors="replace").strip()
    err = stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(t("errors.cli_exit_error", agent_id=agent_cfg['id'], code=proc.returncode, details=err or out))
    return out


async def _dispatch_to_agent(prompt: str, agent_id: Optional[str],
                             client_id: Optional[str] = None,
                             workspace_id: Optional[str] = None) -> tuple[dict[str, Any], str]:
    cfg = _get_agent_cfg(agent_id)
    transport = cfg.get("transport", "ide_bridge")
    logger.info(t("status.log_delegating", agent_id=cfg["id"], transport=transport))
    if transport == "ide_bridge":
        result = await _run_via_ide_bridge(cfg, prompt, client_id, workspace_id)
    elif transport == "openai":
        result = await _run_via_openai(cfg, prompt)
    elif transport == "cli":
        result = await _run_via_cli(cfg, prompt)
    else:
        raise ValueError(t("errors.unknown_agent_transport", transport=transport, agent_id=cfg['id']))
    return cfg, result


async def _check_http_reachable(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.head(url, allow_redirects=False) as response:
                return response.status < 500, t("status.http_status", status=response.status)
    except Exception as exc:
        return False, t("status.http_unreachable", url=url, exc_type=type(exc).__name__)


async def _ping_openai_agent(cfg: dict[str, Any], timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    try:
        await asyncio.wait_for(_get_openai_client(cfg).models.list(), timeout=timeout)
        return {"available": True, "latency_ms": round((time.monotonic()-started)*1000), "reason": "ok"}
    except Exception as exc:
        return {"available": False, "latency_ms": round((time.monotonic()-started)*1000), "reason": f"{type(exc).__name__}: {exc}"}


async def _ping_cli_agent(cfg: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    command = cfg.get("command", "")
    if not command or not shutil.which(command):
        return {"available": False, "latency_ms": None, "reason": t("status.cli_not_found", cmd=command)}
    cfg_dir_raw = cfg.get("config_dir")
    if cfg_dir_raw:
        cfg_dir = Path(os.path.expanduser(os.path.expandvars(cfg_dir_raw)))
        if not cfg_dir.exists():
            return {"available": False, "latency_ms": None, "reason": t("status.cli_config_missing", cfg_dir=cfg_dir)}
    if cfg.get("health_url"):
        ok, reason = await _check_http_reachable(cfg["health_url"])
        return {"available": ok, "latency_ms": round((time.monotonic()-started)*1000), "reason": reason}
    return {"available": True, "latency_ms": round((time.monotonic()-started)*1000), "reason": "ok"}


async def _check_agent_health(cfg: dict[str, Any], config: dict[str, Any], force_refresh: bool = False) -> dict[str, Any]:
    transport = cfg.get("transport", "ide_bridge")
    if transport == "ide_bridge":
        clients = _live_clients(cfg["id"])
        if not _bridge_running:
            return {"available": False, "latency_ms": None,
                    "reason": _bridge_error or t("status.bridge_not_running")}
        if not clients:
            return {"available": False, "latency_ms": None, "reason": t("status.no_heartbeat")}
        return {"available": True, "latency_ms": 0,
                "reason": t("status.available_windows_count", count=len(clients))}
    ttl = float(config.get("healthcheck", {}).get("cache_ttl_sec", 30))
    now = time.monotonic()
    cached = _ping_cache.get(cfg["id"])
    if not force_refresh and cached and now-cached[0] < ttl:
        return cached[1]
    if transport == "openai":
        status = await _ping_openai_agent(cfg, float(config.get("healthcheck", {}).get("openai_timeout_sec", 4)))
    elif transport == "cli":
        status = await _ping_cli_agent(cfg)
    else:
        status = {"available": False, "latency_ms": None, "reason": t("status.unknown_transport", transport=transport)}
    _ping_cache[cfg["id"]] = (now, status)
    return status


@mcp.tool()
async def get_ide_clients(agent_id: Optional[str] = None) -> str:
    """Возвращает активные экземпляры VS Code. Используй client_id для точной маршрутизации задачи."""
    clients = _live_clients(agent_id)
    result = [{"client_id": c["client_id"], "workspace_id": c["workspace_id"],
               "workspace_name": c["workspace_name"], "agents": c["agents"]}
              for c in clients]
    return json.dumps({"count": len(result), "clients": result}, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_weak_agents(only_available: bool = True, force_refresh: bool = False) -> str:
    """Проверяет доступность исполнителей из agents.json и возвращает их статусы."""
    config = _load_config()
    agents = config["agents"]
    if _bridge_running and any(a.get("transport") == "ide_bridge" for a in agents) and not _ide_clients:
        for _ in range(25):
            await asyncio.sleep(0.2)
            if _ide_clients:
                break
    statuses = await asyncio.gather(*[_check_agent_health(a, config, force_refresh) for a in agents])
    result = []
    for agent, health in zip(agents, statuses):
        if only_available and not health["available"]:
            continue
        result.append({"id": agent["id"], "name": agent.get("name", agent["id"]),
                       "transport": agent.get("transport", "ide_bridge"),
                       "description": agent.get("description", ""),
                       "is_default": agent["id"] == config.get("default_agent_id"), **health})
    return json.dumps({"only_available": only_available,
                       "available_count": sum(1 for x in statuses if x["available"]),
                       "total_configured": len(agents), "agents": result}, ensure_ascii=False, indent=2)


@mcp.tool()
async def submit_task(goal: str, step_by_step_instructions: list[str],
                      context_and_inputs: str, expected_output_format: str,
                      constraints: Optional[list[str]] = None,
                      agent_id: Optional[str] = None,
                      client_id: Optional[str] = None,
                      workspace_id: Optional[str] = None) -> str:
    """Ставит задачу в очередь и сразу возвращает task_id. Для ide_bridge можно указать client_id."""
    cfg = _get_agent_cfg(agent_id)
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(step_by_step_instructions, 1)) or t("prompts.no_steps")
    rules = "\n".join(f"- {c}" for c in (constraints or [])) or f"- {t('prompts.no_constraints')}"
    prompt = t("prompts.compiled_template_short", goal=goal, context=context_and_inputs, steps=steps,
               rules=rules, output_format=expected_output_format)
    if cfg.get("transport", "ide_bridge") != "ide_bridge":
        raise ValueError(t("errors.submit_transport_unsupported"))
    client = _select_client(cfg["id"], client_id, workspace_id)
    task_id = str(uuid.uuid4())
    task = {"task_id": task_id, "agent_id": cfg["id"], "agent_name": cfg.get("name", cfg["id"]),
            "client_id": client["client_id"], "workspace_id": client["workspace_id"],
            "prompt": prompt, "status": "queued", "created_at": time.time(), "updated_at": time.time(),
            "result": None, "message": "", "vscode_focus_command": cfg.get("vscode_focus_command", "")}
    queue = _ide_queues.setdefault(client["client_id"], asyncio.Queue())
    if queue.qsize() >= _IDE_QUEUE_LIMIT:
        raise RuntimeError(t("errors.queue_full", limit=_IDE_QUEUE_LIMIT))
    _ide_tasks[task_id] = task
    await queue.put(task_id)
    return json.dumps({"task_id": task_id, "status": "queued", "agent_id": cfg["id"],
                       "client_id": client["client_id"], "workspace_name": client["workspace_name"]}, ensure_ascii=False)


@mcp.tool()
async def get_task_status(task_id: str) -> str:
    """Возвращает состояние задачи по task_id."""
    task = _get_ide_task(task_id)
    if not task:
        return json.dumps({"error": "task_not_found", "task_id": task_id})
    return json.dumps({k: v for k, v in task.items() if k not in ("prompt", "result")}, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_task_result(task_id: str) -> str:
    """Возвращает результат завершённой задачи. Если задача ещё выполняется, возвращает её статус."""
    task = _get_ide_task(task_id)
    if not task:
        return json.dumps({"error": "task_not_found", "task_id": task_id})
    if task["status"] == "completed":
        return str(task.get("result") or "")
    return json.dumps({"task_id": task_id, "status": task["status"], "message": task.get("message", "")}, ensure_ascii=False)


@mcp.tool()
async def cancel_task(task_id: str) -> str:
    """Отменяет ещё не завершённую задачу. Уже отправленный промпт физически остановить в стороннем чате нельзя."""
    task = _get_ide_task(task_id)
    if not task:
        return json.dumps({"error": "task_not_found", "task_id": task_id})
    if task["status"] not in _TERMINAL_TASK_STATUSES:
        task["status"] = "cancelled"
        task["updated_at"] = time.time()
        future = _ide_pending_futures.get(task_id)
        if future and not future.done():
            future.cancel()
    return json.dumps({"task_id": task_id, "status": task["status"]})


@mcp.tool()
async def expand_and_execute(raw_prompt: str, agent_id: Optional[str] = None,
                             context: str = "", output_format: str = "",
                             return_expanded_prompt: bool = False,
                             client_id: Optional[str] = None,
                             workspace_id: Optional[str] = None) -> str:
    """Расширяет краткий запрос через STRONG_MODEL и запускает его на исполнителе."""
    output_format = output_format or t("prompts.default_output_format")
    cfg = _get_agent_cfg(agent_id)
    strong_client, strong_model = _get_strong_client()
    architect_input = t("prompts.architect_input", agent_name=cfg.get('name', cfg['id']),
                        agent_description=cfg.get('description', ''), raw_prompt=raw_prompt,
                        context=context or t("prompts.no_context"), output_format=output_format)
    response = await strong_client.chat.completions.create(
        model=strong_model, temperature=0.2,
        messages=[{"role": "system", "content": ARCHITECT_SYSTEM_PROMPT},
                  {"role": "user", "content": architect_input}])
    detailed = response.choices[0].message.content or raw_prompt
    target, result = await _dispatch_to_agent(detailed, cfg["id"], client_id, workspace_id)
    if return_expanded_prompt:
        return t("prompts.expanded_result_wrapper", agent_id=target['id'], detailed_prompt=detailed, worker_result=result)
    return result


@mcp.tool()
async def delegate_to_weak_agent(goal: str, step_by_step_instructions: list[str],
                                 context_and_inputs: str, expected_output_format: str,
                                 constraints: Optional[list[str]] = None,
                                 agent_id: Optional[str] = None,
                                 client_id: Optional[str] = None,
                                 workspace_id: Optional[str] = None) -> str:
    """Синхронно делегирует подготовленное Kimi Code задание. При нескольких окнах укажи client_id."""
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(step_by_step_instructions, 1)) or t("prompts.no_steps")
    rules = "\n".join(f"- {c}" for c in (constraints or [])) or f"- {t('prompts.no_constraints')}"
    prompt = t("prompts.compiled_template", goal=goal, context=context_and_inputs, steps=steps,
               rules=rules, output_format=expected_output_format)
    _, result = await _dispatch_to_agent(prompt, agent_id, client_id, workspace_id)
    return result


if __name__ == "__main__":
    mcp.run(transport="stdio")
