/** Contexts, layout constants, formatting and styles shared by the transcript. */
import React from "react";
import { Platform, StyleSheet } from "react-native";
import type { HarnessPart } from "@opencuria/chat-core/harness";
import type { ActivityMessageBlock } from "@opencuria/chat-core/harnessActivity";
import type { MessageSkill } from "@opencuria/chat-core/messageSkills";
import {
  parseToolArguments,
  toolDisplayLabel,
} from "@opencuria/chat-core/toolDisplay";

import { nonEmpty } from "@opencuria/chat-core/text";
import type { RenderPublishedApp } from "./ChatMessages.types";

/**
 * Renderer for apps in the transcript. A context, so that install progress
 * updates the card without re-rendering transcript rows.
 */
export const PublishedAppContext = React.createContext<
  RenderPublishedApp | undefined | null
>(null);

/**
 * Opens the workspace desktop an agent asked the user to take over; null
 * where the host has no desktop (the request then shows without a button).
 */
export const DesktopControlContext = React.createContext<(() => void) | null>(
  null,
);

/** The skills that can be chosen; they name the ones a message was sent with. */
export const SkillsContext = React.createContext<readonly MessageSkill[]>([]);

/** Message actions keep native touch targets; their glyphs align with the text. */
export const ACTION_SIZE = Platform.OS === "ios" ? 44 : 36;
export const ACTION_ICON = 17;
/** A prompt bubble fills at most this much of its row. */
const USER_BUBBLE_MAX_WIDTH = "82%";
/** The same as a share, for widths computed from the measured row. */
export const USER_BUBBLE_SHARE = Number.parseFloat(USER_BUBBLE_MAX_WIDTH) / 100;
export const USER_BUBBLE_RADIUS = 24;
/** How long the iOS context menu takes to close after an action. */
export const MENU_DISMISS_MS = 350;
/** Selection handles reach this far beyond a selected bubble. */
export const HANDLE_SLOP = 16;

/** Reports a touch on the transcript, in page coordinates. */
export type SelectionTouch = (pageX: number, pageY: number) => void;
/**
 * The prompt selected in place, if any, listens to touches on the
 * transcript: it ends its selection when the transcript is touched
 * elsewhere, as tapping beside selected text does.
 */
export interface PromptSelection {
  /** Starts listening; the returned function stops it. */
  listen: (touch: SelectionTouch) => () => void;
}

export const PromptSelectionContext = React.createContext<PromptSelection>({
  listen: () => () => undefined,
});
function formatData(value: Record<string, unknown>): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    // Not JSON (a cycle or a BigInt): name what it holds.
    return Object.keys(value).join(", ");
  }
}
/** Tool arguments for the detail panel, without the redundant tool id. */
export function toolInput(part: HarnessPart): string {
  const args = parseToolArguments(part);
  const rest = Object.fromEntries(
    Object.entries(part.input ?? {}).filter(([key]) => key !== "tool"),
  );
  const shown = Object.keys(args).length ? args : rest;
  return Object.keys(shown).length ? formatData(shown) : "";
}

interface StepLabel {
  label: string;
  note: string;
}

function textOf(value: unknown): string | undefined {
  return typeof value === "string" ? nonEmpty(value) : undefined;
}

/** "+12 −3", the lines a patch added and removed. */
function lineCounts(part: HarnessPart): string[] {
  const additions = part.display?.additions ?? 0;
  const deletions = part.display?.deletions ?? 0;
  return [
    additions ? `+${String(additions)}` : "",
    deletions ? `−${String(deletions)}` : "",
  ];
}

function patchStep(part: HarnessPart, failed: string): StepLabel {
  const path =
    textOf(part.display?.path) ?? textOf(part.meta?.["path"]) ?? part.title;
  return {
    label: path ? `Edited ${basename(path)}` : "Edited file",
    note: [...lineCounts(part), failed].filter(Boolean).join(" "),
  };
}

/** Detail-less timeline parts may name their tool only in the projection. */
function toolStep(part: HarnessPart, failed: string): StepLabel {
  const shownTool = part.display?.tool;
  const named = part.tool || !shownTool ? part : { ...part, tool: shownTool };
  return { label: toolDisplayLabel(named), note: failed };
}

const STEP_LABELS: Partial<
  Record<HarnessPart["type"], (part: HarnessPart, failed: string) => StepLabel>
> = {
  patch: patchStep,
  reasoning: (part) => ({
    label: "Thought",
    note: part.display?.summary ?? "",
  }),
  compaction: (part) => ({
    label: nonEmpty(part.title) ?? "Context compacted",
    note: "",
  }),
  tool: toolStep,
};

/** One-line label and quiet note for a step inside an activity run. */
export function stepLabel(part: HarnessPart): StepLabel {
  const failed = part.state === "error" ? "failed" : "";
  const label = STEP_LABELS[part.type];
  return label
    ? label(part, failed)
    : { label: nonEmpty(part.title) ?? part.type, note: failed };
}
function basename(path: string): string {
  return nonEmpty(path.replace(/\/+$/, "").split("/").pop()) ?? path;
}
export function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}
export function blockKey(block: ActivityMessageBlock, index: number): string {
  if (block.kind === "workedFor") {
    const first = block.blocks[0];
    return `workedFor:${first ? blockKey(first, index) : String(index)}`;
  }
  if (block.kind === "activity")
    return `activity:${block.parts[0]?.id ?? String(index)}`;
  return `${block.kind}:${block.part.id}`;
}

export const styles = StyleSheet.create({
  listRoot: { flex: 1, minHeight: 0 },
  appBlock: { marginVertical: 6 },
  empty: {
    flexGrow: 1,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 32,
  },
  // Cards such as the setup guide use the width a phone has.
  emptyContent: { paddingHorizontal: 16, paddingVertical: 16 },
  emptyFill: { width: "100%", alignItems: "center" },
  emptyTitle: {
    fontSize: 22,
    lineHeight: 28,
    fontWeight: "400",
    textAlign: "center",
  },
  listContent: {
    paddingHorizontal: 16,
    paddingTop: 10,
    paddingBottom: 4,
  },
  jumpButton: { position: "absolute", alignSelf: "center", bottom: 0 },
  messageFrame: { maxWidth: 820, width: "100%", gap: 4, paddingBottom: 24 },
  userFrame: { alignSelf: "flex-end", alignItems: "flex-end" },
  assistantFrame: { alignSelf: "flex-start", alignItems: "flex-start" },
  userBubble: {
    maxWidth: USER_BUBBLE_MAX_WIDTH,
    minWidth: 48,
    borderRadius: USER_BUBBLE_RADIUS,
    paddingVertical: 13,
    paddingHorizontal: 16,
  },
  promptRow: { alignSelf: "stretch", alignItems: "flex-end" },
  selectText: { fontSize: 17, lineHeight: 26, padding: 0 },
  promptSkills: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "flex-end",
    gap: 6,
    maxWidth: USER_BUBBLE_MAX_WIDTH,
    marginTop: 2,
  },
  promptSkill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    maxWidth: "100%",
    borderRadius: 12,
    paddingVertical: 4,
    paddingHorizontal: 9,
  },
  promptSkillName: {
    flexShrink: 1,
    fontSize: 12,
    lineHeight: 16,
    fontWeight: "500",
  },
  userMessageContent: { gap: 10 },
  assistantBody: { width: "100%", gap: 6 },
  steerRow: { alignSelf: "flex-end", alignItems: "flex-end", maxWidth: "94%" },
  steerCaption: { fontSize: 11, lineHeight: 16, marginTop: 3 },
  sendingCaption: {
    fontSize: 11,
    lineHeight: 16,
    marginTop: 3,
    alignSelf: "flex-end",
  },
  textBlock: { width: "100%" },
  // Glyphs, not their touch targets, line up with the text above.
  messageActions: {
    flexDirection: "row",
    alignItems: "center",
    marginLeft: -(ACTION_SIZE - ACTION_ICON) / 2,
  },
  editHint: {
    maxWidth: "92%",
    marginTop: 6,
    fontSize: 14,
    lineHeight: 20,
    textAlign: "right",
  },
  streamingCursor: {
    flexDirection: "row",
    alignItems: "center",
    gap: 7,
    height: 24,
  },
  cursorBar: { width: 2, height: 16, borderRadius: 2 },
  activity: { width: "100%" },
  activityHeader: { paddingVertical: 5 },
  activityTitle: { fontSize: 17, lineHeight: 22 },
  workedForContent: { gap: 6 },
  activitySteps: {
    borderLeftWidth: StyleSheet.hairlineWidth,
    marginLeft: 2,
    marginBottom: 4,
    paddingLeft: 12,
  },
  stepRow: { paddingVertical: 5 },
  stepText: { fontSize: 15, lineHeight: 20 },
  subtaskStep: { flexDirection: "row", alignItems: "center", gap: 6 },
  partDetail: { gap: 8, paddingBottom: 8 },
  detailNote: { fontSize: 13, lineHeight: 18, paddingBottom: 8 },
  detailTitle: { fontSize: 14, lineHeight: 20, fontWeight: "600" },
  codePanel: { padding: 12, borderRadius: 12, gap: 6 },
  codeTitle: {
    fontSize: 11,
    fontWeight: "600",
    textTransform: "uppercase",
    letterSpacing: 0.6,
  },
  codeText: { fontSize: 12, lineHeight: 18, fontFamily: "monospace" },
  diff: { maxHeight: 320, padding: 12, borderRadius: 12, marginBottom: 8 },
  diffText: { fontFamily: "monospace", fontSize: 12, lineHeight: 18 },
  pdfCard: {
    minHeight: 52,
    borderRadius: 13,
    paddingHorizontal: 12,
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
  },
  questionCard: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: 15,
    padding: 13,
    gap: 9,
  },
  questionHeader: { flexDirection: "row", alignItems: "center", gap: 8 },
  cardTitle: { flex: 1 },
  cardAction: { alignSelf: "flex-start" },
  todoCard: {
    width: "100%",
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: 18,
    overflow: "hidden",
  },
  todoHeader: { paddingHorizontal: 12, paddingVertical: 10 },
  todoDivider: { height: StyleSheet.hairlineWidth },
  todoRow: { flexDirection: "row", alignItems: "flex-start", paddingLeft: 12 },
  todoIcon: {
    width: 20,
    height: 21,
    marginTop: 10,
    marginRight: 12,
    alignItems: "center",
    justifyContent: "center",
  },
  todoBadge: {
    width: 20,
    height: 20,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
  },
  todoTextBox: { flex: 1, marginRight: 12, paddingVertical: 10 },
  todoText: { fontSize: 17, lineHeight: 21 },
});
