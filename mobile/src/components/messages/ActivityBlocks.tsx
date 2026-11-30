/** Agent work between texts: grouped steps, subtasks and expandable details. */
import React, { useState } from "react";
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
import { useTheme } from "../../ui/theme";
import { Banner, NativeAction } from "../../ui/primitives";
import { ChatMarkdown } from "../ChatMarkdown";

import { ChatMessagesProps } from "./ChatMessages";
import { SteerBubble } from "./PromptBubble";
import {
  CodePanel,
  QuestionCard,
  TodoCard,
  ToolAttachmentCard,
} from "./PartCards";
import { blockKey, stepLabel, styles, toolInput } from "./transcriptShared";

interface BlockProps extends Pick<
  ChatMessagesProps,
  | "resolveMedia"
  | "onOpenFile"
  | "onOpenSubtask"
  | "onRequestPartDetail"
  | "onOpenAttachment"
> {
  block: ActivityMessageBlock;
  elapsedLabel: string;
  streaming: boolean;
  mediaVisible: boolean;
  mediaScopeKey?: string | number;
  todos?: HarnessTodo[];
}

export function BlockView({
  block,
  elapsedLabel,
  streaming,
  todos,
  resolveMedia,
  onOpenFile,
  onOpenSubtask,
  onRequestPartDetail,
  onOpenAttachment,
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
        onOpenAttachment={onOpenAttachment}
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
          markdown={block.part.output ?? ""}
          streaming={streaming}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          resolveMedia={resolveMedia}
          onOpenFile={onOpenFile}
        />
      </View>
    );
  if (block.kind === "question") return <QuestionCard part={block.part} />;
  if (block.kind === "todos")
    return todos?.length ? <TodoCard todos={todos} /> : null;
  return (
    <ActivityGroup
      parts={block.parts}
      onOpenSubtask={onOpenSubtask}
      onRequestPartDetail={onRequestPartDetail}
      resolveMedia={resolveMedia}
      onOpenFile={onOpenFile}
      onOpenAttachment={onOpenAttachment}
      mediaVisible={mediaVisible}
      mediaScopeKey={mediaScopeKey}
    />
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
        onPress={() => setOpen(!open)}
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
          {hidden > 0 ? (
            <NativeAction
              accessibilityRole="button"
              onPress={() => setShown(shown + HARNESS_PAGE_SIZE)}
              style={styles.stepRow}
            >
              <Text style={[styles.stepText, { color: theme.subtleText }]}>
                {`Show ${Math.min(hidden, HARNESS_PAGE_SIZE)} more`}
              </Text>
            </NativeAction>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

export type PartDetailProps = Pick<
  ChatMessagesProps,
  "onRequestPartDetail" | "resolveMedia" | "onOpenFile" | "onOpenAttachment"
> & { mediaVisible?: boolean; mediaScopeKey?: string | number };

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
  onRequestPartDetail?: ChatMessagesProps["onRequestPartDetail"],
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
  parts,
  onOpenSubtask,
  ...detailProps
}: {
  parts: HarnessPart[];
  onOpenSubtask?: ChatMessagesProps["onOpenSubtask"];
} & PartDetailProps): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(HARNESS_PAGE_SIZE);
  const summary = summarizeActivity(parts);
  const hidden = parts.length - shown;
  const first = parts[0]!;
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
          {!lone && hidden > 0 ? (
            <NativeAction
              accessibilityRole="button"
              onPress={() => setShown(shown + HARNESS_PAGE_SIZE)}
              style={styles.stepRow}
            >
              <Text style={[styles.stepText, { color: theme.subtleText }]}>
                {`Show ${Math.min(hidden, HARNESS_PAGE_SIZE)} more`}
              </Text>
            </NativeAction>
          ) : null}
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

function SubtaskStep({
  part,
  onOpenSubtask,
}: {
  part: HarnessPart;
  onOpenSubtask?: ChatMessagesProps["onOpenSubtask"];
}): React.JSX.Element {
  const { theme } = useTheme();
  const child = resolveChildSessionId(part) ?? "";
  const agent = String(part.meta?.agent ?? part.display?.agent ?? "Agent");
  const status =
    part.state === "running"
      ? "Working"
      : part.state === "error"
        ? "Failed"
        : "Completed";
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`${part.title || "Subtask"}, ${agent}, ${status}${child ? ", open subtask conversation" : ""}`}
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
          {part.title || "Subtask"}
          <Text style={{ color: theme.subtleText }}>
            {`\u2002${agent} · ${status}`}
          </Text>
        </Text>
        {child ? <ChevronRight size={15} color={theme.subtleText} /> : null}
      </View>
    </NativeAction>
  );
}

function PartDetail({
  state,
  resolveMedia,
  onOpenFile,
  onOpenAttachment,
  mediaVisible = true,
  mediaScopeKey,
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
          {current.output.trimEnd() ||
            (current.display?.preview ?? [])
              .map(
                (line) =>
                  `${line.type === "add" ? "+" : line.type === "del" ? "−" : " "}${line.content}`,
              )
              .join("\n") ||
            "No diff preview available."}
        </Text>
      </View>
    );
  const input = current.type === "tool" ? toolInput(current) : "";
  const output =
    current.output ||
    (current.type === "compaction"
      ? String(current.display?.summary ?? "")
      : "");
  const attachments = toolAttachments(current);
  if (!input && !output && !attachments.length)
    return (
      <Text style={[styles.detailNote, { color: theme.subtleText }]}>
        No additional details.
      </Text>
    );
  return (
    <View style={styles.partDetail}>
      {input ? <CodePanel title="Input" value={input} /> : null}
      {output ? (
        <ChatMarkdown
          markdown={output}
          variant="quiet"
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          resolveMedia={resolveMedia}
          onOpenFile={onOpenFile}
        />
      ) : null}
      {attachments.map((attachment, index) => (
        <ToolAttachmentCard
          key={`${attachment.filename}-${index}`}
          attachment={attachment}
          onOpenAttachment={onOpenAttachment}
          onOpenFile={onOpenFile}
          resolveMedia={resolveMedia}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
        />
      ))}
    </View>
  );
}
