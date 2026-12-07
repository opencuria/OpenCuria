import { beforeEach, describe, expect, it } from "vitest";
import { createLocalFiles, joinUri, temporaryUri } from "./localFiles";
import {
  __directories,
  __downloads,
  __files,
  __setDownload,
} from "./test-mocks/expo-file-system";

beforeEach(() => {
  __files.clear();
  __directories.clear();
  __downloads.length = 0;
});

describe("joinUri", () => {
  it("joins parts below a base without doubled slashes", () => {
    expect(joinUri("file:///document/", "apps", "a.json")).toBe(
      "file:///document/apps/a.json",
    );
    expect(joinUri("file:///document//", "x")).toBe("file:///document/x");
  });
});

describe("createLocalFiles", () => {
  it("roots documents and cache stores in their own directory", () => {
    expect(createLocalFiles("apps").root).toBe("file:///document/apps");
    expect(createLocalFiles("thumbs", "cache").root).toBe(
      "file:///cache/thumbs",
    );
  });

  it("writes a whole file through its temporary copy and reads it back", async () => {
    const files = createLocalFiles("apps");
    const uri = joinUri(files.root, "app-1", "manifest.json");
    __files.set(temporaryUri(uri), { data: "partial", encoding: "utf8" });
    files.writeText(uri, '{"name":"Todo"}');
    expect(await files.readText(uri)).toBe('{"name":"Todo"}');
    expect(__files.has(temporaryUri(uri))).toBe(false);
    expect(files.exists(uri)).toBe(true);
    expect(files.exists(joinUri(files.root, "app-1"))).toBe(true);
    expect(files.size(uri)).toBe(15);
    files.writeText(uri, "{}");
    expect(await files.readText(uri)).toBe("{}");
  });

  it("rejects reading a file that is not there", async () => {
    const files = createLocalFiles("apps");
    await expect(
      files.readText(joinUri(files.root, "missing.json")),
    ).rejects.toThrow();
    expect(files.exists(joinUri(files.root, "missing.json"))).toBe(false);
  });

  it("lists, removes files and whole directories, and tolerates missing ones", () => {
    const files = createLocalFiles("apps");
    const app = joinUri(files.root, "app-1");
    files.makeDirectory(app);
    files.makeDirectory(app);
    files.writeText(joinUri(app, "a.txt"), "a");
    files.writeText(joinUri(files.root, "index.json"), "[]");
    expect(files.list(files.root).sort()).toEqual(["app-1", "index.json"]);
    expect(files.list(joinUri(files.root, "nothing"))).toEqual([]);
    files.remove(joinUri(files.root, "index.json"));
    expect(files.list(files.root)).toEqual(["app-1"]);
    files.remove(app);
    expect(files.exists(joinUri(app, "a.txt"))).toBe(false);
    expect(files.exists(app)).toBe(false);
    expect(() => {
      files.remove(app);
    }).not.toThrow();
  });

  it("moves and copies files over existing targets", async () => {
    const files = createLocalFiles("apps");
    const a = joinUri(files.root, "a.txt");
    const b = joinUri(files.root, "b.txt");
    files.writeText(a, "first");
    files.writeText(b, "second");
    files.copy(a, b);
    expect(await files.readText(b)).toBe("first");
    expect(files.exists(a)).toBe(true);
    files.writeText(a, "moved");
    files.move(a, b);
    expect(await files.readText(b)).toBe("moved");
    expect(files.exists(a)).toBe(false);
  });

  it("downloads with the given headers and replaces an earlier download", async () => {
    const files = createLocalFiles("apps");
    const to = joinUri(files.root, "bundle.js");
    __setDownload((url) => `body of ${url}`);
    await files.download("https://a/bundle", { Authorization: "Bearer t" }, to);
    await files.download("https://a/bundle2", {}, to);
    expect(await files.readText(to)).toBe("body of https://a/bundle2");
    expect(__downloads[0]).toEqual([
      "https://a/bundle",
      to,
      { headers: { Authorization: "Bearer t" }, idempotent: true },
    ]);
  });

  it("fails a download the server refuses", async () => {
    const files = createLocalFiles("apps");
    __setDownload(() => {
      throw new Error("HTTP 404");
    });
    await expect(
      files.download("https://a/x", {}, joinUri(files.root, "x")),
    ).rejects.toThrow("HTTP 404");
  });
});
