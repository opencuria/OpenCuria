// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
// Stand-ins for ui/SidebarControls, ui/SheetStack, settings/SettingsNavigator and
// settings/SettingsPage: sidebar controls and page stacks.
const React = require("react");
const { Pressable, Text, TextInput, View } = require("react-native");
const controls = require("./controls.cjs");
const forms = require("./forms.cjs");
const menus = require("./menus.cjs");

const h = React.createElement;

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
  const { FormNavigationContext } = require("../../src/ui/formNavigation");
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
  const {
    useSettingsNavigation,
  } = require("../../src/settings/SettingsContext");
  const { visiblePrimaryAction } = require("../../src/ui/formStates");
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
    h(controls.IconButton, {
      label: root ? "Close settings" : "Back",
      onPress: root ? navigation.close : navigation.pop,
    }),
    // Both platforms hide the main action while the empty state offers the same one.
    visible
      ? h(controls.Button, {
          title: visible.title,
          onPress: visible.onPress,
          disabled: visible.disabled,
          busy: visible.busy,
          testID: visible.testID,
        })
      : null,
    actions?.length
      ? h(
          menus.NativeMenu,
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
      : forms.NativeForm({ sections, empty }),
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
      ? h(controls.IconButton, {
          label: "Back",
          onPress: onBack,
          testID: page.testID ? `${page.testID}-back` : undefined,
        })
      : null,
    h(Text, null, page.title),
    page.subtitle ? h(Text, null, page.subtitle) : null,
    ...(page.actions ?? []).map((action) =>
      h(controls.IconButton, {
        key: action.id,
        label: action.label,
        disabled: action.disabled,
        onPress: action.onPress,
        testID: action.testID,
      }),
    ),
    menuActions.length
      ? h(
          menus.NativeMenu,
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
