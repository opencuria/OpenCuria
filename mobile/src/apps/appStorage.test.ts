import { beforeEach, describe, expect, it } from "vitest";
import {
  __directories,
  __files,
} from "../platform/test-mocks/expo-file-system";
import { createExpoAppFileSystem } from "./appStorage";

beforeEach(() => {
  __files.clear();
  __directories.clear();
});

describe("createExpoAppFileSystem", () => {
  it("keeps installed apps in the documents, which the OS does not clear", async () => {
    const files = createExpoAppFileSystem();
    expect(files.root).toBe("file:///document/opencuria-apps");
    const manifest = `${files.root}/app-1/manifest.json`;
    files.writeText(manifest, "{}");
    expect(await files.readText(manifest)).toBe("{}");
    expect(files.list(files.root)).toEqual(["app-1"]);
    expect(
      [...__files.keys()].every((uri) => uri.startsWith("file:///document/")),
    ).toBe(true);
  });
});
