/**
 * Cost and token usage of harness assistant messages, and the session's
 * context-window occupancy for the composer usage ring.
 */

import type { HarnessMessage, HarnessPart } from "./harness";
import {
  formatEffort,
  resolveCatalogModel,
  type ProviderModel,
} from "./harnessModels";
import { isRecord } from "./records";
import { itemAt } from "./lists";

export interface MessageUsage {
  cost: number;
  promptTokens: number;
  completionTokens: number;
}

function asFiniteNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function tokensFromRecord(record: Record<string, unknown> | undefined): {
  prompt: number;
  completion: number;
} {
  if (!record) return { prompt: 0, completion: 0 };
  return {
    prompt: asFiniteNumber(record["prompt"] ?? record["prompt_tokens"]),
    completion: asFiniteNumber(
      record["completion"] ?? record["completion_tokens"],
    ),
  };
}

function usageFromStepFinish(part: HarnessPart): MessageUsage {
  const meta = { ...part.display, ...part.meta };
  const tokens = tokensFromRecord(
    isRecord(meta["tokens"]) ? meta["tokens"] : undefined,
  );
  return {
    cost: asFiniteNumber(meta["cost"]),
    promptTokens: tokens.prompt,
    completionTokens: tokens.completion,
  };
}

/** Resolve billed cost and in/out tokens for an assistant message. */
export function resolveMessageUsage(message: HarnessMessage): MessageUsage {
  const fromMessage = tokensFromRecord(message.tokens);
  const cost = asFiniteNumber(message.cost);
  if (cost > 0 || fromMessage.prompt > 0 || fromMessage.completion > 0) {
    return {
      cost,
      promptTokens: fromMessage.prompt,
      completionTokens: fromMessage.completion,
    };
  }

  return message.parts
    .filter((part) => part.type === "step-finish")
    .map(usageFromStepFinish)
    .reduce<MessageUsage>(
      (sum, part) => ({
        cost: sum.cost + part.cost,
        promptTokens: sum.promptTokens + part.promptTokens,
        completionTokens: sum.completionTokens + part.completionTokens,
      }),
      { cost: 0, promptTokens: 0, completionTokens: 0 },
    );
}

function tokensFromStepFinish(part: HarnessPart): {
  prompt: number;
  completion: number;
} {
  // Live/full parts carry meta; compact timeline snapshots carry display.
  const tokens = part.meta?.["tokens"] ?? part.display?.["tokens"];
  return tokensFromRecord(isRecord(tokens) ? tokens : undefined);
}

/**
 * Current runtime context, falling back to the last completed model step.
 * Reads the parts once from the end: clients resolve this while a turn runs.
 */
function resolveMessageContextTokens(message: HarnessMessage): ContextTokens {
  let lastFinish: HarnessPart | undefined;
  for (let index = message.parts.length - 1; index >= 0; index -= 1) {
    const part = itemAt(message.parts, index);
    if (part.type !== "step-start" && part.type !== "step-finish") continue;
    const context = stepContextTokens(part);
    if (context) return context;
    if (part.type === "step-finish") lastFinish ??= part;
  }
  const tokens = lastFinish
    ? tokensFromStepFinish(lastFinish)
    : tokensFromRecord(message.tokens);
  return {
    prompt: tokens.prompt,
    completion: tokens.completion,
    used: tokens.prompt + tokens.completion,
  };
}

interface ContextTokens {
  prompt: number;
  completion: number;
  used: number;
  limit?: number;
}

/** The context a step marker reports; null without positive usage. */
function stepContextTokens(part: HarnessPart): ContextTokens | null {
  const context = part.meta?.["context"] ?? part.display?.["context"];
  if (!isRecord(context)) return null;
  const tokens = tokensFromRecord(context);
  const used =
    asFiniteNumber(context["total_tokens"]) ||
    tokens.prompt + tokens.completion;
  if (used <= 0) return null;
  const limit = asFiniteNumber(context["context_length"]);
  return { ...tokens, used, ...(limit > 0 ? { limit } : {}) };
}

/** Used tokens from the last assistant message that reports usage. */
export function resolveSessionUsedTokens(messages: HarnessMessage[]): {
  used: number;
  promptTokens: number;
  completionTokens: number;
  limit?: number;
} {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role !== "assistant") continue;
    const tokens = resolveMessageContextTokens(message);
    if (tokens.used > 0) {
      return {
        used: tokens.used,
        promptTokens: tokens.prompt,
        completionTokens: tokens.completion,
        ...(tokens.limit ? { limit: tokens.limit } : {}),
      };
    }
  }
  return { used: 0, promptTokens: 0, completionTokens: 0 };
}

/** Compact token count label (e.g. `82.2K`, `1.0M`). */
export function formatTokenCount(value: number): string {
  const amount = Math.max(0, value);
  if (amount >= 1_000_000) return `${(amount / 1_000_000).toFixed(1)}M`;
  if (amount >= 1_000) return `${(amount / 1_000).toFixed(1)}K`;
  return String(Math.round(amount));
}

function formatTokens(value: number): string {
  return Math.round(value).toLocaleString("en-US");
}

function formatCost(value: number): string {
  if (value >= 1) return `$${value.toFixed(2)}`;
  return `$${value.toFixed(4)}`;
}

/** Compact hover line, or null when there is nothing to show. */
export function formatMessageUsage(usage: MessageUsage): string | null {
  const parts: string[] = [];
  if (usage.cost > 0) parts.push(formatCost(usage.cost));
  if (usage.promptTokens > 0)
    parts.push(`${formatTokens(usage.promptTokens)} in`);
  if (usage.completionTokens > 0) {
    parts.push(`${formatTokens(usage.completionTokens)} out`);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** Hover footer: catalog model, effort, then cost/tokens. */
export function formatMessageHoverLine(
  message: HarnessMessage,
  models: ProviderModel[] = [],
): string | null {
  const segments: string[] = [];
  const modelId = (message.model ?? "").trim();
  if (modelId) {
    segments.push(resolveCatalogModel(models, modelId)?.name ?? modelId);
  } else {
    segments.push("Auto");
  }
  const effort = (message.reasoning_effort ?? "").trim();
  if (effort) segments.push(formatEffort(effort));
  const usage = formatMessageUsage(resolveMessageUsage(message));
  if (usage) segments.push(usage);
  return segments.length > 0 ? segments.join(" · ") : null;
}
