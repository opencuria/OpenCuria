import { isUnanswered } from "@opencuria/client/api";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { TerminalLink, terminalEnd } from "@opencuria/client/terminalLink";
import {
  requestTerminal,
  type StartedTerminal,
  type TerminalGrid,
  type TerminalStart,
} from "@opencuria/client/terminalStart";
import { RememberedValue } from "../../platform/rememberedValue";
import { errorMessage } from "@opencuria/client/failures";
import { keepsTerminals } from "../../state/session/serverVersion";
import {
  base64ToBytes,
  createUtf8StreamDecoder,
  encodeTerminalInput,
} from "../utf8";

export type TerminalStatus =
  | "idle"
  | "starting"
  | "running"
  | "ended"
  | "error";

/** The parts of the client a terminal session uses. */
export interface TerminalClient {
  terminal: Pick<OpenCuriaClient["terminal"], "start" | "close">;
  realtime: Pick<
    OpenCuriaClient["realtime"],
    "on" | "emit" | "isConnected" | "subscribeWorkspace"
  >;
  instance: Pick<OpenCuriaClient["instance"], "version">;
}

export interface TerminalSnapshot {
  status: TerminalStatus;
  /** The shell runs, but the server cannot be reached; what is typed waits. */
  interrupted: boolean;
  error: string | null;
  terminalId: string | null;
  /** Bumped whenever the retained output is replaced (new shell, clear). */
  generation: number;
}

/** Retained output replayed into a remounted terminal view. */
const MAX_TERMINAL_HISTORY = 512 * 1024;
const DEFAULT_GRID: TerminalGrid = { cols: 80, rows: 24 };
/** Shorter interruptions are not worth a word. */
const INTERRUPTION_NOTICE_MS = 1_000;

/** The shell each workspace had open, for when the system ends the app. */
const openShells = new RememberedValue("terminal-shell");

/** A line of the app between the lines of the shell. */
function note(text: string, kind: "notice" | "error" = "notice"): string {
  const color = kind === "error" ? 31 : 33;
  return `\r\n\u001b[${String(color)}m[${text}]\u001b[0m\r\n`;
}

/** Drop the oldest output at a line start so replay stays readable. */
function trimTerminalHistory(
  history: string,
  max = MAX_TERMINAL_HISTORY,
): string {
  if (history.length <= max) return history;
  const cut = history.length - max;
  const lineStart = history.indexOf("\n", cut);
  return history.slice(lineStart === -1 ? cut : lineStart + 1);
}

/**
 * One workspace shell for the mobile terminal. The session outlives the tools
 * sheet: closing and reopening it shows the same shell and its retained
 * output. The shell outlives lost connections, server restarts and the app's
 * process: the session goes back to it and shows what was missed.
 */
export class TerminalSession {
  private snapshot: TerminalSnapshot = {
    status: "idle",
    interrupted: false,
    error: null,
    terminalId: null,
    generation: 0,
  };
  private readonly listeners = new Set<() => void>();
  private readonly outputListeners = new Set<(data: string) => void>();
  private readonly decoder = createUtf8StreamDecoder();
  private history = "";
  private grid: TerminalGrid = DEFAULT_GRID;
  /** The start on its way; a newer one or the end of the session replaces it. */
  private request: TerminalStart | null = null;
  /** The shell on screen. */
  private link: TerminalLink | null = null;
  /** Each start supersedes the previous one. */
  private attempt = 0;
  /** The next connection starts a shell: this one could not or got no answer. */
  private startsOnConnect = false;
  private interruption: ReturnType<typeof setTimeout> | undefined;
  private readonly cleanups: (() => void)[];
  private disposed = false;

  constructor(
    private readonly client: TerminalClient,
    readonly workspaceId: string,
  ) {
    this.cleanups = [
      client.realtime.subscribeWorkspace(workspaceId),
      client.realtime.on("connect", () => {
        this.onConnected();
      }),
    ];
  }

  readonly getSnapshot = (): TerminalSnapshot => this.snapshot;

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** Live output after `getHistory()`; replay history on generation changes. */
  onOutput(listener: (data: string) => void): () => void {
    this.outputListeners.add(listener);
    return () => this.outputListeners.delete(listener);
  }

  getHistory(): string {
    return this.history;
  }

  private set(patch: Partial<TerminalSnapshot>): void {
    if (this.disposed) return;
    this.snapshot = { ...this.snapshot, ...patch };
    for (const listener of this.listeners) listener();
  }

  private append(data: string): void {
    if (!data || this.disposed) return;
    this.history = trimTerminalHistory(this.history + data);
    for (const listener of this.outputListeners) listener(data);
  }

  private replaceHistory(text: string): void {
    this.history = text;
    this.decoder.reset();
    this.set({ generation: this.snapshot.generation + 1 });
  }

  /** Show the shell left open, or a new one, unless one runs or starts. */
  start(): void {
    const { status } = this.snapshot;
    if (status === "running" || status === "starting" || this.disposed) return;
    if (status === "idle") {
      void this.restore();
      return;
    }
    this.replaceHistory("");
    this.launch();
  }

  /** Close the current shell and start a fresh one. */
  restart(): void {
    if (this.disposed) return;
    this.closeShell();
    this.replaceHistory("");
    this.launch();
  }

  /** The app was ended meanwhile: go back to the shell it had open. */
  private async restore(): Promise<void> {
    const attempt = ++this.attempt;
    this.set({ status: "starting" });
    const known = await this.leftOpen();
    if (attempt !== this.attempt) return;
    if (known === null) this.launch();
    else this.follow(known);
  }

  /** The shell that an earlier process of the app left open, if any. */
  private async leftOpen(): Promise<string | null> {
    try {
      const known = await openShells.load(this.workspaceId);
      if (known === null) return null;
      return (await keepsTerminals(this.client.instance)) ? known : null;
    } catch {
      return null;
    }
  }

  private launch(): void {
    this.abandonStart();
    this.set({ status: "starting", error: null, terminalId: null });
    this.startsOnConnect = true;
    // The runner sends the first output to this connection only.
    if (this.client.realtime.isConnected) void this.requestShell();
  }

  private async requestShell(): Promise<void> {
    const request = requestTerminal(this.client, this.workspaceId, this.grid);
    this.request = request;
    try {
      const started = await request.started;
      if (this.request === request) this.follow(started.terminalId, started);
      else this.client.terminal.close(this.workspaceId, started.terminalId);
    } catch (error) {
      if (this.request !== request) return;
      this.request = null;
      this.startsOnConnect = isUnanswered(error);
      this.set({
        status: "error",
        error: errorMessage(error, "Failed to start terminal"),
      });
    }
  }

  private abandonStart(): void {
    this.attempt += 1;
    this.request?.abandon();
    this.request = null;
    this.startsOnConnect = false;
  }

  private onConnected(): void {
    if (this.link) void this.replaceLostShell(this.link);
    // What the old connection asked for never arrives on this one.
    else if (this.startsOnConnect) this.launch();
  }

  /**
   * LEGACY(server-without-version): it ended the shell with the connection and
   * knows no way back to it, so a new one starts.
   */
  private async replaceLostShell(link: TerminalLink): Promise<void> {
    const kept = await keepsTerminals(this.client.instance).catch(() => true);
    if (kept || this.link !== link) return;
    this.closeShell();
    this.append(note("Connection restored — started a new shell"));
    this.launch();
  }

  /** Show a shell: one that just `started`, or one left open. */
  private follow(terminalId: string, started?: StartedTerminal): void {
    this.abandonStart();
    this.decoder.reset();
    this.set({ terminalId });
    // Of a shell left open nothing is shown until it is back.
    let shown = started !== undefined;
    this.link = new TerminalLink({
      realtime: this.client.realtime,
      workspaceId: this.workspaceId,
      terminalId,
      ...(started ? { started } : {}),
      decode: base64ToBytes,
      onOutput: (bytes) => {
        this.append(this.decoder.decode(bytes));
      },
      onSkipped: () => {
        this.decoder.reset();
        this.append(note("Some output is missing here"));
      },
      onLive: (live) => {
        shown ||= live;
        this.showLive(live);
      },
      // The server refused a command for this shell (for example while the
      // workspace is busy); the shell keeps running, so only say why.
      onRefused: (error) => {
        this.append(note(error, "error"));
      },
      onClosed: (reason) => {
        this.forgetShell();
        if (shown) this.end(reason);
        else this.launch();
      },
    });
    this.link.resize(this.grid.cols, this.grid.rows);
    void openShells.save(this.workspaceId, terminalId).catch(() => undefined);
  }

  private showLive(live: boolean): void {
    clearTimeout(this.interruption);
    if (live) this.set({ status: "running", interrupted: false, error: null });
    else
      this.interruption = setTimeout(() => {
        this.set({ interrupted: true });
      }, INTERRUPTION_NOTICE_MS);
  }

  private end(reason: string): void {
    this.append(note(terminalEnd(reason)));
    this.set({ status: "ended", interrupted: false, terminalId: null });
  }

  /** End the shell on screen, if there is one. */
  private closeShell(): void {
    if (!this.link) return;
    this.link.close();
    this.forgetShell();
  }

  private forgetShell(): void {
    clearTimeout(this.interruption);
    this.link = null;
    void openShells.forget(this.workspaceId).catch(() => undefined);
  }

  /** Send keyboard input, or keep it for the connection; false without a shell. */
  write(text: string): boolean {
    const { link } = this;
    if (!text || !link || this.snapshot.status !== "running") return false;
    if (!link.isStaleAnswer(text)) link.write(encodeTerminalInput(text));
    return true;
  }

  /** The view measured a new grid; the PTY follows once it runs. */
  resize(grid: TerminalGrid): void {
    const cols = Math.max(1, Math.floor(grid.cols));
    const rows = Math.max(1, Math.floor(grid.rows));
    this.grid = { cols, rows };
    this.link?.resize(cols, rows);
  }

  /** Clear the screen and retained output, then let the shell redraw its prompt. */
  clear(): void {
    this.replaceHistory("");
    this.write("\u000c");
  }

  /** Close the shell; the session cannot be reused. */
  dispose(): void {
    this.closeShell();
    this.leave();
  }

  /** Stop listening; the shell waits a while for the app to come back. */
  leave(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.abandonStart();
    clearTimeout(this.interruption);
    this.link?.dispose();
    this.link = null;
    for (const cleanup of this.cleanups.splice(0)) cleanup();
    this.listeners.clear();
    this.outputListeners.clear();
  }
}

const registry = new WeakMap<TerminalClient, Map<string, TerminalSession>>();

/** The workspace's terminal session for this client, created on first use. */
export function getTerminalSession(
  client: TerminalClient,
  workspaceId: string,
): TerminalSession {
  let sessions = registry.get(client);
  if (!sessions) {
    sessions = new Map();
    registry.set(client, sessions);
  }
  let session = sessions.get(workspaceId);
  if (!session) {
    session = new TerminalSession(client, workspaceId);
    sessions.set(workspaceId, session);
  }
  return session;
}

/** End the sessions of a client; what their shells need is up to `end`. */
function endSessions(
  client: TerminalClient,
  end: (session: TerminalSession) => void,
): void {
  const sessions = registry.get(client);
  if (!sessions) return;
  registry.delete(client);
  for (const session of sessions.values()) {
    try {
      end(session);
    } catch {
      /* A disposed realtime client already dropped its listeners. */
    }
  }
}

/** Close every terminal of a client (sign-out, organization or server change). */
export function releaseTerminalSessions(client: TerminalClient): void {
  endSessions(client, (session) => {
    session.dispose();
  });
}

/** The app's screens go away; its shells wait a while for their return. */
export function leaveTerminalSessions(client: TerminalClient): void {
  endSessions(client, (session) => {
    session.leave();
  });
}
