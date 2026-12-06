import { existsSync, readdirSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { isRecord } from "@opencuria/chat-core/records";
import { packageDir, PRIVATE } from "../../scripts/sync-app-runtime.mjs";

const MOBILE = fileURLToPath(new URL("../../", import.meta.url));
const RUNTIME = join(MOBILE, "modules/opencuria-app-runtime");
const PUSH = join(MOBILE, "modules/opencuria-push");

interface ExpoModuleConfig {
  apple: {
    modules: string[];
    podspecPath: string | undefined;
    swiftModuleName: string | undefined;
  };
  android: { modules: string[] };
}

const isPrivate = (name: string) =>
  PRIVATE.some((pattern) => pattern.test(name));

function readJson(file: string): Record<string, unknown> {
  const value: unknown = JSON.parse(readFileSync(file, "utf8"));
  return isRecord(value) ? value : {};
}

function section(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

function text(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** The module lists and Swift naming of an `expo-module.config.json`. */
function moduleConfig(file: string): ExpoModuleConfig {
  const config = readJson(file);
  const apple = section(config["apple"]);
  return {
    apple: {
      modules: strings(apple["modules"]),
      podspecPath: text(apple["podspecPath"]),
      swiftModuleName: text(apple["swiftModuleName"]),
    },
    android: { modules: strings(section(config["android"])["modules"]) },
  };
}

/** The dependency names of a package.json. */
function dependencies(file: string): string[] {
  return Object.keys(section(readJson(file)["dependencies"]));
}

/** The first capture of `pattern` in a native source. */
function capture(file: string, pattern: RegExp): string {
  const found = readFileSync(file, "utf8").match(pattern)?.[1];
  expect(found, `${pattern.source} in ${file}`).toBeTruthy();
  return found ?? "";
}

/** String literals of the first `<start> … <end>` block in a native source. */
function literals(file: string, start: string, end: string): string[] {
  const source = readFileSync(join(RUNTIME, file), "utf8");
  const from = source.indexOf(start);
  expect(from, `${start} in ${file}`).toBeGreaterThanOrEqual(0);
  const block = source.slice(from, source.indexOf(end, from + start.length));
  return [...block.matchAll(/"([^"]+)"/g)].map((match) => match[1] ?? "");
}

const ANDROID_PREFIXES = literals(
  "android/src/main/java/expo/modules/opencuriaappruntime/AppRuntimePackages.kt",
  "HOST_ONLY_PREFIXES = listOf(",
  ")",
);
const IOS_SWIFT_MODULES = literals(
  "ios/AppSandbox.swift",
  "hostOnlySwiftModules: Set<String> = [",
  "]",
);
const IOS_SWIFT_PREFIX = "OpenCuria";

/** Every host-only package: OpenCuria's local modules and private dependencies, one level deep. */
function hostOnlyPackages(): Map<string, string> {
  const packages = new Map<string, string>();
  for (const name of readdirSync(join(MOBILE, "modules"))) {
    packages.set(name, join(MOBILE, "modules", name));
  }
  for (const name of dependencies(join(MOBILE, "package.json")).filter(
    isPrivate,
  )) {
    const dir = packageDir(name);
    packages.set(name, dir);
    for (const dependency of dependencies(join(dir, "package.json")).filter(
      isPrivate,
    )) {
      packages.set(dependency, packageDir(dependency));
    }
  }
  return packages;
}

function swiftModule(dir: string, config: ExpoModuleConfig): string {
  if (config.apple.swiftModuleName) return config.apple.swiftModuleName;
  const podspec =
    config.apple.podspecPath ??
    [dir, join(dir, "ios")]
      .flatMap((base) =>
        existsSync(base) ? readdirSync(base).map((f) => join(base, f)) : [],
      )
      .find((file) => file.endsWith(".podspec"));
  expect(podspec, `podspec of ${dir}`).toBeTruthy();
  return basename(podspec ?? "", ".podspec");
}

describe("app runtime host modules", () => {
  const packages = hostOnlyPackages();

  it("names OpenCuria's local modules so the runtime spec leaves them out", () => {
    for (const name of readdirSync(join(MOBILE, "modules"))) {
      expect(isPrivate(name), name).toBe(true);
    }
  });

  it("hides the native modules of every host-only package from apps", () => {
    expect(ANDROID_PREFIXES.length).toBeGreaterThan(0);
    expect(IOS_SWIFT_MODULES.length).toBeGreaterThan(0);
    let checked = 0;
    for (const [name, dir] of packages) {
      const file = join(dir, "expo-module.config.json");
      if (!existsSync(file)) continue;
      const config = moduleConfig(file);
      for (const module of config.android.modules) {
        expect(
          ANDROID_PREFIXES.some((prefix) => module.startsWith(prefix)),
          `${name}: ${module} (AppRuntimePackages.HOST_ONLY_PREFIXES)`,
        ).toBe(true);
        checked++;
      }
      if (config.apple.modules.length) {
        const swift = swiftModule(dir, config);
        expect(
          swift.startsWith(IOS_SWIFT_PREFIX) ||
            IOS_SWIFT_MODULES.includes(swift),
          `${name}: Swift module ${swift} (SandboxModulesProvider)`,
        ).toBe(true);
        checked++;
      }
    }
    expect(checked).toBeGreaterThan(5);
  });
});

describe("push decryption keys", () => {
  // opencuria-push creates this device's private keys and decrypts pushes;
  // an app that reached it or its storage could read OpenCuria's
  // notifications. Apps reach SharedPreferences, the Keystore and the
  // Keychain only under their own prefix, and files only in their own
  // directories (AppFileAccess); the key store keeps no files.
  it("hides the push module from apps on both platforms", () => {
    const config = moduleConfig(join(PUSH, "expo-module.config.json"));
    expect(config.android.modules).toEqual([
      "expo.modules.opencuriapush.OpenCuriaPushModule",
    ]);
    for (const module of config.android.modules) {
      expect(ANDROID_PREFIXES.some((prefix) => module.startsWith(prefix))).toBe(
        true,
      );
    }
    expect(swiftModule(PUSH, config).startsWith(IOS_SWIFT_PREFIX)).toBe(true);
    const spec = join(MOBILE, "../backend/apps/mobile_apps/runtime.json");
    expect(Object.keys(section(readJson(spec)["packages"]))).not.toContain(
      "opencuria-push",
    );
  });

  it("keeps the key storage outside every app's namespace", () => {
    const store = join(
      PUSH,
      "android/src/main/java/expo/modules/opencuriapush/PushKeyStore.kt",
    );
    const native = join(
      RUNTIME,
      "android/src/main/java/expo/modules/opencuriaappruntime",
    );
    const appPreferences = capture(
      join(native, "AppSandbox.kt"),
      /fun preferencesPrefix\(appId: String\) = "([^"$]+)/,
    );
    const appSecureStore = capture(
      join(native, "AppSecureStore.kt"),
      /fun preferencesName\(appId: String\) = "([^"$]+)/,
    );
    const appAliases = capture(
      join(native, "AppSecureStore.kt"),
      /fun aliasPrefix\(appId: String\) = "([^"$]+)/,
    );
    const appKeychain = capture(
      join(RUNTIME, "ios/AppSandbox.swift"),
      /func keychainPrefix\(appId: String\) -> String \{\s*"([^"\\]+)/,
    );
    const preferences = capture(store, /const val PREFERENCES = "([^"]+)"/);
    const alias = capture(store, /const val ALIAS = "([^"]+)"/);
    const service = capture(
      join(PUSH, "ios/Shared/OpenCuriaPushCrypto.swift"),
      /static let service = "([^"]+)"/,
    );
    for (const prefix of [appPreferences, appSecureStore])
      expect(preferences.startsWith(prefix), prefix).toBe(false);
    expect(alias.startsWith(appAliases)).toBe(false);
    expect(service.startsWith(appKeychain)).toBe(false);
  });
});
