import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
// @ts-expect-error -- plain Node script without type declarations
import {
  computeAppRuntime,
  serializeAppRuntime,
} from "../../scripts/sync-app-runtime.mjs";

const RUNTIME = new URL(
  "../../../backend/apps/mobile_apps/runtime.json",
  import.meta.url,
);

describe("app runtime spec", () => {
  it("matches the native modules this app ships", () => {
    // Run `node mobile/scripts/sync-app-runtime.mjs` after dependency changes.
    expect(readFileSync(RUNTIME, "utf8")).toBe(
      serializeAppRuntime(computeAppRuntime()),
    );
  });

  it("offers no library that hands OpenCuria's data to an app", () => {
    // They read, copy, print, capture or share any path or URI natively, or
    // show OpenCuria's notifications (runtime README).
    const { packages } = JSON.parse(readFileSync(RUNTIME, "utf8")) as {
      packages: Record<string, string>;
    };
    for (const name of [
      "expo-sqlite",
      "@shopify/react-native-skia",
      "expo-gl",
      "expo-image",
      "expo-print",
      "expo-media-library",
      "expo-contacts",
      "expo-intent-launcher",
      "expo-mail-composer",
      "expo-sms",
      "expo-video-thumbnails",
      "expo-notifications",
      "react-native-view-shot",
    ])
      expect(Object.keys(packages)).not.toContain(name);
  });
});
