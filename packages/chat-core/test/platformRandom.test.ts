import { afterEach, describe, expect, it, vi } from "vitest";

import {
  platformRandomBytes,
  platformRandomUuid,
  randomUuidV4,
} from "../src/platformRandom";

const UUID_V4 =
  /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("platform randomness", () => {
  it("uses Web Crypto where it exists", () => {
    expect(platformRandomUuid()).toMatch(/^[\da-f-]{36}$/);
    expect(platformRandomBytes(16)).toHaveLength(16);
  });

  it("reports missing or failing Web Crypto as unavailable", () => {
    vi.stubGlobal("crypto", undefined);
    expect(platformRandomUuid()).toBeUndefined();
    expect(platformRandomBytes(16)).toBeUndefined();
    vi.stubGlobal("crypto", {
      randomUUID: () => {
        throw new Error("insecure context");
      },
      getRandomValues: () => {
        throw new Error("insecure context");
      },
    });
    expect(platformRandomUuid()).toBeUndefined();
    expect(platformRandomBytes(16)).toBeUndefined();
  });

  it("builds version 4 UUIDs with or without Web Crypto", () => {
    expect(randomUuidV4()).toMatch(UUID_V4);
    vi.stubGlobal("crypto", {
      getRandomValues: (array: Uint8Array) => array.fill(255),
    });
    expect(randomUuidV4()).toBe("ffffffff-ffff-4fff-bfff-ffffffffffff");
    vi.stubGlobal("crypto", undefined);
    expect(randomUuidV4()).toMatch(UUID_V4);
  });
});
