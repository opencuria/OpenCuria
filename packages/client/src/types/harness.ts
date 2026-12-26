/** Chat timelines and organization agent settings. */

import type { components } from "@opencuria/chat-core/generated/openapi";
import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSteer,
  HarnessTodo,
} from "@opencuria/chat-core/harness";

type Schemas = components["schemas"];

/** Organization small-model, speech and dictation-cleanup defaults. */
export type ProviderConfig = Schemas["ProviderConfigOut"];

export type ProviderConfigInput = Schemas["ProviderConfigIn"];

export type ChatGptOAuthStartInput = Schemas["ChatGPTOAuthStartIn"];

/** Org-wide nesting limit for subagents (default 2). */
export type SubagentConfig = Schemas["SubagentConfigOut"];

/** Org-wide Computer Use limits and optional desktop recording. */
export type ComputerUseConfig = Schemas["ComputerUseConfigOut"];

/** A used model with its engine and mode, which a new chat starts with again. */
export type RecentModelInput = Required<Schemas["RecentModelSaveIn"]>;

export interface HarnessTimeline {
  session: HarnessSession;
  messages: HarnessMessage[];
  permissions: HarnessPermissionRequest[];
  questions: HarnessQuestionRequest[];
  /** Queued (not yet delivered) steers. */
  steers: HarnessSteer[];
  /** Messages scheduled for later. */
  scheduled_messages: HarnessScheduledMessage[];
  /** Messages preceding the returned ones. */
  older_count: number;
  todos: HarnessTodo[];
}

/**
 * Messages a timeline request returns, by message position. `limit` keeps the
 * newest ones of the range from `since` (inclusive) to `before` (exclusive).
 */
export type HarnessTimelineRange = Schemas["TimelineWindowIn"];
