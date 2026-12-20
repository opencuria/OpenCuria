import * as Clipboard from "expo-clipboard";
import { testLoginEntries } from "@opencuria/chat-core/testLogins";
import { pressRow, rowIds, rowOfKind } from "../ui/formRows.fixtures";
import { present } from "../platform/expectations.fixtures";
import { showToast } from "../ui/toast";
import {
  loginFillRow,
  testLoginErrorSections,
  testLoginSections,
  type TestLoginFill,
} from "./testLoginSections";
import { APP_FILE, testLogin, testLoginFile } from "./testLogins.fixtures";

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const admin = testLogin({ note: "Sees every project" });
const viewer = testLogin({ name: "Viewer", username: "viewer", password: "v" });
const entries = testLoginEntries([testLoginFile([admin, viewer])]);
const adminKey = `${APP_FILE}#Admin`;
const viewerKey = `${APP_FILE}#Viewer`;

function accessory(sections: ReturnType<typeof testLoginSections>, id: string) {
  return present(rowOfKind(sections, id, "item").accessory);
}

describe("testLoginSections", () => {
  it("shows each login's name, origin, username, password and note", () => {
    const sections = testLoginSections(entries);
    expect(sections.map(({ title, footer }) => [title, footer])).toEqual([
      [undefined, "Sees every project"],
      [undefined, undefined],
    ]);
    expect(rowIds(sections)).toEqual([
      `test-login:${adminKey}`,
      `test-login-username:${adminKey}`,
      `test-login-password:${adminKey}`,
      `test-login:${viewerKey}`,
      `test-login-username:${viewerKey}`,
      `test-login-password:${viewerKey}`,
    ]);
    expect(
      rowOfKind(sections, `test-login:${adminKey}`, "value"),
    ).toMatchObject({ label: "Admin", value: "http://localhost:5173" });
    expect(
      rowOfKind(sections, `test-login-password:${viewerKey}`, "item"),
    ).toMatchObject({ title: "v", subtitle: "Password" });
  });

  it("copies the username and the password", () => {
    const sections = testLoginSections(entries);
    pressRow(sections, `test-login-username:${adminKey}`);
    expect(Clipboard.setStringAsync).toHaveBeenLastCalledWith(
      "admin@example.com",
    );
    expect(showToast).toHaveBeenLastCalledWith({
      title: "Username copied",
      tone: "success",
    });
    const copy = accessory(sections, `test-login-password:${adminKey}`);
    expect(copy).toMatchObject({
      title: "Copy",
      accessibilityLabel: "Copy password of Admin",
      testID: `test-login-copy-password:${adminKey}`,
    });
    copy.onPress();
    expect(Clipboard.setStringAsync).toHaveBeenLastCalledWith("s3cret");
    expect(showToast).toHaveBeenLastCalledWith({
      title: "Password copied",
      tone: "success",
    });
  });

  it("offers Fill under a title and holds the others while one fills", () => {
    const fill: TestLoginFill = { busy: null, onFill: jest.fn() };
    const idle = testLoginSections(entries, { title: "Test logins", fill });
    expect(idle.map((section) => section.title)).toEqual([
      "Test logins",
      undefined,
    ]);
    const button = accessory(idle, `test-login:${viewerKey}`);
    expect(button).toMatchObject({
      title: "Fill",
      prominent: true,
      busy: false,
      disabled: false,
      testID: `test-login-fill:${viewerKey}`,
    });
    button.onPress();
    pressRow(idle, `test-login:${adminKey}`);
    expect(jest.mocked(fill.onFill).mock.calls).toEqual([
      [entries[1]],
      [entries[0]],
    ]);
    const filling = testLoginSections(entries, {
      fill: { ...fill, busy: adminKey },
    });
    expect(accessory(filling, `test-login:${adminKey}`)).toMatchObject({
      busy: true,
      disabled: true,
    });
    expect(accessory(filling, `test-login:${viewerKey}`)).toMatchObject({
      busy: false,
      disabled: true,
    });
  });

  it("builds any login's Fill row with its detail", () => {
    const run = jest.fn();
    const row = loginFillRow(
      {
        id: "website-login:cred-1",
        key: "cred-1",
        title: "GitHub",
        subtitle: "octocat",
        testID: "website-login-fill:cred-1",
      },
      "cred-1",
      run,
    );
    expect(row).toMatchObject({
      title: "GitHub",
      subtitle: "octocat",
      accessory: {
        busy: true,
        disabled: true,
        accessibilityLabel: "Fill GitHub",
        testID: "website-login-fill:cred-1",
      },
    });
    row.onPress?.();
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("lists nothing without logins", () => {
    expect(testLoginSections([])).toEqual([]);
  });
});

describe("testLoginErrorSections", () => {
  it("warns about each skipped entry with its file", () => {
    expect(testLoginErrorSections([testLoginFile([admin])])).toEqual([]);
    const [section] = testLoginErrorSections([
      testLoginFile([], ["Login 2: password is missing"]),
    ]);
    expect(present(section).rows).toEqual([
      {
        kind: "note",
        id: "test-login-error-0",
        text: `${APP_FILE}: Login 2: password is missing`,
        tone: "warning",
        symbol: "exclamationmark.triangle",
      },
    ]);
  });
});
