/**
 * Cards for tool attachments, published apps, questions, desktop take-over
 * requests, code and todos.
 */
import React, { useMemo, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import {
  ArrowRight,
  Check,
  ChevronRight,
  CircleDashed,
  CircleX,
  FileCode2,
  MessageSquareText,
  Monitor,
} from "lucide-react-native";
import { desktopControlRequest } from "@opencuria/chat-core/desktopControl";
import type { HarnessPart, HarnessTodo } from "@opencuria/chat-core/harness";
import type { ToolAttachment } from "@opencuria/chat-core/harnessAttachments";
import type { PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { useTheme } from "../../ui/theme";
import { Button, NativeAction } from "../../ui/controls";
import { ChatMarkdown } from "../ChatMarkdown";

import { MentionImage } from "./PromptBubble";
import type { PartDetailProps } from "./ChatMessages.types";
import {
  DesktopControlContext,
  PublishedAppContext,
  styles,
} from "./transcriptShared";

/** A tool's picture inline; other files open in the file viewer. */
export function ToolAttachmentCard({
  attachment,
  onOpenFile,
  resolveMedia,
  mediaVisible = true,
  mediaScopeKey,
}: {
  attachment: ToolAttachment;
} & Omit<PartDetailProps, "onRequestPartDetail">): React.JSX.Element {
  const { theme } = useTheme();
  const { path, mime } = attachment;
  const filename =
    (attachment.filename ?? "") ||
    (mime.toLowerCase() === "application/pdf"
      ? "PDF attachment"
      : "Tool attachment");
  if (mime.toLowerCase().startsWith("image/"))
    return (
      <MentionImage
        path={path}
        name={filename}
        resolveMedia={resolveMedia}
        mediaVisible={mediaVisible}
        mediaScopeKey={mediaScopeKey}
      />
    );
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`Open attachment ${filename}`}
      onPress={() => onOpenFile?.(path)}
      style={[styles.pdfCard, { backgroundColor: theme.surfaceMuted }]}
    >
      <FileCode2 size={18} color={theme.mutedText} />
      <View style={{ flex: 1 }}>
        <Text numberOfLines={1} style={{ color: theme.text, fontSize: 14 }}>
          {filename}
        </Text>
        <Text style={{ color: theme.mutedText, fontSize: 12 }}>{mime}</Text>
      </View>
      <ChevronRight size={17} color={theme.mutedText} />
    </NativeAction>
  );
}

/** An app the agent sent to the phone; the host renders its install card. */
export function PublishedAppBlock({
  app,
}: {
  app: PublishedAppReference;
}): React.JSX.Element {
  const { theme } = useTheme();
  const render = React.useContext(PublishedAppContext);
  return (
    <View testID={`chat-app-${app.appId}`} style={styles.appBlock}>
      {render ? (
        render(app)
      ) : (
        <Text style={{ color: theme.mutedText, fontSize: 14 }}>
          {`Sent ${app.name} to your phone`}
        </Text>
      )}
    </View>
  );
}

/** A framed card in the transcript, led by a small icon and a bold title. */
function TitledCard({
  Icon,
  title,
  testID,
  children,
}: React.PropsWithChildren<{
  Icon: typeof Monitor;
  title: string;
  testID: string;
}>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      testID={testID}
      style={[
        styles.questionCard,
        { borderColor: theme.border, backgroundColor: theme.surfaceMuted },
      ]}
    >
      <View style={styles.questionHeader}>
        <Icon size={16} color={theme.mutedText} />
        <Text
          style={[styles.detailTitle, styles.cardTitle, { color: theme.text }]}
        >
          {title}
        </Text>
      </View>
      {children}
    </View>
  );
}

export function QuestionCard({
  part,
}: {
  part: HarnessPart;
}): React.JSX.Element {
  const { theme } = useTheme();
  const rows = Array.isArray(part.display?.question_rows)
    ? part.display.question_rows
    : [];
  return (
    <TitledCard
      Icon={MessageSquareText}
      title="Question"
      testID={`chat-question-${part.id}`}
    >
      {rows.length ? (
        rows.map((row, index) => (
          <View key={index} style={{ gap: 4 }}>
            <Text style={{ color: theme.text, fontSize: 14, lineHeight: 21 }}>
              {row.question}
            </Text>
            {row.answer ? (
              <Text
                style={{ color: theme.mutedText, fontSize: 14, lineHeight: 20 }}
              >
                {row.answer}
              </Text>
            ) : null}
          </View>
        ))
      ) : (
        <ChatMarkdown
          markdown={part.output || part.title || "Question answered"}
        />
      )}
    </TitledCard>
  );
}

/**
 * An agent asks the user to take the desktop over (a captcha, a code) and
 * waits until they gave control back; afterwards a quiet line remains.
 */
export function DesktopControlCard({
  part,
}: {
  part: HarnessPart;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const openDesktop = React.useContext(DesktopControlContext);
  const request = desktopControlRequest(part);
  const testID = `chat-desktop-control-${part.id}`;
  if (!request) return null;
  if (!request.waiting)
    return (
      <Text
        testID={testID}
        style={[styles.stepText, styles.stepRow, { color: theme.mutedText }]}
      >
        {part.state === "error"
          ? "The agent stopped waiting for you"
          : "You gave control back"}
      </Text>
    );
  return (
    <TitledCard
      Icon={Monitor}
      title="The agent asks you to take over the desktop"
      testID={testID}
    >
      {request.reason ? (
        <Text style={{ color: theme.text, fontSize: 14, lineHeight: 21 }}>
          {request.reason}
        </Text>
      ) : null}
      {openDesktop ? (
        <Button
          title="Open desktop"
          symbol="desktopcomputer"
          compact
          onPress={openDesktop}
          style={styles.cardAction}
          testID="desktop-control-open"
        />
      ) : null}
    </TitledCard>
  );
}

export function CodePanel({
  title,
  value,
}: {
  title: string;
  value: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={[styles.codePanel, { backgroundColor: theme.codeBackground }]}>
      <Text style={[styles.codeTitle, { color: theme.subtleText }]}>
        {title}
      </Text>
      <Text selectable style={[styles.codeText, { color: theme.text }]}>
        {value}
      </Text>
    </View>
  );
}

function isFinished(todo: HarnessTodo): boolean {
  return todo.status === "completed" || todo.status === "cancelled";
}

/** One to-do: its status icon and text; finished ones are struck through. */
function TodoRow({
  todo,
  first,
}: {
  todo: HarnessTodo;
  first: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const finished = isFinished(todo);
  const color =
    todo.status === "in_progress"
      ? theme.text
      : finished
        ? theme.subtleText
        : theme.mutedText;
  return (
    <View
      accessible
      accessibilityLabel={`${todo.content}, ${todo.status.replace("_", " ")}`}
      testID={`chat-todo-${todo.id}`}
      style={styles.todoRow}
    >
      <View style={styles.todoIcon}>
        <TodoStatusIcon status={todo.status} />
      </View>
      <View
        style={[
          styles.todoTextBox,
          !first && {
            borderTopWidth: StyleSheet.hairlineWidth,
            borderTopColor: theme.border,
          },
        ]}
      >
        <Text
          style={[
            styles.todoText,
            {
              color,
              textDecorationLine: finished ? "line-through" : "none",
            },
          ]}
        >
          {todo.content}
        </Text>
      </View>
    </View>
  );
}

/** The session's to-do list, shown where the agent last updated it. */
export function TodoCard({
  todos,
}: {
  todos: HarnessTodo[];
}): React.JSX.Element {
  const { theme } = useTheme();
  const sorted = useMemo(
    () => [...todos].sort((left, right) => left.order - right.order),
    [todos],
  );
  const done = todos.filter((todo) => todo.status === "completed").length;
  const settled = todos.every(isFinished);
  // A finished list folds to its header until the reader opens it.
  const [override, setOverride] = useState<boolean | null>(null);
  const open = override ?? !settled;
  return (
    <View
      testID="chat-todos"
      style={[styles.todoCard, { borderColor: theme.border }]}
    >
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`To-dos, ${String(done)} of ${String(todos.length)} done`}
        accessibilityState={{ expanded: open }}
        onPress={() => {
          setOverride(!open);
        }}
        style={styles.todoHeader}
      >
        <Text style={[styles.todoText, { color: theme.text }]}>
          To-dos
          <Text style={{ color: theme.subtleText }}>
            {`\u2002${String(done)}/${String(todos.length)}`}
          </Text>
        </Text>
      </NativeAction>
      {open ? (
        <>
          <View
            style={[styles.todoDivider, { backgroundColor: theme.border }]}
          />
          {sorted.map((todo, index) => (
            <TodoRow key={todo.id} todo={todo} first={index === 0} />
          ))}
        </>
      ) : null}
    </View>
  );
}

function TodoStatusIcon({
  status,
}: {
  status: HarnessTodo["status"];
}): React.JSX.Element {
  const { theme } = useTheme();
  if (status === "pending")
    return (
      <CircleDashed size={20} strokeWidth={1.6} color={theme.subtleText} />
    );
  if (status === "cancelled")
    return <CircleX size={20} strokeWidth={1.6} color={theme.subtleText} />;
  const active = status === "in_progress";
  return (
    <View
      style={[
        styles.todoBadge,
        { backgroundColor: active ? theme.text : theme.subtleText },
      ]}
    >
      {active ? (
        <ArrowRight size={13} strokeWidth={2.6} color={theme.background} />
      ) : (
        <Check size={12} strokeWidth={3} color={theme.background} />
      )}
    </View>
  );
}
