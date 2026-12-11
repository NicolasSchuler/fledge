// Starts the Fledge language server (`fledge lsp`) for LaTeX and BibTeX files.
//
// The server does the work: it checks the paper when a file is opened or saved and
// publishes the findings, which the editor shows. This file only starts the server
// with the settings of the editor, and starts it again when those settings change.
"use strict";

const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

// The languages of the files the server checks.
const LANGUAGES = ["latex", "tex", "bibtex"];
// Saving one of these checks the paper again with the changed settings.
const SETTINGS_FILES = ["fledge.toml", ".fledge.toml"];
// Delay before restarting after a setting changes, so typing in the Settings UI does not
// spawn and fail a server on every keystroke.
const CONFIG_RESTART_DELAY_MS = 300;

let active = false;
let client;
let restartTimer;
// Starts and stops run one after the other, also when settings change in quick succession.
let queue = Promise.resolve();

function createClient() {
  const settings = vscode.workspace.getConfiguration("fledge");
  const rawCommand = settings.get("server.command");
  const trimmedCommand = typeof rawCommand === "string" ? rawCommand.trim() : "";
  const command = trimmedCommand || "fledge";
  const rawArgs = settings.get("server.args");
  const args =
    Array.isArray(rawArgs) && rawArgs.every((item) => typeof item === "string")
      ? rawArgs
      : ["lsp"];
  return new LanguageClient(
    "fledge",
    "Fledge",
    { command, args },
    {
      documentSelector: [
        ...LANGUAGES.map((language) => ({ scheme: "file", language })),
        ...SETTINGS_FILES.map((name) => ({ scheme: "file", pattern: `**/${name}` })),
      ],
      // The two options of the server; it reads them once, when it starts.
      initializationOptions: {
        presets: settings.get("presets") || [],
        suggest: settings.get("suggest") === true,
      },
    },
  );
}

async function start() {
  if (!active) {
    return;
  }
  let starting;
  try {
    starting = createClient();
    await starting.start();
    if (!active) {
      try {
        await starting.stop();
      } finally {
        await starting.dispose();
      }
      return;
    }
    client = starting;
  } catch (error) {
    if (starting) {
      try {
        await starting.dispose();
      } catch {
        // Ignore cleanup errors after a failed startup.
      }
    }
    if (!active) {
      return;
    }
    const reason = error instanceof Error ? error.message : String(error);
    vscode.window.showErrorMessage(
      `Fledge could not start its language server: ${reason} ` +
        "Check that Fledge is installed with its 'lsp' extra and that the setting " +
        "fledge.server.command names the fledge command.",
    );
  }
}

async function stop() {
  const running = client;
  client = undefined;
  if (running) {
    try {
      await running.stop();
    } finally {
      await running.dispose();
    }
  }
}

function clearScheduledRestart() {
  if (restartTimer !== undefined) {
    clearTimeout(restartTimer);
    restartTimer = undefined;
  }
}

function restart() {
  clearScheduledRestart();
  if (!active) {
    return queue;
  }
  // A stop that fails must not keep the server from starting again.
  queue = queue.then(stop).catch(() => undefined).then(start);
  return queue;
}

function scheduleRestart() {
  clearScheduledRestart();
  if (!active) {
    return;
  }
  restartTimer = setTimeout(() => {
    restartTimer = undefined;
    restart();
  }, CONFIG_RESTART_DELAY_MS);
}

function activate(context) {
  active = true;
  context.subscriptions.push(
    vscode.commands.registerCommand("fledge.restartServer", restart),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("fledge")) {
        scheduleRestart();
      }
    }),
  );
  return restart();
}

function deactivate() {
  active = false;
  clearScheduledRestart();
  queue = queue.then(stop).catch(() => undefined);
  return queue;
}

module.exports = { activate, deactivate };
