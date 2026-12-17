import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { DesktopRuntimeCommand } from "../../src/types/desktop";

const MAX_BODY_BYTES = 8 * 1024;
const MAX_TEXT_LENGTH = 2000;
const MAX_ADDRESS_LENGTH = 256;
const LOOPBACK_ADDRESSES = new Set(["127.0.0.1", "::1", "::ffff:127.0.0.1"]);
const TEXT_PATH = "/dev/input/text";
const CONNECT_PATH = "/dev/input/connect";
const HEALTH_PATH = "/dev/input/health";

export interface DevInputApiOptions {
  port: number;
  sendCommand: (command: DesktopRuntimeCommand) => void;
}

export interface DevInputApiHandle {
  close: () => Promise<void>;
}

function respondJson(response: ServerResponse, status: number, payload: unknown): void {
  const body = JSON.stringify(payload);
  response.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
    "Cache-Control": "no-store",
  });
  response.end(body);
}

function isLoopbackRequest(request: IncomingMessage): boolean {
  const remoteAddress = request.socket.remoteAddress ?? "";
  return LOOPBACK_ADDRESSES.has(remoteAddress);
}

async function readJsonBody(request: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    size += buffer.length;
    if (size > MAX_BODY_BYTES) {
      throw new Error("body_too_large");
    }
    chunks.push(buffer);
  }
  const raw = Buffer.concat(chunks).toString("utf8");
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("invalid_json");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error("invalid_json");
  }
  return parsed as Record<string, unknown>;
}

function isValidAdapterAddress(address: string): boolean {
  // host:port 或 ws(s)://host:port；仅接受常见主机字符，避免把奇怪输入透传给客户端。
  return /^(?:wss?:\/\/)?[A-Za-z0-9._\-[\]:]+(?::\d{1,5})?$/.test(address);
}

async function handleRequest(
  request: IncomingMessage,
  response: ServerResponse,
  options: DevInputApiOptions,
): Promise<void> {
  if (!isLoopbackRequest(request)) {
    respondJson(response, 403, { ok: false, error: "loopback_only" });
    return;
  }
  // 浏览器页面的跨源请求带 Origin，直接拒绝，避免网页随意驱动桌宠输入。
  if (request.headers.origin) {
    respondJson(response, 403, { ok: false, error: "origin_not_allowed" });
    return;
  }
  const pathname = new URL(request.url ?? "/", "http://127.0.0.1").pathname;
  if (pathname === HEALTH_PATH) {
    if (request.method !== "GET") {
      respondJson(response, 405, { ok: false, error: "method_not_allowed" });
      return;
    }
    respondJson(response, 200, { ok: true, service: "ag99live-dev-input" });
    return;
  }
  if (pathname !== TEXT_PATH && pathname !== CONNECT_PATH) {
    respondJson(response, 404, { ok: false, error: "not_found" });
    return;
  }
  if (request.method !== "POST") {
    respondJson(response, 405, { ok: false, error: "method_not_allowed" });
    return;
  }

  let body: Record<string, unknown>;
  try {
    body = await readJsonBody(request);
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    respondJson(response, reason === "body_too_large" ? 413 : 400, {
      ok: false,
      error: reason,
    });
    return;
  }

  if (pathname === CONNECT_PATH) {
    const rawAddress = body.address;
    if (typeof rawAddress !== "string") {
      respondJson(response, 400, { ok: false, error: "address_required" });
      return;
    }
    const address = rawAddress.trim();
    if (!address) {
      respondJson(response, 400, { ok: false, error: "address_required" });
      return;
    }
    if (address.length > MAX_ADDRESS_LENGTH) {
      respondJson(response, 413, { ok: false, error: "address_too_long" });
      return;
    }
    if (!isValidAdapterAddress(address)) {
      respondJson(response, 400, { ok: false, error: "address_invalid" });
      return;
    }
    options.sendCommand({ type: "set_address", address });
    options.sendCommand({ type: "connect", address });
    console.info("[DevInputApi] requested adapter connect host=%s", address);
    respondJson(response, 200, { ok: true, address });
    return;
  }

  const rawText = body.text;
  if (typeof rawText !== "string") {
    respondJson(response, 400, { ok: false, error: "text_required" });
    return;
  }
  const message = rawText.trim();
  if (!message) {
    respondJson(response, 400, { ok: false, error: "text_empty" });
    return;
  }
  if (message.length > MAX_TEXT_LENGTH) {
    respondJson(response, 413, { ok: false, error: "text_too_long" });
    return;
  }
  options.sendCommand({ type: "send_text", text: message });
  console.info("[DevInputApi] queued text input length=%s", message.length);
  respondJson(response, 200, { ok: true, length: message.length });
}

/**
 * 开发期本机测试接口：把外部脚本提交的文本转成桌宠现有的 send_text 命令，
 * 或请求桌面客户端切换/重连适配器地址。
 *
 * 仅在开发构建启用，只监听 127.0.0.1，不触碰麦克风与播放控制。
 */
export function startDevInputApi(options: DevInputApiOptions): DevInputApiHandle {
  const server = createServer((request, response) => {
    handleRequest(request, response, options).catch((error: unknown) => {
      console.warn("[DevInputApi] request failed.", error);
      respondJson(response, 500, { ok: false, error: "internal_error" });
    });
  });

  server.on("error", (error) => {
    console.warn("[DevInputApi] server error.", error);
  });
  server.listen(options.port, "127.0.0.1", () => {
    console.info(
      "[DevInputApi] listening on http://127.0.0.1:%s (%s, %s)",
      options.port,
      TEXT_PATH,
      CONNECT_PATH,
    );
  });

  return {
    close: () => new Promise<void>((resolve) => {
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}
