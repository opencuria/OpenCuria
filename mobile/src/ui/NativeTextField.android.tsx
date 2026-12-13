import React, { useImperativeHandle, useRef } from "react";
import {
  Host,
  Icon,
  IconButton,
  OutlinedTextField,
  Text,
  useNativeState,
  type TextFieldRef,
} from "@expo/ui/jetpack-compose";
import { fillMaxWidth, semantics } from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon } from "./androidIcons";
import type { NativeTextFieldProps } from "./NativeTextField.types";
import { useTheme } from "./theme";
import { useNativeTextSync } from "./useNativeTextSync";
import {
  fieldSelectionColors,
  outlinedFieldColors,
  outlinedFieldShape,
} from "./outlinedField.android";
import { definedProps } from "./definedProps";

/** Autofill reads the field's content type. */
const CONTENT_TYPES: Partial<Record<string, string>> = {
  Email: "email",
  Password: "password",
};

const KEYBOARD_TYPES: Record<
  NonNullable<NativeTextFieldProps["keyboardType"]>,
  "email" | "uri" | "text"
> = {
  "email-address": "email",
  url: "uri",
  default: "text",
};

function keyboardOptions(props: NativeTextFieldProps) {
  return {
    capitalization: props.prose ? ("sentences" as const) : ("none" as const),
    autoCorrectEnabled: Boolean(props.prose),
    keyboardType: props.secureTextEntry
      ? ("password" as const)
      : KEYBOARD_TYPES[props.keyboardType ?? "default"],
    imeAction: props.returnKeyType ?? "done",
  };
}

function TrailingIcon({
  action,
}: {
  action: NativeTextFieldProps["trailingAction"];
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const icon = androidIcon(action?.symbol);
  if (!action || !icon) return null;
  return (
    <OutlinedTextField.TrailingIcon>
      <IconButton
        onClick={action.onPress}
        colors={{ contentColor: theme.mutedText }}
        modifiers={[semantics({ contentDescription: action.label })]}
      >
        <Icon source={icon} size={24} />
      </IconButton>
    </OutlinedTextField.TrailingIcon>
  );
}

export function NativeTextField({
  ref,
  ...props
}: NativeTextFieldProps): React.JSX.Element {
  const { theme } = useTheme();
  const text = useNativeState(props.value);
  const onValueChange = useNativeTextSync(
    text,
    props.value,
    props.onChangeText,
  );
  const field = useRef<TextFieldRef>(null);
  useImperativeHandle(ref, () => ({
    focus: () => {
      void field.current?.focus();
    },
  }));
  const submit = () => props.onSubmitEditing?.();
  const contentType = CONTENT_TYPES[props.label];
  return (
    <Host
      matchContents={{ vertical: true }}
      colorScheme={theme.scheme}
      seedColor={theme.seed}
      ignoreSafeAreaKeyboardInsets
    >
      <OutlinedTextField
        ref={field}
        {...definedProps({ autoFocus: props.autoFocus })}
        value={text}
        singleLine
        shape={outlinedFieldShape()}
        colors={outlinedFieldColors(theme)}
        textSelectionColors={fieldSelectionColors(theme)}
        visualTransformation={props.secureTextEntry ? "password" : "none"}
        onValueChange={onValueChange}
        onFocusChanged={(focused) => {
          if (focused) props.onFocus?.();
        }}
        keyboardOptions={keyboardOptions(props)}
        {...(props.onSubmitEditing
          ? {
              keyboardActions: { onDone: submit, onNext: submit, onGo: submit },
            }
          : {})}
        modifiers={[
          fillMaxWidth(),
          semantics({
            contentDescription: props.accessibilityLabel ?? props.label,
            ...(contentType ? { contentType } : {}),
          }),
        ]}
      >
        <OutlinedTextField.Label>
          <Text>{props.label}</Text>
        </OutlinedTextField.Label>
        {props.placeholder ? (
          <OutlinedTextField.Placeholder>
            <Text>{props.placeholder}</Text>
          </OutlinedTextField.Placeholder>
        ) : null}
        <TrailingIcon action={props.trailingAction} />
      </OutlinedTextField>
    </Host>
  );
}
