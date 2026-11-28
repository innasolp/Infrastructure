const vscode = require("vscode");

const BRIDGE_URL = "http://127.0.0.1:8765";
let activeTaskId = null;
let stopped = false;

async function fetchJson(path, options = {}) {
  const res = await fetch(`${BRIDGE_URL}${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function findFocusCommand(ext) {
  const views = ext.packageJSON?.contributes?.views || {};
  for (const container of Object.values(views)) {
    if (Array.isArray(container) && container.length > 0 && container[0].id) {
      return `${container[0].id}.focus`;
    }
  }
  const commands = ext.packageJSON?.contributes?.commands || [];
  const chatCmd = commands.find((c) => /chat|open|focus/i.test(c.command));
  return chatCmd ? chatCmd.command : "";
}

async function sendHeartbeat() {
  let specAgents = [];
  try {
    const spec = await fetchJson("/ide-agents");
    specAgents = spec.agents || [];
  } catch {
    return;
  }

  const agentsStatus = {};
  for (const item of specAgents) {
    const ext = item.extension_id ? vscode.extensions.getExtension(item.extension_id) : null;
    if (!ext) {
      agentsStatus[item.id] = {
        available: false,
        latency_ms: null,
        reason: `Расширение '${item.extension_id}' не установлено в VS Code`,
      };
    } else {
      agentsStatus[item.id] = {
        available: true,
        latency_ms: 1,
        reason: "ok",
      };
    }
  }

  try {
    await fetchJson("/heartbeat", {
      method: "POST",
      body: JSON.stringify({ agents: agentsStatus }),
    });
  } catch {
    // Сервер MCP ещё не запущен — повторим на следующем тике
  }
}

async function pollTasks() {
  while (!stopped) {
    try {
      const data = await fetchJson("/next-task");
      if (data.has_task && data.task) {
        const task = data.task;
        activeTaskId = task.task_id;
        await vscode.env.clipboard.writeText(task.prompt);

        let focusCmd = task.vscode_focus_command;
        if (!focusCmd) {
          const spec = await fetchJson("/ide-agents");
          const cfg = (spec.agents || []).find((a) => a.id === task.agent_id);
          const ext = cfg?.extension_id ? vscode.extensions.getExtension(cfg.extension_id) : null;
          if (ext) focusCmd = await findFocusCommand(ext);
        }

        if (focusCmd) {
          try {
            await vscode.commands.executeCommand(focusCmd);
          } catch {
            // Игнорируем, если панель уже открыта
          }
        }

        vscode.window.showInformationMessage(
          `Задача для ${task.agent_name} скопирована в буфер. Вставьте в чат (Ctrl+V), затем скопируйте ответ и нажмите Ctrl+Alt+M.`
        );
      }
    } catch {
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
}

function activate(context) {
  stopped = false;
  sendHeartbeat();
  const timer = setInterval(sendHeartbeat, 5000);
  pollTasks();

  const sendCmd = vscode.commands.registerCommand("mcpBridge.sendResult", async () => {
    if (!activeTaskId) {
      vscode.window.showWarningMessage("Нет активной задачи от MCP-делегатора.");
      return;
    }
    const resultText = await vscode.env.clipboard.readText();
    const taskId = activeTaskId;
    activeTaskId = null;
    try {
      await fetchJson("/task-result", {
        method: "POST",
        body: JSON.stringify({ task_id: taskId, result: resultText }),
      });
      vscode.window.showInformationMessage("Ответ отправлен обратно в сильного агента.");
    } catch (err) {
      vscode.window.showErrorMessage(`Ошибка отправки ответа в MCP: ${err.message}`);
    }
  });

  context.subscriptions.push(sendCmd, {
    dispose: () => {
      stopped = true;
      clearInterval(timer);
    },
  });
}

function deactivate() {
  stopped = true;
}

module.exports = { activate, deactivate };