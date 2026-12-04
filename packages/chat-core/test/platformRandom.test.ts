import { afterEach, describe, expect, it, vi } from "vitest";

import { platformRandomUuid, randomUuidV4 } from "../src/platformRandom";

const UUID_V4 =
  /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/;
const CRYPTO_UUID = "123e4567-e89b-42d3-a456-426614174000";
/** What random bytes of 0xff become once the version and variant are set. */
const BYTES_UUID = "ffffffff-ffff-4fff-bfff-ffffffffffff";
/** What the Math.random fallback builds when Math.random returns 0. */
const MATH_RANDOM_UUID = "00000000-0000-4000-8000-000000000000";

function failing(): never {
  throw new Error("insecure context");
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("platform randomness", () => {
  it("uses Web Crypto's randomUUID where it exists", () => {
    expect(platformRandomUuid()).toMatch(UUID_V4);
    vi.stubGlobal("crypto", { randomUUID: () => CRYPTO_UUID });
    expect(platformRandomUuid()).toBe(CRYPTO_UUID);
    expect(randomUuidV4()).toBe(CRYPTO_UUID);
  });

  it("reports a missing, empty or failing randomUUID as unavailable", () => {
    vi.stubGlobal("crypto", undefined);
    expect(platformRandomUuid()).toBeUndefined();
    vi.stubGlobal("crypto", { randomUUID: () => "" });
    expect(platformRandomUuid()).toBeUndefined();
    vi.stubGlobal("crypto", { randomUUID: failing });
    expect(platformRandomUuid()).toBeUndefined();
  });

  it("builds a version 4 UUID from random bytes without a valid randomUUID", () => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    const fill = (array: Uint8Array) => array.fill(255);
    vi.stubGlobal("crypto", { getRandomValues: fill });
    expect(randomUuidV4()).toBe(BYTES_UUID);
    vi.stubGlobal("crypto", {
      randomUUID: () => "not-a-uuid",
      getRandomValues: fill,
    });
    expect(randomUuidV4()).toBe(BYTES_UUID);
  });

  it("falls back to Math.random without usable random bytes", () => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    vi.stubGlobal("crypto", undefined);
    expect(randomUuidV4()).toBe(MATH_RANDOM_UUID);
    vi.stubGlobal("crypto", { randomUUID: failing, getRandomValues: failing });
    expect(randomUuidV4()).toBe(MATH_RANDOM_UUID);
    vi.stubGlobal("crypto", { getRandomValues: () => new Uint8Array(8) });
    expect(randomUuidV4()).toBe(MATH_RANDOM_UUID);
  });

  it("builds random version 4 UUIDs with or without Web Crypto", () => {
    expect(randomUuidV4()).toMatch(UUID_V4);
    vi.stubGlobal("crypto", undefined);
    expect(randomUuidV4()).toMatch(UUID_V4);
    expect(randomUuidV4()).not.toBe(randomUuidV4());
  });
});
