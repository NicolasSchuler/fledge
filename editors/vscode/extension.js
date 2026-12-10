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

let client;
// Starts and stops run one after the other, also when settings change in quick succession.
let queue = Promise.resolve();

function createClient() {
  const settings = vscode.workspace.getConfiguration("fledge");
  const command = settings.get("server.command") || "fledge";
  const args = settings.get("server.args") || ["lsp"];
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
  const starting = createClient();
  try {
    await starting.start();
    client = starting;
  } catch (error) {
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
    await running.stop();
  }
}

function restart() {
  // A stop that fails must not keep the server from starting again.
  queue = queue.then(stop).catch(() => undefined).then(start);
  return queue;
}

function activate(context) {
  context.subscriptions.push(
    vscode.commands.registerCommand("fledge.restartServer", restart),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("fledge")) {
        restart();
      }
    }),
  );
  return restart();
}

function deactivate() {
  queue = queue.then(stop).catch(() => undefined);
  return queue;
}

module.exports = { activate, deactivate };
