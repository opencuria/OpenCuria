/**
 * The console guard of the Jest projects (setup.cjs): a test fails when it
 * writes to console.error or console.warn. Exported so its own tests
 * (test/project/consoleGuards.test.ts) install it in a throwaway Jest run.
 */
const { format } = require("node:util");

function guardConsole() {
  const written = [];
  const guardOf =
    (method) =>
    (...data) => {
      written.push(`console.${method}: ${format(...data)}`);
    };
  const guards = { error: guardOf("error"), warn: guardOf("warn") };
  const guard = () => {
    Object.assign(console, guards);
  };
  const removed = () =>
    Object.entries(guards).flatMap(([method, own]) => {
      const current = Reflect.get(console, method);
      if (current === own) return [];
      if (!jest.isMockFunction(current))
        return [`console.${method} replaced by something other than a spy`];
      if (current.getMockImplementation() === undefined)
        return [`console.${method} is a spy without an implementation`];
      return [];
    });
  const check = (when) => {
    const lost = removed();
    const found = written.splice(0);
    guard();
    if (lost.length > 0)
      throw new Error(
        `A test removed the console guard ${when}: ${lost.join(", ")}`,
      );
    if (found.length > 0)
      throw new Error(
        `Unexpected console output ${when}:\n${found.join("\n")}`,
      );
  };
  guard();
  beforeEach(() => {
    guard();
  });
  afterEach(() => {
    check("during or before this test");
  });
  const lateGuardOf =
    (method) =>
    (...data) => {
      throw new Error(
        `Unexpected console output after the last test: console.${method}: ${format(...data)}`,
      );
    };
  afterAll(() => {
    check("after the last test");
    Object.assign(console, {
      error: lateGuardOf("error"),
      warn: lateGuardOf("warn"),
    });
  });
}

module.exports = { guardConsole };
