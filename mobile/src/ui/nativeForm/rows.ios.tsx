/** SwiftUI text, link, profile, card, weekday and date rows of `NativeForm`. */
import React, { useEffect, useRef } from "react";
import {
  Button,
  DatePicker,
  HStack,
  Image,
  Menu,
  NavigationLink,
  ProgressView,
  SecureField,
  Spacer,
  Text,
  TextField,
  VStack,
  useNativeState,
} from "@expo/ui/swift-ui";
import {
  accessibilityAddTraits,
  accessibilityLabel,
  autocorrectionDisabled,
  background,
  buttonBorderShape,
  buttonStyle,
  controlSize,
  disabled,
  font,
  foregroundStyle,
  frame,
  keyboardType,
  lineLimit,
  listRowBackground,
  listRowInsets,
  menuStyle,
  onSubmit,
  padding,
  shapes,
  submitLabel,
  textInputAutocapitalization,
  tint,
  type ModifierConfig,
} from "@expo/ui/swift-ui/modifiers";
import { ProminentLabel } from "../ProminentLabel.ios";
import type { NativeSymbol } from "../controls.types";
import type {
  NativeFormCardRow,
  NativeFormDateRow,
  NativeFormLinkRow,
  NativeFormProfileRow,
  NativeFormTextRow,
  NativeFormWeekdaysRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import { useTheme } from "../theme";
import { spokenLabel, toneColor } from "./shared";
import {
  WEEKDAY_TOGGLES,
  toggleWeekday,
  wallClockDate,
  wallClockValue,
} from "../wallClock";
import { CLEAR, LeadingSymbol, RowSurface } from "./parts.ios";

const KEYBOARDS = {
  default: "default",
  url: "url",
  email: "email-address",
  number: "numeric",
} as const;

export function TextRow({
  row,
  surface,
}: {
  row: NativeFormTextRow;
  surface: RowSurface;
}): React.JSX.Element {
  const text = useNativeState(row.value);
  const latest = useRef(row.value);
  useEffect(() => {
    if (row.value !== latest.current) {
      latest.current = row.value;
      text.set(row.value);
    }
  }, [row.value, text]);
  const common = {
    text,
    testID: row.testID ?? row.id,
    placeholder: row.placeholder ?? row.label,
    autoFocus: row.autoFocus,
    onTextChange: (value: string) => {
      latest.current = value;
      row.onChange(value);
    },
  };
  if (row.secure)
    return (
      <SecureField
        {...common}
        modifiers={[
          accessibilityLabel(row.label),
          disabled(Boolean(row.disabled)),
          submitLabel("done"),
          onSubmit(() => row.onSubmit?.()),
          ...surface,
        ]}
      />
    );
  return (
    <TextField
      {...common}
      axis={row.multiline ? "vertical" : "horizontal"}
      modifiers={[
        accessibilityLabel(row.label),
        disabled(Boolean(row.disabled)),
        keyboardType(KEYBOARDS[row.keyboard ?? "default"]),
        autocorrectionDisabled(!row.prose),
        textInputAutocapitalization(row.prose ? "sentences" : "never"),
        ...(row.monospace ? [font({ design: "monospaced" })] : []),
        // Return starts a new line in multiline prose instead of submitting.
        ...(row.multiline && row.prose
          ? []
          : [submitLabel("done"), onSubmit(() => row.onSubmit?.())]),
        ...(row.multiline
          ? [lineLimit({ min: row.lines?.[0] ?? 2, max: row.lines?.[1] ?? 6 })]
          : []),
        ...surface,
      ]}
    />
  );
}

/** Pushes the row's page onto the settings navigation stack. */
export function LinkRow({
  row,
  surface,
}: {
  row: NativeFormLinkRow;
  surface: RowSurface;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <NavigationLink
      value={row.route}
      testID={row.testID ?? row.id}
      modifiers={[
        disabled(Boolean(row.disabled)),
        accessibilityLabel(spokenLabel(row.title, row.subtitle, row.value)),
        ...surface,
      ]}
    >
      <HStack spacing={14} modifiers={[frame({ minHeight: 36 })]}>
        {row.symbol ? <LeadingSymbol symbol={row.symbol} /> : null}
        <VStack alignment="leading" spacing={2}>
          <Text modifiers={[foregroundStyle(theme.text), lineLimit(1)]}>
            {row.title}
          </Text>
          {row.subtitle ? (
            <Text
              modifiers={[
                font({ textStyle: "subheadline" }),
                foregroundStyle(toneColor(theme, row.subtitleTone)),
                lineLimit(1),
              ]}
            >
              {row.subtitle}
            </Text>
          ) : null}
        </VStack>
        <Spacer />
        {row.busy ? <ProgressView /> : null}
        {row.value ? (
          <Text
            modifiers={[
              foregroundStyle(toneColor(theme, row.valueTone)),
              lineLimit(1),
            ]}
          >
            {row.value}
          </Text>
        ) : null}
      </HStack>
    </NavigationLink>
  );
}

/** The account's initials on a neutral circle and name, above the sections. */
export function ProfileRow({
  row,
}: {
  row: NativeFormProfileRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <VStack
      spacing={12}
      modifiers={[
        frame({ maxWidth: Infinity }),
        listRowBackground(CLEAR),
        listRowInsets({ top: 4, leading: 0, bottom: 8, trailing: 0 }),
        accessibilityLabel(spokenLabel(row.title, row.subtitle)),
      ]}
    >
      <Text
        modifiers={[
          font({ size: 34, weight: "medium" }),
          foregroundStyle(theme.text),
          frame({ width: 88, height: 88 }),
          background(theme.card, shapes.circle()),
        ]}
      >
        {row.initials}
      </Text>
      <VStack spacing={3}>
        <Text
          modifiers={[
            font({ textStyle: "title2", weight: "semibold" }),
            foregroundStyle(theme.text),
            lineLimit(1),
          ]}
        >
          {row.title}
        </Text>
        {row.subtitle ? (
          <Text
            modifiers={[
              font({ textStyle: "subheadline" }),
              foregroundStyle(theme.mutedText),
              lineLimit(1),
            ]}
          >
            {row.subtitle}
          </Text>
        ) : null}
      </VStack>
    </VStack>
  );
}

/** A promoted card with an ink capsule (or menu), like ChatGPT's plan card. */
export function CardRow({
  row,
  surface,
}: {
  row: NativeFormCardRow;
  surface: RowSurface;
}): React.JSX.Element {
  const { theme } = useTheme();
  const capsule = [
    buttonStyle("borderedProminent"),
    buttonBorderShape("capsule"),
    controlSize("large"),
    tint(theme.primary),
    disabled(Boolean(row.disabled)),
  ];
  const label = (
    <ProminentLabel title={row.actionTitle} enabled={!row.disabled} />
  );
  return (
    <HStack
      spacing={12}
      modifiers={[
        padding({ vertical: 6 }),
        frame({ minHeight: 64 }),
        ...surface,
      ]}
    >
      <VStack alignment="leading" spacing={3}>
        <Text
          modifiers={[
            font({ textStyle: "headline" }),
            foregroundStyle(theme.text),
            lineLimit(2),
          ]}
        >
          {row.title}
        </Text>
        {row.subtitle ? (
          <Text
            modifiers={[
              font({ textStyle: "subheadline" }),
              foregroundStyle(theme.mutedText),
              lineLimit(3),
            ]}
          >
            {row.subtitle}
          </Text>
        ) : null}
      </VStack>
      <Spacer />
      {row.onAction || !row.actions?.length ? (
        <Button
          onPress={row.onAction}
          testID={row.testID ?? row.id}
          modifiers={[...capsule, accessibilityLabel(row.actionTitle)]}
        >
          {label}
        </Button>
      ) : (
        <Menu
          label={label}
          testID={row.testID ?? row.id}
          modifiers={[
            menuStyle("button"),
            ...capsule,
            accessibilityLabel(row.actionTitle),
          ]}
        >
          {row.actions.map((action) => (
            <Button
              key={action.id}
              label={action.title}
              systemImage={
                action.selected
                  ? "checkmark"
                  : (action.symbol as NativeSymbol | undefined)
              }
              role={action.destructive ? "destructive" : undefined}
              modifiers={[disabled(Boolean(action.disabled))]}
              onPress={() => row.onSelect?.(action.id)}
            />
          ))}
        </Menu>
      )}
    </HStack>
  );
}

/** Seven round day toggles below the label, as in Clock and Reminders. */
export function WeekdaysRow({
  row,
  surface,
}: {
  row: NativeFormWeekdaysRow;
  surface: RowSurface;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <VStack alignment="leading" spacing={10} modifiers={surface}>
      <HStack>
        <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
        <Spacer />
        {row.summary ? (
          <Text modifiers={[foregroundStyle(theme.mutedText)]}>
            {row.summary}
          </Text>
        ) : null}
      </HStack>
      <HStack spacing={0}>
        {WEEKDAY_TOGGLES.map((day) => {
          const on = row.value.includes(day.value);
          return (
            <Button
              key={day.value}
              testID={`${row.testID ?? row.id}-${day.value}`}
              onPress={() => {
                row.onChange(toggleWeekday(row.value, day.value));
              }}
              // Plain buttons keep each toggle its own tap target in a row.
              modifiers={[
                buttonStyle("plain"),
                frame({ maxWidth: Infinity }),
                disabled(Boolean(row.disabled)),
                accessibilityLabel(day.name),
                accessibilityAddTraits(on ? ["isSelected"] : []),
              ]}
            >
              <Text
                modifiers={[
                  font({ size: 15, weight: "semibold" }),
                  foregroundStyle(on ? theme.primaryForeground : theme.text),
                  frame({ width: 34, height: 34 }),
                  background(
                    on ? theme.primary : theme.controlFill,
                    shapes.circle(),
                  ),
                ]}
              >
                {day.short}
              </Text>
            </Button>
          );
        })}
      </HStack>
    </VStack>
  );
}

/** Compact SwiftUI date or time picker; a red minus removes a listed entry. */
export function DateRow({
  row,
  surface,
}: {
  row: NativeFormDateRow;
  surface: RowSurface;
}): React.JSX.Element {
  const { theme } = useTheme();
  // The calendar draws the selected day in white on the tint; near-white ink
  // would hide it in dark mode.
  const pickerTint = theme.scheme === "dark" ? "#8E8E93" : theme.primary;
  const picker = (extra: ModifierConfig[]) => (
    <DatePicker
      title={row.label}
      selection={wallClockDate(row.mode, row.value)}
      displayedComponents={[row.mode === "date" ? "date" : "hourAndMinute"]}
      range={
        row.minimumDate
          ? { start: wallClockDate("date", row.minimumDate) }
          : undefined
      }
      onDateChange={(date) => {
        const value = wallClockValue(row.mode, date);
        if (value !== row.value) row.onChange(value);
      }}
      testID={row.testID ?? row.id}
      modifiers={[tint(pickerTint), disabled(Boolean(row.disabled)), ...extra]}
    />
  );
  if (!row.onRemove) return picker(surface);
  return (
    <HStack spacing={12} modifiers={surface}>
      <Button
        onPress={row.onRemove}
        testID={`${row.testID ?? row.id}-remove`}
        modifiers={[
          buttonStyle("plain"),
          disabled(Boolean(row.disabled)),
          accessibilityLabel(`Remove ${row.label}`),
        ]}
      >
        <Image
          systemName="minus.circle.fill"
          size={20}
          color={statusColor("critical", theme)}
        />
      </Button>
      {picker([])}
    </HStack>
  );
}
