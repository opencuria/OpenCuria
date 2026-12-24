import { expect, it, vi } from "vitest";

const app = vi.hoisted(() => ({
  module: null as Record<string, unknown> | null,
}));
vi.mock("expo", () => ({
  requireOptionalNativeModule: (name: string) =>
    name === "OpenCuriaPush" ? app.module : null,
}));

/** `forgetAccounts` of an app with the given native module. */
async function load(module: Record<string, unknown> | null) {
  app.module = module;
  vi.resetModules();
  return (await import("./forgetAccounts")).forgetAccounts;
}

it("clears what the device holds of the signed-out account", async () => {
  const native = { forgetAccounts: vi.fn(() => Promise.resolve()) };
  await (
    await load(native)
  )();
  expect(native.forgetAccounts).toHaveBeenCalledTimes(1);
});

it.each([null, {}])(
  "does nothing in a build without it: %o",
  async (native) => {
    const forgetAccounts = await load(native);
    await expect(forgetAccounts()).resolves.toBeUndefined();
  },
);
