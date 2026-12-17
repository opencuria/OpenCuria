import React, { useState } from "react";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { useSettings } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { autosaveSection } from "../../sections";
import { useAutosave } from "../../useAutosave";

/** Django's limit for first and last names. */
const NAME_MAX_LENGTH = 150;

interface NameForm {
  first_name: string;
  last_name: string;
}

function isValidName(form: NameForm): boolean {
  return [form.first_name, form.last_name].every(
    (name) => name.trim().length <= NAME_MAX_LENGTH,
  );
}

function nameSection(
  form: NameForm,
  edit: (next: Partial<NameForm>) => void,
  valid: boolean,
): NativeFormSection {
  return {
    id: "name",
    footer: valid ? undefined : "Names are at most 150 characters long.",
    footerTone: "danger",
    rows: [
      {
        kind: "text",
        id: "first-name",
        label: "First name",
        value: form.first_name,
        onChange: (value) => {
          edit({ first_name: value });
        },
      },
      {
        kind: "text",
        id: "last-name",
        label: "Last name",
        value: form.last_name,
        onChange: (value) => {
          edit({ last_name: value });
        },
      },
    ],
  };
}

/**
 * The signed-in user's name, saved automatically, and their email address,
 * which is the login and stays fixed.
 */
export function ProfilePage(): React.JSX.Element {
  const { user, updateProfile } = useSettings();
  const [form, setForm] = useState<NameForm>(() => ({
    first_name: user.first_name,
    last_name: user.last_name,
  }));
  const valid = isValidName(form);
  const autosave = useAutosave(
    form,
    (value) =>
      updateProfile({
        first_name: value.first_name.trim(),
        last_name: value.last_name.trim(),
      }),
    { valid, failure: "Failed to update your name" },
  );
  const edit = (next: Partial<NameForm>) => {
    setForm((current) => ({ ...current, ...next }));
  };
  return (
    <SettingsPage
      title="Profile"
      sections={[
        nameSection(form, edit, valid),
        autosaveSection(autosave),
        {
          id: "email",
          rows: [
            {
              kind: "value",
              id: "email",
              label: "Email",
              value: user.email,
              stacked: true,
            },
          ],
        },
      ]}
      testID="settings-profile"
    />
  );
}
