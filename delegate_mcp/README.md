# Model Delegator V2 — client_id routing

## Что входит

- `delegator_mcp.py` — MCP-сервер с маршрутизацией по `client_id`, heartbeat по окнам VS Code, статусами задач и async MCP tools.
- `extension.js`, `package.json` — расширение MCP IDE Bridge 0.3.0.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:5af467dc67d03e8e1803c1c67e8f91aa87d519b0f00198d49e48c916fde3038e -->

- `vscode/extensions/vscode-mcp-bridge/vscode_mcp_bridge_install.ps1` — сборка и установка VSIX из исходников рядом со скриптом.

## Установка

1. Сделайте резервную копию текущих файлов.
2. Замените `delegator_mcp.py` новой версией. Оставьте рядом `agents.json`, `i18n.py` и каталог `locales`. Запустите `python_install.ps1`, чтобы создать виртуальное окружение в Windows. В `strong-agent/mcp.json` замените пример пути в `command` на полный путь к `.venv/Scripts/python.exe` в вашем профиле Windows. Если вы создали виртуальное окружение вручную в macOS или Linux, укажите полный путь к `.venv/bin/python`.
3. Установите расширение. Запустите команду из каталога `delegate_mcp`. Скрипт ищет исходники относительно собственного каталога.

   ```powershell
   .\vscode\extensions\vscode-mcp-bridge\vscode_mcp_bridge_install.ps1
   ```

   Для расширения нужен VS Code 1.82 или новее.

<!-- /coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:aed905b2c0bb78c26fd4eabcf0be7f22436b65b975a92bc95ed94a60bb21f0f4 -->

4. Задайте один и тот же секрет в окружении MCP-сервера и настройках VS Code.

   В `mcp.json` в `env` добавьте:

   ```json
   "MCP_BRIDGE_TOKEN": "длинная-случайная-строка"
   ```

   Добавьте следующие параметры в VS Code User Settings JSON. Если вы задали `mcpBridge.url` в настройках рабочего пространства, перенесите его в настройки пользователя.

   ```json
   "mcpBridge.authToken": "та-же-длинная-случайная-строка",
   "mcpBridge.pasteAfterFocus": true,
   "mcpBridge.focusDelayMs": 700
   ```

   Если токен не задан на стороне MCP, сервер оставляет loopback HTTP API без авторизации для совместимости, но для постоянной работы это не рекомендуется.

5. Перезапустите MCP-сервер и окна VS Code.

<!-- /coderabbit-ai-generated:v1 -->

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

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:285205c6ef1a8e4f36e318630c863a1114b8efe6f77804557223cb0c25bada98 -->

- Реестр задач и клиентские heartbeat хранятся в памяти процесса. После перезапуска MCP-сервера задачи теряются. Пока сервер работает, статус и результат завершившейся задачи доступны в течение часа.

<!-- /coderabbit-ai-generated:v1 -->
- `cancel_task` отменяет ожидание/доставку, но не может остановить уже запущенную генерацию в стороннем чате.
- `submit_task` асинхронен только для `ide_bridge`; для `openai` и `cli` используй синхронный `delegate_to_weak_agent` либо `expand_and_execute`.
- Наличие расширения в VS Code означает installed, но не гарантирует авторизацию/готовность чата. Фактическое начало работы отмечается вручную.
- Перед использованием на важных проектах протестируй на отдельном workspace и проверь совместимость с версией Python/MCP SDK.
