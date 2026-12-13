import React from "react";
import {
  KeyboardAvoidingView,
  Modal,
  Platform,
  ScrollView,
  View,
} from "react-native";
import { KeyboardAvoidingView as ImeAvoidingView } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { ModalFrame } from "./ModalFrame";
import type {
  ModalPrimaryAction as PrimaryAction,
  ModalSearch,
} from "./ModalFrame.types";
import { ModalPrimaryAction } from "./ModalPrimaryAction";
import { visiblePrimaryAction } from "./formStates";
import { NativeForm } from "./NativeForm";
import type { NativeFormProps } from "./NativeForm.types";
import type { NativeMenuAction } from "./NativeMenu";
import { ToastHost } from "./ToastHost";
import { useTheme } from "./theme";
import { definedProps } from "./definedProps";

export interface NativeModalProps {
  visible: boolean;
  onClose: () => void;
  title?: string;
  children?: React.ReactNode;
  footer?: React.ReactNode;
  testID?: string;
  dismissible?: boolean;
  /** Main action: navigation bar on iOS, bottom button or FAB on Android. */
  primaryAction?: PrimaryAction;
  search?: ModalSearch;
  /**
   * Swipe-down dismissal (iOS); off while a form has unsaved changes so the
   * close button can confirm discarding them. Defaults to `dismissible`.
   */
  swipeToDismiss?: boolean;
  /** Overflow ("…") menu in the header. */
  actions?: NativeMenuAction[];
  onAction?: (id: string) => void;
  /** Large collapsing title, for top-level collection sheets. */
  largeTitle?: boolean;
  /**
   * The sheet's content as one native form. On iOS it runs inside the
   * sheet's SwiftUI navigation stack (large titles collapse, the glass bar
   * follows the scrolling, SwiftUI avoids the keyboard); on Android it fills
   * the dialog. `children` then only hold overlays such as nested sheets.
   * While the form's empty state offers the same action (same title),
   * `primaryAction` hides.
   */
  form?: NativeFormProps;
}

/** Accessibility of the sheet's root view. */
interface ModalRootProps {
  testID: string | undefined;
  accessibilityViewIsModal: true;
  onAccessibilityEscape: (() => void) | undefined;
}

/** The scrolled or form content with its footer or bottom action. */
function ModalContent({
  form,
  footer,
  primary,
  children,
}: {
  form: NativeFormProps | undefined;
  footer: React.ReactNode;
  primary: PrimaryAction | undefined;
  children: React.ReactNode;
}): React.JSX.Element {
  return (
    <>
      {form ? (
        <View style={{ flex: 1 }}>
          <NativeForm {...form} />
          {children}
        </View>
      ) : (
        <ScrollView
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
          contentContainerStyle={{ padding: 20, gap: 12 }}
        >
          {children}
        </ScrollView>
      )}
      {footer ? (
        <View style={{ padding: 20, gap: 8 }}>{footer}</View>
      ) : primary ? (
        <ModalPrimaryAction action={primary} />
      ) : null}
    </>
  );
}

/** Keeps the content, and its bottom action, above the keyboard. */
function KeyboardSafeArea({
  root,
  children,
}: {
  root: ModalRootProps;
  children: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const style = {
    flex: 1,
    backgroundColor: theme.background,
    paddingBottom: insets.bottom,
  };
  if (Platform.OS !== "android")
    return (
      <KeyboardAvoidingView
        {...definedProps(root)}
        behavior="padding"
        style={style}
      >
        {children}
      </KeyboardAvoidingView>
    );
  // Edge-to-edge dialogs do not resize for the keyboard; pad by the
  // keyboard's overlap so the bottom action stays reachable.
  return (
    <View {...definedProps(root)} style={style}>
      <ImeAvoidingView behavior="padding" automaticOffset style={{ flex: 1 }}>
        {/* Floating buttons are placed against this box, which ends at the keyboard. */}
        <View style={{ flex: 1 }}>{children}</View>
      </ImeAvoidingView>
    </View>
  );
}

/** On iOS SwiftUI draws the form, its background and keyboard avoidance. */
function SwiftFormSheet({
  root,
  header,
  form,
  children,
}: {
  root: ModalRootProps;
  header: Omit<React.ComponentProps<typeof ModalFrame>, "children" | "form">;
  form: NativeFormProps;
  children: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      {...definedProps(root)}
      style={{ flex: 1, backgroundColor: theme.background }}
    >
      <ModalFrame {...header} form={form}>
        {null}
      </ModalFrame>
      {children}
      {/* Inside the modal root, so VoiceOver can reach its toasts. */}
      <ToastHost />
    </View>
  );
}

/** UIKit page-sheet / Android system dialog; the OS owns the presentation. */
export function NativeModal({
  visible,
  onClose,
  title = "OpenCuria",
  children = null,
  footer,
  testID,
  dismissible = true,
  primaryAction,
  search,
  actions,
  onAction,
  largeTitle,
  form,
  swipeToDismiss = dismissible,
}: NativeModalProps): React.JSX.Element | null {
  if (!visible) return null;
  const primary = visiblePrimaryAction(primaryAction, form);
  const close = dismissible ? onClose : undefined;
  const root: ModalRootProps = {
    testID,
    accessibilityViewIsModal: true,
    onAccessibilityEscape: close,
  };
  const header = {
    title,
    largeTitle,
    onClose: close,
    primaryAction: primary,
    search,
    actions,
    onAction,
  };
  return (
    <Modal
      visible
      statusBarTranslucent
      navigationBarTranslucent
      animationType="slide"
      presentationStyle="pageSheet"
      allowSwipeDismissal={swipeToDismiss}
      onRequestClose={close ?? (() => undefined)}
    >
      <View style={{ flex: 1 }}>
        {form && Platform.OS === "ios" ? (
          <SwiftFormSheet root={root} header={header} form={form}>
            {children}
          </SwiftFormSheet>
        ) : (
          <>
            <ModalFrame {...header}>
              <KeyboardSafeArea root={root}>
                <ModalContent form={form} footer={footer} primary={primary}>
                  {children}
                </ModalContent>
              </KeyboardSafeArea>
            </ModalFrame>
            <ToastHost />
          </>
        )}
      </View>
    </Modal>
  );
}
