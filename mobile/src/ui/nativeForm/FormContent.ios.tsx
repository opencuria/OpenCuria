import React from "react";
import {
  Button,
  Form,
  Image,
  ProgressView,
  Section,
  Text,
  VStack,
} from "@expo/ui/swift-ui";
import {
  accessibilityHidden,
  accessibilityLabel,
  background,
  buttonBorderShape,
  buttonStyle,
  controlSize,
  font,
  foregroundStyle,
  frame,
  headerProminence,
  multilineTextAlignment,
  padding,
  refreshable,
  scrollContentBackground,
  scrollDismissesKeyboard,
  tint,
} from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormEmptyState,
  NativeFormProps,
  NativeFormSection,
} from "../NativeForm.types";
import { ProminentLabel } from "../ProminentLabel.ios";
import { useTheme } from "../theme";
import { Row } from "./FormRow.ios";
import { PROMINENT_STYLE } from "./parts.ios";
import { toneColor } from "./shared";
import { definedProps } from "../definedProps";

function FormSection({
  section,
}: {
  section: NativeFormSection;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Section
      {...definedProps({ title: section.title })}
      // Every header is the sentence-case, bold ink header of the sheet.
      modifiers={[headerProminence("increased")]}
      footer={
        section.footer ? (
          <Text
            modifiers={[
              foregroundStyle(toneColor(theme, section.footerTone ?? "muted")),
            ]}
          >
            {section.footer}
          </Text>
        ) : undefined
      }
    >
      {section.rows.map((row) => (
        <Row key={row.id} row={row} />
      ))}
    </Section>
  );
}

/**
 * Empty, no-results or load-failure state: a quiet symbol, a title, a
 * description and at most one prominent ink action.
 */
function EmptyState({
  empty,
}: {
  empty: NativeFormEmptyState;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { action } = empty;
  return (
    <VStack spacing={8} modifiers={[padding({ horizontal: 32 })]}>
      <Image
        systemName={empty.symbol}
        modifiers={[
          font({ size: 44 }),
          foregroundStyle(theme.subtleText),
          padding({ bottom: 6 }),
          accessibilityHidden(true),
        ]}
      />
      <Text
        modifiers={[
          font({ textStyle: "title3", weight: "semibold" }),
          foregroundStyle(theme.text),
          multilineTextAlignment("center"),
        ]}
      >
        {empty.title}
      </Text>
      {empty.description ? (
        <Text
          modifiers={[
            font({ textStyle: "subheadline" }),
            foregroundStyle(theme.mutedText),
            multilineTextAlignment("center"),
          ]}
        >
          {empty.description}
        </Text>
      ) : null}
      {action ? (
        action.busy ? (
          <ProgressView
            {...definedProps({ testID: action.testID })}
            modifiers={[accessibilityLabel(action.title), padding({ top: 14 })]}
          />
        ) : (
          <Button
            onPress={action.onPress}
            {...definedProps({ testID: action.testID })}
            modifiers={[
              buttonStyle(PROMINENT_STYLE),
              buttonBorderShape("capsule"),
              controlSize("large"),
              tint(theme.primary),
              accessibilityLabel(action.title),
              padding({ top: 14 }),
            ]}
          >
            <ProminentLabel title={action.title} symbol={action.symbol} />
          </Button>
        )
      ) : null}
    </VStack>
  );
}

/**
 * The SwiftUI Form without a host, for screens that already run inside
 * SwiftUI: a page of the settings navigation stack or a sheet's form.
 */
export function NativeFormContent({
  sections,
  onRefresh,
  empty,
  loading,
  testID,
}: Pick<
  NativeFormProps,
  "sections" | "onRefresh" | "empty" | "loading" | "testID"
>): React.JSX.Element {
  const { theme } = useTheme();
  if (!sections.length && (loading || empty))
    return (
      // Fills the host or page so the state sits in the middle of the canvas.
      <VStack
        {...definedProps({ testID })}
        modifiers={[
          frame({ maxWidth: Infinity, maxHeight: Infinity }),
          background(theme.background),
        ]}
      >
        {loading || !empty ? <ProgressView /> : <EmptyState empty={empty} />}
      </VStack>
    );
  return (
    <Form
      {...definedProps({ testID })}
      modifiers={[
        scrollContentBackground("hidden"),
        background(theme.background),
        scrollDismissesKeyboard("interactively"),
        ...(onRefresh ? [refreshable(onRefresh)] : []),
      ]}
    >
      {sections.map((section) => (
        <FormSection key={section.id} section={section} />
      ))}
    </Form>
  );
}
