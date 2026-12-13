// Test boundary for UIKit/SwiftUI/Compose controls. Native rendering is verified
// in the development build; component tests exercise application decisions.
// Stand-ins for ui/controls, ui/selection and ui/NativeTextField: buttons, text fields, pickers and options.
const React = require("react");
const { Pressable, Text, TextInput, View } = require("react-native");

const h = React.createElement;

/** `props` without the native-only `names`, which host views do not take. */
function without(props, names) {
  return Object.fromEntries(
    Object.entries(props).filter(([name]) => !names.includes(name)),
  );
}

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
exports.IconButton = ({ icon, label, disabled, ...rest }) => {
  const props = without(rest, ["symbol"]);
  return h(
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
};
exports.NativeAction = (props) => h(Pressable, props);
exports.NativeTextField = React.forwardRef(
  ({ label, trailingAction, ...rest }, ref) => {
    const props = without(rest, ["grouped"]);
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
exports.nativePicker = ({
  label,
  value,
  options,
  disabled,
  onChange,
  testID,
}) =>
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
