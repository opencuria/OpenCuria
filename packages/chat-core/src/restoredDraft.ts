/** Queued messages going back into the composer: withdrawn or stopped before sending. */

/** A message that was queued or scheduled and has not been sent. */
export interface UnsentMessage {
  content: string;
  /** Older servers do not say it for queued steers. */
  skill_ids?: readonly string[] | undefined;
}

/** Text and skills of unsent messages, to put back into the composer. */
export function restoredDraft(messages: readonly UnsentMessage[]): {
  text: string;
  skillIds: string[];
} {
  return {
    text: messages
      .map((message) => message.content)
      .filter((content) => content.trim())
      .join("\n\n"),
    skillIds: [
      ...new Set(messages.flatMap((message) => message.skill_ids ?? [])),
    ],
  };
}

/** What is typed, followed by text that comes back to the draft. */
export function joinDraft(draft: string, returned: string): string {
  if (!returned) return draft;
  return draft.trim()
    ? `${draft.replace(/\s+$/, "")}\n\n${returned}`
    : returned;
}

/** The draft without `text`, if that still stands in it as it came back. */
function withoutText(draft: string, text: string): string {
  const framed = `\n\n${draft.trim()}\n\n`;
  const at = framed.lastIndexOf(`\n\n${text}\n\n`);
  if (at < 0) return draft;
  const after = framed.slice(at + text.length + 2);
  return `${framed.slice(0, at)}${after}`.trim();
}

/**
 * The draft with a text that comes back to it, and without the texts that came
 * back before although their messages had `arrived`.
 */
export function revisedDraft(
  draft: string,
  { text, arrived }: { text: string; arrived: readonly string[] },
): string {
  return joinDraft(arrived.reduce(withoutText, draft), text);
}
