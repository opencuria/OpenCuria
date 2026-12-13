import { createHash, randomUUID as nodeRandomUUID } from "node:crypto";

export const CryptoDigestAlgorithm = { SHA256: "SHA-256" };
export const digestStringAsync = (
  algorithm: string,
  value: string,
): Promise<string> =>
  Promise.resolve(
    createHash(algorithm.replace("-", "").toLowerCase())
      .update(value)
      .digest("hex"),
  );
export function randomUUID(): string {
  return nodeRandomUUID();
}
