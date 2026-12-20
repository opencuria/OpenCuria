/** Test logins of a workspace's apps, shared by the login list tests. */
import type { TestLogin, TestLoginFile } from "@opencuria/client/logins";

export const APP_FILE = "/workspace/app/.opencuria/test-logins.json";

export function testLogin(overrides: Partial<TestLogin> = {}): TestLogin {
  return {
    name: "Admin",
    origin: "http://localhost:5173",
    username: "admin@example.com",
    password: "s3cret",
    note: "",
    ...overrides,
  };
}

/** One repository's file with its logins and the entries it skipped. */
export function testLoginFile(
  logins: TestLogin[],
  errors: string[] = [],
  path = APP_FILE,
): TestLoginFile {
  return { path, logins, errors };
}
