/**
 * A tiny HTTP router on Node's built-in http module (no web framework to install).
 * Supports what this app needs: JSON bodies, path parameters, query strings, async handlers
 * and one central error handler.
 */
import http from "node:http";

export interface Req {
  method: string;
  path: string;
  query: Record<string, string>;
  params: Record<string, string>;
  body: unknown;
}
export class Res {
  statusCode = 200;
  private contentType = "application/json; charset=utf-8";
  private readonly raw: http.ServerResponse;
  constructor(raw: http.ServerResponse) { this.raw = raw; }
  status(code: number): this { this.statusCode = code; return this; }
  type(kind: "html" | "json"): this { this.contentType = kind === "html" ? "text/html; charset=utf-8" : "application/json; charset=utf-8"; return this; }
  json(data: unknown): void { this.contentType = "application/json; charset=utf-8"; this.send(JSON.stringify(data)); }
  send(text: string): void {
    this.raw.writeHead(this.statusCode, { "content-type": this.contentType, "x-content-type-options": "nosniff", "cache-control": "no-store" });
    this.raw.end(text);
  }
}
type Handler = (req: Req, res: Res) => void | Promise<void>;
type ErrorHandler = (err: unknown, res: Res) => void;

const MAX_BODY = 200_000;

function readBody(req: http.IncomingMessage): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    req.on("data", (c: Buffer) => {
      size += c.length;
      if (size > MAX_BODY) { reject(new BodyError("request body too large")); req.destroy(); return; }
      chunks.push(c);
    });
    req.on("end", () => {
      const text = Buffer.concat(chunks).toString("utf-8");
      if (!text.trim()) { resolve(undefined); return; }
      try { resolve(JSON.parse(text)); } catch { reject(new BodyError("request body is not valid JSON")); }
    });
    req.on("error", reject);
  });
}

export class BodyError extends Error {
  constructor(message: string) { super(message); this.name = "BodyError"; }
}

export class App {
  private routes: { method: string; re: RegExp; keys: string[]; handler: Handler }[] = [];
  private onErr: ErrorHandler = (err, res) => { res.status(500).json({ error: err instanceof Error ? err.message : "server error" }); };

  private add(method: string, pattern: string, handler: Handler): void {
    const keys: string[] = [];
    const re = new RegExp("^" + pattern.replace(/:([A-Za-z]+)/g, (_m, k: string) => { keys.push(k); return "([^/]+)"; }) + "/?$");
    this.routes.push({ method, re, keys, handler });
  }
  get(pattern: string, h: Handler): void { this.add("GET", pattern, h); }
  post(pattern: string, h: Handler): void { this.add("POST", pattern, h); }
  onError(h: ErrorHandler): void { this.onErr = h; }

  listen(port: number, host: string, cb?: () => void): http.Server {
    const server = http.createServer((rawReq, rawRes) => { void this.handle(rawReq, rawRes); });
    server.listen(port, host, cb);
    return server;
  }

  private async handle(rawReq: http.IncomingMessage, rawRes: http.ServerResponse): Promise<void> {
    const res = new Res(rawRes);
    try {
      const url = new URL(rawReq.url ?? "/", "http://localhost");
      const method = (rawReq.method ?? "GET").toUpperCase();
      const path = url.pathname;
      const matches = this.routes.filter((r) => r.re.test(path));
      const route = matches.find((r) => r.method === method);
      if (!route) {
        if (matches.length) res.status(405).json({ error: "method not allowed" }); else res.status(404).json({ error: "not found" });
        return;
      }
      const m = route.re.exec(path) as RegExpExecArray;
      const params: Record<string, string> = {};
      route.keys.forEach((k, i) => { params[k] = decodeURIComponent(m[i + 1] ?? ""); });
      const body = method === "POST" ? await readBody(rawReq) : undefined;
      await route.handler({ method, path, query: Object.fromEntries(url.searchParams), params, body }, res);
    } catch (err) {
      if (err instanceof BodyError) res.status(400).json({ error: err.message });
      else this.onErr(err, res);
    }
  }
}
