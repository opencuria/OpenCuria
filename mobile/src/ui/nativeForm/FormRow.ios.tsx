/** SwiftUI rendering of one `NativeForm` row by kind. */
import React from "react";
import {
  Button,
  Gauge,
  HStack,
  Image,
  Picker,
  ProgressView,
  Section,
  Spacer,
  Stepper,
  Text,
  Toggle,
  VStack,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  controlSize,
  disabled,
  font,
  foregroundStyle,
  gaugeStyle,
  labelsHidden,
  lineLimit,
  listRowBackground,
  monospacedDigit,
  multilineTextAlignment,
  pickerStyle,
  tag,
  textSelection,
  tint,
} from "@expo/ui/swift-ui/modifiers";
import type { NativeFormRow } from "../NativeForm.types";
import { statusColor, switchOnColor } from "../statusColors";
import { useTheme } from "../theme";
import { pickerOption, spokenLabel, toneColor, unitProgress } from "./shared";
import { LeadingSymbol, RowSurface } from "./parts.ios";
import { HeaderRow, ItemRow } from "./ItemRow.ios";
import {
  CardRow,
  DateRow,
  LinkRow,
  ProfileRow,
  TextRow,
  WeekdaysRow,
} from "./rows.ios";
import { definedProps } from "../definedProps";

export function Row({ row }: { row: NativeFormRow }): React.JSX.Element {
  const { theme } = useTheme();
  // Grouped rows sit on a card on the canvas; hero and profile rows do not.
  const surface: RowSurface = [listRowBackground(theme.card)];
  switch (row.kind) {
    case "item":
      return <ItemRow row={row} surface={surface} />;
    case "header":
      return <HeaderRow row={row} />;
    case "link":
      return <LinkRow row={row} surface={surface} />;
    case "profile":
      return <ProfileRow row={row} />;
    case "card":
      return <CardRow row={row} surface={surface} />;
    case "text":
      return <TextRow row={row} surface={surface} />;
    case "toggle":
      return (
        <Toggle
          isOn={row.value}
          testID={row.testID ?? row.id}
          onIsOnChange={row.onChange}
          modifiers={[
            // An ink tint would put the white knob on white in dark mode.
            tint(switchOnColor(theme)),
            disabled(Boolean(row.disabled)),
            accessibilityLabel(spokenLabel(row.label, row.subtitle)),
            ...surface,
          ]}
        >
          <HStack spacing={14}>
            {row.symbol ? <LeadingSymbol symbol={row.symbol} /> : null}
            <VStack alignment="leading" spacing={2}>
              <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
              {row.subtitle ? (
                <Text
                  modifiers={[
                    font({ textStyle: "footnote" }),
                    foregroundStyle(toneColor(theme, row.subtitleTone)),
                  ]}
                >
                  {row.subtitle}
                </Text>
              ) : null}
            </VStack>
          </HStack>
        </Toggle>
      );
    case "picker":
      return (
        <Picker
          label={
            row.symbol ? (
              <HStack spacing={14}>
                <LeadingSymbol symbol={row.symbol} />
                <Text modifiers={[foregroundStyle(theme.text)]}>
                  {row.label}
                </Text>
              </HStack>
            ) : (
              row.label
            )
          }
          selection={row.value}
          testID={row.testID ?? row.id}
          onSelectionChange={(value: string) => {
            const option = pickerOption(row, value);
            if (option && !option.disabled) row.onChange(value);
          }}
          modifiers={[
            pickerStyle("menu"),
            tint(theme.primary),
            disabled(Boolean(row.disabled)),
            accessibilityLabel(row.label),
            ...surface,
          ]}
        >
          {row.groups.map((group, index) =>
            group.title ? (
              <Section key={group.title} title={group.title}>
                {group.options.map((option) => (
                  <Text
                    key={option.value}
                    modifiers={[
                      tag(option.value),
                      disabled(Boolean(option.disabled)),
                    ]}
                  >
                    {option.label}
                  </Text>
                ))}
              </Section>
            ) : (
              group.options.map((option) => (
                <Text
                  key={`${index}-${option.value}`}
                  modifiers={[
                    tag(option.value),
                    disabled(Boolean(option.disabled)),
                  ]}
                >
                  {option.label}
                </Text>
              ))
            ),
          )}
        </Picker>
      );
    case "stepper":
      return (
        <HStack modifiers={surface}>
          <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
          <Spacer />
          <Text
            modifiers={[foregroundStyle(theme.mutedText), monospacedDigit()]}
          >
            {row.format(row.value)}
          </Text>
          <Stepper
            label={row.label}
            value={row.value}
            min={row.min}
            max={row.max}
            step={row.step}
            onValueChange={(value) => {
              row.onChange(Math.min(row.max, Math.max(row.min, value)));
            }}
            modifiers={[
              labelsHidden(),
              disabled(Boolean(row.disabled)),
              accessibilityLabel(`${row.label}, ${row.format(row.value)}`),
            ]}
          />
        </HStack>
      );
    case "value": {
      const label = row.symbol ? (
        <HStack spacing={14}>
          <LeadingSymbol symbol={row.symbol} />
          <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
        </HStack>
      ) : (
        <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
      );
      if (row.monospace || row.stacked)
        return (
          <VStack
            alignment="leading"
            spacing={6}
            modifiers={[
              accessibilityLabel(`${row.label}, ${row.value}`),
              ...surface,
            ]}
          >
            {label}
            <Text
              modifiers={[
                font(
                  row.monospace
                    ? { textStyle: "callout", design: "monospaced" }
                    : { textStyle: "body" },
                ),
                foregroundStyle(
                  toneColor(
                    theme,
                    row.tone ?? (row.monospace ? "default" : "muted"),
                  ),
                ),
                textSelection(true),
              ]}
            >
              {row.value}
            </Text>
          </VStack>
        );
      if (row.onPress)
        return (
          <Button
            onPress={row.onPress}
            testID={row.testID ?? row.id}
            modifiers={[
              disabled(Boolean(row.disabled)),
              accessibilityLabel(`${row.label}, ${row.value}`),
              ...surface,
            ]}
          >
            <HStack spacing={8}>
              {label}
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
      return (
        <HStack
          spacing={8}
          modifiers={[
            accessibilityLabel(`${row.label}, ${row.value}`),
            ...surface,
          ]}
        >
          {label}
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
    case "segmented":
      return (
        <Picker
          label={row.label}
          selection={row.value}
          testID={row.testID ?? row.id}
          onSelectionChange={(value: string) => {
            if (value !== row.value) row.onChange(value);
          }}
          modifiers={[
            pickerStyle("segmented"),
            labelsHidden(),
            disabled(Boolean(row.disabled)),
            ...surface,
          ]}
        >
          {row.options.map((option) => (
            <Text
              key={option.value}
              modifiers={[
                tag(option.value),
                ...(option.accessibilityLabel
                  ? [accessibilityLabel(option.accessibilityLabel)]
                  : []),
              ]}
            >
              {option.label}
            </Text>
          ))}
        </Picker>
      );
    case "weekdays":
      return <WeekdaysRow row={row} surface={surface} />;
    case "date":
      return <DateRow row={row} surface={surface} />;
    case "gauge":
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
              tint(
                row.tone === "danger"
                  ? statusColor("critical", theme)
                  : row.tone === "warning"
                    ? statusColor("attention", theme)
                    : theme.primary,
              ),
              accessibilityLabel(`${row.label}, ${row.valueLabel}`),
            ]}
          />
        </VStack>
      );
    case "button": {
      const color = row.disabled
        ? theme.subtleText
        : row.destructive
          ? theme.danger
          : theme.text;
      return (
        <Button
          onPress={row.onPress}
          testID={row.testID ?? row.id}
          {...definedProps({
            role: row.destructive ? ("destructive" as const) : undefined,
          })}
          modifiers={[
            disabled(Boolean(row.disabled || row.busy)),
            accessibilityLabel(row.title),
            ...surface,
          ]}
        >
          <HStack spacing={8}>
            {row.symbol ? (
              <Image
                systemName={row.symbol}
                modifiers={[
                  font({ textStyle: "body" }),
                  foregroundStyle(color),
                ]}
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
    case "note": {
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
  }
}
