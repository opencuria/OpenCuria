/**
 * Compact activity timeline for narrow chat clients (mobile).
 *
 * Unlike `buildMessageBlocks`, every contiguous run of agent work — tool
 * calls (failed ones included), patches, reasoning and subtasks — becomes one
 * activity block summarized as e.g. "Explored 9 files, 2 searches". Only
 * content meant for the reader splits a run: assistant text, delivered
 * steers, answered questions, an agent's request to take the desktop over
 * and the to-do card. Apps sent to the phone
 * show below their message (see `messagePublishedApps`); their tool calls
 * stay in the activity. Finished turns use the same chronological
 * "Worked for" folding as the web client.
 */

import { desktopControlRequest } from "./desktopControl";
import type { HarnessMessage, HarnessPart } from "./harness";
import {
  isQuestionToolPart,
  visibleTimelineParts,
  wrapFinishedWork,
  type WorkedForBlock,
} from "./harnessBlocks";
import { isTaskToolPart } from "./harnessSubtaskActivity";
import { resolveToolName } from "./toolDisplay";

type ActivityTimelineBlock =
  | { kind: "text"; part: HarnessPart }
  | { kind: "steer"; part: HarnessPart }
  | { kind: "question"; part: HarnessPart }
  | { kind: "desktop_control"; part: HarnessPart }
  | { kind: "todos"; part: HarnessPart }
  | { kind: "activity"; parts: HarnessPart[] };

export type ActivityMessageBlock =
  | ActivityTimelineBlock
  | WorkedForBlock<ActivityTimelineBlock>;

/** Lower-case tool id, including the projection of detail-less parts. */
function toolKey(part: HarnessPart): string {
  return (resolveToolName(part) || (part.display?.tool ?? ""))
    .trim()
    .toLowerCase();
}

/** A `todowrite` call: the place where the session to-do list is shown. */
function isTodoToolPart(part: HarnessPart): boolean {
  return part.type === "tool" && toolKey(part) === "todowrite";
}

/** The block a part renders as on its own; null when it joins a work run. */
function ownBlock(
  part: HarnessPart,
  todoPartId: string | null | undefined,
): ActivityTimelineBlock | null {
  if (part.type === "text") return { kind: "text", part };
  if (part.type === "steer") return { kind: "steer", part };
  if (isQuestionToolPart(part)) return { kind: "question", part };
  if (desktopControlRequest(part)) return { kind: "desktop_control", part };
  if (todoPartId && part.id === todoPartId) return { kind: "todos", part };
  if (part.type === "compaction") return { kind: "activity", parts: [part] };
  return null;
}

/**
 * Group visible parts into reader content and activity runs.
 * `todoPartId` marks the call that renders the to-do card in place.
 */
function buildActivityBlocks(
  parts: HarnessPart[],
  options: { todoPartId?: string | null } = {},
): ActivityTimelineBlock[] {
  const blocks: ActivityTimelineBlock[] = [];
  let run: HarnessPart[] = [];
  function flushRun(): void {
    if (run.length) blocks.push({ kind: "activity", parts: run });
    run = [];
  }
  for (const part of visibleTimelineParts(parts)) {
    const block = ownBlock(part, options.todoPartId);
    if (!block) {
      run.push(part);
      continue;
    }
    flushRun();
    // A steer without text shows nothing, but still breaks the run.
    if (block.kind !== "steer" || part.output) blocks.push(block);
  }
  flushRun();
  return blocks;
}

/** Fold completed work while retaining final answers and delivered steers. */
export function buildActivityMessageBlocks(
  parts: HarnessPart[],
  options: { todoPartId?: string | null; finished?: boolean } = {},
): ActivityMessageBlock[] {
  const blocks = buildActivityBlocks(parts, options);
  if (!options.finished) return blocks;
  return wrapFinishedWork(blocks, (block) =>
    block.kind === "activity"
      ? block.parts.some((part) => part.type !== "compaction")
      : block.kind === "question" ||
        block.kind === "desktop_control" ||
        block.kind === "todos",
  );
}

/** Where the session to-do card renders inside an ordered transcript. */
export interface TodoAnchor {
  messageId: string;
  /** The hosting `todowrite` part, or null to append after the message. */
  partId: string | null;
}

/**
 * The latest non-failed `todowrite` call hosts the live to-do list. Engines
 * that publish plans without a tool call (or a call outside the loaded
 * history) fall back to the end of the latest assistant message.
 */
export function findTodoAnchor(messages: HarnessMessage[]): TodoAnchor | null {
  const answers = messages.filter((message) => message.role === "assistant");
  for (const message of [...answers].reverse()) {
    const anchor = latestTodoCall(message);
    if (anchor) return { messageId: message.id, partId: anchor.id };
  }
  const latest = answers[answers.length - 1];
  return latest ? { messageId: latest.id, partId: null } : null;
}

/** The message's latest `todowrite` call that did not fail. */
function latestTodoCall(message: HarnessMessage): HarnessPart | null {
  let anchor: HarnessPart | null = null;
  for (const part of message.parts) {
    if (!isTodoToolPart(part) || part.state === "error") continue;
    if (!anchor || (part.position ?? 0) >= (anchor.position ?? 0)) {
      anchor = part;
    }
  }
  return anchor;
}

type ActivityCategory =
  | "read"
  | "search"
  | "edit"
  | "command"
  | "task"
  | "todo"
  | "other";

const TOOL_CATEGORIES = new Map<string, ActivityCategory>([
  ["read", "read"],
  ["grep", "search"],
  ["glob", "search"],
  ["list", "search"],
  ["websearch", "search"],
  ["edit", "edit"],
  ["write", "edit"],
  ["bash", "command"],
  ["todowrite", "todo"],
]);

function activityCategory(part: HarnessPart): ActivityCategory | null {
  if (part.type === "reasoning" || part.type === "compaction") return null;
  if (part.type === "patch") return "edit";
  if (part.type === "subtask" || isTaskToolPart(part)) return "task";
  if (part.type !== "tool") return "other";
  return TOOL_CATEGORIES.get(toolKey(part)) ?? "other";
}

/** Past and progressive verb per phrase; the first one titles the summary. */
const VERBS = {
  explore: ["Explored", "Exploring"],
  edit: ["Edited", "Editing"],
  command: ["Ran", "Running"],
  task: ["Delegated", "Delegating"],
  todo: ["Updated", "Updating"],
  other: ["Used", "Using"],
} as const;

function count(value: number, singular: string, plural = `${singular}s`) {
  return `${String(value)} ${value === 1 ? singular : plural}`;
}

/** Titles of a run without tool work, past and progressive. */
const QUIET_TITLES = {
  thought: ["Thought", "Thinking"],
  compacted: ["Compacted context", "Compacting context"],
  worked: ["Worked", "Working"],
} as const;

export interface ActivitySummary {
  /** Leading verb or label, e.g. "Explored" or "Thought". */
  title: string;
  /** Counts after the title, e.g. "9 files, 2 searches, 2 other tools". */
  detail: string;
  /** True while any part of the run is still pending or running. */
  running: boolean;
}

/** One-line summary of an activity run, e.g. "Explored 9 files, 2 searches". */
export function summarizeActivity(parts: HarnessPart[]): ActivitySummary {
  const running = parts.some(
    (part) => part.state === "running" || part.state === "pending",
  );
  const tense = running ? 1 : 0;
  const [first, ...rest] = activityPhrases(categoryCounts(parts));
  if (!first) return { title: quietTitle(parts)[tense], detail: "", running };
  const failed = parts.filter((part) => part.state === "error").length;
  const detail = [
    first[1],
    ...rest.map(([key, text]) =>
      key === "other" ? text : `${VERBS[key][0].toLowerCase()} ${text}`,
    ),
    ...(failed ? [`${String(failed)} failed`] : []),
  ].join(", ");
  return { title: VERBS[first[0]][tense], detail, running };
}

function categoryCounts(
  parts: HarnessPart[],
): Record<ActivityCategory, number> {
  const counts: Record<ActivityCategory, number> = {
    read: 0,
    search: 0,
    edit: 0,
    command: 0,
    task: 0,
    todo: 0,
    other: 0,
  };
  for (const part of parts) {
    const category = activityCategory(part);
    if (category) counts[category] += 1;
  }
  return counts;
}

/** The phrases of a summary in display order, each with its verb key. */
function activityPhrases(
  counts: Record<ActivityCategory, number>,
): [keyof typeof VERBS, string][] {
  const explored = [
    counts.read ? count(counts.read, "file") : "",
    counts.search ? count(counts.search, "search", "searches") : "",
  ]
    .filter(Boolean)
    .join(", ");
  const phrases: [keyof typeof VERBS, string][] = [];
  if (explored) phrases.push(["explore", explored]);
  if (counts.edit) phrases.push(["edit", count(counts.edit, "file")]);
  if (counts.command)
    phrases.push(["command", count(counts.command, "command")]);
  if (counts.task) phrases.push(["task", count(counts.task, "task")]);
  if (counts.todo) phrases.push(["todo", "to-dos"]);
  if (counts.other) {
    phrases.push([
      "other",
      count(counts.other, phrases.length ? "other tool" : "tool"),
    ]);
  }
  return phrases;
}

function quietTitle(parts: HarnessPart[]): readonly [string, string] {
  if (parts.some((part) => part.type === "reasoning"))
    return QUIET_TITLES.thought;
  if (parts.some((part) => part.type === "compaction"))
    return QUIET_TITLES.compacted;
  return QUIET_TITLES.worked;
}
