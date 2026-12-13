// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
// Stand-ins for ui/NativeScreen, ui/MediaViewerFrame, ui/ComposerSurface, ui/Drawer, ui/NativeSheet,
// ui/ModalFrame and ui/ToastSurface: screens, sheets and surfaces.
const React = require("react");
const { Pressable, Text, TextInput, View } = require("react-native");
const controls = require("./controls.cjs");
const forms = require("./forms.cjs");
const menus = require("./menus.cjs");

const h = React.createElement;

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
      ? h(controls.IconButton, {
          label: `Back to ${detail.backTitle}`,
          onPress: detail.onBack,
          testID: "chat-back",
        })
      : h(controls.IconButton, {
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
      : h(controls.Button, {
          title: "New chat",
          onPress: onCreate,
          disabled: !canCreate,
          testID: "new-chat",
        }),
    detail
      ? null
      : h(controls.IconButton, {
          label: "Git, Terminal & Files",
          onPress: onTools,
          disabled: !canOpenTools,
          testID: "workspace-tools",
        }),
    h(
      menus.NativeMenu,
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
      ? h(controls.IconButton, { label: "Close", onPress: onClose })
      : null,
    search
      ? h(TextInput, {
          accessibilityLabel: search.placeholder,
          value: search.value,
          onChangeText: search.onChange,
        })
      : null,
    primaryAction
      ? h(controls.Button, {
          title: primaryAction.title,
          onPress: primaryAction.onPress,
          disabled: primaryAction.disabled,
          busy: primaryAction.busy,
          testID: primaryAction.testID,
        })
      : null,
    actions?.length
      ? h(
          menus.NativeMenu,
          { label: `More for ${title}`, actions, onSelect: onAction },
          h(Text, null, "More"),
        )
      : null,
    // Native bars are not siblings of the modal content's accessibility root.
    h(View, null, form ? forms.NativeForm(form) : null, children),
  );
exports.ToastSurface = ({ children }) => h(View, null, children);
