/** SwiftUI rows that show a value or an action: value, gauge, button, note. */
import React from "react";
import {
  Button,
  Gauge,
  HStack,
  Image,
  ProgressView,
  Spacer,
  Text,
  VStack,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  controlSize,
  disabled,
  font,
  foregroundStyle,
  gaugeStyle,
  lineLimit,
  monospacedDigit,
  multilineTextAlignment,
  textSelection,
  tint,
} from "@expo/ui/swift-ui/modifiers";
import { definedProps } from "../definedProps";
import type {
  NativeFormButtonRow,
  NativeFormGaugeRow,
  NativeFormNoteRow,
  NativeFormValueRow,
} from "../NativeForm.types";
import { useTheme } from "../theme";
import { buttonRowColor, gaugeColor, toneColor, unitProgress } from "./shared";
import { LeadingSymbol, type RowSurface } from "./parts.ios";

interface RowProps<Row> {
  row: Row;
  surface: RowSurface;
}

function ValueLabel({ row }: { row: NativeFormValueRow }): React.JSX.Element {
  const { theme } = useTheme();
  const text = (
    <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
  );
  if (!row.symbol) return text;
  return (
    <HStack spacing={14}>
      <LeadingSymbol symbol={row.symbol} />
      {text}
    </HStack>
  );
}

/** Long or code-like values sit below their label and can be selected. */
function StackedValueRow({
  row,
  surface,
}: RowProps<NativeFormValueRow>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <VStack
      alignment="leading"
      spacing={6}
      modifiers={[accessibilityLabel(`${row.label}, ${row.value}`), ...surface]}
    >
      <ValueLabel row={row} />
      <Text
        modifiers={[
          font(
            row.monospace
              ? { textStyle: "callout", design: "monospaced" }
              : { textStyle: "body" },
          ),
          foregroundStyle(
            toneColor(theme, row.tone ?? (row.monospace ? "default" : "muted")),
          ),
          textSelection(true),
        ]}
      >
        {row.value}
      </Text>
    </VStack>
  );
}

/** A value that opens more detail, with a disclosure chevron. */
function PressableValueRow({
  row,
  surface,
  onPress,
}: RowProps<NativeFormValueRow> & { onPress: () => void }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Button
      onPress={onPress}
      testID={row.testID ?? row.id}
      modifiers={[
        disabled(Boolean(row.disabled)),
        accessibilityLabel(`${row.label}, ${row.value}`),
        ...surface,
      ]}
    >
      <HStack spacing={8}>
        <ValueLabel row={row} />
        <Spacer />
        <Text
          modifiers={[
            foregroundStyle(toneColor(theme, row.tone)),
            lineLimit(1),
          ]}
        >
          {row.value}
        </Text>
        <Image
          systemName="chevron.right"
          modifiers={[
            font({ textStyle: "footnote", weight: "semibold" }),
            foregroundStyle(theme.subtleText),
          ]}
        />
      </HStack>
    </Button>
  );
}

export function ValueRow({
  row,
  surface,
}: RowProps<NativeFormValueRow>): React.JSX.Element {
  const { theme } = useTheme();
  if (row.monospace || row.stacked)
    return <StackedValueRow row={row} surface={surface} />;
  if (row.onPress)
    return (
      <PressableValueRow row={row} surface={surface} onPress={row.onPress} />
    );
  return (
    <HStack
      spacing={8}
      modifiers={[accessibilityLabel(`${row.label}, ${row.value}`), ...surface]}
    >
      <ValueLabel row={row} />
      <Spacer />
      <Text
        modifiers={[
          foregroundStyle(toneColor(theme, row.tone)),
          multilineTextAlignment("trailing"),
          lineLimit(2),
        ]}
      >
        {row.value}
      </Text>
    </HStack>
  );
}

export function GaugeRow({
  row,
  surface,
}: RowProps<NativeFormGaugeRow>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <VStack alignment="leading" spacing={6} modifiers={surface}>
      <HStack>
        <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
        <Spacer />
        <Text
          modifiers={[
            foregroundStyle(
              toneColor(theme, row.tone === "default" ? "muted" : row.tone),
            ),
            monospacedDigit(),
          ]}
        >
          {row.valueLabel}
        </Text>
      </HStack>
      <Gauge
        value={unitProgress(row.value)}
        modifiers={[
          gaugeStyle("linearCapacity"),
          tint(gaugeColor(theme, row.tone)),
          accessibilityLabel(`${row.label}, ${row.valueLabel}`),
        ]}
      />
    </VStack>
  );
}

export function ButtonRow({
  row,
  surface,
}: RowProps<NativeFormButtonRow>): React.JSX.Element {
  const { theme } = useTheme();
  const color = buttonRowColor(theme, row);
  return (
    <Button
      onPress={row.onPress}
      testID={row.testID ?? row.id}
      {...definedProps({
        role: row.destructive ? ("destructive" as const) : undefined,
      })}
      modifiers={[
        disabled(row.disabled === true || row.busy === true),
        accessibilityLabel(row.title),
        ...surface,
      ]}
    >
      <HStack spacing={8}>
        {row.symbol ? (
          <Image
            systemName={row.symbol}
            modifiers={[font({ textStyle: "body" }), foregroundStyle(color)]}
          />
        ) : null}
        <Text modifiers={[foregroundStyle(color)]}>{row.title}</Text>
        {row.busy ? (
          <>
            <Spacer />
            <ProgressView />
          </>
        ) : null}
      </HStack>
    </Button>
  );
}

export function NoteRow({
  row,
  surface,
}: RowProps<NativeFormNoteRow>): React.JSX.Element {
  const { theme } = useTheme();
  const color = toneColor(theme, row.tone);
  const text = [font({ textStyle: "footnote" }), foregroundStyle(color)];
  if (!row.busy && !row.symbol)
    return <Text modifiers={[...text, ...surface]}>{row.text}</Text>;
  return (
    <HStack
      spacing={8}
      alignment={row.busy ? "center" : "firstTextBaseline"}
      modifiers={surface}
    >
      {row.busy ? (
        <ProgressView modifiers={[controlSize("small")]} />
      ) : row.symbol ? (
        <Image
          systemName={row.symbol}
          modifiers={[
            font({ textStyle: "footnote", weight: "semibold" }),
            foregroundStyle(color),
          ]}
        />
      ) : null}
      <Text modifiers={text}>{row.text}</Text>
    </HStack>
  );
}
