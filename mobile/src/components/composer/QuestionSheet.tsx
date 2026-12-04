/** Pending questions of the agent: choices, custom answers and drafts. */
import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
  type LayoutChangeEvent,
} from "react-native";
import { MessageCircleQuestion, PenLine } from "lucide-react-native";
import type { HarnessQuestionRequest } from "@opencuria/chat-core/harness";
import {
  collectQuestionAnswers,
  emptyQuestionDraft,
  isQuestionCustomActive,
  selectedQuestionOptions,
  setQuestionCustomAnswer,
  toggleQuestionOption,
  type QuestionDraft,
} from "@opencuria/chat-core/harnessQuestion";
import { gateSourceLabel } from "@opencuria/chat-core/harnessSubtaskActivity";
import { Button } from "../../ui/controls";
import { NativeOption, OPTION_ROW } from "../../ui/selection";
import { useTheme } from "../../ui/theme";

import type { ComposerGates } from "./ComposerSheets.types";
import { SheetHeader, settle, sheetStyles, usePage } from "./SheetHeader";

interface QuestionDrafts {
  get: (request: HarnessQuestionRequest) => QuestionDraft;
  update: (
    request: HarnessQuestionRequest,
    change: (draft: QuestionDraft) => QuestionDraft,
  ) => void;
}

/**
 * Unsent answers per pending request. They live in the stack, so a mention
 * sheet covering the question keeps them; resolved requests drop theirs.
 */
export function useQuestionDrafts(
  requests: HarnessQuestionRequest[],
): QuestionDrafts {
  const [drafts, setDrafts] = useState<Record<string, QuestionDraft>>({});
  const ids = requests.map((request) => request.request_id).join("\n");
  useEffect(() => {
    const pending = new Set(ids.split("\n"));
    setDrafts((current) => {
      const kept = Object.entries(current).filter(([id]) => pending.has(id));
      return kept.length === Object.keys(current).length
        ? current
        : Object.fromEntries(kept);
    });
  }, [ids]);
  const get = useCallback(
    (request: HarnessQuestionRequest) =>
      drafts[request.request_id] ?? emptyQuestionDraft(request),
    [drafts],
  );
  const update = useCallback(
    (
      request: HarnessQuestionRequest,
      change: (draft: QuestionDraft) => QuestionDraft,
    ) => {
      setDrafts((current) => ({
        ...current,
        [request.request_id]: change(
          current[request.request_id] ?? emptyQuestionDraft(request),
        ),
      }));
    },
    [],
  );
  return { get, update };
}

export function QuestionSheet({
  requests,
  drafts,
  submitting,
  onSubmit,
  onSkip,
  collapsed,
  onToggleCollapsed,
}: {
  requests: HarnessQuestionRequest[];
  drafts: QuestionDrafts;
  submitting: boolean;
  onSubmit: ComposerGates["onSubmitQuestion"];
  onSkip: ComposerGates["onSkipQuestion"];
  collapsed: boolean;
  onToggleCollapsed: () => void;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const [page, setPage] = usePage(requests[0]?.request_id, requests.length);
  const inView = useAnswerInView();
  const request = requests[page];
  if (!request) return null;
  const draft = drafts.get(request);
  const numbered = request.questions.length > 1;
  const answers = collectQuestionAnswers(request, draft);
  // Nothing to send yet: Skip is the way out.
  const answered = answers.some((answer) => answer.trim().length > 0);

  const run = (action: () => void | Promise<void>) => {
    if (!submitting) void settle(action);
  };

  return (
    <View testID="composer-question-sheet" style={styles.shrink}>
      <SheetHeader
        icon={<MessageCircleQuestion size={16} color={theme.mutedText} />}
        title="Questions"
        badge={gateSourceLabel(request.agent_name)}
        noun="question"
        page={page}
        total={requests.length}
        onPage={setPage}
        busy={submitting}
        collapsed={collapsed}
        onToggleCollapsed={onToggleCollapsed}
      />
      {collapsed ? null : (
        <>
          <ScrollView
            ref={inView.scroll}
            onLayout={inView.onViewportLayout}
            style={styles.shrink}
            contentContainerStyle={styles.questions}
            keyboardShouldPersistTaps="handled"
            nestedScrollEnabled
            scrollsToTop={false}
          >
            {request.questions.map((question, index) => {
              const selected = selectedQuestionOptions(draft, index);
              const hasOptions = Boolean(question.options?.length);
              const caption = [
                question.header,
                hasOptions && question.multiple ? "Select all that apply" : "",
              ]
                .filter(Boolean)
                .join(" · ");
              return (
                <View
                  key={`${request.request_id}-${String(index)}`}
                  onLayout={(event) => {
                    inView.onQuestionLayout(index, event);
                  }}
                  style={styles.question}
                >
                  <View style={styles.prompt}>
                    {caption ? (
                      <Text
                        style={[styles.caption, { color: theme.mutedText }]}
                      >
                        {caption}
                      </Text>
                    ) : null}
                    <Text
                      accessibilityRole="header"
                      style={[sheetStyles.questionText, { color: theme.text }]}
                    >
                      {numbered ? (
                        <Text style={{ color: theme.subtleText }}>
                          {index + 1}.{" "}
                        </Text>
                      ) : null}
                      {question.question}
                    </Text>
                  </View>
                  <View style={styles.choices}>
                    {question.options?.map((option) => {
                      const picked = selected.includes(option.label);
                      return (
                        <ChoiceCard key={option.label} active={picked}>
                          <NativeOption
                            label={option.label}
                            description={option.description}
                            selected={picked}
                            multiple={question.multiple}
                            disabled={submitting}
                            onPress={() => {
                              drafts.update(request, (current) =>
                                toggleQuestionOption(
                                  current,
                                  request,
                                  index,
                                  option.label,
                                ),
                              );
                            }}
                          />
                        </ChoiceCard>
                      );
                    })}
                    <CustomAnswer
                      question={question.question}
                      hasOptions={hasOptions}
                      value={draft.custom[index] ?? ""}
                      active={isQuestionCustomActive(draft, request, index)}
                      disabled={submitting}
                      onChangeText={(value) => {
                        drafts.update(request, (current) =>
                          setQuestionCustomAnswer(
                            current,
                            request,
                            index,
                            value,
                          ),
                        );
                      }}
                      onFocus={() => {
                        inView.onFocus(index);
                      }}
                      onBlur={inView.onBlur}
                    />
                  </View>
                </View>
              );
            })}
          </ScrollView>
          <View style={sheetStyles.actions}>
            <Button
              title="Skip"
              variant="secondary"
              shape="capsule"
              disabled={submitting}
              onPress={() => {
                run(() => onSkip(request.request_id));
              }}
              style={sheetStyles.action}
              testID="composer-question-skip"
            />
            <Button
              title="Continue"
              variant="primary"
              shape="capsule"
              busy={submitting}
              disabled={!answered}
              onPress={() => {
                run(() => onSubmit(request.request_id, answers));
              }}
              style={sheetStyles.action}
              testID="composer-question-submit"
            />
          </View>
        </>
      )}
    </View>
  );
}

/**
 * Keeps a focused free-text answer in view while the sheet shrinks above the
 * keyboard. The answer row ends its question, so the question's lower edge
 * stays at the bottom of the visible area, also as the sheet keeps resizing.
 */
function useAnswerInView() {
  const scroll = useRef<ScrollView>(null);
  const questions = useRef<{ y: number; height: number }[]>([]);
  const viewport = useRef(0);
  const focused = useRef<number | null>(null);
  const reveal = useCallback((animated: boolean) => {
    const frame =
      focused.current === null ? undefined : questions.current[focused.current];
    if (!frame) return;
    scroll.current?.scrollTo({
      y: Math.max(0, frame.y + frame.height - viewport.current),
      animated,
    });
  }, []);
  return {
    scroll,
    onViewportLayout: (event: LayoutChangeEvent) => {
      viewport.current = event.nativeEvent.layout.height;
      reveal(false);
    },
    onQuestionLayout: (index: number, event: LayoutChangeEvent) => {
      questions.current[index] = event.nativeEvent.layout;
    },
    onFocus: (index: number) => {
      focused.current = index;
      // After the keyboard, which shrinks the sheet, has come up.
      setTimeout(() => {
        reveal(true);
      }, 300);
    },
    onBlur: () => {
      focused.current = null;
    },
  };
}

/** Rounded tile of one choice; a picked choice is outlined in the ink. */
function ChoiceCard({
  active,
  children,
}: React.PropsWithChildren<{ active: boolean }>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      style={[
        styles.choice,
        {
          backgroundColor: theme.controlFill,
          borderColor: active ? theme.primary : "transparent",
        },
      ]}
    >
      {children}
    </View>
  );
}

/**
 * Free-text answer, the last choice beneath the options: its pencil lines up
 * with their indicators. Typing replaces a single choice (chat-core rules).
 */
function CustomAnswer({
  question,
  hasOptions,
  value,
  active,
  disabled,
  onChangeText,
  onFocus,
  onBlur,
}: {
  question: string;
  hasOptions: boolean;
  value: string;
  active: boolean;
  disabled: boolean;
  onChangeText: (value: string) => void;
  onFocus: () => void;
  onBlur: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ChoiceCard active={active}>
      <View testID="composer-question-custom-row" style={styles.custom}>
        <View style={styles.customIcon}>
          <PenLine
            size={18}
            strokeWidth={2}
            color={active ? theme.text : theme.subtleText}
          />
        </View>
        <TextInput
          accessibilityLabel={`Your answer for ${question}`}
          placeholder={hasOptions ? "Something else…" : "Your answer…"}
          placeholderTextColor={theme.subtleText}
          value={value}
          editable={!disabled}
          multiline
          autoCorrect
          spellCheck
          autoCapitalize="sentences"
          submitBehavior="blurAndSubmit"
          returnKeyType="done"
          textAlignVertical="top"
          selectionColor={theme.primary}
          onChangeText={onChangeText}
          onFocus={onFocus}
          onBlur={onBlur}
          style={[styles.customInput, { color: theme.text }]}
          testID="composer-question-custom"
        />
      </View>
    </ChoiceCard>
  );
}

const styles = StyleSheet.create({
  shrink: { flexShrink: 1, minHeight: 0 },
  questions: {
    gap: 24,
    paddingHorizontal: 12,
    paddingTop: 2,
    paddingBottom: 4,
  },
  question: { gap: 12 },
  prompt: { gap: 3, paddingHorizontal: 4 },
  caption: { fontSize: 13, lineHeight: 18, fontWeight: "500" },
  choices: { gap: 8 },
  choice: {
    borderRadius: 16,
    borderCurve: "continuous",
    borderWidth: 1.5,
    overflow: "hidden",
  },
  // As tall as a one-line option row, its text in the label's size.
  custom: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: OPTION_ROW.gap,
    paddingHorizontal: OPTION_ROW.inset,
    paddingVertical: (OPTION_ROW.minHeight - OPTION_ROW.lineHeight) / 2,
  },
  customIcon: {
    width: OPTION_ROW.indicator,
    height: OPTION_ROW.lineHeight,
    alignItems: "center",
    justifyContent: "center",
  },
  customInput: {
    flex: 1,
    minHeight: OPTION_ROW.lineHeight,
    maxHeight: OPTION_ROW.lineHeight * 5,
    padding: 0,
    paddingTop: 0,
    paddingBottom: 0,
    fontSize: OPTION_ROW.fontSize,
    lineHeight: OPTION_ROW.lineHeight,
  },
});
