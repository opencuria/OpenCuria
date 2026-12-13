/** The environment variables or headers of an MCP server in a plugin draft. */
import {
  emptyVariableRow,
  isSavedSecret,
  looksSecret,
  type PluginMcpForm,
  type SecretSource,
  type VariableRow,
} from "@opencuria/chat-core/pluginForms";
import type { Credential } from "@opencuria/client/types/credentials";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import type { SettingsChoice } from "../../SettingsContext";
import { EACH_WORKSPACE, ENTER_VALUE } from "./pluginEntryParts";

type VariablesChange = (variables: VariableRow[]) => VariableRow[];

/** How the variable cards read and change the draft. */
export interface VariableEditing {
  /** Credentials a secret may come from. */
  credentials: Credential[];
  /** Opens the picker of where a secret comes from. */
  choose: (row: VariableRow, onSelect: (value: string) => void) => void;
  onChange: (change: VariablesChange) => void;
}

/** One card's view: the noun ("Variable", "Header") and its position. */
interface Card {
  row: VariableRow;
  label: string;
  noun: string;
  set: (change: (row: VariableRow) => VariableRow) => void;
}

const SOURCE_LABELS: Record<SecretSource, (row: VariableRow) => string> = {
  credential: (row) => row.credentialName || "Choose a credential",
  per_user: () => "Each workspace adds its own",
  value: () => "Entered value",
};

/** The picker value of where a secret comes from. */
function sourceValue(row: VariableRow): string {
  if (row.source === "credential") return row.credentialId;
  return row.source === "per_user" ? EACH_WORKSPACE : ENTER_VALUE;
}

function sourceOf(value: string, credential: Credential | undefined) {
  if (credential) return "credential";
  return value === EACH_WORKSPACE ? "per_user" : "value";
}

/** A secret now comes from `value`: a credential, each workspace or an entry. */
function withSource(
  current: VariableRow,
  value: string,
  credentials: Credential[],
): VariableRow {
  const credential = credentials.find((entry) => entry.id === value);
  const source: SecretSource = sourceOf(value, credential);
  if (current.source === source && !credential) return current;
  return {
    ...current,
    source,
    value: "",
    credentialId: credential?.id ?? "",
    credentialName: credential?.name ?? "",
    serviceId: credential?.service_id ?? current.serviceId,
  };
}

/** Turning Secret on or off starts over with an entered value. */
function withSecret(current: VariableRow, secret: boolean): VariableRow {
  return {
    ...current,
    secret,
    value: "",
    source: "value",
    credentialId: "",
    credentialName: "",
    ...(secret ? {} : { serviceId: "", requirementKey: "" }),
  };
}

function nameRow({ row, label, noun, set }: Card): NativeFormRow {
  return {
    kind: "text",
    id: `variable-key-${row.uid}`,
    label: `${noun} ${label} name`,
    placeholder: "Name",
    monospace: true,
    value: row.key,
    onChange: (key) => {
      set((current) => ({
        ...current,
        key,
        // A name that starts to look secret turns Secret on once.
        secret: current.secret || (!current.key && looksSecret(key)),
      }));
    },
  };
}

function valueRows({ row, label, noun, set }: Card): NativeFormRow[] {
  if (row.secret && row.source !== "value") return [];
  return [
    {
      kind: "text",
      id: `variable-value-${row.uid}`,
      label: `${noun} ${label} value`,
      placeholder: isSavedSecret(row)
        ? `Saved · ${row.credentialName}`
        : "Value",
      secure: row.secret,
      monospace: !row.secret,
      value: row.value,
      onChange: (value: string) => {
        set((current) => ({ ...current, value }));
      },
    },
  ];
}

function sourceRows(card: Card, editing: VariableEditing): NativeFormRow[] {
  const { row, set } = card;
  if (!row.secret) return [];
  return [
    {
      kind: "value",
      id: `variable-source-${row.uid}`,
      label: "Comes from",
      value: SOURCE_LABELS[row.source](row),
      onPress: () => {
        editing.choose(row, (value) => {
          set((current) => withSource(current, value, editing.credentials));
        });
      },
    },
  ];
}

function cardRows(card: Card, editing: VariableEditing): NativeFormRow[] {
  const { row, noun, set } = card;
  return [
    nameRow(card),
    {
      kind: "toggle",
      id: `variable-secret-${row.uid}`,
      label: "Secret",
      value: row.secret,
      onChange: (secret) => {
        set((current) => withSecret(current, secret));
      },
    },
    ...sourceRows(card, editing),
    ...valueRows(card),
    {
      kind: "button",
      id: `variable-remove-${row.uid}`,
      title: `Remove ${row.key.trim() || noun.toLowerCase()}`,
      symbol: "minus.circle.fill",
      destructive: true,
      onPress: () => {
        editing.onChange((current) =>
          current.filter((entry) => entry.uid !== row.uid),
        );
      },
    },
  ];
}

/**
 * Environment variables (command) or headers (URL), one card each: name,
 * value and whether the value is a secret. Saved secrets keep their value
 * while the field stays empty; a new value is saved as a new credential.
 */
export function variableSections(
  mcp: PluginMcpForm,
  editing: VariableEditing,
): NativeFormSection[] {
  const command = mcp.kind === "command";
  const title = command ? "Environment variables" : "Headers";
  const noun = command ? "Variable" : "Header";
  const rows = mcp.variables;
  const cards = rows.map(
    (row, index): NativeFormSection => ({
      id: `variable-${row.uid}`,
      title: index === 0 ? title : undefined,
      rows: cardRows(
        {
          row,
          label: String(index + 1),
          noun,
          set: (change) => {
            editing.onChange((current) =>
              current.map((entry) =>
                entry.uid === row.uid ? change(entry) : entry,
              ),
            );
          },
        },
        editing,
      ),
    }),
  );
  return [
    ...cards,
    {
      id: "variables",
      title: rows.length ? undefined : title,
      footer:
        "Secret values are kept as credentials of the plugin and never shown again.",
      rows: [
        {
          kind: "button",
          id: "add-variable",
          title: command ? "Add variable" : "Add header",
          symbol: "plus",
          onPress: () => {
            editing.onChange((current) => [...current, emptyVariableRow()]);
          },
        },
      ],
    },
  ];
}

/** Where a secret may come from: an entry, each workspace, or a credential. */
export function secretChoice(
  row: VariableRow,
  credentials: Credential[],
  onSelect: (value: string) => void,
): SettingsChoice {
  return {
    title: row.key.trim() || "Secret",
    value: sourceValue(row),
    groups: [
      {
        options: [
          { value: ENTER_VALUE, label: "Enter a value" },
          { value: EACH_WORKSPACE, label: "Each workspace adds its own" },
        ],
      },
      ...(credentials.length
        ? [
            {
              title: "Use a credential",
              options: credentials.map((credential) => ({
                value: credential.id,
                label: credential.name,
                subtitle: credential.service_name,
              })),
            },
          ]
        : []),
    ],
    onSelect,
  };
}
