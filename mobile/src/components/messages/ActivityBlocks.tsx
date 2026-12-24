/** Agent work between texts: grouped steps, subtasks and expandable details. */
import React, { memo, useState } from "react";
import { Text, View } from "react-native";
import { ChevronRight } from "lucide-react-native";
import type { HarnessPart, HarnessTodo } from "@opencuria/chat-core/harness";
import {
  summarizeActivity,
  type ActivityMessageBlock,
} from "@opencuria/chat-core/harnessActivity";
import { HARNESS_PAGE_SIZE } from "@opencuria/chat-core/harnessPagination";
import { toolAttachments } from "@opencuria/chat-core/harnessAttachments";
import { resolveChildSessionId } from "@opencuria/chat-core/harnessSubtaskActivity";
import { sameFields, sameItems } from "../../state/same";
import { useTheme } from "../../ui/theme";
import { Banner } from "../../ui/primitives";
import { NativeAction } from "../../ui/controls";
import { ChatMarkdown } from "../ChatMarkdown";

import type {
  OpenFile,
  OpenSubtask,
  PartDetailProps,
  RequestPartDetail,
} from "./ChatMessages.types";
import type { ChatMediaResolver } from "../useWorkspaceMedia";
import { SteerBubble } from "./PromptBubble";
import {
  CodePanel,
  DesktopControlCard,
  QuestionCard,
  TodoCard,
  ToolAttachmentCard,
} from "./PartCards";
import { blockKey, stepLabel, styles, toolInput } from "./transcriptShared";

interface BlockProps {
  resolveMedia?: ChatMediaResolver | undefined;
  onOpenFile?: OpenFile | undefined;
  onOpenSubtask?: OpenSubtask | undefined;
  onRequestPartDetail?: RequestPartDetail | undefined;
  block: ActivityMessageBlock;
  elapsedLabel: string;
  streaming: boolean;
  mediaVisible: boolean;
  mediaScopeKey?: string | number | undefined;
  todos?: HarnessTodo[] | undefined;
}

/** Whether two blocks show the same parts; a part that changes is replaced. */
function sameBlock(
  left: ActivityMessageBlock,
  right: ActivityMessageBlock,
): boolean {
  if (left.kind === "workedFor")
    return (
      right.kind === "workedFor" &&
      sameItems(left.blocks, right.blocks, sameBlock)
    );
  if (left.kind === "activity")
    return right.kind === "activity" && sameItems(left.parts, right.parts);
  return (
    left.kind === right.kind && "part" in right && left.part === right.part
  );
}

function sameBlockProps(
  { block: previousBlock, ...previous }: BlockProps,
  { block, ...next }: BlockProps,
): boolean {
  return sameBlock(previousBlock, block) && sameFields(previous, next);
}

/**
 * One block of an answer. Every token rebuilds the answer's blocks, so a
 * block renders again only when its own parts or what it shows changed.
 */
export const BlockView = memo(function BlockView({
  block,
  elapsedLabel,
  streaming,
  todos,
  resolveMedia,
  onOpenFile,
  onOpenSubtask,
  onRequestPartDetail,
  mediaVisible,
  mediaScopeKey,
}: BlockProps): React.JSX.Element | null {
  if (block.kind === "workedFor")
    return (
      <WorkedForBlock
        blocks={block.blocks}
        elapsedLabel={elapsedLabel}
        streaming={streaming}
        todos={todos}
        resolveMedia={resolveMedia}
        onOpenFile={onOpenFile}
        onOpenSubtask={onOpenSubtask}
        onRequestPartDetail={onRequestPartDetail}
        mediaVisible={mediaVisible}
        mediaScopeKey={mediaScopeKey}
      />
    );
  if (block.kind === "steer")
    return (
      <SteerBubble
        partId={block.part.id}
        markdown={block.part.output}
        mediaScopeKey={mediaScopeKey}
        mediaVisible={mediaVisible}
        resolveMedia={resolveMedia}
        onOpenFile={onOpenFile}
      />
    );
  if (block.kind === "text")
    return (
      <View testID={`chat-part-${block.part.id}`} style={styles.textBlock}>
        <ChatMarkdown
          markdown={block.part.output}
          streaming={streaming}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          resolveMedia={resolveMedia}
          onOpenFile={onOpenFile}
        />
      </View>
    );
  if (block.kind === "question") return <QuestionCard part={block.part} />;
  if (block.kind === "desktop_control")
    return <DesktopControlCard part={block.part} />;
  if (block.kind === "todos")
    return todos?.length ? <TodoCard todos={todos} /> : null;
  const [first] = block.parts;
  if (!first) return null;
  return (
    <ActivityGroup
      first={first}
      parts={block.parts}
      onOpenSubtask={onOpenSubtask}
      onRequestPartDetail={onRequestPartDetail}
      resolveMedia={resolveMedia}
      onOpenFile={onOpenFile}
      mediaVisible={mediaVisible}
      mediaScopeKey={mediaScopeKey}
    />
  );
}, sameBlockProps);

/** The next page of steps, while some are hidden. */
function ShowMore({
  hidden,
  onPress,
}: {
  hidden: number;
  onPress: () => void;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (hidden <= 0) return null;
  return (
    <NativeAction
      accessibilityRole="button"
      onPress={onPress}
      style={styles.stepRow}
    >
      <Text style={[styles.stepText, { color: theme.subtleText }]}>
        {`Show ${String(Math.min(hidden, HARNESS_PAGE_SIZE))} more`}
      </Text>
    </NativeAction>
  );
}

/** Finished work uses the same quiet disclosure as exploration and commands. */
function WorkedForBlock({
  blocks,
  ...props
}: Omit<BlockProps, "block"> & {
  blocks: Extract<ActivityMessageBlock, { kind: "workedFor" }>["blocks"];
}): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(HARNESS_PAGE_SIZE);
  const label = props.elapsedLabel
    ? `Worked for ${props.elapsedLabel}`
    : "Worked";
  const hidden = blocks.length - shown;
  return (
    <View testID="chat-worked-for" style={styles.activity}>
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={label}
        accessibilityState={{ expanded: open }}
        onPress={() => {
          setOpen(!open);
        }}
        style={styles.activityHeader}
      >
        <Text style={[styles.activityTitle, { color: theme.mutedText }]}>
          {label}
        </Text>
      </NativeAction>
      {open ? (
        <View
          style={[
            styles.activitySteps,
            styles.workedForContent,
            { borderLeftColor: theme.border },
          ]}
        >
          {blocks.slice(0, shown).map((block, index) => (
            <BlockView key={blockKey(block, index)} block={block} {...props} />
          ))}
          <ShowMore
            hidden={hidden}
            onPress={() => {
              setShown(shown + HARNESS_PAGE_SIZE);
            }}
          />
        </View>
      ) : null}
    </View>
  );
}

interface PartDetailState {
  current: HarnessPart;
  loading: boolean;
  error: boolean;
  load: () => Promise<void>;
  /** Fetch omitted heavy fields the first time the part is expanded. */
  ensure: () => void;
}

function usePartDetail(
  part: HarnessPart,
  onRequestPartDetail?: RequestPartDetail,
): PartDetailState {
  const [detail, setDetail] = useState<HarnessPart | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const load = async () => {
    if (!onRequestPartDetail || loading) return;
    setLoading(true);
    setError(false);
    try {
      const loaded = await onRequestPartDetail(part.session_id, part.id);
      if (loaded) setDetail(loaded);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  };
  return {
    current: detail ?? part,
    loading,
    error,
    load,
    ensure: () => {
      if (part.detail_loaded === false && !detail) void load();
    },
  };
}

/**
 * One quiet line such as "Explored 9 files, 2 searches" for a run of agent
 * work. It expands to the individual steps, one page at a time; a lone thought
 * or compaction expands straight to its text.
 */
function ActivityGroup({
  first,
  parts,
  onOpenSubtask,
  ...detailProps
}: {
  /** The first of `parts`; a group always has one. */
  first: HarnessPart;
  parts: HarnessPart[];
  onOpenSubtask?: OpenSubtask | undefined;
} & PartDetailProps): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(HARNESS_PAGE_SIZE);
  const summary = summarizeActivity(parts);
  const hidden = parts.length - shown;
  const lone =
    parts.length === 1 &&
    (first.type === "reasoning" || first.type === "compaction");
  const detail = usePartDetail(first, detailProps.onRequestPartDetail);
  return (
    <View testID={`chat-activity-${first.id}`} style={styles.activity}>
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={[summary.title, summary.detail]
          .filter(Boolean)
          .join(" ")}
        accessibilityState={{ expanded: open, busy: summary.running }}
        onPress={() => {
          setOpen(!open);
          if (!open && lone) detail.ensure();
        }}
        style={styles.activityHeader}
      >
        <Text style={[styles.activityTitle, { color: theme.mutedText }]}>
          {summary.title}
          {summary.detail ? (
            <Text style={{ color: theme.subtleText }}>
              {`\u2002${summary.detail}`}
            </Text>
          ) : null}
        </Text>
      </NativeAction>
      {open ? (
        <View style={[styles.activitySteps, { borderLeftColor: theme.border }]}>
          {lone ? (
            <PartDetail state={detail} {...detailProps} />
          ) : (
            parts
              .slice(0, shown)
              .map((part) =>
                part.type === "subtask" ? (
                  <SubtaskStep
                    key={part.id}
                    part={part}
                    onOpenSubtask={onOpenSubtask}
                  />
                ) : (
                  <ActivityStep key={part.id} part={part} {...detailProps} />
                ),
              )
          )}
          <ShowMore
            hidden={lone ? 0 : hidden}
            onPress={() => {
              setShown(shown + HARNESS_PAGE_SIZE);
            }}
          />
        </View>
      ) : null}
    </View>
  );
}

function ActivityStep({
  part,
  ...detailProps
}: { part: HarnessPart } & PartDetailProps): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const detail = usePartDetail(part, detailProps.onRequestPartDetail);
  const { label, note } = stepLabel(detail.current);
  return (
    <View testID={`chat-work-row-${part.id}`}>
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={note ? `${label}, ${note}` : label}
        accessibilityState={{ expanded: open }}
        onPress={() => {
          setOpen(!open);
          if (!open) detail.ensure();
        }}
        style={styles.stepRow}
      >
        <Text
          numberOfLines={open ? undefined : 1}
          style={[styles.stepText, { color: theme.mutedText }]}
        >
          {label}
          {note ? (
            <Text style={{ color: theme.subtleText }}>{`\u2002${note}`}</Text>
          ) : null}
        </Text>
      </NativeAction>
      {open ? <PartDetail state={detail} {...detailProps} /> : null}
    </View>
  );
}

/** What a subtask step reads: its title, agent and state. */
function subtaskSummary(part: HarnessPart) {
  const named = part.meta?.["agent"] ?? part.display?.agent;
  const status =
    part.state === "running"
      ? "Working"
      : part.state === "error"
        ? "Failed"
        : "Completed";
  return {
    title: part.title || "Subtask",
    agent: typeof named === "string" ? named : "Agent",
    status,
  };
}

function SubtaskStep({
  part,
  onOpenSubtask,
}: {
  part: HarnessPart;
  onOpenSubtask?: OpenSubtask | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const child = resolveChildSessionId(part) ?? "";
  const { title, agent, status } = subtaskSummary(part);
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`${title}, ${agent}, ${status}${child ? ", open subtask conversation" : ""}`}
      disabled={!child}
      onPress={() => onOpenSubtask?.(child)}
      testID={`chat-subtask-${part.id}`}
      style={styles.stepRow}
    >
      <View style={styles.subtaskStep}>
        <Text
          numberOfLines={1}
          style={[styles.stepText, { flex: 1, color: theme.mutedText }]}
        >
          {title}
          <Text style={{ color: theme.subtleText }}>
            {`\u2002${agent} · ${status}`}
          </Text>
        </Text>
        {child ? <ChevronRight size={15} color={theme.subtleText} /> : null}
      </View>
    </NativeAction>
  );
}

const DIFF_MARKS = { add: "+", del: "−" } as const;

/** A patch's diff: its output, else the preview lines, else a note. */
function patchText(part: HarnessPart): string {
  const preview = (part.display?.preview ?? [])
    .map(
      (line) =>
        `${line.type === "add" || line.type === "del" ? DIFF_MARKS[line.type] : " "}${line.content}`,
    )
    .join("\n");
  return part.output.trimEnd() || preview || "No diff preview available.";
}

/** A tool's input, a step's output (a compaction's summary) and attachments. */
function partContent(part: HarnessPart) {
  return {
    input: part.type === "tool" ? toolInput(part) : "",
    output:
      part.output ||
      (part.type === "compaction" ? (part.display?.summary ?? "") : ""),
    attachments: toolAttachments(part),
  };
}

/** A step's input, output and attachments, or a note that there are none. */
function PartDetailBody({
  current,
  resolveMedia,
  onOpenFile,
  mediaVisible = true,
  mediaScopeKey,
}: { current: HarnessPart } & PartDetailProps): React.JSX.Element {
  const { theme } = useTheme();
  const { input, output, attachments } = partContent(current);
  if (!input && !output && !attachments.length)
    return (
      <Text style={[styles.detailNote, { color: theme.subtleText }]}>
        No additional details.
      </Text>
    );
  const media = { resolveMedia, mediaVisible, mediaScopeKey, onOpenFile };
  return (
    <View style={styles.partDetail}>
      {input ? <CodePanel title="Input" value={input} /> : null}
      {output ? (
        <ChatMarkdown markdown={output} variant="quiet" {...media} />
      ) : null}
      {attachments.map((attachment, index) => (
        <ToolAttachmentCard
          key={`${attachment.filename ?? "attachment"}-${String(index)}`}
          attachment={attachment}
          {...media}
        />
      ))}
    </View>
  );
}

function PartDetail({
  state,
  ...detailProps
}: { state: PartDetailState } & PartDetailProps): React.JSX.Element {
  const { theme } = useTheme();
  const { current, loading, error, load } = state;
  if (loading)
    return (
      <Text style={[styles.detailNote, { color: theme.subtleText }]}>
        Loading details…
      </Text>
    );
  if (error)
    return (
      <Banner
        tone="neutral"
        message="Could not load this detail."
        actionLabel="Retry"
        onAction={() => {
          void load();
        }}
      />
    );
  if (current.type === "patch")
    return (
      <View style={[styles.diff, { backgroundColor: theme.codeBackground }]}>
        <Text selectable style={[styles.diffText, { color: theme.mutedText }]}>
          {patchText(current)}
        </Text>
      </View>
    );
  return <PartDetailBody current={current} {...detailProps} />;
}
