import { fork, type ChildProcess } from "node:child_process";
import { fileURLToPath } from "node:url";
import type {
  CallToolResult,
  ContentBlock,
} from "@modelcontextprotocol/sdk/types.js";
import { Execution } from "./execution.js";
import { NativeClient } from "./native.js";
import {
  CuaError,
  DEFAULT_TIMEOUT_MS,
  MAX_CODE_BYTES,
  MAX_TIMEOUT_MS,
  errorResult,
  type RuntimeContext,
  type SupervisorMessage,
  type WorkerEvent,
} from "./protocol.js";

type NativeEvent = Extract<WorkerEvent, { type: "native" }>;
type DoneEvent = Extract<WorkerEvent, { type: "done" }>;

/** A validated `js` call. */
interface Call {
  code: string;
  timeout: number;
  context: RuntimeContext;
  signal: AbortSignal | undefined;
  /** Shown before the code's output. */
  notice: string;
}

/** Failures that leave the worker's state unknown: it restarts. */
const RESTARTING_ERRORS = new Set([
  "TIMEOUT",
  "CANCELLED",
  "OUTPUT_LIMIT",
  "WORKER_CLOSED",
]);
const RESTARTED_DESKTOP =
  "[The desktop restarted since the previous call: its windows are new, so bind apps again with cua.getApp(...). Variables and functions are kept.]\n";

function invalid(message: string): CuaError {
  return new CuaError("INVALID_ARGUMENT", message);
}

/** The code and timeout of a `js` call, or why they are invalid. */
function parseCode(
  args: Record<string, unknown>,
): { code: string; timeout: number } | CuaError {
  const code = args["code"];
  const timeout = args["timeout_ms"] ?? DEFAULT_TIMEOUT_MS;
  if (typeof code !== "string" || !code.trim())
    return invalid("js expects non-empty JavaScript source");
  if (Buffer.byteLength(code) > MAX_CODE_BYTES)
    return invalid("code exceeds 64 KiB");
  if (
    typeof timeout !== "number" ||
    !Number.isSafeInteger(timeout) ||
    timeout < 1 ||
    timeout > MAX_TIMEOUT_MS
  )
    return invalid("timeout_ms must be a positive execution timeout");
  return { code, timeout };
}

function timeoutError(): CuaError {
  return new CuaError(
    "TIMEOUT",
    "JavaScript timed out; state was reset and effects may already have occurred",
    "unknown",
  );
}

/** How a finished call failed: the worker says whether V8 timed it out. */
function doneError(event: DoneEvent): CuaError | undefined {
  if (event.timedOut) return timeoutError();
  if (!event.error) return undefined;
  return new CuaError(
    "JAVASCRIPT_ERROR",
    event.error.slice(0, 2000),
    "possible",
  );
}

/** Supervise one chat session's persistent worker without executing model code here. */
export class Supervisor {
  private worker: ChildProcess | undefined;
  private native: NativeClient | undefined;
  private active: Execution | undefined;
  /** A call is past its checks but not yet running (the driver may be restarting). */
  private starting = false;
  private ended = false;
  private finishing: Promise<void> | undefined;
  private context: RuntimeContext | undefined;
  private readonly endedTurns = new Set<string>();

  /** Why a context cannot run here, if it cannot. */
  private contextError(context: RuntimeContext): CuaError | undefined {
    if (!context.session_id || !context.turn_id)
      return new CuaError(
        "INVALID_CONTEXT",
        "A backend session and turn identity are required",
      );
    // A runtime belongs to one chat session; its turns may change.
    if (this.context && this.context.session_id !== context.session_id)
      return new CuaError(
        "INVALID_CONTEXT",
        "A runtime cannot change its owning session",
      );
    return undefined;
  }

  bindContext(context: RuntimeContext): void {
    const error = this.contextError(context);
    if (error) throw error;
    this.context ??= context;
  }

  /** End or interrupt a turn: running code stops, JS state stays for later turns. */
  async endTurn(turnId: string, reason: string): Promise<void> {
    if (reason === "Stop" && turnId) {
      this.endedTurns.add(turnId);
      const oldest = this.endedTurns.values().next();
      if (this.endedTurns.size > 256 && !oldest.done)
        this.endedTurns.delete(oldest.value);
    }
    const active = this.active;
    if (active && (reason !== "Stop" || active.context.turn_id === turnId)) {
      active.finish(
        new CuaError(
          "CANCELLED",
          "JavaScript was cancelled because the turn ended; state was reset and effects may already have occurred",
          "unknown",
        ),
      );
    }
    await this.finishing;
  }

  private startWorker(): ChildProcess {
    if (this.worker) return this.worker;
    const worker = fork(
      fileURLToPath(new URL("./worker.js", import.meta.url)),
      [],
      {
        stdio: ["ignore", "pipe", "pipe", "ipc"],
        serialization: "advanced",
        execArgv: ["--max-old-space-size=256"],
        env: { PATH: "/usr/bin:/bin", HOME: process.env["HOME"] },
      },
    );
    this.worker = worker;
    for (const output of [worker.stdout, worker.stderr])
      output?.on("data", (data: Buffer) => {
        if (this.active)
          this.content(this.active, {
            type: "text",
            text: data.toString("utf8"),
          });
      });
    worker.on("message", (event: WorkerEvent) => {
      this.event(event);
    });
    worker.on("error", () => {
      this.active?.finish(
        new CuaError(
          "WORKER_UNAVAILABLE",
          "Could not start the JavaScript worker",
        ),
      );
    });
    worker.on("exit", () => {
      if (this.worker !== worker) return;
      this.worker = undefined;
      this.active?.finish(
        new CuaError("WORKER_CLOSED", "JavaScript state was reset", "unknown"),
      );
    });
    return worker;
  }

  private content(
    active: Execution,
    content: ContentBlock,
    name?: string,
  ): void {
    if (this.active === active) active.add(content, name);
  }

  private event(event: WorkerEvent): void {
    const active = this.active;
    if (!active || event.id !== active.id) return;
    if (event.type === "content")
      this.content(active, event.content, event.name);
    else if (event.type === "done") active.finish(doneError(event));
    else this.forward(active, event);
  }

  /** Forward a driver request of the running code, opening the driver's execution first. */
  private forward(active: Execution, event: NativeEvent): void {
    const native = (this.native ??= new NativeClient(active.context));
    active.nativeBegin ??= native.request("begin", {
      executionId: active.id,
    });
    const operation = this.runNative(active, native, event);
    active.operations.add(operation);
    void operation.finally(() => active.operations.delete(operation));
  }

  private async runNative(
    active: Execution,
    native: NativeClient,
    event: NativeEvent,
  ): Promise<void> {
    const requestId = event.requestId;
    try {
      await active.nativeBegin;
      if (this.active !== active)
        throw new CuaError("EXECUTION_ENDED", "The JavaScript execution ended");
      const value = await native.request(event.request.op, event.request.args);
      this.reply(active, { type: "native_result", requestId, value });
    } catch (error) {
      this.reply(active, {
        type: "native_result",
        requestId,
        error:
          error instanceof Error ? error.message : "Native operation failed",
      });
    }
  }

  private reply(active: Execution, message: SupervisorMessage): void {
    if (this.active === active && this.worker?.connected)
      this.worker.send(message);
  }

  /** Why the runtime cannot take a call now, if it cannot. */
  private stateError(context: RuntimeContext): CuaError | undefined {
    if (this.ended) return new CuaError("TURN_ENDED", "This runtime has ended");
    if (this.endedTurns.has(context.turn_id))
      return new CuaError(
        "TURN_ENDED",
        "This runtime cannot resume an ended turn",
      );
    if (this.active || this.finishing || this.starting)
      return new CuaError("BUSY", "Another JavaScript execution is active");
    return undefined;
  }

  /**
   * A restarted display or runner closes every window: only the desktop
   * driver restarts. Variables and helper functions stay; app bindings report
   * that they must be bound again. Input ownership changes (another agent
   * typed in between) keep everything.
   */
  private async restartNotice(context: RuntimeContext): Promise<string> {
    if (
      !this.context ||
      !this.worker ||
      (this.context.generation === context.generation &&
        this.context.epoch === context.epoch)
    )
      return "";
    await this.native?.close();
    this.native = undefined;
    return RESTARTED_DESKTOP;
  }

  async execute(
    args: Record<string, unknown>,
    context: RuntimeContext,
    signal?: AbortSignal,
  ): Promise<CallToolResult> {
    const state = this.stateError(context);
    if (state) return errorResult(state);
    const parsed = parseCode(args);
    if (parsed instanceof CuaError) return errorResult(parsed);
    const contextError = this.contextError(context);
    if (contextError) return errorResult(contextError);
    // Calls arriving together (parallel tool calls) are checked in one tick:
    // the second must see this one before it awaits anything.
    this.starting = true;
    let notice: string;
    try {
      notice = await this.restartNotice(context);
    } finally {
      this.starting = false;
    }
    this.context = context;
    const worker = this.startWorker();
    return await this.run(worker, { ...parsed, context, signal, notice });
  }

  private run(worker: ChildProcess, call: Call): Promise<CallToolResult> {
    const startedAt = performance.now();
    return new Promise<CallToolResult>((resolve) => {
      let settled = false;
      const active = new Execution(call.context, (error) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        call.signal?.removeEventListener("abort", cancel);
        this.active = undefined; // Fence late CUA callbacks before any await.
        this.finishing = this.settle(active, error, startedAt)
          .then(resolve, () => {
            resolve(
              errorResult(
                new CuaError(
                  "CLEANUP_UNCONFIRMED",
                  "Runtime cleanup failed",
                  "unknown",
                ),
              ),
            );
          })
          .finally(() => {
            this.finishing = undefined;
          });
      });
      const cancel = () => {
        active.finish(
          new CuaError(
            "CANCELLED",
            "JavaScript was cancelled; state was reset and effects may already have occurred",
            "unknown",
          ),
        );
      };
      const timer = setTimeout(() => {
        active.finish(timeoutError());
      }, call.timeout);
      this.active = active;
      if (call.notice)
        this.content(active, { type: "text", text: call.notice }, "cua.notice");
      if (call.signal?.aborted) {
        cancel();
        return;
      }
      call.signal?.addEventListener("abort", cancel, { once: true });
      worker.send({
        type: "execute",
        id: active.id,
        code: call.code,
        timeout: call.timeout,
        context: call.context,
      } satisfies SupervisorMessage);
    });
  }

  /** Clean up after a call and build its result. */
  private async settle(
    active: Execution,
    error: Error | undefined,
    startedAt: number,
  ): Promise<CallToolResult> {
    if (
      error instanceof CuaError &&
      (RESTARTING_ERRORS.has(error.code) || active.operations.size > 0)
    ) {
      await this.stopWorker();
      await this.native?.close();
      this.native = undefined;
    }
    await Promise.allSettled([...active.operations]);
    const cleanup = await this.endNativeInput(active);
    return active.result(error ?? cleanup, startedAt);
  }

  /** Release the driver's input for the call; a failure is reported, not thrown. */
  private async endNativeInput(
    active: Execution,
  ): Promise<CuaError | undefined> {
    if (!active.nativeBegin) return undefined;
    try {
      await this.native?.request("end");
      return undefined;
    } catch {
      return new CuaError(
        "CLEANUP_UNCONFIRMED",
        "Could not confirm desktop input cleanup",
        "unknown",
      );
    }
  }

  private async stopWorker(): Promise<void> {
    const worker = this.worker;
    this.worker = undefined;
    if (worker?.exitCode !== null || worker.signalCode !== null) return;
    await new Promise<void>((resolve) => {
      worker.once("exit", () => {
        resolve();
      });
      worker.kill("SIGKILL");
    });
  }

  async reset(): Promise<void> {
    this.active?.finish(
      new CuaError("CANCELLED", "JavaScript state was reset", "unknown"),
    );
    await this.finishing;
    await this.stopWorker();
    await this.native?.close();
    this.native = undefined;
  }

  async end(): Promise<void> {
    this.ended = true;
    await this.reset();
  }
}
