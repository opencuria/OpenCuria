/** Pure tool labels, argument parsing and computer-use summaries. */

import type { HarnessPart } from "./harness";
import { isRecord } from "./records";

/** Parse `input.arguments` whether it is a JSON string or an object. */
export function parseToolArguments(part: HarnessPart): Record<string, unknown> {
  const raw = part.input?.["arguments"];
  if (isRecord(raw)) return raw;
  if (typeof raw !== "string" || !raw.trim()) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    return isRecord(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

/** Tool id from `part.tool` or persisted `input.tool`. */
export function resolveToolName(part: HarnessPart): string {
  const named = (part.tool ?? "").trim();
  if (named) return named;
  const fromInput = part.input?.["tool"];
  if (typeof fromInput === "string" && fromInput.trim())
    return fromInput.trim();
  return "";
}

/** Copy a fetched part so `tool` is populated from `input.tool` after reload. */
export function hydrateHarnessPart(part: HarnessPart): HarnessPart {
  const tool = resolveToolName(part);
  if (tool && part.tool !== tool) {
    return { ...part, tool };
  }
  return part;
}

/** String argument helper for display labels. */
export function stringArg(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean")
    return String(value);
  return "";
}

export function truncatePreview(text: string, max = 2000): string {
  if (text.length <= max) return text;
  return `${text.slice(0, max)}\n…[truncated ${String(text.length)} chars total]`;
}

function basename(path: string): string {
  const trimmed = path.replace(/\/+$/, "");
  const slash = trimmed.lastIndexOf("/");
  return slash >= 0 ? trimmed.slice(slash + 1) : trimmed;
}

/** Recognize the stable product tool identity, including persisted calls. */
export function isComputerUseTool(part: HarnessPart): boolean {
  return /^mcp_computer-use_cua_repl_js(?:_reset)?$/.test(
    resolveToolName(part),
  );
}

/** Compact one-line summary for computer-use tool arguments. */
export function computerUseSummary(part: HarnessPart): string {
  const tool = resolveToolName(part);
  const args = parseToolArguments(part);
  return (
    stringArg(args, "title").slice(0, 80) ||
    (tool.endsWith("_reset") ? "Reset Computer Use" : "Computer Use")
  );
}

type ToolLabel = (args: Record<string, unknown>) => string;

/** `format(value)` of one string argument, else the fallback label. */
function argumentLabel(
  key: string,
  format: (value: string) => string,
  fallback: string,
): ToolLabel {
  return (args) => {
    const value = stringArg(args, key);
    return value ? format(value) : fallback;
  };
}

/** The command's first line. */
function bashLabel(args: Record<string, unknown>): string {
  const command = stringArg(args, "command").split("\n")[0] ?? "";
  return command ? `$ ${command}` : "bash";
}

function webSearchLabel(args: Record<string, unknown>): string {
  const query = stringArg(args, "query");
  const action = stringArg(args, "action");
  if (!query) return action ? `Web search · ${action}` : "Web search";
  return `Search ${query}${action ? ` · ${action}` : ""}`;
}

/** Fallback labels of the built-in tools, from their arguments. */
const TOOL_LABELS = new Map<string, ToolLabel>([
  ["bash", bashLabel],
  ["read", argumentLabel("path", (path) => `Read ${basename(path)}`, "read")],
  [
    "write",
    argumentLabel("path", (path) => `Write ${basename(path)}`, "write"),
  ],
  ["edit", argumentLabel("path", (path) => `Edit ${basename(path)}`, "edit")],
  ["glob", argumentLabel("pattern", (pattern) => `Glob ${pattern}`, "glob")],
  ["grep", argumentLabel("pattern", (pattern) => `Grep ${pattern}`, "grep")],
  ["list", argumentLabel("path", (path) => `List ${path}`, "list")],
  ["webfetch", argumentLabel("url", (url) => `Fetch ${url}`, "webfetch")],
  ["websearch", webSearchLabel],
  [
    "memory",
    argumentLabel(
      "operation",
      (operation) => `Memory · ${operation}`,
      "Memory",
    ),
  ],
  [
    "image_generation",
    argumentLabel(
      "prompt",
      (prompt) => `Generate image: ${prompt}`,
      "Generate image",
    ),
  ],
  ["tool_call", argumentLabel("name", (name) => `Call ${name}`, "Tool call")],
  ["todowrite", () => "Update todos"],
  ["question", () => "Question"],
  ["task", () => "Subagent"],
]);

/** Row label: persisted title, then a tool-specific fallback from arguments. */
export function toolDisplayLabel(part: HarnessPart): string {
  if (part.type === "reasoning") return "Thought";
  if (isComputerUseTool(part)) return part.title || computerUseSummary(part);
  if (part.title.trim()) return part.title;
  const tool = resolveToolName(part);
  const label = TOOL_LABELS.get(tool);
  return label ? label(parseToolArguments(part)) : tool || "tool";
}
