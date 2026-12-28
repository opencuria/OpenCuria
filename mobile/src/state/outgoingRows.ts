/** Messages on their way as rows above the composer, by chat. */

import type { HarnessSteer } from "@opencuria/chat-core/harness";

const NONE: readonly HarnessSteer[] = Object.freeze([]);

export class OutgoingRows {
  private readonly chats = new Map<string, readonly HarnessSteer[]>();

  /** The rows of `chat`: the same array until they change. */
  of(chat: string): readonly HarnessSteer[] {
    return this.chats.get(chat) ?? NONE;
  }

  /** Shows the message once, as the last of its chat. */
  add(
    chat: string,
    { id, text, skillIds }: { id: string; text: string; skillIds: string[] },
  ): void {
    this.remove(id);
    this.chats.set(chat, [
      ...this.of(chat),
      {
        id,
        content: text,
        skill_ids: skillIds,
        client_message_ids: [],
        created_at: new Date().toISOString(),
      },
    ]);
  }

  /** Returns whether the message had a row. */
  remove(id: string): boolean {
    for (const [chat, rows] of this.chats) {
      const rest = rows.filter((row) => row.id !== id);
      if (rest.length === rows.length) continue;
      if (rest.length > 0) this.chats.set(chat, rest);
      else this.chats.delete(chat);
      return true;
    }
    return false;
  }
}
