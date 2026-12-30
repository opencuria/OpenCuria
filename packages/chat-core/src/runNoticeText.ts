/** Wording of the run notice above the composer: its links and its time. */
import { formatSendTime } from "./sendLater";

/** A piece of a notice; with `href` it opens that page. */
export interface NoticeSegment {
  text: string;
  href?: string;
}

/** An address up to the punctuation that ends its sentence. */
const LINK = /https:\/\/[^\s<>"']*[^\s<>"'.,;:!?)\]]/g;

/** Splits `text` at its web addresses, which stay readable as a whole. */
export function noticeSegments(text: string): NoticeSegment[] {
  const segments: NoticeSegment[] = [];
  let end = 0;
  for (const { 0: href, index } of text.matchAll(LINK)) {
    if (index > end) segments.push({ text: text.slice(end, index) });
    segments.push({ text: href, href });
    end = index + href.length;
  }
  if (end < text.length) segments.push({ text: text.slice(end) });
  return segments;
}

/**
 * When the account whose limit ended the run is available again, in the
 * device's time zone: "Available again: Tomorrow, 1:40 AM".
 */
export function availableAgain(retryAt: string, now: Date): string {
  const time = formatSendTime(retryAt, now);
  if (!time) return "";
  return Date.parse(retryAt) > now.getTime()
    ? `Available again: ${time}`
    : "Available again";
}
