// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
const React = require("react");
const { Pressable, Text, TextInput, View } = require("react-native");
const h = React.createElement;

exports.Button = ({ title, icon, busy, disabled, ...props }) =>
  h(
    Pressable,
    {
      ...props,
      accessibilityRole: "button",
      accessibilityLabel: props.accessibilityLabel ?? title,
      disabled: disabled || busy,
      accessibilityState: {
        disabled: Boolean(disabled || busy),
        busy: Boolean(busy),
      },
    },
    icon,
    h(Text, null, busy ? `${title}…` : title),
  );
exports.IconButton = ({ icon, symbol, label, disabled, ...props }) =>
  h(
    Pressable,
    {
      ...props,
      accessibilityRole: "button",
      accessibilityLabel: label,
      disabled,
      accessibilityState: {
        ...props.accessibilityState,
        disabled: Boolean(disabled),
      },
    },
    icon,
  );
exports.NativeAction = (props) => h(Pressable, props);
exports.NativeScreen = ({ title, left, right, children }) =>
  h(View, null, h(Text, null, title), left, right, children);
exports.MediaViewerFrame = ({
  title,
  chromeVisible,
  onBack,
  onShare,
  shareDisabled,
  children,
}) =>
  h(
    View,
    { style: { flex: 1 } },
    chromeVisible
      ? h(
          View,
          { testID: "media-viewer-bar" },
          h(
            Pressable,
            {
              accessibilityRole: "button",
              accessibilityLabel: "Back",
              onPress: onBack,
            },
            h(Text, null, "Back"),
          ),
          h(Text, null, title),
          h(
            Pressable,
            {
              accessibilityRole: "button",
              accessibilityLabel: "Share",
              disabled: shareDisabled,
              accessibilityState: { disabled: Boolean(shareDisabled) },
              onPress: onShare,
            },
            h(Text, null, "Share"),
          ),
        )
      : null,
    children,
  );
exports.ComposerSurface = ({ children }) => h(View, null, children);
exports.ComposerSheetSurface = ({ children, style }) =>
  h(View, { style }, children);
exports.ComposerSheetPeek = ({ style }) => h(View, { style });
exports.composerSheetsFloat = false;
exports.NativeTextField = React.forwardRef(
  ({ label, grouped, trailingAction, ...props }, ref) => {
    const input = h(TextInput, {
      ...props,
      accessibilityLabel: props.accessibilityLabel ?? label,
      ref,
    });
    if (!trailingAction) return input;
    return h(
      View,
      null,
      input,
      h(Pressable, {
        accessibilityRole: "button",
        accessibilityLabel: trailingAction.label,
        testID: trailingAction.testID,
        onPress: trailingAction.onPress,
      }),
    );
  },
);

/** The picker row of the form stand-in. */
const nativePicker = ({ label, value, options, disabled, onChange, testID }) =>
  h(
    View,
    { testID: testID ?? `native-picker-${label}`, accessibilityLabel: label },
    ...options.map((option) =>
      h(
        Pressable,
        {
          key: option.value,
          accessibilityRole: "button",
          accessibilityLabel: option.label,
          disabled: disabled || option.disabled,
          accessibilityState: {
            disabled: Boolean(disabled || option.disabled),
            selected: value === option.value,
          },
          onPress: () => onChange(option.value),
        },
        h(Text, null, option.label),
      ),
    ),
  );
exports.NativeSegmentedPicker = ({ label, value, options, onChange, testID }) =>
  h(
    View,
    { testID, accessibilityRole: "radiogroup", accessibilityLabel: label },
    ...options.map((option) =>
      h(
        Pressable,
        {
          key: option.value,
          accessibilityRole: "radio",
          accessibilityLabel: option.accessibilityLabel ?? option.label,
          accessibilityState: { checked: value === option.value },
          onPress: () => {
            if (option.value !== value) onChange(option.value);
          },
        },
        h(Text, null, option.label),
      ),
    ),
  );
exports.OPTION_ROW = {
  inset: 14,
  indicator: 22,
  gap: 12,
  minHeight: 48,
  fontSize: 17,
  lineHeight: 22,
};
exports.NativeOption = ({
  label,
  description,
  selected,
  multiple,
  disabled,
  onPress,
}) =>
  h(
    Pressable,
    {
      accessibilityRole: multiple ? "checkbox" : "radio",
      accessibilityLabel: [label, description].filter(Boolean).join(", "),
      accessibilityState: { checked: selected, disabled: Boolean(disabled) },
      disabled,
      onPress,
    },
    h(Text, null, label),
    description ? h(Text, null, description) : null,
  );

exports.NativeMenu = ({
  children,
  label,
  accessibilityLabel,
  actions,
  onSelect,
  longPress,
  testID,
  style,
}) => {
  const [open, setOpen] = React.useState(false);
  return h(
    View,
    { style },
    h(
      Pressable,
      {
        testID,
        accessibilityRole: "button",
        accessibilityLabel: accessibilityLabel ?? label,
        [longPress ? "onLongPress" : "onPress"]: () => setOpen(true),
      },
      children,
    ),
    ...(open
      ? actions.map((action) =>
          h(
            Pressable,
            {
              key: action.id,
              accessibilityRole: "button",
              accessibilityLabel: action.title,
              disabled: action.disabled,
              onPress: () => {
                setOpen(false);
                onSelect(action.id);
              },
            },
            h(Text, null, action.title),
          ),
        )
      : []),
  );
};

exports.NativeContextMenu = ({
  children,
  label,
  actions,
  onSelect,
  fitContent,
}) => {
  const [open, setOpen] = React.useState(false);
  if (fitContent)
    return h(
      View,
      null,
      children(() => setOpen(true)),
      open ? h(Text, { accessibilityRole: "header" }, label) : null,
      ...(open
        ? actions.map((action) =>
            h(
              Pressable,
              {
                key: action.id,
                accessibilityRole: "button",
                accessibilityLabel: action.title,
                disabled: action.disabled,
                onPress: () => {
                  setOpen(false);
                  onSelect(action.id);
                },
              },
              h(Text, null, action.title),
            ),
          )
        : []),
    );
  return h(
    View,
    null,
    children(),
    h(
      exports.NativeMenu,
      { label: `Actions for ${label}`, actions, onSelect },
      h(Text, null, "More"),
    ),
  );
};

exports.NativeList = ({ sections }) =>
  h(
    View,
    null,
    ...sections.map((section) =>
      h(
        View,
        { key: section.id, testID: `section-${section.id}` },
        section.title
          ? section.onExpandedChange
            ? h(
                Pressable,
                {
                  accessibilityRole: "button",
                  accessibilityLabel: `${section.expanded ? "Collapse" : "Expand"} workspace ${section.title}`,
                  onPress: () => section.onExpandedChange(!section.expanded),
                },
                h(Text, null, section.title),
              )
            : h(Text, null, section.title)
          : null,
        section.onPress
          ? h(
              Pressable,
              {
                accessibilityRole: "button",
                accessibilityLabel: `Open workspace ${section.title}`,
                onPress: section.onPress,
              },
              h(Text, null, section.title),
            )
          : null,
        ...(section.expanded === false
          ? []
          : section.rows.map((row) =>
              h(
                View,
                { key: row.id },
                row.onPress
                  ? h(
                      Pressable,
                      {
                        testID: row.testID ?? row.id,
                        accessibilityRole: "button",
                        accessibilityLabel: [row.title, row.subtitle]
                          .filter(Boolean)
                          .join(", "),
                        accessibilityState: {
                          disabled: Boolean(row.disabled),
                          selected: Boolean(row.selected),
                        },
                        disabled: row.disabled,
                        onPress: row.onPress,
                      },
                      h(Text, null, row.title),
                      row.subtitle ? h(Text, null, row.subtitle) : null,
                    )
                  : h(Text, null, row.title),
                row.actions?.length
                  ? h(
                      exports.NativeMenu,
                      {
                        label: `Actions for ${row.title}`,
                        actions: row.actions,
                        onSelect: row.onAction,
                      },
                      h(Text, null, "More"),
                    )
                  : null,
              ),
            )),
      ),
    ),
  );

exports.Drawer = ({
  visible,
  navigation,
  children,
  title,
  onOpen,
  onCreate,
  canCreate,
  onTools,
  canOpenTools,
  menuActions,
  onMenuAction,
  detail,
}) =>
  h(
    View,
    null,
    detail
      ? h(exports.IconButton, {
          label: `Back to ${detail.backTitle}`,
          onPress: detail.onBack,
          testID: "chat-back",
        })
      : h(exports.IconButton, {
          label: "Open sidebar",
          onPress: onOpen,
          testID: "main-menu",
        }),
    detail
      ? h(
          View,
          { testID: "chat-detail-title" },
          h(Text, null, detail.title),
          h(Text, null, detail.subtitle),
        )
      : null,
    detail
      ? null
      : h(exports.Button, {
          title: "New chat",
          onPress: onCreate,
          disabled: !canCreate,
          testID: "new-chat",
        }),
    detail
      ? null
      : h(exports.IconButton, {
          label: "Git, Terminal & Files",
          onPress: onTools,
          disabled: !canOpenTools,
          testID: "workspace-tools",
        }),
    h(
      exports.NativeMenu,
      {
        label: `More for ${title}`,
        actions: menuActions,
        onSelect: onMenuAction,
        testID: "chat-menu",
      },
      h(Text, null, "More"),
    ),
    h(
      View,
      {
        testID: "conversation-drawer",
        accessibilityElementsHidden: !visible,
        importantForAccessibility: visible ? "auto" : "no-hide-descendants",
        style: { display: visible ? "flex" : "none" },
      },
      navigation,
    ),
    children,
  );

exports.NativeSheet = ({ visible, children, testID }) =>
  visible ? h(View, { testID }, children) : null;

exports.ModalFrame = ({
  title,
  onClose,
  actions,
  onAction,
  primaryAction,
  search,
  form,
  children,
}) =>
  h(
    View,
    null,
    h(Text, null, title),
    onClose
      ? h(exports.IconButton, { label: "Close", onPress: onClose })
      : null,
    search
      ? h(TextInput, {
          accessibilityLabel: search.placeholder,
          value: search.value,
          onChangeText: search.onChange,
        })
      : null,
    primaryAction
      ? h(exports.Button, {
          title: primaryAction.title,
          onPress: primaryAction.onPress,
          disabled: primaryAction.disabled,
          busy: primaryAction.busy,
          testID: primaryAction.testID,
        })
      : null,
    actions?.length
      ? h(
          exports.NativeMenu,
          { label: `More for ${title}`, actions, onSelect: onAction },
          h(Text, null, "More"),
        )
      : null,
    // Native bars are not siblings of the modal content's accessibility root.
    h(View, null, form ? exports.NativeForm(form) : null, children),
  );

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
  const { useFormNavigation } = require("../src/ui/formNavigation");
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
          ? h(exports.Button, {
              title: row.accessory.title,
              accessibilityLabel: row.accessory.accessibilityLabel,
              busy: row.accessory.busy,
              testID: row.accessory.testID,
              disabled: row.accessory.disabled || row.disabled,
              onPress: row.accessory.onPress,
            })
          : null,
        row.onInfo
          ? h(exports.IconButton, {
              label: row.infoLabel ?? `Details for ${row.title}`,
              onPress: row.onInfo,
            })
          : null,
        menu.length
          ? h(
              exports.NativeMenu,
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
          h(exports.Button, {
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
          ? h(exports.Button, {
              title: row.actionTitle,
              disabled: row.disabled,
              testID: row.testID ?? row.id,
              onPress: row.onAction,
            })
          : h(
              exports.NativeMenu,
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
      return nativePicker({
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
        h(exports.Button, {
          title: `Decrease ${row.label}`,
          disabled: row.disabled || row.value <= row.min,
          onPress: () => row.onChange(Math.max(row.min, row.value - row.step)),
        }),
        h(exports.Button, {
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
        exports.NativeSegmentedPicker({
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
          ? h(exports.IconButton, {
              label: `Remove ${row.label}`,
              disabled: row.disabled,
              onPress: row.onRemove,
            })
          : null,
      );
    case "gauge":
      return h(Text, { key }, `${row.label}: ${row.valueLabel}`);
    case "button":
      return h(exports.Button, {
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
              ? h(exports.Button, {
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
exports.ToastSurface = ({ children }) => h(View, null, children);

// Sidebar controls: SwiftUI glass buttons / Material buttons and search field.
exports.SidebarIconButton = ({ label, onPress, testID }) =>
  h(Pressable, {
    accessibilityRole: "button",
    accessibilityLabel: label,
    onPress,
    testID,
  });
exports.AccountButton = ({ initials, label, onPress, testID }) =>
  h(
    Pressable,
    { accessibilityRole: "button", accessibilityLabel: label, onPress, testID },
    h(Text, null, initials),
  );
exports.NewChatButton = ({ onPress, disabled, testID }) =>
  h(
    Pressable,
    {
      accessibilityRole: "button",
      accessibilityLabel: "New chat",
      accessibilityState: { disabled: Boolean(disabled) },
      disabled,
      onPress,
      testID,
    },
    h(Text, null, "New chat"),
  );
exports.SidebarSearchField = ({
  value,
  onChange,
  onCancel,
  placeholder,
  accessibilityLabel,
  testID,
}) =>
  h(
    View,
    { testID },
    h(TextInput, {
      accessibilityLabel,
      placeholder,
      value,
      onChangeText: onChange,
    }),
    h(
      Pressable,
      {
        accessibilityRole: "button",
        accessibilityLabel: "Cancel",
        onPress: onCancel,
      },
      h(Text, null, "Cancel"),
    ),
  );

// Settings navigation: the top page only, pushed through link rows.
exports.SettingsNavigator = ({ path, onPathChange, root, renderRoute }) => {
  const { FormNavigationContext } = require("../src/ui/formNavigation");
  const top = path[path.length - 1];
  return h(
    FormNavigationContext.Provider,
    { value: { push: (next) => onPathChange([...path, next]) } },
    top
      ? h(View, { key: top, testID: `settings-route-${top}` }, renderRoute(top))
      : root,
  );
};
exports.SettingsPage = ({
  title,
  sections,
  root,
  primaryAction,
  actions,
  onAction,
  empty,
  loading,
  search,
  testID,
}) => {
  const { useSettingsNavigation } = require("../src/settings/SettingsContext");
  const { visiblePrimaryAction } = require("../src/ui/formStates");
  const navigation = useSettingsNavigation();
  const visible = visiblePrimaryAction(primaryAction, {
    sections,
    empty,
    loading,
  });
  return h(
    View,
    { testID },
    h(Text, { accessibilityRole: "header" }, title),
    h(exports.IconButton, {
      label: root ? "Close settings" : "Back",
      onPress: root ? navigation.close : navigation.pop,
    }),
    // Both platforms hide the main action while the empty state offers the same one.
    visible
      ? h(exports.Button, {
          title: visible.title,
          onPress: visible.onPress,
          disabled: visible.disabled,
          busy: visible.busy,
          testID: visible.testID,
        })
      : null,
    actions?.length
      ? h(
          exports.NativeMenu,
          { label: `More for ${title}`, actions, onSelect: onAction },
          h(Text, null, "More"),
        )
      : null,
    search
      ? h(TextInput, {
          accessibilityLabel: search.placeholder,
          value: search.value,
          onChangeText: search.onChange,
        })
      : null,
    loading && !sections.length
      ? h(Text, null, "Loading")
      : exports.NativeForm({ sections, empty }),
  );
};

// Sheet pages: a UIKit navigation controller / Material bars. Only the top
// page is on screen; its bar shows back, title, actions and the menu.
function sheetPage(page, onBack) {
  const menuActions = page.menu
    ? page.menu.sections.flatMap((section) => section.actions)
    : [];
  return h(
    View,
    { testID: page.testID },
    onBack
      ? h(exports.IconButton, {
          label: "Back",
          onPress: onBack,
          testID: page.testID ? `${page.testID}-back` : undefined,
        })
      : null,
    h(Text, null, page.title),
    page.subtitle ? h(Text, null, page.subtitle) : null,
    ...(page.actions ?? []).map((action) =>
      h(exports.IconButton, {
        key: action.id,
        label: action.label,
        disabled: action.disabled,
        onPress: action.onPress,
        testID: action.testID,
      }),
    ),
    menuActions.length
      ? h(
          exports.NativeMenu,
          {
            label: page.menu.label,
            actions: menuActions,
            onSelect: page.menu.onSelect,
            testID: page.menu.testID,
          },
          h(Text, null, page.menu.label),
        )
      : null,
    page.children,
  );
}
exports.SheetStack = ({ root, detail, detailShown, onDetailShownChange }) =>
  detail && detailShown
    ? sheetPage(detail, () => onDetailShownChange(false))
    : sheetPage(root);
