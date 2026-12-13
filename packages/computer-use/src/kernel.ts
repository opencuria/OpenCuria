/**
 * The JavaScript kernel of one chat session, hosted by the worker process
 * (worker.ts): it runs one `js` call at a time through the inspector in REPL
 * mode, sends the call's output and driver requests to the supervisor and
 * reports how the call ended.
 */
import { AsyncLocalStorage } from "node:async_hooks";
import type inspector from "node:inspector";
import { format, inspect } from "node:util";
import type { ContentBlock } from "@modelcontextprotocol/sdk/types.js";
import { createCua } from "./api.js";
import { imageContent, readWorkspaceFile } from "./nodeRepl.js";
import {
  isRecord,
  type NativeArgs,
  type NativeReply,
  type SupervisorMessage,
  type WorkerEvent,
  type WorkerRequest,
} from "./protocol.js";

type ExceptionDetails = inspector.Runtime.ExceptionDetails;
type NativeResult = Extract<SupervisorMessage, { type: "native_result" }>;

/** The inspector calls the kernel makes (node:inspector's Session). */
interface Inspector {
  post(
    method: string,
    params?: object,
    callback?: (error: Error | null, result?: object) => void,
  ): void;
}

/** The IPC channel to the supervisor (the worker's process). */
interface Channel {
  readonly connected: boolean;
  send?: ((event: WorkerEvent) => unknown) | undefined;
}

interface PendingRequest {
  resolve: (value: NativeReply) => void;
  reject: (error: Error) => void;
}

/** The position of an unexpected token, as the reference runtime reports it. */
function syntaxPosition(details: ExceptionDetails, message: string): string {
  const token = /^Unexpected token '(.*)'$/.exec(message)?.[1];
  if (token === undefined) return message;
  const line = String(details.lineNumber + 1);
  const column = details.columnNumber;
  return `[${line}:${String(column)}-${line}:${String(column + token.length)}]: Unexpected token: '${token}'`;
}

function exceptionMessage(details: ExceptionDetails): string {
  const description = details.exception?.description ?? details.text;
  const message = (description.split("\n    at ")[0] ?? "").replace(
    /^(?:Uncaught )?(?:\w*Error): /,
    "",
  );
  if (details.exception?.className !== "SyntaxError") return message;
  return `${syntaxPosition(details, message)} — nothing from this call ran, so none of its declarations exist. Fix the syntax and resend the whole call.`;
}

function isExceptionDetails(value: unknown): value is ExceptionDetails {
  return (
    isRecord(value) &&
    typeof value["text"] === "string" &&
    typeof value["lineNumber"] === "number" &&
    typeof value["columnNumber"] === "number"
  );
}

/**
 * Why an evaluation failed: its exception, else the inspector's error. V8
 * ends an evaluation past its timeout with a bare inspector error ("Internal
 * error"); the done event tells the supervisor that it timed out.
 */
function failureOf(
  error: Error | null,
  result: object | undefined,
  timedOut: boolean,
): string | undefined {
  const details = isRecord(result) ? result["exceptionDetails"] : undefined;
  if (isExceptionDetails(details)) return exceptionMessage(details);
  return error && timedOut ? "JavaScript execution timed out" : error?.message;
}

/**
 * How much earlier than its timeout by `performance.now()` V8 may end an
 * evaluation: Node runs V8's timeout task on a libuv timer of whole
 * milliseconds against the loop's cached clock, which ended `while (true) {}`
 * with a 100 ms timeout after 99.4 ms in about 1 of 100 runs on a busy host.
 */
const TIMER_SLACK_MS = 5;

/** Runs the session's `js` calls and keeps their state between calls. */
export class Kernel {
  /** What agent code sees as globals: the CUA API, nodeRepl and console. */
  readonly globals;
  private readonly inspector: Inspector;
  private readonly channel: Channel;
  private current: WorkerRequest | undefined;
  private readonly execution = new AsyncLocalStorage<string>();
  private requestId = 0;
  private readonly pending = new Map<number, PendingRequest>();
  private pendingConsoleNewline = false;

  constructor(inspector: Inspector, channel: Channel) {
    this.inspector = inspector;
    this.channel = channel;
    this.globals = this.createGlobals();
  }

  /** A message of the supervisor: a driver answer, or a call to run when idle. */
  receive(message: SupervisorMessage): void {
    if (message.type === "native_result") this.answer(message);
    else if (!this.current) this.run(message);
  }

  /**
   * A promise the agent's code leaves rejected (an unawaited call that fails)
   * is reported on the running call's output, as Node's REPL reports it; it
   * does not end the worker, so the session's state stays. Between calls there
   * is no output to report it on.
   */
  reportRejection(reason: unknown): void {
    if (!this.current) return;
    const prefix = this.pendingConsoleNewline ? "\n" : "";
    this.pendingConsoleNewline = false;
    const description =
      reason instanceof Error
        ? `${reason.name}: ${reason.message}`
        : inspect(reason);
    this.send({
      type: "content",
      id: this.current.id,
      content: {
        type: "text",
        text: `${prefix}Uncaught (in promise) ${description}\n`,
      },
    });
  }

  private createGlobals() {
    const write = (value: unknown, name?: string): void => {
      this.write(value, name);
    };
    const emitImage = async (value: unknown): Promise<void> => {
      this.emit(await imageContent(value));
    };
    const consoleLine = (...values: unknown[]): void => {
      this.write(format(...values));
      this.pendingConsoleNewline = true;
    };
    const requestMeta = () => this.current?.context.request_meta;
    return {
      cua: createCua(
        (op, args) => this.native(op, args),
        write,
        emitImage,
        requestMeta,
      ),
      nodeRepl: Object.freeze({
        write,
        emitImage,
        readFile: readWorkspaceFile,
        get requestMeta() {
          return requestMeta();
        },
      }),
      console: Object.freeze({
        log: consoleLine,
        info: consoleLine,
        debug: consoleLine,
        error: consoleLine,
        warn: consoleLine,
        dir: (value: unknown) => {
          consoleLine(inspect(value));
        },
      }),
    };
  }

  private send(event: WorkerEvent): void {
    if (this.channel.connected) this.channel.send?.(event);
  }

  /** The running call, if the caller belongs to it. */
  private callOfCaller(): WorkerRequest | undefined {
    const current = this.current;
    return current && this.execution.getStore() === current.id
      ? current
      : undefined;
  }

  private emit(content: ContentBlock, name?: string): void {
    const current = this.callOfCaller();
    if (!current) throw new Error("No active JavaScript execution");
    this.send({ type: "content", id: current.id, content, name });
  }

  private write(value: unknown, name?: string): void {
    if (this.pendingConsoleNewline) {
      this.emit({ type: "text", text: "\n" });
      this.pendingConsoleNewline = false;
    }
    this.emit(
      {
        type: "text",
        text: typeof value === "string" ? value : inspect(value),
      },
      name,
    );
  }

  private async native(
    op: string,
    args: NativeArgs = {},
  ): Promise<NativeReply> {
    const current = this.callOfCaller();
    if (!current) throw new Error("CUA operation outside an active js call");
    const id = ++this.requestId;
    const promise = new Promise<NativeReply>((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
    });
    this.send({
      type: "native",
      id: current.id,
      requestId: id,
      request: { op, args },
    });
    return await promise;
  }

  private answer(message: NativeResult): void {
    const entry = this.pending.get(message.requestId);
    if (!entry) return;
    this.pending.delete(message.requestId);
    if ("error" in message) entry.reject(new Error(message.error));
    else entry.resolve(message.value);
  }

  private run(request: WorkerRequest): void {
    this.current = request;
    this.pendingConsoleNewline = false;
    const startedAt = performance.now();
    this.execution.run(request.id, () => {
      this.inspector.post(
        "Runtime.evaluate",
        {
          expression: request.code,
          replMode: true,
          awaitPromise: true,
          timeout: request.timeout,
          objectGroup: request.id,
        },
        // replMode and timeout are V8 options the Node typings lack, so the
        // untyped overload answers; the reply is narrowed below.
        (error, result) => {
          const timedOut =
            error !== null &&
            performance.now() - startedAt >= request.timeout - TIMER_SLACK_MS;
          this.finish(request.id, failureOf(error, result, timedOut), timedOut);
        },
      );
    });
  }

  private finish(
    objectGroup: string,
    error: string | undefined,
    timedOut: boolean,
  ): void {
    let failure = error;
    if (this.pending.size && !failure)
      failure = "Await every CUA operation before js returns.";
    const id = this.current?.id;
    this.current = undefined;
    for (const entry of this.pending.values())
      entry.reject(new Error("JavaScript execution ended"));
    this.pending.clear();
    this.inspector.post("Runtime.releaseObjectGroup", { objectGroup });
    this.inspector.post("Runtime.discardConsoleEntries");
    this.send({ type: "done", id, error: failure, timedOut });
  }
}
