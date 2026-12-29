/**
 * Test logins of a workspace's apps as form cards, shared by the workspace
 * sheet's Test logins page and the desktop's login menu, and the Fill row of
 * every login in that menu. Test logins are test data: their username and
 * password are shown and copied.
 */
import * as Clipboard from "expo-clipboard";
import {
  testLoginErrors,
  type TestLoginEntry,
} from "@opencuria/chat-core/testLogins";
import type { TestLoginFile } from "@opencuria/client/logins";
import type {
  NativeFormItemRow,
  NativeFormRow,
  NativeFormSection,
} from "../ui/NativeForm.types";
import { showSuccess } from "../settings/feedback";

/** Filling from the desktop's login menu: the login being filled, if any. */
export interface TestLoginFill {
  busy: string | null;
  onFill: (entry: TestLoginEntry) => void;
}

const FIELDS = { username: "Username", password: "Password" } as const;

function copyRow(
  entry: TestLoginEntry,
  field: keyof typeof FIELDS,
): NativeFormRow {
  const label = FIELDS[field];
  const value = entry.login[field];
  const copy = () => {
    void Clipboard.setStringAsync(value);
    showSuccess(`${label} copied`);
  };
  return {
    kind: "item",
    id: `test-login-${field}:${entry.key}`,
    title: value,
    subtitle: label,
    onPress: copy,
    accessory: {
      title: "Copy",
      onPress: copy,
      accessibilityLabel: `Copy ${field} of ${entry.login.name}`,
      testID: `test-login-copy-${field}:${entry.key}`,
    },
  };
}

/**
 * A login of the desktop menu: its name (and detail) with a Fill capsule
 * that spins while this login fills; the others wait meanwhile.
 */
export function loginFillRow(
  row: {
    id: string;
    key: string;
    title: string;
    subtitle?: string;
    testID: string;
  },
  busy: string | null,
  run: () => void,
): NativeFormItemRow {
  return {
    kind: "item",
    id: row.id,
    title: row.title,
    subtitle: row.subtitle,
    onPress: run,
    accessory: {
      title: "Fill",
      prominent: true,
      busy: busy === row.key,
      disabled: busy !== null,
      onPress: run,
      accessibilityLabel: `Fill ${row.title}`,
      testID: row.testID,
    },
  };
}

/** The login's name with Fill in the desktop menu, else with its origin. */
function nameRow(entry: TestLoginEntry, fill?: TestLoginFill): NativeFormRow {
  const { login, key } = entry;
  const id = `test-login:${key}`;
  if (!fill)
    return { kind: "value", id, label: login.name, value: login.origin };
  const testID = `test-login-fill:${key}`;
  return loginFillRow({ id, key, title: login.name, testID }, fill.busy, () => {
    fill.onFill(entry);
  });
}

/**
 * One card per login: its name (with Fill when `fill` is given), username
 * and password with Copy, and its note. `title` heads the first card.
 */
export function testLoginSections(
  entries: readonly TestLoginEntry[],
  { title, fill }: { title?: string; fill?: TestLoginFill } = {},
): NativeFormSection[] {
  return entries.map((entry, index) => ({
    id: `test-login-card:${entry.key}`,
    title: index === 0 ? title : undefined,
    footer: entry.login.note || undefined,
    rows: [
      nameRow(entry, fill),
      copyRow(entry, "username"),
      copyRow(entry, "password"),
    ],
  }));
}

/** The entries the files skipped, each a warning naming its file. */
export function testLoginErrorSections(
  files: readonly TestLoginFile[],
): NativeFormSection[] {
  const errors = testLoginErrors(files);
  if (!errors.length) return [];
  return [
    {
      id: "test-login-errors",
      rows: errors.map((text, index) => ({
        kind: "note",
        id: `test-login-error-${String(index)}`,
        text,
        tone: "warning",
        symbol: "exclamationmark.triangle",
      })),
    },
  ];
}
