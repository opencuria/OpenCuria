/**
 * The Web Crypto parts a UUID needs. `randomUUID` exists only in secure contexts
 * (the DOM types claim it always does), and `crypto` itself may be missing.
 */
interface UuidCrypto {
  randomUUID?: () => string
  getRandomValues?: (array: Uint8Array<ArrayBuffer>) => Uint8Array<ArrayBuffer>
}

function webCrypto(): UuidCrypto | undefined {
  const scope: { crypto?: UuidCrypto } = globalThis
  return scope.crypto
}

/** Generate a cryptographic UUID, including on HTTP where randomUUID is absent. */
export function createSecureUuid(): string | null {
  try {
    const crypto = webCrypto()
    if (crypto?.randomUUID) return crypto.randomUUID()
    if (!crypto?.getRandomValues) return null
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    // RFC 4122 version 4 and variant bits.
    bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40
    bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
  } catch {
    return null
  }
}
