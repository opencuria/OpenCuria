// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
// Stand-ins for ui/NativeMenu, ui/ContextMenu and ui/NativeList: menus and lists.
const React = require("react");
const { Pressable, Text, View } = require("react-native");

const h = React.createElement;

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
