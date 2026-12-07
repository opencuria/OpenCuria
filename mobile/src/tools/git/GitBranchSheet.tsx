import React, { useState } from "react";
import { Text } from "react-native";
import { Button } from "../../ui/controls";
import { NativeModal } from "../../ui/NativeModal";
import { NativeOption } from "../../ui/selection";
import { NativeTextField } from "../../ui/NativeTextField";
import { useTheme } from "../../ui/theme";

export type GitBranchForm =
  | { mode: "create"; fromHash: string; baseLabel: string; stash?: string }
  | { mode: "rename"; branch: string };

function formDescription(form: GitBranchForm): string {
  if (form.mode === "rename") return `Rename ${form.branch}.`;
  const stash = form.stash ? " (the stash is applied onto the new branch)" : "";
  return `New branch at ${form.baseLabel}${stash}.`;
}

/** The name a form starts with: a renamed branch's own name. */
function initialName(form: GitBranchForm | null): string {
  return form?.mode === "rename" ? form.branch : "";
}

/** The name field and the checkout choice, reset whenever a form opens. */
function useBranchFields(form: GitBranchForm | null) {
  const [name, setName] = useState(() => initialName(form));
  const [checkout, setCheckout] = useState(true);
  const [openedForm, setOpenedForm] = useState(form);
  if (form !== openedForm) {
    setOpenedForm(form);
    if (form) {
      setName(initialName(form));
      setCheckout(true);
    }
  }
  return { name, setName, checkout, setCheckout };
}

/** Create (at a commit or from a stash) or rename a branch, like the webapp dialog. */
export function GitBranchSheet({
  form,
  busy,
  onClose,
  onSubmit,
}: {
  form: GitBranchForm | null;
  busy: boolean;
  onClose: () => void;
  onSubmit: (name: string, checkout: boolean) => Promise<boolean>;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const { name, setName, checkout, setCheckout } = useBranchFields(form);
  const [submitting, setSubmitting] = useState(false);
  if (!form) return null;
  const creating = form.mode === "create";
  const trimmed = name.trim();
  const unchanged = form.mode === "rename" && trimmed === form.branch;
  const canSubmit = !submitting && !busy && trimmed.length > 0 && !unchanged;
  const submit = () => {
    if (!canSubmit) return;
    setSubmitting(true);
    void onSubmit(trimmed, checkout)
      .then((done) => {
        if (done) onClose();
      })
      .finally(() => {
        setSubmitting(false);
      });
  };
  return (
    <NativeModal
      visible
      onClose={onClose}
      title={creating ? "Create branch" : "Rename branch"}
      testID="git-branch-sheet"
    >
      <Text style={{ color: theme.mutedText, fontSize: 15 }}>
        {formDescription(form)}
      </Text>
      <NativeTextField
        label="Branch name"
        value={name}
        onChangeText={setName}
        placeholder="e.g. feature/my-work"
        autoFocus
        returnKeyType="done"
        onSubmitEditing={submit}
        testID="git-branch-name"
      />
      {creating && !form.stash ? (
        <NativeOption
          label="Check out new branch"
          selected={checkout}
          multiple
          onPress={() => {
            setCheckout((value) => !value);
          }}
        />
      ) : null}
      <Button
        title={creating ? "Create branch" : "Rename"}
        variant="primary"
        busy={submitting}
        disabled={!canSubmit}
        onPress={submit}
        testID="git-branch-submit"
      />
    </NativeModal>
  );
}
