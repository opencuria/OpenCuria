import { describe, expect, it, vi } from "vitest";
import {
  emptyMcpForm,
  emptyVariableRow,
  type VariableRow,
} from "@opencuria/chat-core/pluginForms";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import { EACH_WORKSPACE, ENTER_VALUE } from "./pluginEntryParts";
import {
  secretChoice,
  variableSections,
  type VariableEditing,
} from "./pluginVariables";

const token = buildCredential({
  id: "cred-1",
  name: "Work token",
  service_id: "svc-gh",
  service_name: "GitHub",
});

/** Editing over a list of rows that the sections' changes update. */
function editing(rows: VariableRow[]) {
  const state = { rows };
  const choose = vi.fn<VariableEditing["choose"]>();
  const value: VariableEditing = {
    credentials: [token],
    choose,
    onChange: (change) => {
      state.rows = change(state.rows);
    },
  };
  return { state, choose, value };
}

function rowOf(rows: NativeFormRow[] | undefined, id: string) {
  const row = rows?.find((entry) => entry.id === id);
  if (!row) throw new Error(`no row ${id}`);
  return row;
}

function press(row: NativeFormRow) {
  if (row.kind !== "button" && row.kind !== "value")
    throw new Error("not pressable");
  row.onPress?.();
}

function change(row: NativeFormRow, value: string | boolean) {
  if (row.kind === "text" && typeof value === "string") row.onChange(value);
  else if (row.kind === "toggle" && typeof value === "boolean")
    row.onChange(value);
  else throw new Error("not editable");
}

const command = (variables: VariableRow[]) => ({
  ...emptyMcpForm("command"),
  variables,
});

describe("variableSections", () => {
  it("offers adding the first environment variable of a command server", () => {
    const { state, value } = editing([]);
    const sections = variableSections(command([]), value);
    expect(sections).toHaveLength(1);
    expect(sections[0]?.title).toBe("Environment variables");
    press(rowOf(sections[0]?.rows, "add-variable"));
    expect(state.rows).toHaveLength(1);
  });

  it("calls them headers on a URL server", () => {
    const row = emptyVariableRow("Accept", "json");
    const { value } = editing([row]);
    const sections = variableSections(
      { ...emptyMcpForm("url"), variables: [row] },
      value,
    );
    expect(sections[0]?.title).toBe("Headers");
    expect(rowOf(sections[0]?.rows, `variable-key-${row.uid}`)).toMatchObject({
      label: "Header 1 name",
    });
    expect(rowOf(sections[1]?.rows, "add-variable")).toMatchObject({
      title: "Add header",
    });
  });

  it("turns Secret on once when a new name looks secret", () => {
    const row = emptyVariableRow();
    const { state, value } = editing([row]);
    const card = variableSections(command([row]), value)[0];
    change(rowOf(card?.rows, `variable-key-${row.uid}`), "API_TOKEN");
    expect(state.rows[0]).toMatchObject({ key: "API_TOKEN", secret: true });

    const plain = { ...emptyVariableRow("PATH"), uid: "plain" };
    const other = editing([plain]);
    const plainCard = variableSections(command([plain]), other.value)[0];
    change(rowOf(plainCard?.rows, "variable-key-plain"), "PATH_TOKEN");
    expect(other.state.rows[0]?.secret).toBe(false);
  });

  it("edits a plain value and removes a card", () => {
    const row = emptyVariableRow("PATH", "/bin");
    const { state, value } = editing([row]);
    const card = variableSections(command([row]), value)[0];
    const field = rowOf(card?.rows, `variable-value-${row.uid}`);
    expect(field).toMatchObject({
      secure: false,
      monospace: true,
      value: "/bin",
    });
    change(field, "/usr/bin");
    expect(state.rows[0]?.value).toBe("/usr/bin");
    expect(rowOf(card?.rows, `variable-remove-${row.uid}`)).toMatchObject({
      title: "Remove PATH",
    });
    press(rowOf(card?.rows, `variable-remove-${row.uid}`));
    expect(state.rows).toEqual([]);
  });

  it("starts a secret over with an entered value when Secret changes", () => {
    const row: VariableRow = {
      ...emptyVariableRow("TOKEN"),
      secret: true,
      source: "credential",
      credentialId: "cred-1",
      credentialName: "Work token",
      serviceId: "svc-gh",
      requirementKey: "token",
    };
    const { state, value } = editing([row]);
    const card = variableSections(command([row]), value)[0];
    change(rowOf(card?.rows, `variable-secret-${row.uid}`), false);
    expect(state.rows[0]).toMatchObject({
      secret: false,
      source: "value",
      value: "",
      credentialId: "",
      serviceId: "",
      requirementKey: "",
    });
  });

  it("hides the value of a secret that comes from a credential and picks its source", () => {
    const row: VariableRow = { ...emptyVariableRow("TOKEN"), secret: true };
    const { state, choose, value } = editing([row]);
    const card = variableSections(command([row]), value)[0];
    expect(rowOf(card?.rows, `variable-value-${row.uid}`)).toMatchObject({
      secure: true,
      placeholder: "Value",
    });
    const source = rowOf(card?.rows, `variable-source-${row.uid}`);
    expect(source).toMatchObject({ value: "Entered value" });
    press(source);
    choose.mock.calls[0]?.[1]("cred-1");
    expect(state.rows[0]).toMatchObject({
      source: "credential",
      credentialId: "cred-1",
      credentialName: "Work token",
      serviceId: "svc-gh",
    });
    const picked = state.rows[0];
    if (!picked) throw new Error("no row");
    const next = variableSections(command([picked]), value)[0];
    expect(
      next?.rows.some((entry) => entry.id === `variable-value-${row.uid}`),
    ).toBe(false);
    expect(rowOf(next?.rows, `variable-source-${row.uid}`)).toMatchObject({
      value: "Work token",
    });
  });

  it("lets each workspace add its own secret and keeps an unchanged source", () => {
    const row: VariableRow = {
      ...emptyVariableRow("TOKEN"),
      secret: true,
      value: "x",
    };
    const { state, choose, value } = editing([row]);
    press(
      rowOf(
        variableSections(command([row]), value)[0]?.rows,
        `variable-source-${row.uid}`,
      ),
    );
    const select = choose.mock.calls[0]?.[1];
    select?.(ENTER_VALUE);
    expect(state.rows[0]).toBe(row);
    select?.(EACH_WORKSPACE);
    expect(state.rows[0]).toMatchObject({ source: "per_user", value: "" });
  });

  it("shows a saved secret's credential as the placeholder", () => {
    const row: VariableRow = {
      ...emptyVariableRow("TOKEN"),
      secret: true,
      credentialId: "cred-1",
      credentialName: "Plugin: TOKEN",
    };
    const { value } = editing([row]);
    expect(
      rowOf(
        variableSections(command([row]), value)[0]?.rows,
        `variable-value-${row.uid}`,
      ),
    ).toMatchObject({ placeholder: "Saved · Plugin: TOKEN" });
  });
});

const optionValues = (choice: ReturnType<typeof secretChoice>) =>
  choice.groups.map((group) => group.options.map((option) => option.value));

describe("secretChoice", () => {
  it("offers an entry, each workspace and the usable credentials", () => {
    const onSelect = vi.fn();
    const row: VariableRow = { ...emptyVariableRow(" TOKEN "), secret: true };
    const choice = secretChoice(row, [token], onSelect);
    expect(choice.title).toBe("TOKEN");
    expect(choice.value).toBe(ENTER_VALUE);
    expect(optionValues(choice)).toEqual([
      [ENTER_VALUE, EACH_WORKSPACE],
      ["cred-1"],
    ]);
    expect(choice.groups[1]?.options[0]).toMatchObject({
      label: "Work token",
      subtitle: "GitHub",
    });
    expect(choice.onSelect).toBe(onSelect);
  });

  it("marks the current source and leaves out an empty credential group", () => {
    const perUser: VariableRow = {
      ...emptyVariableRow(),
      secret: true,
      source: "per_user",
    };
    const choice = secretChoice(perUser, [], vi.fn());
    expect(choice.title).toBe("Secret");
    expect(choice.value).toBe(EACH_WORKSPACE);
    expect(choice.groups).toHaveLength(1);
    const credential: VariableRow = {
      ...perUser,
      source: "credential",
      credentialId: "cred-1",
    };
    expect(secretChoice(credential, [token], vi.fn()).value).toBe("cred-1");
  });
});
