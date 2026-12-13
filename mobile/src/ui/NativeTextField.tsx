import React, { useImperativeHandle, useRef } from "react";
import {
  Button,
  HStack,
  Host,
  Image,
  SecureField,
  TextField,
  useNativeState,
  type TextFieldRef,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  autocorrectionDisabled,
  buttonStyle,
  contentShape,
  font,
  foregroundStyle,
  frame,
  keyboardType,
  onSubmit,
  shapes,
  submitLabel,
  textContentType,
  textFieldStyle,
  textInputAutocapitalization,
  type ModifierConfig,
} from "@expo/ui/swift-ui/modifiers";
import type { NativeTextFieldProps } from "./NativeTextField.types";
import { useTheme } from "./theme";
import { useNativeTextSync } from "./useNativeTextSync";
import { definedProps } from "./definedProps";

/** Password managers fill the fields they recognize by their content type. */
const CONTENT_TYPES: Partial<
  Record<string, Parameters<typeof textContentType>[0]>
> = {
  Password: "password",
  Email: "username",
};

function fieldModifiers(props: NativeTextFieldProps): ModifierConfig[] {
  const contentType = CONTENT_TYPES[props.label];
  return [
    textFieldStyle(props.grouped ? "plain" : "roundedBorder"),
    frame({ minHeight: props.grouped ? 52 : 44, maxWidth: Infinity }),
    accessibilityLabel(props.accessibilityLabel ?? props.label),
    keyboardType(props.keyboardType ?? "default"),
    ...(props.prose ? [] : [autocorrectionDisabled()]),
    textInputAutocapitalization(props.prose ? "sentences" : "never"),
    submitLabel(props.returnKeyType ?? "done"),
    onSubmit(() => props.onSubmitEditing?.()),
    ...(contentType ? [textContentType(contentType)] : []),
  ];
}

/** The reveal-password style button inside the field's trailing edge. */
function TrailingAction({
  action,
}: {
  action: NonNullable<NativeTextFieldProps["trailingAction"]>;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Button
      onPress={action.onPress}
      {...definedProps({ testID: action.testID })}
      modifiers={[buttonStyle("borderless"), accessibilityLabel(action.label)]}
    >
      <Image
        systemName={action.symbol}
        modifiers={[
          font({ textStyle: "body" }),
          foregroundStyle(theme.subtleText),
          // The glyph sits at the row's trailing inset; the 44 pt frame
          // around it is the target.
          frame({ minWidth: 44, minHeight: 44, alignment: "trailing" }),
          contentShape(shapes.rectangle()),
        ]}
      />
    </Button>
  );
}

export function NativeTextField({
  ref,
  ...props
}: NativeTextFieldProps): React.JSX.Element {
  const { theme } = useTheme();
  const text = useNativeState(props.value);
  const onTextChange = useNativeTextSync(text, props.value, props.onChangeText);
  const field = useRef<TextFieldRef>(null);
  useImperativeHandle(ref, () => ({
    focus: () => {
      void field.current?.focus();
    },
  }));
  const common = {
    ref: field,
    text,
    ...definedProps({ autoFocus: props.autoFocus, testID: props.testID }),
    // A grouped row has no label of its own; its placeholder names it.
    placeholder: props.grouped
      ? props.label
      : (props.placeholder ?? props.label),
    onTextChange,
    onFocusChange: (focused: boolean) => {
      if (focused) props.onFocus?.();
    },
    modifiers: fieldModifiers(props),
  };
  const input = props.secureTextEntry ? (
    <SecureField {...common} />
  ) : (
    <TextField {...common} />
  );
  return (
    <Host
      matchContents={{ vertical: true }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
      ignoreSafeArea="all"
    >
      {props.trailingAction ? (
        <HStack spacing={4}>
          {input}
          <TrailingAction action={props.trailingAction} />
        </HStack>
      ) : (
        input
      )}
    </Host>
  );
}
