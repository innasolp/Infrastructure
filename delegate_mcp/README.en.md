# Model Delegator V2 — client_id routing

## What's included

- `delegator_mcp.py` — MCP server with `client_id` routing, heartbeat for VS Code windows, task statuses, and async MCP tools.
- `extension.js`, `package.json` — MCP IDE Bridge 0.3.0 extension.
- `install.ps1` — builds the VSIX from the sources in this folder and installs it.

## Installation

1. Back up your current files.
2. Replace `delegator_mcp.py` with the new version. Keep your `agents.json` next to it.
3. Install the extension from this folder using the PowerShell command:

   ```powershell
   .\install.ps1
   ```

4. Set the same secret in the MCP server environment and VS Code settings.

   In `mcp.json`, under `env`, add:

   ```json
   "MCP_BRIDGE_TOKEN": "long-random-string"
   ```

   In the VS Code Settings JSON, add:

   ```json
   "mcpBridge.authToken": "the-same-long-random-string",
   "mcpBridge.pasteAfterFocus": true,
   "mcpBridge.focusDelayMs": 700
   ```

   If the token is not set on the MCP side, the server leaves the loopback HTTP API unauthenticated for compatibility, but this is not recommended for continuous operation.

5. Restart the MCP server and VS Code windows.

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

- The task registry and client heartbeats are stored in process memory. After restarting the MCP server, unfinished tasks are lost.
- `cancel_task` cancels the waiting/delivery but cannot stop generation already running in a third-party chat.
- `submit_task` is asynchronous only for `ide_bridge`; for `openai` and `cli`, use the synchronous `delegate_to_weak_agent` or `expand_and_execute`.
- The presence of the extension in VS Code means "installed", but it does not guarantee authorization/readiness of the chat. The actual start of work is marked manually.
- Before using on important projects, test it on a separate workspace and check compatibility with the Python/MCP SDK version.
