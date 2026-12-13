import { readdirSync, readFileSync } from "node:fs";
import type { KnipConfig } from "knip";
import { GENERATED_SOURCES } from "./generated";

/** Escapes a package name for a regular expression. */
function literal(name: string): string {
  return name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * The native packages the app runtime offers to apps published by agents:
 * `backend/apps/mobile_apps/runtime.json`, which
 * `mobile/scripts/sync-app-runtime.mjs` writes from mobile's dependencies.
 * Their JavaScript comes with each app bundle, so no OpenCuria module has to
 * import them. One pattern, so the list cannot go stale; packages that
 * OpenCuria imports itself match it without effect.
 */
function appRuntimePackages(): RegExp {
  const runtime: unknown = JSON.parse(
    readFileSync(
      new URL("backend/apps/mobile_apps/runtime.json", import.meta.url),
      "utf8",
    ),
  );
  if (
    typeof runtime !== "object" ||
    runtime === null ||
    !("packages" in runtime) ||
    typeof runtime.packages !== "object" ||
    runtime.packages === null
  ) {
    throw new Error(
      "runtime.json has no packages; run node mobile/scripts/sync-app-runtime.mjs",
    );
  }
  const names = Object.keys(runtime.packages).map(literal);
  return new RegExp(`^(?:${names.join("|")})$`);
}

/**
 * Mobile platform variants with a default file (`X.android.tsx` next to
 * `X.tsx`), as production entries. Imports name the default path (`./X`) and
 * Metro picks the variant by platform, so no import reaches the variant; its
 * exports are the default file's (mobile/test/project/platformVariants.test.ts).
 * A variant without a default file is imported by its own path, so knip
 * reaches it and reports its unused exports and an unused file.
 */
function pairedPlatformVariants(): string[] {
  const sources = new URL("mobile/src/", import.meta.url);
  const files = new Set(
    readdirSync(sources, { recursive: true, encoding: "utf8" }).map(
      (path) => `src/${path.replaceAll("\\", "/")}`,
    ),
  );
  return [...files]
    .filter((path) => {
      const base = /^(.+)\.(?:ios|android)\.tsx?$/.exec(path)?.[1];
      return (
        base !== undefined &&
        (files.has(`${base}.ts`) || files.has(`${base}.tsx`))
      );
    })
    .sort()
    .map((path) => `${path}!`);
}

export default {
  treatConfigHintsAsErrors: true,
  treatTagHintsAsErrors: true,
  ignore: [...GENERATED_SOURCES],
  workspaces: {
    ".": {
      includeEntryExports: true,
      entry: ["eslint.shared.ts"],
      project: ["*.{ts,mjs,cjs}"],
      // npm run lint:dupes runs jscpd from scripts/repo_rules/clones.py
      // (node_modules/.bin/jscpd), which knip cannot follow.
      ignoreDependencies: ["jscpd"],
    },
    webapp: {
      includeEntryExports: true,
      project: [
        "src/**/*.{ts,vue,css}!",
        "!src/**/*.fixtures.ts!",
        "test/**/*.ts",
        "build/**/*.ts",
        "*.ts",
      ],
    },
    mobile: {
      entry: [
        ...pairedPlatformVariants(),
        // Writes src/components/fileIconSvgs.generated.ts, which the app ships:
        // part of the production graph, unlike the other scripts.
        "scripts/generate-file-icons.mjs!",
        "metro.config.cjs",
        "scripts/!(generate-file-icons).mjs",
        "test/native-ui/*.cjs",
      ],
      project: [
        "app/**/*.tsx!",
        "src/**/*.{ts,tsx}!",
        "!src/platform/test-mocks/**!",
        "!src/**/*.fixtures.{ts,tsx}!",
        "!src/platform/test-vite.config.ts!",
        "!src/settings/testUtils.tsx!",
        "*.{ts,cjs}",
        "plugins/**/*.{js,ts}",
        "scripts/**/!(generate-file-icons).mjs",
        "test/**/*.cjs",
      ],
      metro: false,
      ignoreDependencies: [appRuntimePackages()],
    },
    "packages/chat-core": {
      includeEntryExports: true,
      project: [
        "src/**/*.ts!",
        "!src/**/*.fixtures.ts!",
        "test/**/*.ts",
        "*.ts",
      ],
    },
    "packages/client": {
      includeEntryExports: true,
      project: [
        "src/**/*.ts!",
        "!src/**/*.fixtures.ts!",
        "test/**/*.ts",
        "*.ts",
      ],
    },
    "packages/computer-use": {
      includeEntryExports: true,
      entry: [
        "src/server.ts!",
        "src/worker.ts!",
        "build.mjs",
        "test/*.test.mjs",
      ],
      project: ["src/**/*.ts!", "test/**/*.mjs", "*.{ts,mjs}"],
      // GLib's D-Bus command line (libglib2.0-bin), not an npm package: the
      // desktop tests call it to switch on the accessibility bus
      // (test/testUtils.mjs desktopEnvironment).
      ignoreBinaries: ["gdbus"],
    },
  },
} satisfies KnipConfig;
