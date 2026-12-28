import { expect, it, vi } from "vitest";
import { serverVersion, versionProblem } from "./serverVersion";

it("keeps simultaneous compatibility checks separate across signed-in servers", async () => {
  const first = {
    version: vi.fn(() => Promise.resolve({ major: 1, version: "1.5" })),
  };
  const second = {
    version: vi.fn(() => Promise.resolve({ major: 2, version: "2.0" })),
  };
  await Promise.all([serverVersion(first), serverVersion(second)]);
  expect(versionProblem(await serverVersion(first), "1.4")).toBeNull();
  expect(versionProblem(await serverVersion(second), "1.4")?.title).toBe(
    "Please update the app",
  );
  expect(first.version).toHaveBeenCalledOnce();
  expect(second.version).toHaveBeenCalledOnce();
});
