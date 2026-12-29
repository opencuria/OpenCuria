/**
 * The output of a part that arrives in pieces. Each piece says where it starts,
 * so that pieces and snapshots of the server fit together in any order: nothing
 * is shown twice, and lost text is filled in by the next snapshot.
 */
import type { HarnessPart } from "./harness";

/** How much text of a part got lost on the way so far. */
export function missedLength(part: HarnessPart | undefined): number {
  return part?.missed?.length ?? 0;
}

/** Where the text ends that is known of `part`, lost pieces counted. */
function knownEnd(part: HarnessPart): number {
  return part.output.length + missedLength(part);
}

/**
 * Append the part of `piece` that `part` does not hold yet; `offset` is where
 * the piece starts in the whole output. Returns what was added.
 */
export function appendPiece(
  part: HarnessPart,
  piece: string,
  offset: number | undefined,
): string {
  const end = knownEnd(part);
  // LEGACY(worker-without-ownership): its pieces do not say where they start.
  const start = offset ?? end;
  if (start > end)
    part.missed = {
      at: part.output.length,
      length: missedLength(part) + start - end,
    };
  const added = start < end ? piece.slice(end - start) : piece;
  part.output += added;
  return added;
}

/**
 * The output of a part as a snapshot of the server and the live stream know
 * it: the snapshot has no gaps, the stream may already be further.
 */
export function joinedOutput(
  server: HarnessPart,
  live: HarnessPart,
): Pick<HarnessPart, "output" | "missed"> {
  const { output } = server;
  if (knownEnd(live) <= output.length) return { output };
  const { missed } = live;
  if (!missed) return { output: live.output };
  /** What the snapshot has of the text behind the last gap. */
  const beyond = output.length - (missed.at + missed.length);
  if (beyond >= 0)
    return { output: output + live.output.slice(missed.at + beyond) };
  if (output.length <= missed.at) return { output: live.output, missed };
  return {
    output: output + live.output.slice(missed.at),
    missed: { at: output.length, length: -beyond },
  };
}
