const shared = {
  setupFilesAfterEnv: ["<rootDir>/test/setup.cjs"],
  // Tests run in random order: every test starts with mocks without calls.
  clearMocks: true,
  // Vitest tests the logic of the same sources (vitest.config.ts), so each
  // runner measures the files its tests load: no collectCoverageFrom, which
  // would count every unloaded file too; helpers and other workspaces' code
  // are never measured. `npm run check:coverage` fails a module with logic
  // that neither runner loads.
  coveragePathIgnorePatterns: [
    "/node_modules/",
    "^(?!<rootDir>/)",
    "/test/",
    "/test-mocks/",
    String.raw`\.fixtures\.tsx?$`,
    "/testUtils\\.",
  ],
  // Worklets run their JavaScript implementation instead of the native runtime.
  resolver: "react-native-worklets/jest/resolver",
  transformIgnorePatterns: [
    "node_modules/(?!((jest-)?react-native|@react-native(-community|-menu)?|@opencuria|@legendapp|expo(nent)?|@expo(nent)?/.*|expo-.*|@react-navigation/.*|react-navigation|react-native-.*|lucide-react-native|decode-uri-component|css-select|css-what|domutils|domhandler|dom-serializer|domelementtype|nth-check|boolbase|entities|marked|remend)/)",
  ],
};

module.exports = {
  // Random order of the tests in a file; the summary prints the seed and
  // `--seed=<seed>` repeats that order.
  randomize: true,
  // A skipped or todo test fails the run (test/setup.notRun.cjs, which
  // setup.cjs also uses to ban expected failures).
  reporters: ["default", "<rootDir>/test/setup.notRun.cjs"],
  // V8 coverage (`npm run test:coverage`) for the floors of
  // scripts/repo_rules/coverage/mobile-ui.json.
  coverageProvider: "v8",
  coverageReporters: ["text-summary", "json-summary"],
  coverageDirectory: "<rootDir>/coverage/ui",
  // A worker keeps every module its test files load; with V8 coverage on it
  // grew past 3 GB and was killed for memory. Past 1 GB it is replaced after
  // its current test file.
  workerIdleMemoryLimit: "1GB",
  projects: [
    {
      ...shared,
      // jest-expo resolves `./X` to `X.ios.tsx`, else `X.tsx`, as Metro on iOS.
      displayName: "ios",
      preset: "jest-expo",
      testMatch: ["<rootDir>/src/**/*.test.tsx"],
      testPathIgnorePatterns: [
        "/node_modules/",
        String.raw`\.android\.test\.tsx$`,
      ],
    },
    {
      ...shared,
      // `X.android.test.tsx` tests the Android variant: it imports `./X`,
      // which this preset resolves to `X.android.tsx` (Platform.OS "android").
      displayName: "android",
      preset: "jest-expo/android",
      setupFilesAfterEnv: ["<rootDir>/test/setup.android.cjs"],
      testMatch: ["<rootDir>/src/**/*.android.test.tsx"],
    },
  ],
};
