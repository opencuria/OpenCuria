const shared = {
  setupFilesAfterEnv: ["<rootDir>/test/setup.cjs"],
  // Worklets run their JavaScript implementation instead of the native runtime.
  resolver: "react-native-worklets/jest/resolver",
  transformIgnorePatterns: [
    "node_modules/(?!((jest-)?react-native|@react-native(-community|-menu)?|@opencuria|@legendapp|expo(nent)?|@expo(nent)?/.*|expo-.*|@react-navigation/.*|react-navigation|react-native-.*|lucide-react-native|marked|remend)/)",
  ],
};

module.exports = {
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
      setupFilesAfterEnv: [
        "<rootDir>/test/setup.cjs",
        "<rootDir>/test/setup.android.cjs",
      ],
      testMatch: ["<rootDir>/src/**/*.android.test.tsx"],
    },
  ],
};
