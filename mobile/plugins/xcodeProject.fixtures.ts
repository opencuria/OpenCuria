import { createRequire } from "node:module";
import xcode, { type XcodeProject } from "xcode";
import { isRecord } from "@opencuria/chat-core/records";

const load = createRequire(import.meta.url);

/**
 * A config plugin module (CommonJS) by its path from this folder, for the test
 * to check its exports.
 */
export function pluginModule(path: string): unknown {
  const plugin: unknown = load(path);
  return plugin;
}

/** An Xcode project with exactly these object sections. */
export function xcodeProject(
  objects: Record<string, Record<string, unknown>>,
): XcodeProject {
  const project = xcode.project("project.pbxproj");
  project.hash = { project: { objects } };
  return project;
}

/** One object of a section, which the test expects to exist. */
export function pbxObject(
  project: XcodeProject,
  section: string,
  key: string,
): Record<string, unknown> {
  const value = project.hash.project.objects[section]?.[key];
  if (!isRecord(value)) throw new Error(`no ${section} ${key}`);
  return value;
}

/** The objects of a section, without the `<key>_comment` entries. */
export function pbxObjects(
  project: XcodeProject,
  section: string,
): Record<string, unknown>[] {
  return Object.entries(project.hash.project.objects[section] ?? {})
    .filter(([key]) => !key.endsWith("_comment"))
    .map(([, value]) => value)
    .filter(isRecord);
}

/** The record entries of a list field (children, files, build phases). */
export function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.filter(isRecord) : [];
}

/** A nested field, or undefined where the path ends early. */
export function dig(value: unknown, ...keys: string[]): unknown {
  let current = value;
  for (const key of keys)
    current = isRecord(current) ? current[key] : undefined;
  return current;
}
