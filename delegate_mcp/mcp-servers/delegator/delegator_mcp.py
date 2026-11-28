import asyncio
import json
import logging
import os
import shutil
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import aiohttp
from aiohttp import web
from mcp.server.fastmcp import FastMCP
from openai import AsyncOpenAI

# В STDIO-транспорте MCP весь stdout зарезервирован под JSON-RPC — логи пишем только в stderr.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("delegator-mcp")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "agents.json"
_raw_cfg_path = os.environ.get("AGENTS_CONFIG_PATH")
CONFIG_PATH = (
    Path(os.path.expanduser(os.path.expandvars(_raw_cfg_path)))
    if _raw_cfg_path
    else DEFAULT_CONFIG_PATH
)

ARCHITECT_SYSTEM_PROMPT = """Ты — инженер-архитектор промптов. Переведи краткий запрос в исчерпывающее, однозначное техническое задание для более слабой модели или IDE-агента.

Правила:
1. Убери любую двусмысленность: исполнитель не должен додумывать требования.
2. Разбей задачу на строгие последовательные шаги (Шаг 1, Шаг 2...).
3. Явно укажи входные данные, имена файлов/типов/методов, граничные случаи и запреты.
4. Задай жёсткий формат вывода без вводных и заключительных слов.
5. Верни только сам итоговый промпт для агента-исполнителя."""

DEFAULT_WORKER_SYSTEM_PROMPT = (
    "Ты — точный инженер-исполнитель. Строго следуй полученной пошаговой инструкции, "
    "соблюдай все ограничения и формат вывода. Не отклоняйся от спецификации."
)

# --- Внутреннее состояние ---
_strong_client: Optional[AsyncOpenAI] = None
_openai_clients_cache: dict[tuple[str, str, str], AsyncOpenAI] = {}
_ping_cache: dict[str, tuple[float, dict[str, Any]]] = {}

_ide_task_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
_ide_pending_futures: dict[str, asyncio.Future[str]] = {}
_ide_state: dict[str, Any] = {
    "last_seen": 0.0,
    "agents": {},
}
_bridge_running: bool = False
_bridge_error: Optional[str] = None


# --- Работа с конфигурацией ---

def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"Файл конфигурации агентов не найден: {CONFIG_PATH}. "
            "Положите agents.json рядом с delegator_mcp.py или задайте AGENTS_CONFIG_PATH."
        )
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data.get("agents"), list) or not data["agents"]:
        raise ValueError(f"В {CONFIG_PATH} отсутствует непустой список 'agents'.")
    return data


def _get_agent_cfg(agent_id: Optional[str]) -> dict[str, Any]:
    config = _load_config()
    agents_by_id = {a["id"]: a for a in config["agents"]}
    target_id = agent_id or config.get("default_agent_id") or config["agents"][0]["id"]

    if target_id not in agents_by_id:
        available = ", ".join(agents_by_id.keys())
        raise ValueError(f"Агент '{target_id}' не найден. Доступные agent_id: {available}")
    return agents_by_id[target_id]


def _get_strong_client() -> tuple[AsyncOpenAI, str]:
    """Ленивая инициализация клиента сильной модели (нужен только для expand_and_execute)."""
    global _strong_client
    api_key = os.environ.get("STRONG_API_KEY")
    base_url = os.environ.get("STRONG_BASE_URL")
    model = os.environ.get("STRONG_MODEL")

    if not api_key or not base_url or not model:
        raise ValueError(
            "Для вызова expand_and_execute задайте STRONG_API_KEY, STRONG_BASE_URL и STRONG_MODEL "
            "в блоке env вашего mcp.json (либо используйте delegate_to_weak_agent)."
        )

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
        raise ValueError(f"Не задана переменная окружения '{api_key_env}' для агента '{agent_cfg['id']}'.")

    cache_key = (base_url, api_key, project or "")
    if cache_key not in _openai_clients_cache:
        _openai_clients_cache[cache_key] = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            project=project,
        )
    return _openai_clients_cache[cache_key]


# --- Локальный HTTP-мост для расширений VS Code (GigaCode, SourceCraft, Koda) ---

async def _handle_ide_agents_spec(request: web.Request) -> web.Response:
    """Отдаёт расширению mcp-ide-bridge список IDE-агентов для проверки."""
    try:
        config = _load_config()
    except Exception as exc:
        return web.json_response({"agents": [], "error": str(exc)}, status=500)

    ide_agents = [
        {
            "id": a["id"],
            "extension_id": a.get("extension_id", ""),
            "vscode_focus_command": a.get("vscode_focus_command", ""),
            "health_url": a.get("health_url", ""),
        }
        for a in config["agents"]
        if a.get("transport") == "ide_bridge"
    ]
    return web.json_response({"agents": ide_agents})


async def _handle_heartbeat(request: web.Request) -> web.Response:
    """Принимает пульс от VS Code со статусами установленных плагинов."""
    payload = await request.json()
    _ide_state["last_seen"] = time.monotonic()
    _ide_state["agents"] = payload.get("agents", {})
    return web.json_response({"ok": True})


async def _handle_next_task(request: web.Request) -> web.Response:
    """Long-polling эндпоинт: расширение VS Code забирает следующую задачу."""
    try:
        task = await asyncio.wait_for(_ide_task_queue.get(), timeout=25.0)
        return web.json_response({"has_task": True, "task": task})
    except asyncio.TimeoutError:
        return web.json_response({"has_task": False})


async def _handle_task_result(request: web.Request) -> web.Response:
    """Принимает скопированный ответ из чата IDE обратно в MCP-сервер."""
    payload = await request.json()
    task_id = payload.get("task_id")
    result_text = payload.get("result", "")
    error_text = payload.get("error")

    future = _ide_pending_futures.pop(task_id, None)
    if future and not future.done():
        if error_text:
            future.set_exception(RuntimeError(str(error_text)))
        else:
            future.set_result(str(result_text))

    return web.json_response({"ok": True})


async def _start_ide_bridge() -> Optional[web.AppRunner]:
    global _bridge_running, _bridge_error

    host, port = "127.0.0.1", 8765
    try:
        config = _load_config()
        bridge_cfg = config.get("bridge", {})
        host = bridge_cfg.get("host", host)
        port = int(bridge_cfg.get("port", port))
    except Exception as exc:
        logger.warning(
            "Не удалось прочитать bridge-настройки из %s (%s), использую %s:%s",
            CONFIG_PATH,
            exc,
            host,
            port,
        )

    app = web.Application()
    app.router.add_get("/ide-agents", _handle_ide_agents_spec)
    app.router.add_post("/heartbeat", _handle_heartbeat)
    app.router.add_get("/next-task", _handle_next_task)
    app.router.add_post("/task-result", _handle_task_result)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, host=host, port=port)
        await site.start()
        _bridge_running = True
        _bridge_error = None
        logger.info("IDE-мост запущен на http://%s:%s", host, port)
        return runner
    except OSError as exc:
        _bridge_running = False
        _bridge_error = (
            f"не удалось занять {host}:{port} ({exc}) — "
            "возможно, запущен второй экземпляр делегатора"
        )
        logger.warning("IDE-мост не запущен: %s", _bridge_error)
        await runner.cleanup()
        return None


@asynccontextmanager
async def app_lifespan(server: FastMCP):
    runner = await _start_ide_bridge()
    try:
        yield
    finally:
        if runner is not None:
            await runner.cleanup()


mcp = FastMCP("ModelDelegator", lifespan=app_lifespan)


# --- Пинги и проверка доступности ---

async def _check_http_reachable(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.head(url, allow_redirects=False) as resp:
                if resp.status >= 500:
                    return False, f"HTTP {resp.status} от {url}"
                return True, f"HTTP {resp.status}"
    except Exception as exc:
        return False, f"нет связи с {url}: {type(exc).__name__}"


async def _ping_openai_agent(agent_cfg: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Бесплатная проверка доступности OpenAI-совместимого API через GET /v1/models."""
    started = time.monotonic()
    try:
        client = _get_openai_client(agent_cfg)
        await asyncio.wait_for(client.models.list(), timeout=timeout)
        return {
            "available": True,
            "latency_ms": round((time.monotonic() - started) * 1000),
            "reason": "ok",
        }
    except Exception as exc:
        return {
            "available": False,
            "latency_ms": round((time.monotonic() - started) * 1000),
            "reason": f"{type(exc).__name__}: {exc}",
        }


def _ping_ide_agent(agent_cfg: dict[str, Any], heartbeat_ttl: float) -> dict[str, Any]:
    """Проверка статуса IDE-плагина по последнему heartbeat от mcp-ide-bridge."""
    if not _bridge_running:
        return {
            "available": False,
            "latency_ms": None,
            "reason": _bridge_error or "IDE-мост не запущен",
        }

    last_seen = _ide_state["last_seen"]
    age = time.monotonic() - last_seen
    if last_seen == 0.0 or age > heartbeat_ttl:
        return {
            "available": False,
            "latency_ms": None,
            "reason": "VS Code не подключён к мосту (нет свежего heartbeat)",
        }

    reported = _ide_state["agents"].get(agent_cfg["id"])
    if not reported:
        return {
            "available": False,
            "latency_ms": None,
            "reason": "Мост ещё не прислал статус этого агента",
        }

    return {
        "available": bool(reported.get("available")),
        "latency_ms": reported.get("latency_ms"),
        "reason": reported.get("reason", "ok"),
    }


async def _ping_cli_agent(agent_cfg: dict[str, Any]) -> dict[str, Any]:
    """Проверка CLI-агента: бинарник в PATH, каталог конфига и опциональный health_url."""
    started = time.monotonic()
    cmd = agent_cfg.get("command", "")
    if not cmd or not shutil.which(cmd):
        return {
            "available": False,
            "latency_ms": None,
            "reason": f"команда '{cmd}' не найдена в PATH",
        }

    cfg_dir_raw = agent_cfg.get("config_dir")
    if cfg_dir_raw:
        cfg_dir = Path(os.path.expanduser(os.path.expandvars(cfg_dir_raw)))
        if not cfg_dir.exists():
            return {
                "available": False,
                "latency_ms": round((time.monotonic() - started) * 1000),
                "reason": f"каталог конфигурации {cfg_dir} не найден",
            }

    health_url = agent_cfg.get("health_url")
    if health_url:
        ok, net_reason = await _check_http_reachable(health_url, timeout=3.0)
        return {
            "available": ok,
            "latency_ms": round((time.monotonic() - started) * 1000),
            "reason": f"ok ({net_reason})" if ok else net_reason,
        }

    return {
        "available": True,
        "latency_ms": round((time.monotonic() - started) * 1000),
        "reason": "ok",
    }


async def _check_agent_health(
    agent_cfg: dict[str, Any],
    config: dict[str, Any],
    force_refresh: bool = False,
) -> dict[str, Any]:
    hc_cfg = config.get("healthcheck", {})
    cache_ttl = float(hc_cfg.get("cache_ttl_sec", 30))
    openai_timeout = float(hc_cfg.get("openai_timeout_sec", 4.0))
    heartbeat_ttl = float(config.get("bridge", {}).get("heartbeat_ttl_sec", 25))

    transport = agent_cfg.get("transport", "ide_bridge")
    agent_id = agent_cfg["id"]
    now = time.monotonic()

    if transport == "ide_bridge":
        return _ping_ide_agent(agent_cfg, heartbeat_ttl=heartbeat_ttl)

    if not force_refresh:
        cached = _ping_cache.get(agent_id)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

    if transport == "openai":
        status = await _ping_openai_agent(agent_cfg, timeout=openai_timeout)
    elif transport == "cli":
        status = await _ping_cli_agent(agent_cfg)
    else:
        status = {"available": False, "latency_ms": None, "reason": f"Неизвестный transport '{transport}'"}

    _ping_cache[agent_id] = (now, status)
    return status


# --- Транспорты выполнения ---

async def _run_via_ide_bridge(agent_cfg: dict[str, Any], prompt: str) -> str:
    if not _bridge_running:
        raise RuntimeError(f"IDE-мост недоступен: {_bridge_error or 'не запущен'}")

    task_id = str(uuid.uuid4())
    timeout = float(agent_cfg.get("timeout_sec", 180))
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()
    _ide_pending_futures[task_id] = future

    await _ide_task_queue.put(
        {
            "task_id": task_id,
            "agent_id": agent_cfg["id"],
            "agent_name": agent_cfg.get("name", agent_cfg["id"]),
            "vscode_focus_command": agent_cfg.get("vscode_focus_command", ""),
            "prompt": prompt,
        }
    )

    try:
        return await asyncio.wait_for(future, timeout=timeout)
    except asyncio.TimeoutError:
        _ide_pending_futures.pop(task_id, None)
        raise TimeoutError(
            f"Агент '{agent_cfg['id']}' в VS Code не вернул ответ за {timeout}с. "
            "Проверьте, что окно IDE открыто, расширение mcp-ide-bridge активно и вы отправили ответ по Ctrl+Alt+M."
        )


async def _run_via_openai(agent_cfg: dict[str, Any], prompt: str) -> str:
    client = _get_openai_client(agent_cfg)
    model_name = agent_cfg["model"]
    folder_env = agent_cfg.get("folder_id_env", "")
    if folder_env and "<FOLDER_ID>" in model_name:
        folder_id = os.environ.get(folder_env, "")
        if folder_id:
            model_name = model_name.replace("<FOLDER_ID>", folder_id)

    resp = await client.chat.completions.create(
        model=model_name,
        temperature=float(agent_cfg.get("temperature", 0.1)),
        messages=[
            {"role": "system", "content": agent_cfg.get("system_prompt", DEFAULT_WORKER_SYSTEM_PROMPT)},
            {"role": "user", "content": prompt},
        ],
    )
    return resp.choices[0].message.content or ""


async def _run_via_cli(agent_cfg: dict[str, Any], prompt: str) -> str:
    command = agent_cfg["command"]
    raw_args = agent_cfg.get("args", [])
    input_mode = agent_cfg.get("input_mode", "stdin")
    timeout = float(agent_cfg.get("timeout_sec", 180))
    env = {**os.environ, **agent_cfg.get("env", {})}

    if input_mode == "arg":
        args = [arg.replace("{prompt}", prompt) for arg in raw_args]
        stdin_bytes = None
    else:
        args = raw_args
        stdin_bytes = prompt.encode("utf-8")

    proc = await asyncio.create_subprocess_exec(
        command,
        *args,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(input=stdin_bytes), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise TimeoutError(f"CLI-агент '{agent_cfg['id']}' превысил таймаут {timeout}с")

    out_text = stdout.decode("utf-8", errors="replace").strip()
    err_text = stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(
            f"CLI-агент '{agent_cfg['id']}' завершился с кодом {proc.returncode}: {err_text or out_text}"
        )
    return out_text


async def _dispatch_to_agent(detailed_prompt: str, agent_id: Optional[str]) -> tuple[dict[str, Any], str]:
    agent_cfg = _get_agent_cfg(agent_id)
    transport = agent_cfg.get("transport", "ide_bridge")

    logger.info("Делегирование задачи агенту '%s' (transport=%s)", agent_cfg["id"], transport)

    if transport == "ide_bridge":
        result = await _run_via_ide_bridge(agent_cfg, detailed_prompt)
    elif transport == "openai":
        result = await _run_via_openai(agent_cfg, detailed_prompt)
    elif transport == "cli":
        result = await _run_via_cli(agent_cfg, detailed_prompt)
    else:
        raise ValueError(f"Неизвестный transport '{transport}' у агента '{agent_cfg['id']}'")

    return agent_cfg, result


# --- MCP Инструменты ---

@mcp.tool()
async def get_weak_agents(
    only_available: bool = True,
    force_refresh: bool = False,
) -> str:
    """
    Проверяет доступность настроенных слабых агентов из agents.json и возвращает
    список исполнителей с их agent_id, специализацией и статусом.

    Вызывай этот инструмент перед делегированием, чтобы выбрать доступный agent_id.
    Если список пуст, вызови с only_available=False для диагностики причин недоступности.

    Args:
        only_available: Если True (по умолчанию), вернуть только доступных сейчас агентов.
        force_refresh: Если True, выполнить свежий пинг сетевых агентов в обход кэша.
    """
    config = _load_config()
    default_id = config.get("default_agent_id")
    agents = config["agents"]

    # Защита от холодного старта: при первом запуске MCP-сервера ждём первый пульс от VS Code до 5 секунд.
    has_ide_agents = any(a.get("transport") == "ide_bridge" for a in agents)
    if _bridge_running and has_ide_agents and _ide_state["last_seen"] == 0.0:
        for _ in range(25):
            await asyncio.sleep(0.2)
            if _ide_state["last_seen"] > 0.0:
                break

    statuses = await asyncio.gather(
        *[_check_agent_health(a, config, force_refresh=force_refresh) for a in agents]
    )

    result_list = []
    for agent, health in zip(agents, statuses):
        if only_available and not health["available"]:
            continue
        result_list.append(
            {
                "id": agent["id"],
                "name": agent.get("name", agent["id"]),
                "transport": agent.get("transport", "ide_bridge"),
                "description": agent.get("description", ""),
                "is_default": agent["id"] == default_id,
                "available": health["available"],
                "latency_ms": health["latency_ms"],
                "status_reason": health["reason"],
            }
        )

    return json.dumps(
        {
            "only_available": only_available,
            "available_count": sum(1 for s in statuses if s["available"]),
            "total_configured": len(agents),
            "agents": result_list,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
async def expand_and_execute(
    raw_prompt: str,
    agent_id: Optional[str] = None,
    context: str = "",
    output_format: str = "Чёткий структурированный ответ без вводных слов",
    return_expanded_prompt: bool = False,
) -> str:
    """
    Переводит краткий промпт в подробное пошаговое ТЗ через API сильной модели
    (STRONG_MODEL) и запускает его на выбранном слабом агенте.

    Args:
        raw_prompt: Исходная краткая формулировка задачи.
        agent_id: ID слабого агента из get_weak_agents(). Если не указан — берётся default_agent_id.
        context: Код, схемы данных, правила проекта.
        output_format: Желаемый формат ответа исполнителя.
        return_expanded_prompt: Если True, дополнительно вернёт скомпилированный промпт.
    """
    target_cfg = _get_agent_cfg(agent_id)
    strong_client, strong_model = _get_strong_client()

    logger.info("Компиляция промпта через %s для агента '%s'", strong_model, target_cfg["id"])

    architect_input = (
        f"Целевой агент: {target_cfg.get('name', target_cfg['id'])} ({target_cfg.get('description', '')})\n\n"
        f"Исходная задача:\n{raw_prompt}\n\n"
        f"Контекст:\n{context or 'Не предоставлен'}\n\n"
        f"Формат вывода:\n{output_format}"
    )

    arch_response = await strong_client.chat.completions.create(
        model=strong_model,
        temperature=0.2,
        messages=[
            {"role": "system", "content": ARCHITECT_SYSTEM_PROMPT},
            {"role": "user", "content": architect_input},
        ],
    )
    detailed_prompt = arch_response.choices[0].message.content or raw_prompt

    agent_cfg, worker_result = await _dispatch_to_agent(detailed_prompt, target_cfg["id"])

    if return_expanded_prompt:
        return (
            f"### Промпт для `{agent_cfg['id']}`\n```text\n{detailed_prompt}\n```\n\n"
            f"### Ответ агента `{agent_cfg['id']}`\n{worker_result}"
        )
    return worker_result


@mcp.tool()
async def delegate_to_weak_agent(
    goal: str,
    step_by_step_instructions: list[str],
    context_and_inputs: str,
    expected_output_format: str,
    constraints: Optional[list[str]] = None,
    agent_id: Optional[str] = None,
) -> str:
    """
    Делегирует задачу выбранному слабому агенту без лишнего API-вызова на переписывание.

    ИНСТРУКЦИЯ ДЛЯ СИЛЬНОЙ МОДЕЛИ:
    1. Сначала вызови get_weak_agents(), чтобы выбрать доступный agent_id.
    2. Самостоятельно разверни задачу в максимально подробные, однозначные атомарные шаги,
       чтобы слабая модель или IDE-агент выполнили её без додумывания.

    Args:
        goal: Конечная цель задачи в 1–2 предложениях.
        step_by_step_instructions: Подробный пошаговый алгоритм действий.
        context_and_inputs: Все необходимые исходные данные, фрагменты кода и пути к файлам.
        expected_output_format: Точный формат ожидаемого результата.
        constraints: Явные запреты и граничные условия (например, 'не менять сигнатуры методов').
        agent_id: ID слабого агента из get_weak_agents(). Если не указан — берётся default_agent_id.
    """
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(step_by_step_instructions, 1))
    rules = "\n".join(f"- {c}" for c in (constraints or [])) or "- Нет"

    compiled_prompt = (
        f"ЦЕЛЬ:\n{goal}\n\n"
        f"ВХОДНЫЕ ДАННЫЕ И КОНТЕКСТ:\n{context_and_inputs}\n\n"
        f"ПОШАГОВАЯ ИНСТРУКЦИЯ (выполняй строго по порядку):\n{steps}\n\n"
        f"ОГРАНИЧЕНИЯ:\n{rules}\n\n"
        f"ФОРМАТ ОТВЕТА:\n{expected_output_format}"
    )

    _, worker_result = await _dispatch_to_agent(compiled_prompt, agent_id)
    return worker_result


if __name__ == "__main__":
    mcp.run(transport="stdio")