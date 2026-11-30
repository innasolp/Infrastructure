import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import delegator_mcp as dm


@pytest.mark.asyncio
async def test_cli_stdin_mode_executes_real_subprocess(isolated_env: Path) -> None:
    result = await dm.delegate_to_weak_agent(
        goal="Привести текст к верхнему регистру",
        step_by_step_instructions=["Верни строку hello_world"],
        context_and_inputs="test",
        expected_output_format="text",
        agent_id="cli-echo",
    )
    assert "HELLO_WORLD" in result
    assert "GOAL:" in result


@pytest.mark.asyncio
async def test_cli_arg_mode_replaces_prompt_placeholder(isolated_env: Path) -> None:
    cfg = json.loads(isolated_env.read_text(encoding="utf-8"))
    cfg["agents"].append(
        {
            "id": "cli-arg",
            "name": "CLI Arg Mode",
            "transport": "cli",
            "command": sys.executable,
            "args": ["-X", "utf8", "-c", "import sys; print(len(sys.argv[1]))", "{prompt}"],
            "input_mode": "arg",
            "timeout_sec": 5,
        }
    )
    isolated_env.write_text(json.dumps(cfg), encoding="utf-8")

    output = await dm._run_via_cli(dm._get_agent_cfg("cli-arg"), "12345")
    assert output == "5"


@pytest.mark.asyncio
async def test_cli_nonzero_exit_code_raises_runtime_error(isolated_env: Path) -> None:
    cfg = json.loads(isolated_env.read_text(encoding="utf-8"))
    cfg["agents"].append(
        {
            "id": "cli-fail",
            "name": "CLI Failing Process",
            "transport": "cli",
            "command": sys.executable,
            "args": ["-c", "import sys; sys.stderr.write('boom'); sys.exit(2)"],
            "input_mode": "stdin",
            "timeout_sec": 5,
        }
    )
    isolated_env.write_text(json.dumps(cfg), encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"exited with code 2:.*boom"):
        await dm._run_via_cli(dm._get_agent_cfg("cli-fail"), "input")


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "cancelled"])
async def test_cli_terminates_hung_subprocess(isolated_env: Path, cancel: bool) -> None:
    cfg = json.loads(isolated_env.read_text(encoding="utf-8"))
    cfg["agents"].append(
        {
            "id": "cli-hang",
            "name": "CLI Hanging Process",
            "transport": "cli",
            "command": sys.executable,
            "args": ["-c", "import time; time.sleep(10)"],
            "input_mode": "stdin",
            "timeout_sec": 5 if cancel else 0.1,
        }
    )
    isolated_env.write_text(json.dumps(cfg), encoding="utf-8")

    started = asyncio.Event()
    captured_process = None
    _original_create_subprocess_exec = asyncio.create_subprocess_exec

    async def _capture_subprocess_exec(*args, **kwargs):
        nonlocal captured_process
        captured_process = await _original_create_subprocess_exec(*args, **kwargs)
        started.set()
        return captured_process

    with patch.object(asyncio, "create_subprocess_exec", _capture_subprocess_exec):
        try:
            cfg = dm._get_agent_cfg("cli-hang")
            if cancel:
                task = asyncio.create_task(dm._run_via_cli(cfg, "input"))
                try:
                    await asyncio.wait_for(started.wait(), timeout=2)
                finally:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            else:
                with pytest.raises(TimeoutError, match="cli-hang"):
                    await dm._run_via_cli(cfg, "input")
            assert captured_process is not None
            assert captured_process.returncode is not None
        finally:
            if captured_process is not None and captured_process.returncode is None:
                captured_process.kill()
                await captured_process.communicate()
