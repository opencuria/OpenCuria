import type { HarnessSession } from "@opencuria/chat-core/harness";
import { formatSubagentType } from "@opencuria/chat-core/harnessSubtaskActivity";

/** What the chat header shows while a subagent's conversation is open. */
export interface SubagentHeader {
  /** Conversation the back button returns to. */
  parentId: string;
  /** Top-level chat, set only when the subagent runs below another subagent. */
  rootId: string | null;
  title: string;
  /** Agent type, plus "Working…" while it runs. */
  subtitle: string;
  /** Parent chat's name for the back button. */
  backTitle: string;
}

/** The top-level chat when it is neither the parent nor the session itself. */
function rootAbove(
  lineage: readonly HarnessSession[],
  parentId: string,
  sessionId: string,
): string | null {
  const root = lineage[0];
  return root && root.id !== parentId && root.id !== sessionId ? root.id : null;
}

/**
 * Header of a subagent conversation; `null` for top-level chats.
 * `lineage` runs from the top-level chat to `session`.
 */
export function subagentHeader(
  session: HarnessSession | null,
  lineage: readonly HarnessSession[],
): SubagentHeader | null {
  const parentId = session?.parent_id;
  if (!session || !parentId) return null;
  const parent = lineage.find((row) => row.id === parentId);
  const agent = formatSubagentType(session.agent_name) ?? "Subagent";
  return {
    parentId,
    rootId: rootAbove(lineage, parentId, session.id),
    title: session.title.trim() || agent,
    subtitle: session.status === "busy" ? `${agent} · Working…` : agent,
    backTitle: (parent?.title.trim() ?? "") || "parent chat",
  };
}
