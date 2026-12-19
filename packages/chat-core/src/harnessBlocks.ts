/**
 * Group harness message parts into render blocks for the chat timeline.
 *
 * Parts stay in chronological order. Consecutive simple tool calls collapse
 * into a "Worked" group. Reasoning and failed tools break the run and render
 * as standalone rows. Subtasks, patches, and answered questions stay as
 * top-level cards. Pending questions stay invisible (they live in the
 * composer sheet) and only appear as cards once answered.
 * After a turn finishes, wrapFinishedWork wraps the flat chronological
 * timeline into "Worked for" card(s) from the first response block
 * (initial text/reasoning plus interleaved text/tools) through the last
 * tool/subagent and its result/patch — tools are never hoisted above
 * intervening text, and only trailing text after the last tool stays
 * outside. Compaction dividers move inside to honor chronology unless
 * they lead the turn before any response. Delivered steers (user messages
 * sent into the running turn) stay visible outside and split the timeline
 * into separate slices.
 */

import { desktopControlRequest } from "./desktopControl";
import type { HarnessPart, HarnessPartType } from "./harness";
import { isTaskToolPart } from "./harnessSubtaskActivity";
import { resolveToolName } from "./toolDisplay";

const GROUPABLE_TYPES = new Set<HarnessPartType>(["tool"]);
const SKIP_TYPES = new Set<HarnessPartType>(["step-start", "step-finish"]);
const PATCHED_FILE_TOOLS = new Set(["edit", "write"]);

/**
 * A `question` tool call. Pending ones stay
 * invisible (composer sheet owns them); answered ones render as cards.
 */
export function isQuestionToolPart(part: HarnessPart): boolean {
  if (part.type !== "tool") return false;
  return questionToolName(part).toLowerCase() === "question";
}

/** The tool name: the input's, the resolved one, else a light row's display. */
function questionToolName(part: HarnessPart): string {
  const inputTool = part.input?.["tool"];
  if (inputTool) return typeof inputTool === "string" ? inputTool : "";
  const projectedTool =
    part.detail_loaded === false ? part.display?.tool : undefined;
  return resolveToolName(part) || (projectedTool ?? "");
}

/** True while the question is still open (no answers yet). */
function isPendingQuestionPart(part: HarnessPart): boolean {
  return (
    isQuestionToolPart(part) &&
    (part.state === "running" || part.state === "pending")
  );
}

/** A simple tool call that can join a consecutive "Worked" run. */
export function isWorkItem(part: HarnessPart): boolean {
  if (isQuestionToolPart(part) || desktopControlRequest(part)) return false;
  return GROUPABLE_TYPES.has(part.type) && part.state !== "error";
}

interface TextRenderBlock {
  kind: "text";
  part: HarnessPart;
}
interface SingleRenderBlock {
  kind: "single";
  part: HarnessPart;
}
interface GroupRenderBlock {
  kind: "group";
  parts: HarnessPart[];
}
interface CardRenderBlock {
  kind: "card";
  part: HarnessPart;
}
interface CompactionRenderBlock {
  kind: "compaction";
  part: HarnessPart;
}
interface SteerRenderBlock {
  kind: "steer";
  part: HarnessPart;
}
export interface WorkedForBlock<Block> {
  kind: "workedFor";
  blocks: Block[];
}
type WorkedForRenderBlock = WorkedForBlock<RenderBlock>;

export type RenderBlock =
  | TextRenderBlock
  | SingleRenderBlock
  | GroupRenderBlock
  | CardRenderBlock
  | CompactionRenderBlock
  | SteerRenderBlock;

/** Top-level blocks after a finished turn may wrap work in `workedFor`. */
export type MessageRenderBlock = RenderBlock | WorkedForRenderBlock;

function isEmptyText(part: HarnessPart): boolean {
  return part.type === "text" && !part.output;
}

function isStandaloneWork(part: HarnessPart): boolean {
  if (isQuestionToolPart(part)) return false;
  return (
    part.type === "reasoning" ||
    (part.type === "tool" && part.state === "error")
  );
}

function patchCallIds(parts: HarnessPart[]): Set<string> {
  const ids = new Set<string>();
  for (const part of parts) {
    const callId = (part.call_id ?? "").trim();
    if (part.type === "patch" && callId) ids.add(callId);
  }
  return ids;
}

/** Successful edit/write whose patch card already represents the same call. */
function isPatchedFileTool(
  part: HarnessPart,
  patchedCalls: Set<string>,
): boolean {
  if (part.type !== "tool" || part.state === "error") return false;
  const tool = resolveToolName(part).toLowerCase();
  if (!PATCHED_FILE_TOOLS.has(tool)) return false;
  const callId = (part.call_id ?? "").trim();
  return Boolean(callId) && patchedCalls.has(callId);
}

/**
 * Drop parts that never render a timeline row: step markers, empty text,
 * edit/write calls already shown by their patch, task calls duplicated by a
 * subtask part and still-open questions (the composer sheet owns those).
 */
export function visibleTimelineParts(parts: HarnessPart[]): HarnessPart[] {
  const hasSubtask = parts.some((part) => part.type === "subtask");
  const patchedCalls = patchCallIds(parts);
  return parts.filter(
    (part) =>
      !SKIP_TYPES.has(part.type) &&
      !isEmptyText(part) &&
      !isPatchedFileTool(part, patchedCalls) &&
      !(hasSubtask && isTaskToolPart(part)) &&
      !isPendingQuestionPart(part),
  );
}

/**
 * Collapse consecutive successful/running tool parts into a group when two
 * or more appear in a row. Reasoning, errors, text, and cards flush the run.
 */
function buildRenderBlocks(parts: HarnessPart[]): RenderBlock[] {
  const blocks: RenderBlock[] = [];
  let run: HarnessPart[] = [];

  function flushRun(): void {
    const [only, ...more] = run;
    if (!only) return;
    blocks.push(
      more.length
        ? { kind: "group", parts: [...run] }
        : { kind: "single", part: only },
    );
    run = [];
  }

  for (const part of visibleTimelineParts(parts)) {
    const kind = blockKindOf(part);
    if (kind === "work") {
      run.push(part);
      continue;
    }
    flushRun();
    // A steer without text shows nothing, but still breaks the run.
    if (kind !== "steer" || part.output) blocks.push({ kind, part });
  }

  flushRun();
  return blocks;
}

/**
 * How a visible part renders. Answered/skipped/failed questions are compact
 * Q/A cards on patch level. A steer is a user message sent while the agent
 * ran: it breaks tool runs so the work before and after it never merges
 * into one group. Groupable work joins the current run.
 */
function blockKindOf(
  part: HarnessPart,
): Exclude<RenderBlock["kind"], "group"> | "work" {
  if (isQuestionToolPart(part) || desktopControlRequest(part)) return "card";
  if (
    part.type === "text" ||
    part.type === "compaction" ||
    part.type === "steer"
  )
    return part.type;
  if (isStandaloneWork(part)) return "single";
  return isWorkItem(part) ? "work" : "card";
}

/** Blocks that always stay visible outside "Worked for" and split its slices. */
function isTimelineAnchor(block: { kind: string }): boolean {
  return block.kind === "steer";
}

function isOuterWorkBlock(block: { kind: string }): boolean {
  return (
    block.kind !== "text" &&
    block.kind !== "compaction" &&
    !isTimelineAnchor(block)
  );
}

/**
 * Wrap the flat chronological timeline into "Worked for" card(s) from the
 * first response block through the last work block, preserving strict
 * chronological order (never hoist tools above intervening text).
 *
 * - No work → no card (text-only, compaction-only stay flat).
 * - Each card spans blocks[firstResponse .. lastWork] where firstResponse
 *   is the first text/work response block and lastWork is the final
 *   single/group/card (tool, reasoning, error, subtask/patch/question
 *   card). Inner text/compaction between response blocks stays inside in
 *   order; a leading compaction divider before any response stays outside.
 * - Delivered steers are the user's own messages and always stay visible
 *   outside. Each response slice keeps its own chronological card. Only
 *   trailing blocks after the last work
 *   (typically the final answer text) stay outside after the card.
 */
export function wrapFinishedWork<Block extends { kind: string }>(
  blocks: Block[],
  isWorkBlock: (block: Block) => boolean = isOuterWorkBlock,
): (Block | WorkedForBlock<Block>)[] {
  // Delivered steers (user messages) stay visible outside the collapsed
  // card. Split the flat timeline at each and wrap every response slice (first
  // response .. last work) separately so tools never hoist above
  // intervening blocks, anchors never hide inside the card, and order stays
  // strictly chronological. Compaction dividers between response blocks
  // move inside to honor chronology; a leading divider before any response
  // text/work stays outside.
  if (!blocks.some(isTimelineAnchor)) {
    return wrapWorkSlice(blocks, isWorkBlock);
  }
  const top: (Block | WorkedForBlock<Block>)[] = [];
  let slice: Block[] = [];
  function flushSlice(): void {
    if (slice.length === 0) return;
    const wrapped = wrapWorkSlice(slice, isWorkBlock);
    top.push(...wrapped);
    slice = [];
  }
  for (const block of blocks) {
    if (isTimelineAnchor(block)) {
      flushSlice();
      top.push(block);
      continue;
    }
    slice.push(block);
  }
  flushSlice();
  return top;
}

/** Wrap one anchor-free slice from its first response through its last work. */
function wrapWorkSlice<Block extends { kind: string }>(
  blocks: Block[],
  isWorkBlock: (block: Block) => boolean,
): (Block | WorkedForBlock<Block>)[] {
  let lastWork = -1;
  blocks.forEach((block, index) => {
    if (isWorkBlock(block)) lastWork = index;
  });
  if (lastWork === -1) return blocks;
  // The first text/work response; at the latest the last work block itself
  // (a leading compaction divider stays outside).
  const start = blocks.findIndex(
    (block) => block.kind === "text" || isWorkBlock(block),
  );
  const inner = blocks.slice(start, lastWork + 1);
  const shell: WorkedForBlock<Block> = { kind: "workedFor", blocks: inner };
  return [...blocks.slice(0, start), shell, ...blocks.slice(lastWork + 1)];
}

function sameParts(previous: HarnessPart[], next: HarnessPart[]): boolean {
  return (
    previous.length === next.length &&
    previous.every((part, index) => part === next[index])
  );
}

function reuseBlock(
  previous: MessageRenderBlock | undefined,
  next: MessageRenderBlock,
): MessageRenderBlock {
  if (previous?.kind === "group" && next.kind === "group") {
    return sameParts(previous.parts, next.parts) ? previous : next;
  }
  if (previous?.kind === "workedFor" && next.kind === "workedFor") {
    return reuseWorkedFor(previous, next);
  }
  return previous && samePart(previous, next) ? previous : next;
}

function reuseWorkedFor(
  previous: WorkedForRenderBlock,
  next: WorkedForRenderBlock,
): WorkedForRenderBlock {
  const blocks = reuseBlocks(previous.blocks, next.blocks);
  return blocks === previous.blocks ? previous : { kind: "workedFor", blocks };
}

/** Single-part blocks of the same kind showing the same part object. */
function samePart(
  previous: MessageRenderBlock,
  next: MessageRenderBlock,
): boolean {
  return (
    previous.kind === next.kind &&
    "part" in previous &&
    "part" in next &&
    previous.part === next.part
  );
}

/** Keep each block whose kind and part references match the same position. */
function reuseBlocks<Block extends MessageRenderBlock>(
  previous: Block[],
  next: Block[],
): Block[] {
  let unchanged = previous.length === next.length;
  const blocks = next.map((block, index) => {
    // A reused block came from `previous`, so it is a `Block` as well.
    const reused = reuseBlock(previous[index], block) as Block;
    if (reused !== previous[index]) unchanged = false;
    return reused;
  });
  return unchanged ? previous : blocks;
}

/**
 * Build timeline blocks, wrapping work after the assistant turn is idle.
 *
 * Pass the previous result as `previous` to keep unchanged block objects
 * (and the whole array when nothing moved), so renderers can skip blocks a
 * streamed delta did not touch. Parts are compared by reference: mutable
 * stores keep a part's object, immutable snapshots replace changed parts.
 */
export function buildMessageBlocks(
  parts: HarnessPart[],
  options: { finished?: boolean; previous?: MessageRenderBlock[] } = {},
): MessageRenderBlock[] {
  const rendered = buildRenderBlocks(parts);
  const blocks = options.finished ? wrapFinishedWork(rendered) : rendered;
  return options.previous ? reuseBlocks(options.previous, blocks) : blocks;
}

/** Number of grouped tool rows inside a work run. */
export function countWorkItems(parts: HarnessPart[]): number {
  return parts.filter(isWorkItem).length;
}
