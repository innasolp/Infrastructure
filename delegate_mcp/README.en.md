# Model Delegator V2 — client_id routing

## What's included

- `delegator_mcp.py` — MCP server with `client_id` routing, heartbeat for VS Code windows, task statuses, and async MCP tools.
- `extension.js`, `package.json` — MCP IDE Bridge 0.3.0 extension.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:47eae6f74050ef75f0657ca103fc6fc57db2319b65bacfca2e9f72f162746e66 -->

- `vscode/extensions/vscode-mcp-bridge/vscode_mcp_bridge_install.ps1` — builds and installs the VSIX using the sources beside the script.

## Installation

1. Back up your current files.
2. Replace `delegator_mcp.py` with the new version. Keep `agents.json`, `i18n.py`, and the `locales` directory beside it. Run `python_install.ps1` to create the Windows virtual environment. In `strong-agent/mcp.json`, set `command` to the full path of `.venv/Scripts/python.exe` under your Windows profile, replacing the example profile path. For a manually installed virtual environment on macOS or Linux, use the full path to `.venv/bin/python`.
3. Install the extension. Run this command from `delegate_mcp`; the script finds its sources relative to its own location.

   ```powershell
   .\vscode\extensions\vscode-mcp-bridge\vscode_mcp_bridge_install.ps1
   ```

   The extension requires VS Code 1.82 or later.

<!-- /coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:c024e9e198fe3fb97cee5c9da631718b7b043cc5f0f409a9ef851985b694bdfd -->

4. Set the same secret in the MCP server environment and VS Code settings.

   In `mcp.json`, under `env`, add:

   ```json
   "MCP_BRIDGE_TOKEN": "long-random-string"
   ```

   In VS Code User Settings JSON, add the following. If you customized `mcpBridge.url` in Workspace Settings, move it to User Settings.

   ```json
   "mcpBridge.authToken": "the-same-long-random-string",
   "mcpBridge.pasteAfterFocus": true,
   "mcpBridge.focusDelayMs": 700
   ```

   If the token is not set on the MCP side, the server leaves the loopback HTTP API unauthenticated for compatibility, but this is not recommended for continuous operation.

5. Restart the MCP server and VS Code windows.

<!-- /coderabbit-ai-generated:v1 -->

## Routing

- Each running window gets a new `client_id` when the extension is activated.
- `workspace_id` — SHA-256 of the workspace root folder URIs (first 24 hex characters); the absolute path is not sent to the server.
- Call `get_ide_clients()` to get the list of windows.
- If there is only one window, `delegate_to_weak_agent` / `submit_task` will select it automatically.
- If there are multiple windows, pass the `client_id` from `get_ide_clients()`.
- You can pass `workspace_id` if it is known and uniquely identifies the window.

## New MCP tools

- `get_ide_clients(agent_id?)`
- `submit_task(goal, step_by_step_instructions, context_and_inputs, expected_output_format, constraints?, agent_id?, client_id?, workspace_id?)`
- `get_task_status(task_id)`
- `get_task_result(task_id)`
- `cancel_task(task_id)`

The existing `get_weak_agents`, `expand_and_execute`, `delegate_to_weak_agent` are preserved. The last two have optional `client_id` and `workspace_id` added.

## Manual IDE cycle

1. The Bridge receives the task, copies the prompt to the clipboard, and shows a notification.
2. Paste the prompt into the executor's chat and send it.
3. Press `Ctrl+Alt+R` (status `running`).
4. Copy the agent's response and press `Ctrl+Alt+M`.

## Limitations of the current implementation

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:2789cd803997d7dbad5baef9b379dd2e5f1cf7e0b1875e276bbe33ec27d77f68 -->

- The task registry and client heartbeats are stored in process memory. After restarting the MCP server, tasks are lost. In a running server, terminal task status and results are available for one hour after the task ends.

<!-- /coderabbit-ai-generated:v1 -->
- `cancel_task` cancels the waiting/delivery but cannot stop generation already running in a third-party chat.
- `submit_task` is asynchronous only for `ide_bridge`; for `openai` and `cli`, use the synchronous `delegate_to_weak_agent` or `expand_and_execute`.
- The presence of the extension in VS Code means "installed", but it does not guarantee authorization/readiness of the chat. The actual start of work is marked manually.
- Before using on important projects, test it on a separate workspace and check compatibility with the Python/MCP SDK version.
