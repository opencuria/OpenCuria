import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { fileURLToPath } from "node:url";
import {
  CuaError,
  MAX_RESULT_BYTES,
  isRecord,
  type NativeArgs,
  type NativeReply,
  type RuntimeContext,
} from "./protocol.js";

interface PendingRequest {
  resolve: (value: NativeReply) => void;
  reject: (error: Error) => void;
}

function driverEnvironment(context: RuntimeContext): NodeJS.ProcessEnv {
  const env = process.env;
  return {
    PATH: "/usr/bin:/bin",
    HOME: env["HOME"],
    DISPLAY: context.display ?? env["DISPLAY"],
    XAUTHORITY: context.xauthority ?? env["XAUTHORITY"],
    DBUS_SESSION_BUS_ADDRESS:
      context.dbus_session_bus_address ?? env["DBUS_SESSION_BUS_ADDRESS"],
    OPENCURIA_CUA_GENERATION: String(context.generation ?? 0),
    OPENCURIA_CUA_MAX_DIMENSION: String(
      context.screenshot_max_dimension ?? 2400,
    ),
  };
}

function protocolError(): CuaError {
  return new CuaError(
    "NATIVE_PROTOCOL_ERROR",
    "Invalid native response",
    "unknown",
  );
}

/** One bounded JSON-lines connection to the workspace's Linux driver. */
export class NativeClient {
  private process: ChildProcessWithoutNullStreams | undefined;
  private counter = 0;
  private tail = "";
  private closed = false;
  private readonly pending = new Map<number, PendingRequest>();

  constructor(private readonly context: RuntimeContext) {}

  private start(): ChildProcessWithoutNullStreams {
    if (this.process) return this.process;
    // -B: the installed runtime is verified byte for byte and must stay free of __pycache__.
    const child = spawn(
      "/usr/bin/python3",
      ["-B", fileURLToPath(new URL("./linux.py", import.meta.url))],
      { env: driverEnvironment(this.context), stdio: ["pipe", "pipe", "pipe"] },
    );
    this.process = child;
    // A write to a driver that died unnoticed fails with EPIPE; its "exit" fails the request.
    child.stdin.on("error", () => undefined);
    child.stderr.resume(); // Native errors are returned as bounded protocol errors.
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      this.receive(child, chunk);
    });
    child.on("error", () => {
      this.fail(
        new CuaError(
          "DRIVER_UNAVAILABLE",
          "Could not start the Linux desktop driver",
        ),
      );
    });
    child.on("exit", () => {
      this.fail(
        new CuaError(
          "DRIVER_CLOSED",
          "Linux desktop driver disconnected",
          "unknown",
        ),
      );
      this.process = undefined;
    });
    return child;
  }

  private receive(child: ChildProcessWithoutNullStreams, chunk: string): void {
    this.tail += chunk;
    if (Buffer.byteLength(this.tail) > MAX_RESULT_BYTES) {
      this.fail(
        new CuaError(
          "OUTPUT_LIMIT",
          "Native response exceeded its byte limit",
          "unknown",
        ),
      );
      child.kill();
      return;
    }
    let end: number;
    while ((end = this.tail.indexOf("\n")) !== -1) {
      const line = this.tail.slice(0, end);
      this.tail = this.tail.slice(end + 1);
      try {
        this.settle(line);
      } catch {
        this.fail(protocolError());
        child.kill();
      }
    }
  }

  /** Settle the request one reply line answers; throws on an invalid line. */
  private settle(line: string): void {
    const reply: unknown = JSON.parse(line);
    if (!isRecord(reply)) throw protocolError();
    const id = reply["id"];
    if (typeof id !== "number") return;
    const entry = this.pending.get(id);
    if (!entry) return;
    const output = reply["output"];
    if (reply["ok"]) {
      // Still pending: the protocol failure rejects this request with the others.
      if (!isRecord(output)) throw protocolError();
      this.pending.delete(id);
      entry.resolve(output);
      return;
    }
    this.pending.delete(id);
    const code = reply["code"];
    const effectStatus = reply["effect_status"];
    entry.reject(
      new CuaError(
        typeof code === "string" ? code : "NATIVE_ERROR",
        String(reply["error"]).slice(0, 2000),
        typeof effectStatus === "string" ? effectStatus : "unknown",
      ),
    );
  }

  private fail(error: Error): void {
    for (const entry of this.pending.values()) entry.reject(error);
    this.pending.clear();
  }

  async request(op: string, args: NativeArgs = {}): Promise<NativeReply> {
    if (this.closed)
      throw new CuaError("DRIVER_CLOSED", "Native driver has ended");
    const child = this.start();
    const id = ++this.counter;
    const result = new Promise<NativeReply>((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
    });
    child.stdin.write(JSON.stringify({ id, op, args }) + "\n");
    return await result;
  }

  async close(): Promise<void> {
    this.closed = true;
    const child = this.process;
    if (!child) return;
    this.process = undefined;
    child.stdin.end();
    await new Promise<void>((resolve) => {
      const kill = setTimeout(() => child.kill("SIGKILL"), 2000);
      child.once("exit", () => {
        clearTimeout(kill);
        resolve();
      });
      child.kill("SIGTERM");
    });
    this.fail(
      new CuaError(
        "DRIVER_CLOSED",
        "Linux desktop driver was closed",
        "unknown",
      ),
    );
  }
}
