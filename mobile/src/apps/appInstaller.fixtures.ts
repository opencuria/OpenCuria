/**
 * An in-memory device file system and published app versions for the app
 * installer's tests (Vitest).
 */
import { createHash } from "node:crypto";
import { expect } from "vitest";
import type { AppManifest } from "@opencuria/client/types/apps";
import type { AppFileSystem } from "./appStorage";
import { nth, present } from "../platform/expectations.fixtures";

const md5 = (text: string) => createHash("md5").update(text).digest("hex");
export const ROOT = "file:///docs/opencuria-apps";

/**
 * Where the native runtime (`modules/opencuria-app-runtime`, `AppSandbox`)
 * expects an app's files below {@link ROOT}, spelled out: a layout that
 * drifts from it fails the tests.
 */
export function appPaths(appId: string) {
  const app = `${ROOT}/${appId}`;
  return {
    app,
    data: `${app}/data`,
    assets: `${app}/assets`,
    icon: `${app}/icon.png`,
    versions: `${app}/versions`,
    bundle: (versionId: string) => `${app}/versions/${versionId}/index.bundle`,
    manifest: (versionId: string) =>
      `${app}/versions/${versionId}/manifest.json`,
    asset: (key: string, extension: string) =>
      `${app}/assets/${extension ? `${key}.${extension}` : key}`,
  };
}

/**
 * In-memory file system; `remote` holds what the server serves by sha256.
 * Like expo-file-system, a download needs its directory to exist.
 */
export class MemoryFileSystem implements AppFileSystem {
  readonly root = ROOT;
  files = new Map<string, string>();
  directories = new Set<string>();
  remote = new Map<string, string>();
  downloads: string[] = [];
  /** Downloads of these sha256 arrive with a byte too many. */
  corrupt = new Set<string>();
  /** Downloads of these sha256 arrive rotated by a byte: damaged at the same size. */
  rotated = new Set<string>();
  /** Downloads of these sha256 take a few milliseconds. */
  slow = new Set<string>();

  exists(uri: string) {
    return this.files.has(uri) || this.directories.has(uri);
  }
  readText(uri: string) {
    const text = this.files.get(uri);
    if (text === undefined) return Promise.reject(new Error(`missing ${uri}`));
    return Promise.resolve(text);
  }
  writeText(uri: string, text: string) {
    this.files.set(uri, text);
  }
  makeDirectory(uri: string) {
    this.directories.add(uri);
  }
  remove(uri: string) {
    this.files.delete(uri);
    this.directories.delete(uri);
    for (const key of [...this.files.keys(), ...this.directories])
      if (key.startsWith(`${uri}/`)) {
        this.files.delete(key);
        this.directories.delete(key);
      }
  }
  list(uri: string) {
    const names = new Set<string>();
    for (const key of [...this.files.keys(), ...this.directories])
      if (key.startsWith(`${uri}/`))
        names.add(nth(key.slice(uri.length + 1).split("/"), 0));
    return [...names];
  }
  move(from: string, to: string) {
    this.files.set(to, present(this.files.get(from)));
    this.files.delete(from);
  }
  size(uri: string) {
    return this.files.get(uri)?.length ?? 0;
  }
  md5(uri: string) {
    const text = this.files.get(uri);
    return text === undefined ? null : md5(text);
  }
  private damaged(sha: string, body: string): string {
    if (this.corrupt.has(sha)) return `${body}!`;
    return this.rotated.has(sha) ? body.slice(1) + body.slice(0, 1) : body;
  }
  async download(url: string, headers: Record<string, string>, to: string) {
    expect(headers["Authorization"]).toBe("Bearer token");
    const directory = to.slice(0, to.lastIndexOf("/"));
    if (!this.directories.has(directory))
      throw new Error(`No directory ${directory}`);
    const sha = present(url.split("/").filter(Boolean).pop());
    this.downloads.push(sha);
    if (this.slow.has(sha)) await new Promise((done) => setTimeout(done, 5));
    const body = this.remote.get(sha);
    if (body === undefined) throw new Error("404");
    this.files.set(to, this.damaged(sha, body));
  }
}

function file(fs: MemoryFileSystem, content: string) {
  const sha256 = `sha-${content}`;
  fs.remote.set(sha256, content);
  return { sha256, md5: md5(content), size: content.length };
}

export function manifest(
  fs: MemoryFileSystem,
  version: { id: string; number: number; bundle: string; assets: string[] },
): AppManifest {
  return {
    app_id: "app-1",
    version_id: version.id,
    number: version.number,
    name: "Todo",
    slug: "todo",
    version_name: `1.${String(version.number)}.0`,
    sdk_version: "57.0.0",
    platform: "android",
    expo_config: { name: "Todo", orientation: "portrait" },
    bundle: file(fs, version.bundle),
    assets: version.assets.map((content) => ({
      ...file(fs, content),
      key: `k${md5(content).slice(0, 8)}`,
      extension: "png",
    })),
    icon: file(fs, "icon"),
    created_at: "2026-11-07T10:00:00Z",
  };
}

export const options = () => ({
  scope: "https://curia|org|1",
  fileRequest: (sha256: string) => ({
    url: `https://curia/api/v1/apps/app-1/versions/v/files/${sha256}/`,
    headers: { Authorization: "Bearer token" },
  }),
});
