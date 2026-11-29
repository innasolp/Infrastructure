const vscode = require("vscode");
const crypto = require("crypto");

let clientId = null;
let workspaceId = "no-workspace";
let workspaceName = "Безымянное окно";
let activeTask = null;
let stopped = false;
let heartbeatTimer = null;
let pollPromise = null;
let heartbeatRunning = false;

function bridgeConfig() {
  const cfg = vscode.workspace.getConfiguration("mcpBridge");
  return {
    url: (cfg.get("url", "http://127.0.0.1:8765") || "").replace(/\/$/, ""),
    token: cfg.get("authToken", "") || "",
  };
}

async function fetchJson(path, options = {}) {
  const { url, token } = bridgeConfig();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${url}${path}`, {
    ...options,
    headers,
    signal: options.signal || AbortSignal.timeout(25000),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

function getWorkspaceIdentity() {
  const folders = vscode.workspace.workspaceFolders || [];
  if (!folders.length) return { id: "no-workspace", name: "Окно без workspace" };
  const uris = folders.map((f) => f.uri.toString()).sort();
  const id = crypto.createHash("sha256").update(uris.join("\n")).digest("hex").slice(0, 24);
  const name = folders.length === 1 ? folders[0].name : folders.map((f) => f.name).join(", ");
  return { id, name };
}

async function sendHeartbeat() {
  if (heartbeatRunning || stopped) return;
  heartbeatRunning = true;
  try {
    const identity = getWorkspaceIdentity();
    workspaceId = identity.id;
    workspaceName = identity.name;
    const spec = await fetchJson("/ide-agents", { signal: AbortSignal.timeout(5000) });
    const agents = {};
    for (const item of spec.agents || []) {
      const ext = item.extension_id ? vscode.extensions.getExtension(item.extension_id) : null;
      agents[item.id] = {
        available: Boolean(ext),
        installed: Boolean(ext),
        activated: Boolean(ext && ext.isActive),
        latency_ms: null,
        reason: ext ? (ext.isActive ? "installed_and_activated" : "installed_not_activated")
          : `Расширение '${item.extension_id}' не установлено`,
      };
    }
    await fetchJson("/heartbeat", {
      method: "POST",
      body: JSON.stringify({
        client_id: clientId,
        workspace_id: workspaceId,
        workspace_name: workspaceName,
        agents,
      }),
      signal: AbortSignal.timeout(5000),
    });
  } catch (error) {
    // Сервер может быть ещё не запущен; следующий heartbeat повторит подключение.
    console.warn("MCP IDE Bridge heartbeat:", error.message);
  } finally {
    heartbeatRunning = false;
  }
}

async function reportTaskStatus(task, status, message = "") {
  return fetchJson("/task-status", {
    method: "POST",
    body: JSON.stringify({ task_id: task.task_id, client_id: clientId, status, message }),
    signal: AbortSignal.timeout(5000),
  });
}

const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled", "timeout"]);

async function reconcileTask() {
  if (!activeTask) return;
  try {
    const res = await fetchJson("/task-status", {
      method: "POST",
      body: JSON.stringify({ task_id: activeTask.task_id, client_id: clientId }),
      signal: AbortSignal.timeout(5000),
    });
    if (res.status && TERMINAL_STATUSES.has(res.status)) {
      if (activeTask && activeTask.task_id === res.task_id) activeTask = null;
    }
  } catch {
    // Connection failure — retain activeTask for retry.
  }
}

async function pollTasks() {
  while (!stopped) {
    if (activeTask) {
      await reconcileTask();
      if (!activeTask) continue;
      await new Promise((resolve) => setTimeout(resolve, 1000));
      continue;
    }
    try {
      const data = await fetchJson(`/next-task?client_id=${encodeURIComponent(clientId)}`, {
        signal: AbortSignal.timeout(25000),
      });
      if (!data.has_task || !data.task) continue;
      activeTask = data.task;
      const task = activeTask;
      await vscode.env.clipboard.writeText(task.prompt);
      if (task.vscode_focus_command) {
        try { await vscode.commands.executeCommand(task.vscode_focus_command); }
        catch (error) { console.warn("Не удалось открыть чат исполнителя:", error.message); }
      }
      const action = "Отметить запуск";
      vscode.window.showInformationMessage(
        `Задача для ${task.agent_name} скопирована. Вставьте её в чат (Ctrl+V), отправьте агенту, затем нажмите Ctrl+Alt+R. После ответа скопируйте его и нажмите Ctrl+Alt+M.`,
        action,
      ).then(async (choice) => {
        if (choice === action && task && task.task_id === activeTask?.task_id) {
          try {
            await reportTaskStatus(task, "running");
            vscode.window.showInformationMessage("Задача отмечена как выполняющаяся.");
          } catch (error) {
            vscode.window.showErrorMessage(`Не удалось обновить статус: ${error.message}`);
          }
        }
      });
    } catch (error) {
      if (!stopped) {
        console.warn("MCP IDE Bridge polling:", error.message);
        await new Promise((resolve) => setTimeout(resolve, 2500));
      }
    }
  }
}

function activate(context) {
  stopped = false;
  clientId = crypto.randomUUID(); // уникален для каждого запущенного окна VS Code
  const workspace = getWorkspaceIdentity();
  workspaceId = workspace.id;
  workspaceName = workspace.name;

  sendHeartbeat();
  heartbeatTimer = setInterval(sendHeartbeat, 5000);
  pollPromise = pollTasks();

  const sendResult = vscode.commands.registerCommand("mcpBridge.sendResult", async () => {
    if (!activeTask) {
      vscode.window.showWarningMessage("Нет активной задачи от MCP-делегатора.");
      return;
    }
    const resultText = await vscode.env.clipboard.readText();
    if (!resultText.trim()) {
      vscode.window.showWarningMessage("Буфер обмена пуст.");
      return;
    }
    const task = activeTask;
    try {
      await fetchJson("/task-result", {
        method: "POST",
        body: JSON.stringify({ task_id: task.task_id, client_id: clientId, result: resultText }),
        signal: AbortSignal.timeout(10000),
      });
      if (activeTask && activeTask.task_id === task.task_id) activeTask = null;
      vscode.window.showInformationMessage("Ответ отправлен обратно в MCP.");
    } catch (error) {
      // Не очищаем activeTask: пользователь может повторить отправку.
      vscode.window.showErrorMessage(`Ответ не отправлен; задача сохранена для повтора: ${error.message}`);
    }
  });

  const markRunning = vscode.commands.registerCommand("mcpBridge.markRunning", async () => {
    if (!activeTask) {
      vscode.window.showWarningMessage("Нет активной задачи.");
      return;
    }
    try {
      await reportTaskStatus(activeTask, "running");
      vscode.window.showInformationMessage("Задача отмечена как выполняющаяся.");
    } catch (error) {
      vscode.window.showErrorMessage(`Не удалось обновить статус: ${error.message}`);
    }
  });

  const showClient = vscode.commands.registerCommand("mcpBridge.showClientId", async () => {
    await vscode.env.clipboard.writeText(clientId);
    vscode.window.showInformationMessage(`client_id скопирован: ${clientId}`);
  });

  context.subscriptions.push(sendResult, markRunning, showClient, {
    dispose: () => {
      stopped = true;
      if (heartbeatTimer) clearInterval(heartbeatTimer);
    },
  });
}

function deactivate() {
  stopped = true;
  if (heartbeatTimer) clearInterval(heartbeatTimer);
}

module.exports = { activate, deactivate };
