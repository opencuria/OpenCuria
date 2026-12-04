import React, { useEffect, useImperativeHandle, useRef } from "react";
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
import {
  fieldSelectionColors,
  outlinedFieldColors,
  outlinedFieldShape,
} from "./outlinedField.android";
import { definedProps } from "./definedProps";

export function NativeTextField(
  props: NativeTextFieldProps,
): React.JSX.Element {
  const { theme } = useTheme();
  const text = useNativeState(props.value);
  const latest = useRef(props.value);
  const field = useRef<TextFieldRef>(null);
  useEffect(() => {
    if (props.value !== latest.current) {
      latest.current = props.value;
      text.set(props.value);
    }
  }, [props.value, text]);
  useImperativeHandle(props.ref, () => ({
    focus: () => {
      void field.current?.focus();
    },
  }));
  const submit = () => props.onSubmitEditing?.();
  const action = props.trailingAction;
  const actionIcon = androidIcon(action?.symbol);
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
        onValueChange={(value) => {
          latest.current = value;
          props.onChangeText(value);
        }}
        onFocusChanged={(focused) => {
          if (focused) props.onFocus?.();
        }}
        keyboardOptions={{
          capitalization: props.prose ? "sentences" : "none",
          autoCorrectEnabled: Boolean(props.prose),
          keyboardType: props.secureTextEntry
            ? "password"
            : props.keyboardType === "email-address"
              ? "email"
              : props.keyboardType === "url"
                ? "uri"
                : "text",
          imeAction: props.returnKeyType ?? "done",
        }}
        {...definedProps({
          keyboardActions: props.onSubmitEditing
            ? { onDone: submit, onNext: submit, onGo: submit }
            : undefined,
        })}
        modifiers={[
          fillMaxWidth(),
          semantics({
            contentDescription: props.accessibilityLabel ?? props.label,
            ...(props.label === "Email"
              ? { contentType: "email" }
              : props.label === "Password"
                ? { contentType: "password" }
                : {}),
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
        {action && actionIcon ? (
          <OutlinedTextField.TrailingIcon>
            <IconButton
              onClick={action.onPress}
              colors={{ contentColor: theme.mutedText }}
              modifiers={[semantics({ contentDescription: action.label })]}
            >
              <Icon source={actionIcon} size={24} />
            </IconButton>
          </OutlinedTextField.TrailingIcon>
        ) : null}
      </OutlinedTextField>
    </Host>
  );
}
