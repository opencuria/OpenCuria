/** Copying a message's text to the clipboard. */
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import type { CopyMessage } from "./ChatMessages.types";

/**
 * Puts `text` on the clipboard, then tells the host. The clipboard loads on
 * demand because it can be unavailable on a platform; failures stay quiet,
 * and the host's callback is informational.
 */
export async function copyMessageText(
  message: HarnessMessage,
  text: string,
  onCopy: CopyMessage | undefined,
): Promise<void> {
  try {
    const Clipboard = await import("expo-clipboard");
    await Clipboard.setStringAsync(text);
  } catch {
    // The clipboard is unavailable: nothing was copied.
    return;
  }
  try {
    await onCopy?.(message, text);
  } catch {
    /* The text is copied; the host's callback is informational. */
  }
}
