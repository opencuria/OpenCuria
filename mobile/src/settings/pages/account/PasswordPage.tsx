import React, { useState } from "react";
import { useNotifications } from "../../../notifications/NotificationContext";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { showFailure, showSuccess } from "../../feedback";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";

interface PasswordForm {
  current: string;
  next: string;
  confirm: string;
}

const EMPTY: PasswordForm = { current: "", next: "", confirm: "" };

function passwordSections(
  form: PasswordForm,
  edit: (next: Partial<PasswordForm>) => void,
  save: () => void,
): NativeFormSection[] {
  const mismatch = Boolean(form.confirm) && form.confirm !== form.next;
  return [
    {
      id: "current",
      rows: [
        {
          kind: "text",
          id: "current-password",
          label: "Current password",
          value: form.current,
          secure: true,
          autoFocus: true,
          onChange: (value) => {
            edit({ current: value });
          },
        },
      ],
    },
    {
      id: "new",
      footer: mismatch
        ? "The new passwords don’t match."
        : "Your other devices will be signed out.",
      footerTone: mismatch ? "danger" : "muted",
      rows: [
        {
          kind: "text",
          id: "new-password",
          label: "New password",
          value: form.next,
          secure: true,
          onChange: (value) => {
            edit({ next: value });
          },
        },
        {
          kind: "text",
          id: "confirm-password",
          label: "Confirm new password",
          value: form.confirm,
          secure: true,
          onChange: (value) => {
            edit({ confirm: value });
          },
          onSubmit: save,
        },
      ],
    },
  ];
}

/**
 * Changes the password of an account that has one. The server signs out
 * every device; this one continues with the new session it answers with.
 */
export function PasswordPage(): React.JSX.Element {
  const { changePassword } = useSettings();
  const { controller } = useNotifications();
  const navigation = useSettingsNavigation();
  const [form, setForm] = useState<PasswordForm>(EMPTY);
  const [busy, setBusy] = useState(false);
  const ready =
    Boolean(form.current && form.next) && form.next === form.confirm;
  const save = async () => {
    if (!ready || busy) return;
    setBusy(true);
    try {
      await changePassword({
        current_password: form.current,
        new_password: form.next,
      });
      showSuccess("Password changed", "Your other devices were signed out.");
      // Push registrations end with the old password: register this device again.
      void controller?.refresh();
      navigation.pop();
    } catch (cause) {
      showFailure("Password not changed", cause);
    } finally {
      setBusy(false);
    }
  };
  const edit = (next: Partial<PasswordForm>) => {
    setForm((current) => ({ ...current, ...next }));
  };
  return (
    <SettingsPage
      title="Password"
      sections={passwordSections(form, edit, () => void save())}
      primaryAction={{
        title: "Change",
        onPress: () => void save(),
        disabled: !ready,
        busy,
        testID: "change-password",
      }}
      testID="settings-password"
    />
  );
}
