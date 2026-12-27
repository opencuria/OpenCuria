import type { ServerEvents } from "@opencuria/chat-core/generated/realtimeFrontend";

export interface TerminalGrid {
  cols: number;
  rows: number;
}

export interface StartedTerminal {
  terminalId: string;
  /** Where its output begins; runners before 1.0 do not number it. */
  position: number | undefined;
}

export interface TerminalStart {
  /** Settles once the runner started this shell or could not. */
  started: Promise<StartedTerminal>;
  /** Stop waiting; a shell that still starts is closed on arrival. */
  abandon: () => void;
}

/** What starting a shell needs of the client. */
export interface TerminalStarter {
  terminal: {
    start: (
      workspaceId: string,
      cols: number,
      rows: number,
    ) => Promise<{ task_id: string }>;
    close: (workspaceId: string, terminalId: string) => unknown;
  };
  realtime: {
    on: <E extends "terminal:started" | "workspace:error">(
      event: E,
      callback: (data: ServerEvents[E]) => void,
    ) => () => void;
  };
}

/** A start without an answer has failed after this long. */
const START_TIMEOUT_MS = 120_000;

/** Start one shell and follow only the events of that start. */
export function requestTerminal(
  { terminal, realtime }: TerminalStarter,
  workspaceId: string,
  grid: TerminalGrid,
): TerminalStart {
  type Outcome = StartedTerminal | Error;
  // Events can arrive before the start request resolves; keep them by task.
  const early = new Map<string, Outcome>();
  let taskId: string | null = null;
  let abandoned = false;
  let settled = false;
  let resolveStarted!: (terminal: StartedTerminal) => void;
  let rejectStarted!: (reason: Error) => void;
  const started = new Promise<StartedTerminal>((resolve, reject) => {
    resolveStarted = resolve;
    rejectStarted = reject;
  });

  function settle(outcome: Outcome): void {
    if (settled) return;
    settled = true;
    offStarted();
    offError();
    clearTimeout(timer);
    if (outcome instanceof Error) rejectStarted(outcome);
    else if (abandoned) terminal.close(workspaceId, outcome.terminalId);
    else resolveStarted(outcome);
  }

  function track(task: string | undefined, outcome: Outcome): void {
    if (!task) return;
    if (taskId === null) early.set(task, outcome);
    else if (task === taskId) settle(outcome);
  }

  const offStarted = realtime.on("terminal:started", (data) => {
    if (data.workspace_id !== workspaceId) return;
    track(data.task_id, {
      terminalId: data.terminal_id,
      position: data.position,
    });
  });
  // The runner reports a failed PTY start as workspace:error for the task.
  const offError = realtime.on("workspace:error", (data) => {
    if (data.workspace_id !== workspaceId) return;
    track(data.task_id, new Error(data.error || "Failed to start terminal"));
  });
  const timer = setTimeout(() => {
    settle(new Error("The terminal did not start in time"));
  }, START_TIMEOUT_MS);

  terminal
    .start(workspaceId, grid.cols, grid.rows)
    .then(({ task_id }) => {
      taskId = task_id;
      const outcome = early.get(task_id);
      early.clear();
      if (outcome) settle(outcome);
    })
    .catch((error: unknown) => {
      settle(
        error instanceof Error ? error : new Error("Failed to start terminal"),
      );
    });

  return {
    started,
    abandon: () => {
      abandoned = true;
    },
  };
}
