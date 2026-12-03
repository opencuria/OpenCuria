import { afterEach, describe, expect, it, vi } from "vitest";

import { platformRandomBytes, platformRandomUuid } from "../src/platformRandom";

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
});
