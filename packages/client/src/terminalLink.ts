import type {
  TerminalAttached,
  TerminalOutput,
} from "@opencuria/chat-core/generated/realtimeFrontend";
import type { RealtimeClient } from "./realtime";

/** What a terminal needs of the realtime connection. */
type TerminalRealtime = Pick<RealtimeClient, "on" | "emit" | "isConnected">;

/** One running shell of the user. */
export interface TerminalLinkOptions {
  realtime: TerminalRealtime;
  workspaceId: string;
  terminalId: string;
  /**
   * What this connection's own `terminal:started` said: its output arrives
   * without asking. Any other shell is attached to first.
   */
  started?: { position?: number | undefined };
  /** Decodes the base64 of the wire format. */
  decode: (data: string) => Uint8Array;
  onOutput: (bytes: Uint8Array) => void;
  /** The output between what was shown and what follows is lost. */
  onSkipped: () => void;
  /** Whether what is typed arrives and output comes in, now. */
  onLive: (live: boolean) => void;
  /** The shell ended (`unknown`: it was gone already); the link is over. */
  onClosed: (reason: string) => void;
  /** What was typed last may not have arrived; the shell goes on. */
  onRefused: (error: string) => void;
}

interface Chunk {
  position: number;
  bytes: Uint8Array;
}

const END_REASONS: Partial<Record<string, string>> = {
  idle: "Terminal closed after inactivity",
  detached: "Terminal closed after a long interruption",
  evicted: "Terminal closed: too many open terminals",
  unknown: "The terminal is no longer running",
};

/** What to tell the user of a shell that ended for `reason`. */
export function terminalEnd(reason: string): string {
  return END_REASONS[reason] ?? "Terminal session ended";
}

/** An attach may wait for a runner that is away: 20 s, then 10 s per call. */
const ANSWER_TIMEOUT_MS = 45_000;
/** A chunk that comes too early has this long until the one before it. */
const GAP_WAIT_MS = 2_000;
const RETRY_DELAYS_MS = [1_000, 2_000, 4_000, 8_000, 15_000];
/** The server refuses what was typed at the latest after this long. */
const TYPED_WAIT_MS = 35_000;
/** Characters typed without a connection that are kept until it is back. */
const MAX_WAITING_INPUT = 64 * 1024;
/** Old output comes in one go: it is over after this long without any. */
const REPLAY_QUIET_MS = 1_000;
const REPLAY_MAX_MS = 10_000;

/**
 * What a terminal emulator answers by itself, after the escape character, when
 * a program asks for its kind, cursor, modes or colours. Keys look different.
 */
const EMULATOR_ANSWER = /^(?:\[[?>]?[\d;]*(?:\$y|[cnR])|[P\]]\d)/u;
const ESCAPE = "\u001b";

/**
 * Keeps this client on one shell across connections and restarts of the server
 * or the runner: the output is complete, in order and shown once, what was
 * typed meanwhile follows, and the end of the shell is always told.
 *
 * Output carries its byte offset in the shell's whole output. Runners repeat
 * what they still keep from any offset on, so the link remembers the next one
 * it needs and asks again from there.
 */
export class TerminalLink {
  /** Offset after the last byte shown; null shows whatever is still kept. */
  private next: number | null;
  private live = false;
  private closed = false;
  /** Output that cannot be shown yet. */
  private held: Chunk[] = [];
  private input: string[] = [];
  private grid: { cols: number; rows: number } | null = null;
  private sentGrid = "";
  /** When something was typed that the server may still refuse; 0: nothing. */
  private typedAt = 0;
  private attempts = 0;
  /** An attach waits for its answer. */
  private asking = false;
  private attachTimer: ReturnType<typeof setTimeout> | undefined;
  private gapTimer: ReturnType<typeof setTimeout> | undefined;
  /** Runs while output is shown that an earlier page showed already. */
  private replayTimer: ReturnType<typeof setTimeout> | undefined;
  private replayEnds = 0;
  private readonly cleanups: (() => void)[];

  constructor(private readonly options: TerminalLinkOptions) {
    const { realtime, started } = options;
    this.next = started?.position ?? null;
    this.cleanups = [
      realtime.on("terminal:attached", (event) => {
        if (this.owns(event)) this.onAttached(event);
      }),
      realtime.on("terminal:output", (event) => {
        if (this.owns(event)) this.onOutput(event);
      }),
      realtime.on("terminal:closed", (event) => {
        if (this.owns(event)) this.end(event.reason ?? "");
      }),
      realtime.on("terminal:error", (event) => {
        if (this.owns(event)) this.onError(event.error);
      }),
      realtime.on("disconnect", () => {
        this.pause();
      }),
      realtime.on("connect", () => {
        this.reattach();
      }),
      ...(["runner:offline", "runner:online"] as const).map((event) =>
        realtime.on(event, ({ workspace_id }) => {
          if (workspace_id === options.workspaceId && !this.hasNoWayBack())
            this.reattach();
        }),
      ),
    ];
    if (started) this.resume();
    else this.attach();
  }

  get terminalId(): string {
    return this.options.terminalId;
  }

  /**
   * Whether what the emulator sends for `text` answers a question out of old
   * output. The program got its answer back then; a second one would be typed
   * into the shell.
   */
  isStaleAnswer(text: string): boolean {
    return (
      this.replayTimer !== undefined &&
      text.startsWith(ESCAPE) &&
      EMULATOR_ANSWER.test(text.slice(ESCAPE.length))
    );
  }

  /** Send keyboard input (base64); without a connection it waits for one. */
  write(data: string): void {
    if (this.closed) return;
    if (this.live) {
      this.sendInput(data);
      return;
    }
    const waiting = this.input.reduce((sum, item) => sum + item.length, 0);
    if (waiting + data.length <= MAX_WAITING_INPUT) this.input.push(data);
  }

  /** The window shows this many columns and rows. */
  resize(cols: number, rows: number): void {
    this.grid = { cols, rows };
    if (this.live) this.sendGrid();
  }

  /** End the shell. */
  close(): void {
    if (this.closed) return;
    this.dispose();
    this.options.realtime.emit("frontend:terminal_close", this.address());
  }

  /** Leave the shell to its next client; it waits for one for a while. */
  dispose(): void {
    this.closed = true;
    this.live = false;
    this.stopTimers();
    clearTimeout(this.replayTimer);
    for (const cleanup of this.cleanups.splice(0)) cleanup();
  }

  private address(): { workspace_id: string; terminal_id: string } {
    const { workspaceId, terminalId } = this.options;
    return { workspace_id: workspaceId, terminal_id: terminalId };
  }

  private owns(event: {
    workspace_id?: string;
    terminal_id?: string;
  }): boolean {
    return (
      !this.closed &&
      event.workspace_id === this.options.workspaceId &&
      event.terminal_id === this.options.terminalId
    );
  }

  /**
   * LEGACY(runner-without-capabilities): nobody can attach to their shells, and
   * their output has no offsets.
   */
  private hasNoWayBack(): boolean {
    return this.live && this.next === null;
  }

  /** The connection or the runner changed: do not wait for the next attempt. */
  private reattach(): void {
    this.attempts = 0;
    this.attach();
  }

  /** Ask for the output from `next` on; the next connection does otherwise. */
  private attach(): void {
    this.pause();
    if (!this.options.realtime.isConnected) return;
    this.options.realtime.emit("frontend:terminal_attach", {
      ...this.address(),
      position: this.next,
    });
    this.asking = true;
    this.retryIn(ANSWER_TIMEOUT_MS);
  }

  private retryIn(delay: number): void {
    clearTimeout(this.attachTimer);
    this.attachTimer = setTimeout(() => {
      this.attach();
    }, delay);
  }

  private onAttached({ position }: TerminalAttached): void {
    if (this.live) return;
    if (this.next !== null && position > this.next) this.options.onSkipped();
    if (this.next === null) {
      this.replayEnds = Date.now() + REPLAY_MAX_MS;
      this.replay();
    }
    if (this.next === null || position > this.next) this.next = position;
    this.resume();
    this.showHeld();
  }

  private replay(): void {
    clearTimeout(this.replayTimer);
    const left = Math.min(REPLAY_QUIET_MS, this.replayEnds - Date.now());
    this.replayTimer = setTimeout(() => {
      this.replayTimer = undefined;
    }, left);
  }

  /**
   * One failure refuses everything that waits in the server's row, each with an
   * event of its own: what was typed, a new size and an attach behind them.
   */
  private onError(error: string): void {
    if (Date.now() - this.typedAt < TYPED_WAIT_MS) {
      this.typedAt = 0;
      this.options.onRefused(error);
    }
    if (this.hasNoWayBack() || !(this.live || this.asking)) return;
    this.pause();
    const delay =
      RETRY_DELAYS_MS[Math.min(this.attempts, RETRY_DELAYS_MS.length - 1)] ?? 0;
    this.attempts += 1;
    this.retryIn(delay);
  }

  /** Output arrives: everything that waited goes out. */
  private resume(): void {
    this.stopTimers();
    this.attempts = 0;
    this.typedAt = 0;
    this.live = true;
    for (const data of this.input.splice(0)) this.sendInput(data);
    // The size sent before may be lost or refused.
    this.sentGrid = "";
    this.sendGrid();
    this.options.onLive(true);
  }

  /** No output until the shell is attached again. */
  private pause(): void {
    this.stopTimers();
    this.asking = false;
    this.held = [];
    if (!this.live) return;
    this.live = false;
    this.options.onLive(false);
  }

  private stopTimers(): void {
    clearTimeout(this.attachTimer);
    clearTimeout(this.gapTimer);
    this.gapTimer = undefined;
  }

  private onOutput({ data, position }: TerminalOutput): void {
    const bytes = this.options.decode(data);
    if (position === undefined) {
      // LEGACY(runner-without-capabilities): their output is not numbered and
      // comes only once.
      this.options.onOutput(bytes);
      return;
    }
    if (this.live) this.show({ position, bytes });
    else this.held.push({ position, bytes });
  }

  /** Show what of a chunk is new; one that comes too early is held back. */
  private show(chunk: Chunk): void {
    this.next ??= chunk.position;
    const known = this.next - chunk.position;
    if (known < 0) {
      this.held.push(chunk);
      this.gapTimer ??= setTimeout(() => {
        this.attach();
      }, GAP_WAIT_MS);
      return;
    }
    if (known >= chunk.bytes.length) return;
    this.next = chunk.position + chunk.bytes.length;
    if (this.replayTimer !== undefined) this.replay();
    this.options.onOutput(chunk.bytes.subarray(known));
    if (this.held.length > 0) this.showHeld();
  }

  private showHeld(): void {
    const held = this.held.sort((a, b) => a.position - b.position);
    this.held = [];
    clearTimeout(this.gapTimer);
    this.gapTimer = undefined;
    for (const chunk of held) this.show(chunk);
  }

  private sendInput(data: string): void {
    this.typedAt = Date.now();
    this.options.realtime.emit("frontend:terminal_input", {
      ...this.address(),
      data,
    });
  }

  private sendGrid(): void {
    if (!this.grid) return;
    const key = `${String(this.grid.cols)}x${String(this.grid.rows)}`;
    if (key === this.sentGrid) return;
    this.sentGrid = key;
    this.options.realtime.emit("frontend:terminal_resize", {
      ...this.address(),
      ...this.grid,
    });
  }

  private end(reason: string): void {
    this.dispose();
    this.options.onClosed(reason);
  }
}
