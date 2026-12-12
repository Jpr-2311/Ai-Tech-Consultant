import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));

/** Minimal .env reader (KEY=value lines, # comments, optional quotes). Values in the file win over stray OS variables, as in Task 1. */
export function loadDotEnv(file: string, env: NodeJS.ProcessEnv = process.env): void {
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, "utf-8").split(/\r?\n/)) {
    const m = /^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/.exec(line);
    if (!m || line.trimStart().startsWith("#")) continue;
    let v = m[2] ?? "";
    if (/^(['"]).*\1$/.test(v)) v = v.slice(1, -1);
    else v = v.replace(/\s+#.*$/, "");
    if (v !== "") env[m[1] as string] = v;
  }
}

/** Reads ../.env (repo root) so one file configures all three tasks. Real env vars lose to it, as in Task 1. */
export function loadConfig(env: NodeJS.ProcessEnv = process.env) {
  loadDotEnv(path.resolve(here, "../../.env"), env);
  const num = (v: string | undefined, d: number) => (v && Number.isFinite(Number(v)) ? Number(v) : d);
  return {
    kbUrl: env["KB_URL"] ?? "http://localhost:8000",
    kbApiKey: env["KB_API_KEY"] || undefined,
    provider: (env["INBOX_LLM_PROVIDER"] ?? env["LLM_PROVIDER"] ?? "gemini") as "gemini" | "claude" | "nvidia",
    geminiModel: env["GEMINI_MODEL"] ?? "gemini-3.5-flash-lite",
    claudeModel: env["CLAUDE_MODEL"] ?? "claude-haiku-5-5",
    nvidiaModel: env["NVIDIA_MODEL"] ?? "nvidia/nemotron-3.5-lightning-30b-a3b",
    dbPath: env["INBOX_DB_PATH"] ?? "data/inbox.sqlite",
    port: num(env["INBOX_PORT"], 3000),
    autoSendThreshold: num(env["AUTO_SEND_THRESHOLD"], 20),
  };
}
export type Config = ReturnType<typeof loadConfig>;
