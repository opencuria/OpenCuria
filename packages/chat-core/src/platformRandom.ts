/**
 * Web Crypto randomness where the runtime offers it. Hermes, older Safari and
 * non-secure pages lack parts of it, whatever the DOM types declare, so both
 * helpers report "not available" instead of throwing.
 */

/** The parts of Web Crypto the helpers use; either may be missing. */
interface PlatformCrypto {
  randomUUID?: () => string;
  getRandomValues?: (array: Uint8Array) => Uint8Array;
}

function platformCrypto(): PlatformCrypto | undefined {
  return (globalThis as { crypto?: PlatformCrypto }).crypto;
}

/** `crypto.randomUUID()`, or undefined where it is missing or throws. */
export function platformRandomUuid(): string | undefined {
  try {
    const uuid = platformCrypto()?.randomUUID?.();
    return uuid === "" ? undefined : uuid;
  } catch {
    return undefined;
  }
}

/** `length` random bytes, or undefined where getRandomValues is missing or throws. */
export function platformRandomBytes(length: number): Uint8Array | undefined {
  try {
    const bytes = platformCrypto()?.getRandomValues?.(new Uint8Array(length));
    return bytes?.length === length ? bytes : undefined;
  } catch {
    return undefined;
  }
}
