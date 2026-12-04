/** Material input rows of `NativeForm`: text, pickers, weekdays and dates. */
import React, { useState } from "react";
import {
  Box,
  Column,
  DatePickerDialog,
  DropdownMenu,
  DropdownMenuItem,
  Icon,
  IconButton,
  ListItem,
  OutlinedTextField,
  Row,
  Text,
  TimePickerDialog,
  useNativeState,
} from "@expo/ui/jetpack-compose";
import {
  Shapes,
  background,
  clickable,
  clip,
  fillMaxWidth,
  padding,
  semantics,
  size,
  testID as composeTestID,
  toggleable,
  tween,
  weight,
} from "@expo/ui/jetpack-compose/modifiers";
import { bundledIcon } from "../androidIcons";
import type {
  NativeFormDateRow,
  NativeFormPickerRow,
  NativeFormTextRow,
  NativeFormValueRow,
  NativeFormWeekdaysRow,
} from "../NativeForm.types";
import {
  fieldSelectionColors,
  outlinedFieldColors,
  outlinedFieldShape,
} from "../outlinedField.android";
import { useTheme } from "../theme";
import { pickerOption, toneColor } from "./shared";
import {
  WEEKDAY_TOGGLES,
  formatWallClock,
  toggleWeekday,
  uses24HourClock,
  wallClockDate,
  wallClockValue,
} from "../wallClock";

import {
  LeadingIcon,
  menuItemColors,
  pickerColors,
  rowColors,
} from "./parts.android";
import { definedProps } from "../definedProps";
import expandMoreIcon from "../../../assets/native-icons/expand-more.xml";
import { useNativeTextSync } from "../useNativeTextSync";

const KEYBOARD_TYPES: Record<
  NonNullable<NativeFormTextRow["keyboard"]>,
  "uri" | "email" | "number" | "text"
> = {
  url: "uri",
  email: "email",
  number: "number",
  default: "text",
};

function textKeyboardOptions(row: NativeFormTextRow) {
  return {
    capitalization: row.prose ? ("sentences" as const) : ("none" as const),
    autoCorrectEnabled: Boolean(row.prose),
    keyboardType: row.secure
      ? ("password" as const)
      : KEYBOARD_TYPES[row.keyboard ?? "default"],
    // Enter starts a new line in multiline prose.
    imeAction:
      row.multiline && row.prose ? ("default" as const) : ("done" as const),
  };
}

/** Multiline fields grow between their line bounds; others stay one line. */
function lineBounds(row: NativeFormTextRow) {
  if (!row.multiline) return { singleLine: true };
  return {
    singleLine: false,
    minLines: row.lines?.[0] ?? 2,
    maxLines: row.lines?.[1] ?? 6,
  };
}

export function TextRow({
  row,
}: {
  row: NativeFormTextRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const text = useNativeState(row.value);
  const onValueChange = useNativeTextSync(text, row.value, row.onChange);
  return (
    <OutlinedTextField
      value={text}
      {...definedProps({ autoFocus: row.autoFocus })}
      enabled={!row.disabled}
      {...lineBounds(row)}
      onValueChange={onValueChange}
      shape={outlinedFieldShape()}
      colors={outlinedFieldColors(theme)}
      textSelectionColors={fieldSelectionColors(theme)}
      {...(row.monospace ? { textStyle: { fontFamily: "monospace" } } : {})}
      visualTransformation={row.secure ? "password" : "none"}
      keyboardOptions={textKeyboardOptions(row)}
      {...(row.onSubmit ? { keyboardActions: { onDone: row.onSubmit } } : {})}
      modifiers={[
        fillMaxWidth(),
        padding(16, 8, 16, 14),
        composeTestID(row.testID ?? row.id),
        semantics({ contentDescription: row.label }),
      ]}
    >
      {/* Unstyled, so Material shrinks the label into the outline. */}
      <OutlinedTextField.Label>
        <Text>{row.label}</Text>
      </OutlinedTextField.Label>
      {row.placeholder ? (
        <OutlinedTextField.Placeholder>
          <Text>{row.placeholder}</Text>
        </OutlinedTextField.Placeholder>
      ) : null}
    </OutlinedTextField>
  );
}

/** The closed picker: label, chosen option and a disclosure arrow. */
function PickerTrigger({
  row,
  onOpen,
}: {
  row: NativeFormPickerRow;
  onOpen: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const selected = pickerOption(row, row.value);
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({
          contentDescription: `${row.label}, ${selected?.label ?? ""}`,
        }),
        ...(row.disabled ? [] : [clickable(onOpen)]),
      ]}
    >
      {row.symbol ? (
        <ListItem.LeadingContent>
          <LeadingIcon symbol={row.symbol} />
        </ListItem.LeadingContent>
      ) : null}
      <ListItem.HeadlineContent>
        <Text
          color={row.disabled ? theme.subtleText : theme.text}
          style={{ typography: "bodyLarge" }}
        >
          {row.label}
        </Text>
      </ListItem.HeadlineContent>
      <ListItem.SupportingContent>
        <Text
          color={theme.mutedText}
          maxLines={1}
          overflow="ellipsis"
          style={{ typography: "bodyMedium" }}
        >
          {selected?.label ?? "Choose"}
        </Text>
      </ListItem.SupportingContent>
      <ListItem.TrailingContent>
        <Icon source={expandMoreIcon} tint={theme.mutedText} size={24} />
      </ListItem.TrailingContent>
    </ListItem>
  );
}

function GroupTitle({ title }: { title: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <DropdownMenuItem
      enabled={false}
      elementColors={{ disabledTextColor: theme.mutedText }}
    >
      <DropdownMenuItem.Text>
        <Text style={{ typography: "labelMedium", fontWeight: "600" }}>
          {title}
        </Text>
      </DropdownMenuItem.Text>
    </DropdownMenuItem>
  );
}

function PickerOptionItem({
  option,
  chosen,
  onChoose,
}: {
  option: NativeFormPickerRow["groups"][number]["options"][number];
  chosen: boolean;
  onChoose: (value: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <DropdownMenuItem
      enabled={!option.disabled}
      {...definedProps({ elementColors: menuItemColors(theme) })}
      onClick={() => {
        onChoose(option.value);
      }}
    >
      <DropdownMenuItem.Text>
        <Text
          style={{
            typography: "labelLarge",
            fontWeight: chosen ? "600" : "400",
          }}
        >
          {option.label}
        </Text>
      </DropdownMenuItem.Text>
      {chosen ? (
        <DropdownMenuItem.TrailingIcon>
          <Icon source={bundledIcon("checkmark")} size={20} />
        </DropdownMenuItem.TrailingIcon>
      ) : null}
    </DropdownMenuItem>
  );
}

export function PickerRow({
  row,
}: {
  row: NativeFormPickerRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const choose = (value: string) => {
    setOpen(false);
    row.onChange(value);
  };
  return (
    <DropdownMenu
      expanded={open}
      color={theme.raised}
      onDismissRequest={() => {
        setOpen(false);
      }}
      modifiers={[fillMaxWidth()]}
    >
      <DropdownMenu.Trigger>
        <PickerTrigger
          row={row}
          onOpen={() => {
            setOpen(true);
          }}
        />
      </DropdownMenu.Trigger>
      <DropdownMenu.Items>
        {row.groups.flatMap((group, index) => [
          ...(group.title
            ? [
                <GroupTitle
                  key={`group-${String(index)}`}
                  title={group.title}
                />,
              ]
            : []),
          ...group.options.map((option) => (
            <PickerOptionItem
              key={`${String(index)}-${option.value}`}
              option={option}
              chosen={option.value === row.value}
              onChoose={choose}
            />
          )),
        ])}
      </DropdownMenu.Items>
    </DropdownMenu>
  );
}

/** A row that opens another choice, like a picker: label, value, chevron. */
export function NavigationRow({
  row,
}: {
  row: NativeFormValueRow & { onPress: () => void };
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({ contentDescription: `${row.label}, ${row.value}` }),
        ...(row.disabled ? [] : [clickable(row.onPress)]),
      ]}
    >
      {row.symbol ? (
        <ListItem.LeadingContent>
          <LeadingIcon symbol={row.symbol} />
        </ListItem.LeadingContent>
      ) : null}
      <ListItem.HeadlineContent>
        <Text
          color={row.disabled ? theme.subtleText : theme.text}
          style={{ typography: "bodyLarge" }}
        >
          {row.label}
        </Text>
      </ListItem.HeadlineContent>
      <ListItem.SupportingContent>
        <Text
          color={toneColor(theme, row.tone)}
          maxLines={1}
          overflow="ellipsis"
          style={{ typography: "bodyMedium" }}
        >
          {row.value}
        </Text>
      </ListItem.SupportingContent>
      <ListItem.TrailingContent>
        <Icon
          source={bundledIcon("chevron.right")}
          tint={theme.subtleText}
          size={24}
        />
      </ListItem.TrailingContent>
    </ListItem>
  );
}

/** Seven round day toggles, as in the Clock app's alarm editor. */
export function WeekdaysRow({
  row,
}: {
  row: NativeFormWeekdaysRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Column
      verticalArrangement={{ spacedBy: 12 }}
      modifiers={[fillMaxWidth(), padding(16, 12, 16, 14)]}
    >
      <Row verticalAlignment="center" modifiers={[fillMaxWidth()]}>
        <Text
          color={row.disabled ? theme.subtleText : theme.text}
          style={{ typography: "bodyLarge" }}
          modifiers={[weight(1)]}
        >
          {row.label}
        </Text>
        {row.summary ? (
          <Text color={theme.mutedText} style={{ typography: "bodyMedium" }}>
            {row.summary}
          </Text>
        ) : null}
      </Row>
      <Row
        horizontalArrangement="spaceBetween"
        verticalAlignment="center"
        modifiers={[fillMaxWidth()]}
      >
        {WEEKDAY_TOGGLES.map((day) => {
          const on = row.value.includes(day.value);
          return (
            <Box
              key={day.value}
              contentAlignment="center"
              modifiers={[
                size(38, 38),
                clip(Shapes.Circle),
                background(on ? theme.primary : theme.controlFill, {
                  animationSpec: tween({ durationMillis: 150 }),
                }),
                ...(row.disabled
                  ? []
                  : [
                      toggleable(
                        on,
                        () => {
                          row.onChange(toggleWeekday(row.value, day.value));
                        },
                        { role: "checkbox" },
                      ),
                    ]),
                semantics({ contentDescription: day.name }),
                composeTestID(`${row.testID ?? row.id}-${String(day.value)}`),
              ]}
            >
              <Text
                color={
                  on
                    ? theme.primaryForeground
                    : row.disabled
                      ? theme.subtleText
                      : theme.text
                }
                style={{ fontSize: 15, fontWeight: "600" }}
              >
                {day.short}
              </Text>
            </Box>
          );
        })}
      </Row>
    </Column>
  );
}

/** Material dates are UTC midnights; times are device-local. */
function WallClockDialog({
  row,
  onClose,
}: {
  row: NativeFormDateRow;
  onClose: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const choose = (value: string) => {
    onClose();
    if (value !== row.value) row.onChange(value);
  };
  if (row.mode === "time")
    return (
      <TimePickerDialog
        initialDate={wallClockDate("time", row.value).toISOString()}
        is24Hour={uses24HourClock()}
        color={theme.primary}
        elementColors={pickerColors(theme)}
        onDateSelected={(date) => {
          choose(wallClockValue("time", date));
        }}
        onDismissRequest={onClose}
      />
    );
  return (
    <DatePickerDialog
      initialDate={`${row.value}T00:00:00Z`}
      {...(row.minimumDate
        ? {
            selectableDates: {
              start: new Date(`${row.minimumDate}T00:00:00Z`),
            },
          }
        : {})}
      // The tint also colors the dialog's buttons.
      color={theme.primary}
      elementColors={pickerColors(theme)}
      // Text input mode keeps seeded colors that `elementColors` can't reach.
      showVariantToggle={false}
      onDateSelected={(date) => {
        choose(date.toISOString().slice(0, 10));
      }}
      onDismissRequest={onClose}
    />
  );
}

function RemoveDateButton({
  row,
  onRemove,
}: {
  row: NativeFormDateRow;
  onRemove: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <IconButton
      onClick={onRemove}
      enabled={!row.disabled}
      colors={{
        contentColor: theme.mutedText,
        disabledContentColor: theme.subtleText,
      }}
      modifiers={[
        semantics({ contentDescription: `Remove ${row.label}` }),
        composeTestID(`${row.testID ?? row.id}-remove`),
      ]}
    >
      <Icon source={bundledIcon("xmark")} size={20} />
    </IconButton>
  );
}

/**
 * The value opens Material's date or time picker dialog. Material dates are
 * UTC midnights; times are device-local, like the pickers' own calendars.
 */
export function DateRow({
  row,
}: {
  row: NativeFormDateRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const shown = formatWallClock(row.mode, row.value);
  const ink = row.disabled ? theme.subtleText : theme.text;
  return (
    <>
      <ListItem
        colors={rowColors(theme)}
        modifiers={[
          fillMaxWidth(),
          composeTestID(row.testID ?? row.id),
          semantics({ contentDescription: `${row.label}, ${shown}` }),
          ...(row.disabled
            ? []
            : [
                clickable(() => {
                  setOpen(true);
                }),
              ]),
        ]}
      >
        <ListItem.HeadlineContent>
          <Text color={ink} style={{ typography: "bodyLarge" }}>
            {row.label}
          </Text>
        </ListItem.HeadlineContent>
        <ListItem.TrailingContent>
          <Row verticalAlignment="center">
            <Text color={ink} style={{ typography: "titleMedium" }}>
              {shown}
            </Text>
            {row.onRemove ? (
              <RemoveDateButton row={row} onRemove={row.onRemove} />
            ) : null}
          </Row>
        </ListItem.TrailingContent>
      </ListItem>
      {open ? (
        <WallClockDialog
          row={row}
          onClose={() => {
            setOpen(false);
          }}
        />
      ) : null}
    </>
  );
}
