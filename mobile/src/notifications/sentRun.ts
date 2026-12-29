import type {
  AgentActivityRow,
  AgentActivitySnapshot,
} from "@opencuria/client/types/account";

/** A run whose message is on its way to the server. */
export interface SentRun {
  /** null for a new chat, which gets its ID from the server. */
  sessionId: string | null;
  workspaceId: string;
  /** The chat's title, or a new chat's prompt. */
  title: string;
  workspaceName: string;
}

/** What the display shows without the server, before its state replaces it. */
const TRUSTED_MS = 5 * 60_000;
/** Rows the display has room for; the counts cover the rest. */
const MAX_ROWS = 3;

/** A new chat is named after its prompt at first, as on the server. */
const firstLine = (text: string) =>
  (text.trim().split("\n")[0] ?? "").slice(0, 60).trim();

const isFinished = (row: AgentActivityRow) =>
  row.phase === "completed" ||
  row.phase === "error" ||
  row.phase === "interrupted";

/**
 * The server's last state with a run it does not know yet, in the order the
 * server lists runs: those that need the user, then the newest running one.
 * It keeps the server's time, so any later state of the server replaces it.
 */
export function withSentRun(
  snapshot: AgentActivitySnapshot,
  run: SentRun,
  now: Date,
): AgentActivitySnapshot {
  const before = snapshot.activities.find(
    (row) => row.sessionId === run.sessionId,
  );
  const others = snapshot.activities.filter((row) => row !== before);
  const waiting = others.filter((row) => row.phase.startsWith("waiting"));
  const wasFinished = before !== undefined && isFinished(before);
  const isNew = before === undefined || wasFinished;
  const row: AgentActivityRow = {
    // The app opens without a chat until the server's state names it.
    sessionId: run.sessionId ?? "",
    workspaceId: run.workspaceId,
    title: firstLine(run.title) || "New chat",
    workspaceName: run.workspaceName,
    phase: "running",
    startedAt: now.toISOString(),
    finishedAt: null,
    stepsDone: null,
    stepsTotal: null,
  };
  return {
    ...snapshot,
    activeCount: snapshot.activeCount + (isNew ? 1 : 0),
    finishedCount: snapshot.finishedCount - (wasFinished ? 1 : 0),
    activities: [
      ...waiting,
      row,
      ...others.filter((other) => !waiting.includes(other)),
    ].slice(0, MAX_ROWS),
    staleAt: new Date(now.getTime() + TRUSTED_MS).toISOString(),
  };
}
