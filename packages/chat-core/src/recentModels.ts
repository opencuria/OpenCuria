/**
 * The user's recently used models, newest first, and the selection a new
 * chat starts with. The server keeps the list; clients mirror it.
 */

import type { components } from "./generated/openapi";
import type { HarnessId, HarnessSession, HarnessSessionMode } from "./harness";
import {
  isHarnessEngineAvailable,
  resolveCatalogModel,
  snapEffort,
  type HarnessEngine,
  type ProviderModel,
} from "./harnessModels";

type RecentModelRow = components["schemas"]["RecentModelOut"];

/** Recent models a picker shows. */
export const MAX_RECENT_MODELS = 6;

/** A used model with the effort, engine and mode it ran with. */
export interface RecentModelEntry {
  id: string;
  effort: string;
  harnessId: HarnessId;
  mode: HarnessSessionMode;
}

/** The server's rows as entries; older servers send no engine and mode. */
export function recentModelEntries(
  rows: Partial<RecentModelRow>[],
): RecentModelEntry[] {
  const entries = new Map<string, RecentModelEntry>();
  for (const row of rows) {
    const id = (row.model ?? "").trim();
    if (!id || entries.has(id)) continue;
    entries.set(id, {
      id,
      effort: (row.effort ?? "").trim().toLowerCase(),
      harnessId: row.harness_id ?? "native",
      mode: row.mode ?? "build",
    });
  }
  return [...entries.values()];
}

/** The entry as the server records it. */
export function recentModelInput(
  entry: RecentModelEntry,
): Omit<RecentModelRow, "last_used_at"> {
  return {
    model: entry.id,
    effort: entry.effort,
    harness_id: entry.harnessId,
    mode: entry.mode,
  };
}

/**
 * What a chat ran with once the server accepted a message; `requested` is the
 * model sent along. None while the chat follows its agent's default.
 */
export function sessionRecentModel(
  session: Pick<
    HarnessSession,
    "model" | "reasoning_effort" | "harness_id" | "mode"
  >,
  requested: string,
): RecentModelEntry | null {
  const id = session.model.trim() || requested.trim();
  if (!id) return null;
  return {
    id,
    effort: session.reasoning_effort.trim().toLowerCase(),
    harnessId: session.harness_id,
    mode: session.mode,
  };
}

/** The list after `used` was used: it leads, each model stays listed once. */
export function withRecentModel(
  entries: RecentModelEntry[],
  used: RecentModelEntry,
): RecentModelEntry[] {
  return [used, ...entries.filter((entry) => entry.id !== used.id)];
}

/** The recent models `models` still offers, newest first, as many as shown. */
export function recentModelsIn(
  models: ProviderModel[],
  entries: RecentModelEntry[],
): ProviderModel[] {
  return entries
    .flatMap((entry) => resolveCatalogModel(models, entry.id) ?? [])
    .slice(0, MAX_RECENT_MODELS);
}

/** What a new chat starts with: the last used entry if its engine is available. */
export function lastUsedSelection(
  entries: RecentModelEntry[],
  engines: HarnessEngine[],
): RecentModelEntry | undefined {
  const [last] = entries;
  return last && isHarnessEngineAvailable(last.harnessId, engines)
    ? last
    : undefined;
}

/** The entry's model and a supported effort; none once the model is gone. */
export function recentModelChoice(
  entry: RecentModelEntry,
  models: ProviderModel[],
): { model: string; effort: string } | undefined {
  const model = resolveCatalogModel(models, entry.id);
  return model && { model: model.id, effort: snapEffort(model, entry.effort) };
}
