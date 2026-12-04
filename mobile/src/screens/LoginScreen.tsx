import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  LayoutAnimation,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { StatusBar } from "expo-status-bar";
import {
  KeyboardAvoidingView,
  KeyboardEvents,
  useReanimatedKeyboardAnimation,
} from "react-native-keyboard-controller";
import Animated, {
  interpolate,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withSequence,
  withTiming,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { ChevronDown, ChevronUp, Lock, Wifi } from "lucide-react-native";
import { Banner } from "../ui/primitives";
import { Button, NativeAction } from "../ui/controls";
import { FieldGroup } from "../ui/FieldGroup";
import { rejectHaptic } from "../platform/haptics";
import { NativeTextField } from "../ui/NativeTextField";
import type { NativeTextFieldHandle } from "../ui/NativeTextField.types";
import { useTheme } from "../ui/theme";
import { LoginStage, STAGE_GROUND } from "./LoginStage";
import { useSession } from "../state/session/SessionContext";
import {
  describeServerUrl,
  tryNormalizeServerUrl,
} from "../state/session/serverConfig";

const DEFAULT_SERVER_URL = process.env["EXPO_PUBLIC_DEFAULT_SERVER_URL"] ?? "";

/** The sheet's top corners; it overlaps the stage by as much. */
const SHEET_RADIUS = 32;
/** Room the stage keeps for the mark however much the form needs. */
const STAGE_MIN_HEIGHT = 56;

type LoginForm = ReturnType<typeof useLoginForm>;

/**
 * The sign-in form. The server only needs attention while it is unset or
 * rejected, so its field opens then.
 */
function useLoginForm(markAttempt: () => void) {
  const { login, error, clearError } = useSession();
  const [serverUrl, setServerUrl] = useState(DEFAULT_SERVER_URL);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const server = tryNormalizeServerUrl(serverUrl);
  const [serverOpen, setServerOpen] = useState(!server);
  if (error && !server && !serverOpen) setServerOpen(true);
  const submit = async () => {
    if (submitting) return;
    setSubmitting(true);
    clearError();
    markAttempt();
    try {
      await login(serverUrl, email, password);
    } finally {
      setSubmitting(false);
    }
  };
  return {
    serverUrl,
    setServerUrl,
    email,
    setEmail,
    password,
    setPassword,
    showPassword,
    setShowPassword,
    submitting,
    server,
    serverOpen,
    toggleServer: () => {
      LayoutAnimation.configureNext(LayoutAnimation.Presets.easeInEaseOut);
      setServerOpen((open) => !open);
    },
    submit,
  };
}

/**
 * The fields close the content: on short screens the keyboard would cover
 * the last ones, so they scroll fully into view above the action. A rejected
 * sign-in shakes the fields, like a wrong passcode, and brings its reason
 * into view.
 */
function useLoginFeedback(
  scroll: React.RefObject<ScrollView | null>,
  error: string | null,
) {
  const reduceMotion = useReducedMotion();
  const shake = useSharedValue(0);
  const attempted = useRef(false);
  useEffect(() => {
    const shown = KeyboardEvents.addListener("keyboardDidShow", () =>
      scroll.current?.scrollToEnd({ animated: true }),
    );
    return () => {
      shown.remove();
    };
  }, [scroll]);
  useEffect(() => {
    if (!error || !attempted.current) return;
    attempted.current = false;
    rejectHaptic();
    requestAnimationFrame(() =>
      scroll.current?.scrollToEnd({ animated: true }),
    );
    if (reduceMotion) return;
    shake.value = withSequence(
      withTiming(-10, { duration: 50 }),
      withTiming(9, { duration: 70 }),
      withTiming(-6, { duration: 70 }),
      withTiming(3, { duration: 60 }),
      withTiming(0, { duration: 50 }),
    );
  }, [error, reduceMotion, shake, scroll]);
  const fieldsStyle = useAnimatedStyle(() => ({
    transform: [{ translateX: shake.value }],
  }));
  const markAttempt = useCallback(() => {
    attempted.current = true;
  }, []);
  return { fieldsStyle, markAttempt };
}

/** "to curia.example": shows or hides the server field. */
function ServerToggle({ form }: { form: LoginForm }): React.JSX.Element {
  const { theme } = useTheme();
  const { server, serverOpen } = form;
  const ServerIcon = server?.serverUrl.startsWith("http://") ? Wifi : Lock;
  const Chevron = serverOpen ? ChevronUp : ChevronDown;
  const serverLabel = server
    ? describeServerUrl(server.serverUrl)
    : "your server";
  return (
    <NativeAction
      fitContent
      onPress={form.toggleServer}
      accessibilityLabel={`Server ${serverLabel}`}
      accessibilityHint={
        serverOpen ? "Hides the server field" : "Shows the server field"
      }
      testID="login-server-toggle"
      style={styles.server}
    >
      <Text style={[styles.serverText, { color: theme.mutedText }]}>to</Text>
      {server ? (
        <ServerIcon size={15} strokeWidth={2.4} color={theme.mutedText} />
      ) : null}
      <Text
        numberOfLines={1}
        style={[
          styles.serverText,
          styles.host,
          { color: server ? theme.text : theme.mutedText },
        ]}
      >
        {serverLabel}
      </Text>
      <Chevron size={17} strokeWidth={2.4} color={theme.subtleText} />
    </NativeAction>
  );
}

/** Server (while open), email and password, one after the other. */
function LoginFields({ form }: { form: LoginForm }): React.JSX.Element {
  const { clearError } = useSession();
  const emailRef = useRef<NativeTextFieldHandle>(null);
  const passwordRef = useRef<NativeTextFieldHandle>(null);
  const { showPassword } = form;
  return (
    <FieldGroup>
      {form.serverOpen ? (
        <NativeTextField
          grouped
          label="Server"
          value={form.serverUrl}
          onChangeText={form.setServerUrl}
          onFocus={clearError}
          keyboardType="url"
          placeholder="https://curia.example"
          testID="login-server"
          returnKeyType="next"
          onSubmitEditing={() => emailRef.current?.focus()}
        />
      ) : null}
      <NativeTextField
        grouped
        ref={emailRef}
        label="Email"
        value={form.email}
        onChangeText={form.setEmail}
        onFocus={clearError}
        keyboardType="email-address"
        placeholder="you@example.com"
        testID="login-email"
        returnKeyType="next"
        onSubmitEditing={() => passwordRef.current?.focus()}
      />
      <NativeTextField
        grouped
        ref={passwordRef}
        label="Password"
        value={form.password}
        onChangeText={form.setPassword}
        onFocus={clearError}
        secureTextEntry={!showPassword}
        testID="login-password"
        returnKeyType="go"
        onSubmitEditing={() => {
          void form.submit();
        }}
        trailingAction={{
          symbol: showPassword ? "eye.slash" : "eye",
          label: showPassword ? "Hide password" : "Show password",
          onPress: () => {
            form.setShowPassword((visible) => !visible);
          },
          testID: "login-password-toggle",
        }}
      />
    </FieldGroup>
  );
}

/** The sheet below the stage: title, server, fields and why sign-in failed. */
function LoginSheet({
  form,
  fieldsStyle,
}: {
  form: LoginForm;
  fieldsStyle: ReturnType<typeof useLoginFeedback>["fieldsStyle"];
}): React.JSX.Element {
  const { theme } = useTheme();
  const { error } = useSession();
  return (
    <View style={[styles.sheet, { backgroundColor: theme.background }]}>
      <View style={styles.column}>
        <Text
          accessibilityRole="header"
          style={[styles.title, { color: theme.text }]}
        >
          Sign in
        </Text>
        {/* Completes the title: “Sign in to curia.example”. */}
        <ServerToggle form={form} />
        <View style={styles.form}>
          <Animated.View style={fieldsStyle}>
            <LoginFields form={form} />
          </Animated.View>
          {form.serverOpen ? (
            <Text style={[styles.note, { color: theme.mutedText }]}>
              Use http:// only inside your local network.
            </Text>
          ) : null}
          {error ? (
            <Banner tone="error" message={error} testID="login-error" />
          ) : null}
        </View>
      </View>
    </View>
  );
}

/** Sign in, above the home indicator at rest and the keyboard while typing. */
function LoginFooter({ form }: { form: LoginForm }): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const { booting } = useSession();
  const keyboard = useReanimatedKeyboardAnimation();
  const footerStyle = useAnimatedStyle(() => ({
    paddingBottom: interpolate(
      keyboard.progress.value,
      [0, 1],
      [insets.bottom + 16, 12],
    ),
  }));
  return (
    <Animated.View
      style={[
        styles.footer,
        footerStyle,
        { backgroundColor: theme.background },
      ]}
    >
      <View style={styles.column}>
        <Button
          title="Sign in"
          variant="primary"
          shape="capsule"
          onPress={() => {
            void form.submit();
          }}
          busy={form.submitting || booting}
          disabled={
            !form.serverUrl.trim() || !form.email.trim() || !form.password
          }
          style={styles.submit}
          testID="login-submit"
        />
      </View>
    </Animated.View>
  );
}

export function LoginScreen(): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const { error, booting } = useSession();
  const scroll = useRef<ScrollView>(null);
  const { fieldsStyle, markAttempt } = useLoginFeedback(scroll, error);
  const form = useLoginForm(markAttempt);
  return (
    <View style={[styles.root, { backgroundColor: theme.background }]}>
      {/* The stage stays dark in both appearances. */}
      <StatusBar style="light" />
      <KeyboardAvoidingView behavior="padding" style={styles.root}>
        <ScrollView
          ref={scroll}
          style={styles.root}
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="on-drag"
          showsVerticalScrollIndicator={false}
          overScrollMode="never"
          contentContainerStyle={styles.content}
        >
          {/* Pulled past the top, the stage continues instead of the canvas. */}
          <View style={styles.stageBleed} />
          <LoginStage
            server={Boolean(form.server)}
            email={Boolean(form.email.trim())}
            password={Boolean(form.password)}
            working={form.submitting || booting}
            insetTop={insets.top}
            insetBottom={SHEET_RADIUS}
            style={[
              styles.stage,
              { minHeight: insets.top + SHEET_RADIUS + STAGE_MIN_HEIGHT },
            ]}
          />
          <LoginSheet form={form} fieldsStyle={fieldsStyle} />
        </ScrollView>
        <LoginFooter form={form} />
      </KeyboardAvoidingView>
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  content: { flexGrow: 1 },
  stageBleed: {
    position: "absolute",
    top: -1000,
    height: 1000,
    left: 0,
    right: 0,
    backgroundColor: STAGE_GROUND,
  },
  stage: { flexGrow: 1 },
  sheet: {
    marginTop: -SHEET_RADIUS,
    borderTopLeftRadius: SHEET_RADIUS,
    borderTopRightRadius: SHEET_RADIUS,
    borderCurve: "continuous",
    alignItems: "center",
    paddingTop: 30,
    paddingHorizontal: 24,
    paddingBottom: 8,
  },
  column: { width: "100%", maxWidth: 420 },
  title: {
    fontSize: 40,
    lineHeight: 46,
    fontWeight: "800",
    letterSpacing: -1.2,
  },
  server: {
    alignSelf: "flex-start",
    maxWidth: "100%",
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    minHeight: 44,
  },
  serverText: { fontSize: 19, lineHeight: 24 },
  host: { fontWeight: "600", flexShrink: 1 },
  form: { marginTop: 14, gap: 12 },
  note: { fontSize: 13, lineHeight: 18, paddingHorizontal: 18 },
  footer: { alignItems: "center", paddingHorizontal: 24, paddingTop: 12 },
  submit: { minHeight: 54 },
});
