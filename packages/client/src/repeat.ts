/**
 * Trying again after a request got no answer, as while the server restarts or
 * the connection drops. Only for requests that may arrive twice.
 */
export interface RepeatPolicy {
  /**
   * Pause before each further try in milliseconds; each is shortened at random
   * by up to half, so that clients do not all come back in the same moment.
   */
  delays: readonly number[];
  /** No further try begins this long after the first one. */
  withinMs?: number;
}

/** The server counts a message with its own id once, however often it arrives. */
export function isRepeatable(input: {
  client_message_id?: string | null;
}): boolean {
  return Boolean(input.client_message_id);
}

/** A user's message: it outlasts the restart of a server. */
export const REPEAT_MESSAGE: RepeatPolicy = {
  delays: [500, 1_000, 2_000, 4_000, ...Array<number>(22).fill(8_000)],
  withinMs: 90_000,
};

/** A read: it outlasts a quick restart, so that a page heals by itself. */
export const REPEAT_READ: RepeatPolicy = {
  delays: [500, 1_500, 4_000, ...Array<number>(16).fill(5_000)],
  withinMs: 40_000,
};
/** Tries of a read without any connection: whoever waits learns that sooner. */
export const READ_TRIES_OFFLINE = 4;

/** A file: its transfer takes any time, so only the interruptions count. */
export const REPEAT_UPLOAD: RepeatPolicy = {
  delays: [1_000, 2_000, 4_000, 8_000, 15_000, 15_000, 15_000],
};

/** Wait; an abort ends the wait early. */
function pause(delay: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, delay);
    signal?.addEventListener("abort", done, { once: true });
  });
}

/**
 * Send `request` until it is answered: while it fails in a way that `mayRepeat`
 * accepts after so many tries and `policy` allows another one. An aborted
 * `signal` is left to the request, which then rejects with the caller's reason.
 */
export async function repeatRequest<T>(
  request: () => Promise<T>,
  policy: RepeatPolicy,
  mayRepeat: (error: unknown, tries: number) => boolean,
  signal?: AbortSignal,
): Promise<T> {
  const deadline = Date.now() + (policy.withinMs ?? Number.POSITIVE_INFINITY);
  for (const [index, delay] of policy.delays.entries()) {
    const tries = index + 1;
    try {
      return await request();
    } catch (error) {
      if (signal?.aborted || !mayRepeat(error, tries)) throw error;
      const wait = delay * (1 - Math.random() / 2);
      if (Date.now() + wait >= deadline) throw error;
      await pause(wait, signal);
      // The wait may outlast what the request was made for.
      if (!mayRepeat(error, tries)) throw error;
    }
  }
  return request();
}
