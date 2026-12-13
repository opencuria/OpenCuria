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

const rowId = (row) => row.testID ?? row.id;
const optionalText = (value) => (value ? h(Text, null, value) : null);

/** Actions of an item's menu: swipe and row actions, each once. */
function itemMenu(row) {
  return [
    ...(row.leadingSwipe ?? []),
    ...(row.actions ?? []),
    ...(row.trailingSwipe ?? []),
  ].filter(
    (action, index, all) =>
      all.findIndex((entry) => entry.id === action.id) === index,
  );
}

function itemLabel(row) {
  return [
    [row.leadingText, row.leadingCaption].filter(Boolean).join(" "),
    row.title,
    row.subtitle,
  ]
    .filter(Boolean)
    .join(", ");
}

function itemButton(row) {
  const disabled = row.disabled || !row.onPress;
  return h(
    Pressable,
    {
      testID: rowId(row),
      accessibilityRole: "button",
      accessibilityLabel: itemLabel(row),
      accessibilityState: {
        disabled: Boolean(disabled),
        selected: Boolean(row.selected),
        busy: Boolean(row.busy),
      },
      disabled,
      onPress: row.onPress,
    },
    optionalText(row.leadingText),
    optionalText(row.leadingCaption),
    row.image
      ? h(View, { testID: `${rowId(row)}-image`, accessibilityHint: row.image })
      : null,
    h(Text, null, row.title),
    optionalText(row.subtitle),
    optionalText(row.badge),
  );
}

function itemAccessory(row) {
  const accessory = row.accessory;
  if (!accessory) return null;
  return h(controls.Button, {
    title: accessory.title,
    accessibilityLabel: accessory.accessibilityLabel,
    busy: accessory.busy,
    testID: accessory.testID,
    disabled: accessory.disabled || row.disabled,
    onPress: accessory.onPress,
  });
}

function itemRow(row, key) {
  const menu = itemMenu(row);
  return h(
    View,
    { key },
    itemButton(row),
    itemAccessory(row),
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

function headerRow(row, key) {
  return h(
    View,
    { key, testID: rowId(row) },
    h(Text, null, row.title),
    optionalText(row.subtitle),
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
}

function profileRow(row, key) {
  return h(
    View,
    { key, testID: rowId(row), accessibilityLabel: row.title },
    h(Text, null, row.initials),
    h(Text, null, row.title),
    optionalText(row.subtitle),
  );
}

function cardAction(row) {
  if (row.onAction || !row.actions?.length)
    return h(controls.Button, {
      title: row.actionTitle,
      disabled: row.disabled,
      testID: rowId(row),
      onPress: row.onAction,
    });
  return h(
    menus.NativeMenu,
    {
      label: row.actionTitle,
      actions: row.actions,
      onSelect: row.onSelect,
      testID: rowId(row),
    },
    h(Text, null, row.actionTitle),
  );
}

function cardRow(row, key) {
  return h(
    View,
    { key },
    h(Text, null, row.title),
    optionalText(row.subtitle),
    cardAction(row),
  );
}

function textRow(row, key) {
  return h(TextInput, {
    key,
    testID: rowId(row),
    accessibilityLabel: row.label,
    placeholder: row.placeholder,
    value: row.value,
    editable: !row.disabled,
    secureTextEntry: Boolean(row.secure),
    onChangeText: row.onChange,
    onSubmitEditing: row.onSubmit,
  });
}

function toggleRow(row, key) {
  return h(
    Pressable,
    {
      key,
      testID: rowId(row),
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
    optionalText(row.subtitle),
  );
}

function pickerRow(row, key) {
  return controls.nativePicker({
    key,
    label: row.label,
    value: row.value,
    disabled: row.disabled,
    testID: rowId(row),
    options: row.groups.flatMap((group) => group.options),
    onChange: row.onChange,
  });
}

function stepperRow(row, key) {
  return h(
    View,
    { key, testID: rowId(row) },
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
}

function valueRow(row, key) {
  if (!row.onPress)
    return h(Text, { key, testID: rowId(row) }, `${row.label}: ${row.value}`);
  return h(
    Pressable,
    {
      key,
      testID: rowId(row),
      accessibilityRole: "button",
      accessibilityLabel: `${row.label}, ${row.value}`,
      disabled: row.disabled,
      onPress: row.onPress,
    },
    h(Text, null, `${row.label}: ${row.value}`),
  );
}

function segmentedRow(row, key) {
  return h(
    View,
    { key },
    controls.NativeSegmentedPicker({
      label: row.label,
      value: row.value,
      options: row.options,
      onChange: row.onChange,
      testID: rowId(row),
    }),
  );
}

function weekdayToggle(row, name, day) {
  const on = row.value.includes(day);
  return h(
    Pressable,
    {
      key: name,
      testID: `${rowId(row)}-${day}`,
      accessibilityRole: "checkbox",
      accessibilityLabel: name,
      accessibilityState: { checked: on, disabled: Boolean(row.disabled) },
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
}

function weekdaysRow(row, key) {
  return h(
    View,
    { key, testID: rowId(row), accessibilityLabel: row.label },
    h(Text, null, row.label),
    optionalText(row.summary),
    ...WEEKDAY_NAMES.map((name, day) => weekdayToggle(row, name, day)),
  );
}

function dateRow(row, key) {
  return h(
    View,
    { key },
    h(TextInput, {
      testID: rowId(row),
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
}

const gaugeRow = (row, key) =>
  h(Text, { key }, `${row.label}: ${row.valueLabel}`);

const buttonRow = (row, key) =>
  h(controls.Button, {
    key,
    title: row.title,
    testID: rowId(row),
    disabled: row.disabled,
    busy: row.busy,
    onPress: row.onPress,
  });

const noteRow = (row, key) => h(Text, { key }, row.text);

/** One stand-in per NativeForm row kind. */
const ROWS = {
  item: itemRow,
  header: headerRow,
  link: (row, key) => h(LinkRow, { key, row }),
  profile: profileRow,
  card: cardRow,
  text: textRow,
  toggle: toggleRow,
  picker: pickerRow,
  stepper: stepperRow,
  value: valueRow,
  segmented: segmentedRow,
  weekdays: weekdaysRow,
  date: dateRow,
  gauge: gaugeRow,
  button: buttonRow,
  note: noteRow,
};

function formRow(row) {
  const render = Object.hasOwn(ROWS, row.kind) ? ROWS[row.kind] : null;
  return render ? render(row, row.id) : null;
}

function emptyForm(empty) {
  return [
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
  ];
}

function formSection(section) {
  return h(
    View,
    { key: section.id, testID: `form-section-${section.id}` },
    section.title ? h(Text, null, section.title) : null,
    ...section.rows.map(formRow),
    section.footer ? h(Text, null, section.footer) : null,
  );
}

function formContent({ sections, empty, loading }) {
  if (sections.length) return sections.map(formSection);
  if (loading) return [h(Text, { key: "loading" }, "Loading")];
  return empty ? emptyForm(empty) : [];
}

exports.NativeForm = ({ sections, empty, loading, testID }) =>
  h(View, { testID }, ...formContent({ sections, empty, loading }));
// The host-less form a SwiftUI navigation stack renders (iOS sheets, settings).
exports.NativeFormContent = (props) => exports.NativeForm(props);
