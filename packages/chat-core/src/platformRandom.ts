/**
 * Web Crypto randomness where the runtime offers it. Hermes, older Safari and
 * non-secure pages lack parts of it, whatever the DOM types declare, so a
 * missing or failing part reads as "not available" instead of throwing.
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
function platformRandomBytes(length: number): Uint8Array | undefined {
  try {
    const bytes = platformCrypto()?.getRandomValues?.(new Uint8Array(length));
    return bytes?.length === length ? bytes : undefined;
  } catch {
    return undefined;
  }
}

const UUID_RE = /^[\da-f]{8}(-[\da-f]{4}){3}-[\da-f]{12}$/;

function uuidFromHex(hex: string): string {
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-");
}

/**
 * An RFC 4122 version 4 UUID: Web Crypto's when it gives a valid one (Safari
 * and non-secure pages omit randomUUID), else from random bytes, else from
 * Math.random.
 */
export function randomUuidV4(): string {
  return randomUuid() ?? uuidFromRandomBytes() ?? uuidFromMathRandom();
}

function randomUuid(): string | undefined {
  const uuid = platformRandomUuid();
  return uuid !== undefined && UUID_RE.test(uuid) ? uuid : undefined;
}

function uuidFromRandomBytes(): string | undefined {
  const bytes = platformRandomBytes(16);
  if (!bytes) return undefined;
  const hex = Array.from(bytes, (byte, index) =>
    versionedByte(byte, index).toString(16).padStart(2, "0"),
  ).join("");
  return uuidFromHex(hex);
}

/** A random byte with the RFC 4122 version 4 and variant bits set. */
function versionedByte(byte: number, index: number): number {
  if (index === 6) return (byte & 0x0f) | 0x40;
  if (index === 8) return (byte & 0x3f) | 0x80;
  return byte;
}

function uuidFromMathRandom(): string {
  const nibbles = Array.from({ length: 32 }, () =>
    Math.floor(Math.random() * 16),
  );
  nibbles[12] = 4;
  nibbles[16] = ((nibbles[16] ?? 0) & 0x3) | 0x8;
  return uuidFromHex(nibbles.map((nibble) => nibble.toString(16)).join(""));
}
