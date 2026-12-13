/**
 * Typed views of the Linux driver's replies. The driver ships in the same
 * artifact, so only the structure the agent API relies on is checked; a reply
 * without it is a protocol error.
 */

import { CuaError, isRecord, type NativeReply } from "./protocol.js";
import type { Node, Tree } from "./tree.js";
import type { AppInfo, WindowInfo } from "./windowMatching.js";

export type Rect = [number, number, number, number];

/** What the driver's `state` operation adds when asked for an image. */
export interface Screenshot {
  image: string;
  width: number;
  height: number;
  scale: number;
  region: Rect | null;
}

function protocolError(operation: string): CuaError {
  return new CuaError(
    "NATIVE_PROTOCOL_ERROR",
    `Invalid native response to ${operation}`,
    "unknown",
  );
}

function hasId(value: unknown, type: "number" | "string"): boolean {
  return isRecord(value) && typeof value["id"] === type;
}

function isWindowInfo(value: unknown): value is WindowInfo {
  return hasId(value, "number");
}

function isAppInfo(value: unknown): value is AppInfo {
  return hasId(value, "string");
}

function isNode(value: unknown): value is Node {
  return hasId(value, "number");
}

function listOf<T>(
  reply: NativeReply,
  operation: string,
  guard: (value: unknown) => value is T,
): T[] {
  const items = reply["items"];
  if (!Array.isArray(items) || !items.every(guard))
    throw protocolError(operation);
  return items;
}

export function windowsOf(reply: NativeReply): WindowInfo[] {
  return listOf(reply, "windows", isWindowInfo);
}

export function appsOf(reply: NativeReply): AppInfo[] {
  return listOf(reply, "apps", isAppInfo);
}

function isTree(reply: NativeReply): reply is NativeReply & Tree {
  const nodes = reply["nodes"];
  return Array.isArray(nodes) && nodes.every(isNode);
}

export function treeOf(reply: NativeReply): Tree {
  if (!isTree(reply)) throw protocolError("state");
  return reply;
}

function isScreenshot(reply: NativeReply): reply is NativeReply & Screenshot {
  return (
    typeof reply["image"] === "string" &&
    (reply["region"] === null || Array.isArray(reply["region"]))
  );
}

export function screenshotOf(reply: NativeReply): Screenshot {
  if (!isScreenshot(reply)) throw protocolError("state");
  return reply;
}

function isStringList(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

/** The files a file chooser or drop took. */
export function filesOf(reply: NativeReply, operation: string): string[] {
  const files = reply["files"];
  if (!isStringList(files)) throw protocolError(operation);
  return files;
}

/** The title of the file chooser that took the files. */
export function dialogOf(reply: NativeReply): string | undefined {
  const dialog = reply["dialog"];
  return typeof dialog === "string" ? dialog : undefined;
}

export function charactersSentOf(reply: NativeReply): number {
  const sent = reply["charactersSent"];
  if (typeof sent !== "number") throw protocolError("type_characters");
  return sent;
}
