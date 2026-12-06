/** Types of sync-app-runtime.mjs for the tests that import it. */

/** The native runtime that apps published by agents can rely on. */
export interface AppRuntime {
  sdk_version: string;
  react_native_version: string;
  packages: Record<string, string>;
}

export declare const PRIVATE: readonly RegExp[];

export declare function packageDir(name: string): string;

export declare function computeAppRuntime(): AppRuntime;

export declare function serializeAppRuntime(runtime: AppRuntime): string;
