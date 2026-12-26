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
