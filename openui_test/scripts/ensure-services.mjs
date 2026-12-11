// Runs before `npm run dev` (the "predev" script). The app needs three servers:
// this Next.js frontend, the FastAPI backend (:8000) and the Better Auth login
// service (:4000). Starting only the frontend makes sign-in fail, so this starts
// whichever of the other two is not running yet. They keep running in the
// background after `npm run dev` stops; their output goes to logs/*.log.

import { spawn } from "node:child_process";
import { existsSync, mkdirSync, openSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..", "..");
const logs = path.join(root, "logs");

function portOpen(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: "127.0.0.1", port });
    socket.setTimeout(1000);
    socket.once("connect", () => { socket.destroy(); resolve(true); });
    socket.once("timeout", () => { socket.destroy(); resolve(false); });
    socket.once("error", () => resolve(false));
  });
}

async function waitFor(port, seconds) {
  for (let i = 0; i < seconds; i += 1) {
    if (await portOpen(port)) return true;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  return false;
}

function startDetached(name, command, args, cwd) {
  mkdirSync(logs, { recursive: true });
  const log = openSync(path.join(logs, `${name}.log`), "a");
  const child = spawn(command, args, { cwd, detached: true, windowsHide: true, stdio: ["ignore", log, log] });
  child.unref();
}

async function ensure({ name, port, command, args, cwd, wait }) {
  if (await portOpen(port)) {
    console.log(`  ${name.padEnd(8)} ok       :${port}`);
    return;
  }
  console.log(`  ${name.padEnd(8)} starting :${port}  (log: logs/${name}.log)`);
  startDetached(name, command, args, cwd);
  if (!(await waitFor(port, wait))) {
    console.warn(`  ${name.padEnd(8)} did not start on :${port}. See logs/${name}.log`);
  }
}

console.log("Checking the servers the app needs...");

if (!(await portOpen(27017))) {
  console.warn("  mongodb  NOT running on :27017. Start it (scripts/start-mongodb.ps1); sign-in and data need it.");
} else {
  console.log("  mongodb  ok       :27017");
}

const venvPython = path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const authDir = path.join(root, "auth-service");

await Promise.all([
  existsSync(path.join(authDir, ".env"))
    ? ensure({ name: "auth", port: 4000, command: process.execPath, args: ["--env-file=.env", "src/server.js"], cwd: authDir, wait: 40 })
    : Promise.resolve(console.warn("  auth     auth-service/.env is missing: run start-fresh.ps1 once to create it.")),
  ensure({
    name: "backend",
    port: 8000,
    command: existsSync(venvPython) ? venvPython : "python",
    args: ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
    cwd: root,
    wait: 60,
  }),
]);
