/** Cards for tool attachments, published apps, questions, code and todos. */
import React, { useMemo, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import { Image } from "expo-image";
import {
  ArrowRight,
  Check,
  ChevronRight,
  CircleDashed,
  CircleX,
  FileCode2,
  MessageSquareText,
} from "lucide-react-native";
import type { HarnessPart, HarnessTodo } from "@opencuria/chat-core/harness";
import { toolAttachments } from "@opencuria/chat-core/harnessAttachments";
import { type PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { useTheme } from "../../ui/theme";
import { NativeAction } from "../../ui/primitives";
import { ChatMarkdown } from "../ChatMarkdown";

import { MentionImage } from "./PromptBubble";
import { PartDetailProps } from "./ActivityBlocks";
import { PublishedAppContext, styles } from "./transcriptShared";

export function ToolAttachmentCard({
  attachment,
  onOpenAttachment,
  onOpenFile,
  resolveMedia,
  mediaVisible = true,
  mediaScopeKey,
}: {
  attachment: ReturnType<typeof toolAttachments>[number];
} & Omit<PartDetailProps, "onRequestPartDetail">): React.JSX.Element {
  const { theme } = useTheme();
  const { path, url, mime } = attachment;
  const filename =
    attachment.filename ||
    (mime.toLowerCase() === "application/pdf"
      ? "PDF attachment"
      : "Tool attachment");
  const isImage = mime.toLowerCase().startsWith("image/");
  // Current parts reference a workspace file; legacy parts inline a data URL.
  if (path && isImage)
    return (
      <MentionImage
        path={path}
        name={filename}
        resolveMedia={resolveMedia}
        mediaVisible={mediaVisible}
        mediaScopeKey={mediaScopeKey}
      />
    );
  const open = () => {
    if (path) onOpenFile?.(path);
    else if (url) onOpenAttachment?.({ uri: url, filename, mime });
  };
  if (isImage && url) {
    return (
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`Open image preview ${filename}`}
        onPress={open}
        style={styles.toolAttachmentImage}
      >
        <Image
          source={{ uri: url }}
          contentFit="contain"
          style={styles.attachmentImage}
          accessibilityLabel={filename}
        />
        <Text
          numberOfLines={1}
          style={{ color: theme.subtleText, fontSize: 12 }}
        >
          {filename}
        </Text>
      </NativeAction>
    );
  }
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`Open attachment ${filename}`}
      onPress={open}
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
    <View
      testID={`chat-question-${part.id}`}
      style={[
        styles.questionCard,
        { borderColor: theme.border, backgroundColor: theme.surfaceMuted },
      ]}
    >
      <View style={styles.questionHeader}>
        <MessageSquareText size={16} color={theme.mutedText} />
        <Text style={[styles.detailTitle, { color: theme.text }]}>
          Question
        </Text>
      </View>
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
    </View>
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
  const settled = todos.every(
    (todo) => todo.status === "completed" || todo.status === "cancelled",
  );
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
        accessibilityLabel={`To-dos, ${done} of ${todos.length} done`}
        accessibilityState={{ expanded: open }}
        onPress={() => setOverride(!open)}
        style={styles.todoHeader}
      >
        <Text style={[styles.todoText, { color: theme.text }]}>
          To-dos
          <Text style={{ color: theme.subtleText }}>
            {`\u2002${done}/${todos.length}`}
          </Text>
        </Text>
      </NativeAction>
      {open ? (
        <>
          <View
            style={[styles.todoDivider, { backgroundColor: theme.border }]}
          />
          {sorted.map((todo, index) => {
            const finished =
              todo.status === "completed" || todo.status === "cancelled";
            return (
              <View
                key={todo.id}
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
                    index > 0 && {
                      borderTopWidth: StyleSheet.hairlineWidth,
                      borderTopColor: theme.border,
                    },
                  ]}
                >
                  <Text
                    style={[
                      styles.todoText,
                      {
                        color:
                          todo.status === "in_progress"
                            ? theme.text
                            : finished
                              ? theme.subtleText
                              : theme.mutedText,
                        textDecorationLine: finished ? "line-through" : "none",
                      },
                    ]}
                  >
                    {todo.content}
                  </Text>
                </View>
              </View>
            );
          })}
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
