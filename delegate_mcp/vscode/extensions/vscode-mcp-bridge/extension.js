const vscode = require("vscode");
const crypto = require("crypto");
const { execFile } = require("child_process");
const { promisify } = require("util");
const { initI18n, t } = require("./i18n");
const execFileAsync = promisify(execFile);
const pasteShortcut = process.platform === "darwin" ? "Command+V" : "Ctrl+V";

function bridgeConfig() {
  const cfg = vscode.workspace.getConfiguration("mcpBridge");
  return {
    url: (cfg.get("url", "http://127.0.0.1:8765") || "").replace(/\/$/, ""),
    token: cfg.get("authToken", "") || "",
    pasteAfterFocus: cfg.get("pasteAfterFocus", true),
    focusDelayMs: cfg.get("focusDelayMs", 500),
    agentFocusCommands: cfg.get("agentFocusCommands", {}),
    language: cfg.get("language", "") || "",
  };
}

initI18n(bridgeConfig().language);

let clientId = null;
let workspaceId = "no-workspace";
let workspaceName = t("status.default_workspace_name");
let activeTask = null;
let stopped = false;
let heartbeatTimer = null;
let pollPromise = null;
let heartbeatRunning = false;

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
  if (!response.ok) {
    const error = new Error(body.error || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return body;
}

function getWorkspaceIdentity() {
  const folders = vscode.workspace.workspaceFolders || [];
  if (!folders.length) return { id: "no-workspace", name: t("status.no_workspace_name") };
  const uris = folders.map((f) => f.uri.toString()).sort();
  const id = crypto.createHash("sha256").update(uris.join("\n")).digest("hex").slice(0, 24);
  const name = folders.length === 1 ? folders[0].name : folders.map((f) => f.name).join(", ");
  return { id, name };
}

async function sendHeartbeat() {
  if (heartbeatRunning || stopped) return;
  heartbeatRunning = true;
  try {
    const spec = await fetchJson("/ide-agents", { signal: AbortSignal.timeout(5000) });
    const agents = {};
    for (const item of spec.agents || []) {
      const ext = item.extension_id ? vscode.extensions.getExtension(item.extension_id) : null;
      agents[item.id] = {
        available: Boolean(ext),
        installed: Boolean(ext),
        activated: Boolean(ext && ext.isActive),
        latency_ms: null,
        reason: ext
          ? (ext.isActive ? t("status.agent_installed_activated") : t("status.agent_installed_not_activated"))
          : t("status.agent_not_installed", { extension_id: item.extension_id }),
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
    console.warn(t("logs.heartbeat"), error.message);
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


function resolveFocusCommand(task) {
  if (task.vscode_focus_command) return task.vscode_focus_command;
  const commands = bridgeConfig().agentFocusCommands || {};
  return commands[task.agent_id] || "";
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Sends Ctrl+V / Cmd+V to the currently focused VS Code chat input.
// This deliberately does not send Enter: the user reviews and submits the prompt.
async function simulatePasteShortcut() {
  if (process.platform === "win32") {
    await execFileAsync("powershell.exe", [
      "-NoProfile", "-NonInteractive", "-Command",
      "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('^v')",
    ], { timeout: 5000, windowsHide: true });
    return;
  }
  if (process.platform === "darwin") {
    await execFileAsync("osascript", [
      "-e", 'tell application "System Events" to keystroke "v" using {command down}',
    ], { timeout: 5000 });
    return;
  }
  await execFileAsync("xdotool", ["key", "--clearmodifiers", "ctrl+v"], { timeout: 5000 });
}

async function focusAndPasteTask(task) {
  const focusCommand = resolveFocusCommand(task);
  if (!focusCommand) {
    return { pasted: false, reason: t("ui.no_focus_command") };
  }

  await vscode.commands.executeCommand(focusCommand);
  await delay(Math.max(150, Math.min(Number(bridgeConfig().focusDelayMs) || 500, 5000)));

  if (!bridgeConfig().pasteAfterFocus) {
    return { pasted: false, reason: t("ui.auto_paste_disabled") };
  }

  try {
    await simulatePasteShortcut();
    return { pasted: true };
  } catch (error) {
    return { pasted: false, reason: t("ui.paste_failed", { error: error.message }) };
  }
}

async function pollTasks() {
  while (!stopped) {
    if (activeTask) {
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
      let pasteResult;
      try {
        pasteResult = await focusAndPasteTask(task);
      } catch (error) {
        pasteResult = { pasted: false, reason: t("ui.focus_failed", { error: error.message }) };
      }
      const action = t("ui.mark_running_action");
      const pasteMessage = pasteResult.pasted
        ? t("ui.pasted_ok")
        : t("ui.pasted_to_clipboard", { reason: pasteResult.reason, shortcut: pasteShortcut });
      vscode.window.showInformationMessage(
        t("ui.task_ready_notice", { agent_name: task.agent_name, paste_message: pasteMessage }),
        action,
      ).then(async (choice) => {
        if (choice === action && activeTask?.task_id === task.task_id) {
          try {
            await reportTaskStatus(task, "running");
            vscode.window.showInformationMessage(t("ui.marked_running"));
          } catch (error) {
            vscode.window.showErrorMessage(t("ui.status_update_failed", { error: error.message }));
          }
        }
      });
    } catch (error) {
      if (!stopped) {
        console.warn(t("logs.polling"), error.message);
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
      vscode.window.showWarningMessage(t("ui.no_active_task_from_mcp"));
      return;
    }
    const task = activeTask;
    const resultText = await vscode.env.clipboard.readText();
    if (activeTask?.task_id !== task.task_id) return;
    if (!resultText.trim()) {
      vscode.window.showWarningMessage(t("ui.clipboard_empty"));
      return;
    }
    try {
      await fetchJson("/task-result", {
        method: "POST",
        body: JSON.stringify({ task_id: task.task_id, client_id: clientId, result: resultText }),
        signal: AbortSignal.timeout(10000),
      });
      if (activeTask?.task_id === task.task_id) activeTask = null;
      vscode.window.showInformationMessage(t("ui.result_sent"));
    } catch (error) {
      if (error.status === 404 || error.status === 409) {
        if (activeTask?.task_id === task.task_id) activeTask = null;
        vscode.window.showErrorMessage(t("ui.result_rejected", { error: error.message }));
      } else {
        vscode.window.showErrorMessage(t("ui.result_send_failed", { error: error.message }));
      }
    }
  });

  const markRunning = vscode.commands.registerCommand("mcpBridge.markRunning", async () => {
    if (!activeTask) {
      vscode.window.showWarningMessage(t("ui.no_active_task"));
      return;
    }
    try {
      await reportTaskStatus(activeTask, "running");
      vscode.window.showInformationMessage(t("ui.marked_running"));
    } catch (error) {
      vscode.window.showErrorMessage(t("ui.status_update_failed", { error: error.message }));
    }
  });

  const pastePrompt = vscode.commands.registerCommand("mcpBridge.focusAndPastePrompt", async () => {
    if (!activeTask) {
      vscode.window.showWarningMessage(t("ui.no_active_task_for_paste"));
      return;
    }
    await vscode.env.clipboard.writeText(activeTask.prompt);
    try {
      const result = await focusAndPasteTask(activeTask);
      vscode.window.showInformationMessage(result.pasted
        ? t("ui.prompt_pasted")
        : t("ui.prompt_copied_manual", { reason: result.reason, shortcut: pasteShortcut }));
    } catch (error) {
      vscode.window.showErrorMessage(t("ui.focus_failed_clipboard_kept", { error: error.message }));
    }
  });

  const showClient = vscode.commands.registerCommand("mcpBridge.showClientId", async () => {
    await vscode.env.clipboard.writeText(clientId);
    vscode.window.showInformationMessage(t("ui.client_id_copied", { client_id: clientId }));
  });

  context.subscriptions.push(sendResult, markRunning, pastePrompt, showClient, {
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