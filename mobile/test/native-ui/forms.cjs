// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
// Stand-ins for ui/NativeForm: form sections and their rows.
const React = require("react");
const { Pressable, Text, TextInput, View } = require("react-native");
const controls = require("./controls.cjs");
const menus = require("./menus.cjs");

const h = React.createElement;

const WEEKDAY_NAMES = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];

// Link rows push through the settings navigator, as NavigationLink does.
function LinkRow({ row }) {
  const { useFormNavigation } = require("../../src/ui/formNavigation");
  const navigation = useFormNavigation();
  return h(
    Pressable,
    {
      testID: row.testID ?? row.id,
      accessibilityRole: "link",
      accessibilityLabel: [row.title, row.subtitle, row.value]
        .filter(Boolean)
        .join(", "),
      accessibilityState: {
        disabled: Boolean(row.disabled),
        busy: Boolean(row.busy),
      },
      disabled: row.disabled,
      onPress: () => navigation?.push(row.route),
    },
    h(Text, null, row.title),
    row.subtitle ? h(Text, null, row.subtitle) : null,
    row.value ? h(Text, null, row.value) : null,
  );
}

function formRow(row) {
  const key = row.id;
  switch (row.kind) {
    case "item": {
      const menu = [
        ...(row.leadingSwipe ?? []),
        ...(row.actions ?? []),
        ...(row.trailingSwipe ?? []),
      ].filter(
        (action, index, all) =>
          all.findIndex((entry) => entry.id === action.id) === index,
      );
      return h(
        View,
        { key },
        h(
          Pressable,
          {
            testID: row.testID ?? row.id,
            accessibilityRole: "button",
            accessibilityLabel: [
              [row.leadingText, row.leadingCaption].filter(Boolean).join(" "),
              row.title,
              row.subtitle,
            ]
              .filter(Boolean)
              .join(", "),
            accessibilityState: {
              disabled: Boolean(row.disabled || !row.onPress),
              selected: Boolean(row.selected),
              busy: Boolean(row.busy),
            },
            disabled: row.disabled || !row.onPress,
            onPress: row.onPress,
          },
          row.leadingText ? h(Text, null, row.leadingText) : null,
          row.leadingCaption ? h(Text, null, row.leadingCaption) : null,
          row.image
            ? h(View, {
                testID: `${row.testID ?? row.id}-image`,
                accessibilityHint: row.image,
              })
            : null,
          h(Text, null, row.title),
          row.subtitle ? h(Text, null, row.subtitle) : null,
          row.badge ? h(Text, null, row.badge) : null,
        ),
        row.accessory
          ? h(controls.Button, {
              title: row.accessory.title,
              accessibilityLabel: row.accessory.accessibilityLabel,
              busy: row.accessory.busy,
              testID: row.accessory.testID,
              disabled: row.accessory.disabled || row.disabled,
              onPress: row.accessory.onPress,
            })
          : null,
        row.onInfo
          ? h(controls.IconButton, {
              label: row.infoLabel ?? `Details for ${row.title}`,
              onPress: row.onInfo,
            })
          : null,
        menu.length
          ? h(
              menus.NativeMenu,
              {
                label: `Actions for ${row.title}`,
                actions: menu,
                onSelect: row.onAction,
              },
              h(Text, null, "More"),
            )
          : null,
      );
    }
    case "header":
      return h(
        View,
        { key, testID: row.testID ?? row.id },
        h(Text, null, row.title),
        row.subtitle ? h(Text, null, row.subtitle) : null,
        ...row.actions.map((action) =>
          h(controls.Button, {
            key: action.id,
            title: action.title,
            disabled: action.disabled,
            testID: `${row.id}-${action.id}`,
            onPress: () => row.onAction(action.id),
          }),
        ),
      );
    case "link":
      return h(LinkRow, { key, row });
    case "profile":
      return h(
        View,
        { key, testID: row.testID ?? row.id, accessibilityLabel: row.title },
        h(Text, null, row.initials),
        h(Text, null, row.title),
        row.subtitle ? h(Text, null, row.subtitle) : null,
      );
    case "card":
      return h(
        View,
        { key },
        h(Text, null, row.title),
        row.subtitle ? h(Text, null, row.subtitle) : null,
        row.onAction || !row.actions?.length
          ? h(controls.Button, {
              title: row.actionTitle,
              disabled: row.disabled,
              testID: row.testID ?? row.id,
              onPress: row.onAction,
            })
          : h(
              menus.NativeMenu,
              {
                label: row.actionTitle,
                actions: row.actions,
                onSelect: row.onSelect,
                testID: row.testID ?? row.id,
              },
              h(Text, null, row.actionTitle),
            ),
      );
    case "text":
      return h(TextInput, {
        key,
        testID: row.testID ?? row.id,
        accessibilityLabel: row.label,
        placeholder: row.placeholder,
        value: row.value,
        editable: !row.disabled,
        secureTextEntry: Boolean(row.secure),
        onChangeText: row.onChange,
        onSubmitEditing: row.onSubmit,
      });
    case "toggle":
      return h(
        Pressable,
        {
          key,
          testID: row.testID ?? row.id,
          accessibilityRole: "switch",
          accessibilityLabel: row.label,
          accessibilityHint: row.subtitle,
          accessibilityState: {
            checked: Boolean(row.value),
            disabled: Boolean(row.disabled),
          },
          disabled: row.disabled,
          onPress: () => row.onChange(!row.value),
        },
        h(Text, null, row.label),
        row.subtitle ? h(Text, null, row.subtitle) : null,
      );
    case "picker":
      return controls.nativePicker({
        key,
        label: row.label,
        value: row.value,
        disabled: row.disabled,
        testID: row.testID ?? row.id,
        options: row.groups.flatMap((group) => group.options),
        onChange: row.onChange,
      });
    case "stepper":
      return h(
        View,
        { key, testID: row.testID ?? row.id },
        h(Text, null, `${row.label}: ${row.format(row.value)}`),
        h(controls.Button, {
          title: `Decrease ${row.label}`,
          disabled: row.disabled || row.value <= row.min,
          onPress: () => row.onChange(Math.max(row.min, row.value - row.step)),
        }),
        h(controls.Button, {
          title: `Increase ${row.label}`,
          disabled: row.disabled || row.value >= row.max,
          onPress: () => row.onChange(Math.min(row.max, row.value + row.step)),
        }),
      );
    case "value":
      return row.onPress
        ? h(
            Pressable,
            {
              key,
              testID: row.testID ?? row.id,
              accessibilityRole: "button",
              accessibilityLabel: `${row.label}, ${row.value}`,
              disabled: row.disabled,
              onPress: row.onPress,
            },
            h(Text, null, `${row.label}: ${row.value}`),
          )
        : h(
            Text,
            { key, testID: row.testID ?? row.id },
            `${row.label}: ${row.value}`,
          );
    case "segmented":
      return h(
        View,
        { key },
        controls.NativeSegmentedPicker({
          label: row.label,
          value: row.value,
          options: row.options,
          onChange: row.onChange,
          testID: row.testID ?? row.id,
        }),
      );
    case "weekdays":
      return h(
        View,
        {
          key,
          testID: row.testID ?? row.id,
          accessibilityLabel: row.label,
        },
        h(Text, null, row.label),
        row.summary ? h(Text, null, row.summary) : null,
        ...WEEKDAY_NAMES.map((name, day) => {
          const on = row.value.includes(day);
          return h(
            Pressable,
            {
              key: name,
              testID: `${row.testID ?? row.id}-${day}`,
              accessibilityRole: "checkbox",
              accessibilityLabel: name,
              accessibilityState: {
                checked: on,
                disabled: Boolean(row.disabled),
              },
              disabled: row.disabled,
              onPress: () =>
                row.onChange(
                  on
                    ? row.value.filter((entry) => entry !== day)
                    : [...row.value, day].sort((a, b) => a - b),
                ),
            },
            h(Text, null, name.slice(0, 1)),
          );
        }),
      );
    case "date":
      return h(
        View,
        { key },
        h(TextInput, {
          testID: row.testID ?? row.id,
          accessibilityLabel: row.label,
          value: row.value,
          editable: !row.disabled,
          onChangeText: row.onChange,
        }),
        row.onRemove
          ? h(controls.IconButton, {
              label: `Remove ${row.label}`,
              disabled: row.disabled,
              onPress: row.onRemove,
            })
          : null,
      );
    case "gauge":
      return h(Text, { key }, `${row.label}: ${row.valueLabel}`);
    case "button":
      return h(controls.Button, {
        key,
        title: row.title,
        testID: row.testID ?? row.id,
        disabled: row.disabled,
        busy: row.busy,
        onPress: row.onPress,
      });
    case "note":
      return h(Text, { key }, row.text);
    default:
      return null;
  }
}

exports.NativeForm = ({ sections, empty, loading, testID }) =>
  h(
    View,
    { testID },
    ...(!sections.length && loading
      ? [h(Text, { key: "loading" }, "Loading")]
      : !sections.length && empty
        ? [
            h(Text, { key: "empty-title" }, empty.title),
            empty.description
              ? h(Text, { key: "empty-description" }, empty.description)
              : null,
            empty.action
              ? h(controls.Button, {
                  key: "empty-action",
                  title: empty.action.title,
                  busy: empty.action.busy,
                  testID: empty.action.testID,
                  onPress: empty.action.onPress,
                })
              : null,
          ]
        : sections.map((section) =>
            h(
              View,
              { key: section.id, testID: `form-section-${section.id}` },
              section.title ? h(Text, null, section.title) : null,
              ...section.rows.map(formRow),
              section.footer ? h(Text, null, section.footer) : null,
            ),
          )),
  );
// The host-less form a SwiftUI navigation stack renders (iOS sheets, settings).
exports.NativeFormContent = (props) => exports.NativeForm(props);
