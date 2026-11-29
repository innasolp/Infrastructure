# Model Delegator V2 — client_id routing

## Что входит

- `delegator_mcp.py` — MCP-сервер с маршрутизацией по `client_id`, heartbeat по окнам VS Code, статусами задач и async MCP tools.
- `extension.js`, `package.json` — расширение MCP IDE Bridge 0.2.0.
- `vscode/extensions/vscode-mcp-bridge/vscode_mcp_bridge_install.ps1` — сборка VSIX из исходников этой папки и установка.

## Установка

1. Сделайте резервную копию текущих файлов.
2. Замените `delegator_mcp.py` новой версией. Оставьте рядом свой `agents.json`.
3. Установите расширение из этой папки командой PowerShell:

    ```powershell
    Set-Location vscode\extensions\vscode-mcp-bridge
    .\vscode_mcp_bridge_install.ps1
    ```

4. Задайте один и тот же секрет в окружении MCP-сервера и настройках VS Code.

   В `mcp.json` в `env` добавьте:

   ```json
   "MCP_BRIDGE_TOKEN": "длинная-случайная-строка"
   ```

   В VS Code Settings JSON добавьте:

   ```json
   "mcpBridge.authToken": "та-же-длинная-случайная-строка"
   ```

   Если токен не задан на стороне MCP, сервер оставляет loopback HTTP API без авторизации для совместимости, но для постоянной работы это не рекомендуется.

5. Перезапустите MCP-сервер и окна VS Code.

## Маршрутизация

- Каждое запущенное окно получает новый `client_id` при активации расширения.
- `workspace_id` — SHA-256 от URI корневых папок workspace (первые 24 hex-символа); абсолютный путь не передаётся серверу.
- Вызови `get_ide_clients()` для списка окон.
- Если окно одно, `delegate_to_weak_agent` / `submit_task` выберут его автоматически.
- Если окон несколько, передай `client_id` из `get_ide_clients()`.
- Можно передать `workspace_id`, если он известен и однозначно выбирает окно.

## Новые MCP tools

- `get_ide_clients(agent_id?)`
- `submit_task(goal, step_by_step_instructions, context_and_inputs, expected_output_format, constraints?, agent_id?, client_id?, workspace_id?)`
- `get_task_status(task_id)`
- `get_task_result(task_id)`
- `cancel_task(task_id)`

Существующие `get_weak_agents`, `expand_and_execute`, `delegate_to_weak_agent` сохранены. У двух последних добавлены необязательные `client_id` и `workspace_id`.

## Ручной цикл IDE

1. Bridge получает задачу, копирует prompt в clipboard и показывает уведомление.
2. Вставь prompt в чат исполнителя и отправь.
3. Нажми `Ctrl+Alt+R` (статус `running`).
4. Скопируй ответ агента и нажми `Ctrl+Alt+M`.

## Ограничения текущей реализации

- Реестр задач и клиентские heartbeat хранятся в памяти процесса. После перезапуска MCP-сервера незавершённые задачи теряются.
- `cancel_task` отменяет ожидание/доставку, но не может остановить уже запущенную генерацию в стороннем чате.
- `submit_task` асинхронен только для `ide_bridge`; для `openai` и `cli` используй синхронный `delegate_to_weak_agent` либо `expand_and_execute`.
- Наличие расширения в VS Code означает installed, но не гарантирует авторизацию/готовность чата. Фактическое начало работы отмечается вручную.
- Перед использованием на важных проектах протестируй на отдельном workspace и проверь совместимость с версией Python/MCP SDK.
