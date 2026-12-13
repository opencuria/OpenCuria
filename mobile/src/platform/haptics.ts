import * as Haptics from "expo-haptics";
import { Platform } from "react-native";

/**
 * Plays the Android pattern or the iOS feedback. Feedback must never break a
 * gesture: a development client built before `expo-haptics` was added has no
 * native module, so its calls reject, and that rejection is dropped.
 */
function play(
  android: () => Haptics.AndroidHaptics,
  ios: () => Promise<void>,
): void {
  const feedback =
    Platform.OS === "android"
      ? Haptics.performAndroidHapticsAsync(android())
      : ios();
  void feedback.catch(() => undefined);
}

/**
 * A short, crisp tick when a gesture crosses the point where releasing acts,
 * such as pulling up to open the workspace tools.
 */
export function gestureThresholdHaptic(): void {
  play(
    () => Haptics.AndroidHaptics.Confirm,
    () => Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium),
  );
}

/** The system's rejection pattern, e.g. when a sign-in fails. */
export function rejectHaptic(): void {
  play(
    () => Haptics.AndroidHaptics.Reject,
    () => Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error),
  );
}

/** A light tick for a discrete action under the finger, such as a click. */
export function lightTapHaptic(): void {
  play(
    () => Haptics.AndroidHaptics.Clock_Tick,
    () => Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light),
  );
}
