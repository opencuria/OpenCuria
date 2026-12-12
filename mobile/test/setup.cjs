require("react-native-gesture-handler/jestSetup");
require("react-native-reanimated").setUpTests();

// No test passes by failing: every `failing` of the test API throws, and so
// does marking a test's record while the file runs.
const NotRun = require("./setup.notRun.cjs");
NotRun.forbidExpectedFailures(globalThis);
NotRun.lockExpectedFailures(globalThis);

// jest-expo's image loader answers callbacks; React Native asks for promises
// (`Image.getSize`), so its stand-in answers like the native module.
for (const platform of ["Android", "IOS"]) {
  const loader = require(
    `react-native/src/private/specs_DEPRECATED/modules/NativeImageLoader${platform}`,
  ).default;
  if (!loader) continue;
  loader.getSize = jest.fn(async () => ({ width: 320, height: 240 }));
  loader.getSizeWithHeaders = jest.fn(async () => ({
    width: 320,
    height: 240,
  }));
}

// OpenCuria runs as a development or production build, never in Expo Go
// (it ships its own native modules); jest-expo's stand-ins include Expo Go's
// module, which makes libraries take their Expo Go paths and warn about them.
jest.mock("expo/src/environment/ExpoGo", () => ({
  isRunningInExpoGo: () => false,
  getExpoGoProjectConfig: () => null,
}));
jest.mock("react-native-safe-area-context", () => {
  const mock = require("react-native-safe-area-context/jest/mock");
  return mock.default ?? mock;
});
jest.mock("react-native-keyboard-controller", () =>
  require("react-native-keyboard-controller/jest"),
);
jest.mock("../src/ui/controls", () => require("./native-ui/controls.cjs"));
jest.mock("../src/ui/ModalFrame", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/NativeScreen", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/MediaViewerFrame", () =>
  require("./native-ui/frames.cjs"),
);
jest.mock("../src/ui/ComposerSurface", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/ToastSurface", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/NativeMenu", () => require("./native-ui/menus.cjs"));
jest.mock("../src/ui/ContextMenu", () => require("./native-ui/menus.cjs"));
jest.mock("../src/ui/NativeList", () => require("./native-ui/menus.cjs"));
jest.mock("../src/ui/NativeForm", () => require("./native-ui/forms.cjs"));
jest.mock("../src/ui/selection", () => require("./native-ui/controls.cjs"));
jest.mock("../src/ui/NativeTextField", () =>
  require("./native-ui/controls.cjs"),
);
jest.mock("../src/ui/Drawer", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/NativeSheet", () => require("./native-ui/frames.cjs"));
jest.mock("../src/ui/SheetStack", () => require("./native-ui/navigation.cjs"));
jest.mock("../src/ui/SidebarControls", () =>
  require("./native-ui/navigation.cjs"),
);
jest.mock("../src/settings/SettingsNavigator", () =>
  require("./native-ui/navigation.cjs"),
);
jest.mock("../src/settings/SettingsPage", () =>
  require("./native-ui/navigation.cjs"),
);
jest.mock("@expo/ui/community/segmented-control", () => ({
  SegmentedControl: () => null,
}));
jest.mock("react-native-enriched-markdown", () => ({
  EnrichedMarkdownText: ({ markdown, ...props }) => {
    const React = require("react");
    const { Text } = require("react-native");
    return React.createElement(Text, props, markdown);
  },
}));

jest.mock("expo-video", () => ({
  useVideoPlayer: (source) => ({ source, play: jest.fn(), pause: jest.fn() }),
  VideoView: (props) => {
    const React = require("react");
    const { View } = require("react-native");
    return React.createElement(View, props);
  },
}));

// React Native's TextInput moves the caret with `setSelection`; its Jest mock
// lacks the method.
{
  const TextInput =
    require("react-native/Libraries/Components/TextInput/TextInput").default;
  TextInput.prototype.setSelection ??= jest.fn();
}

// Expo UI keeps SwiftUI view state (`useNativeState`, e.g. a search field's
// text) in a native shared object that jest-expo's module stand-in lacks.
// This one keeps the value in JavaScript; tests fire the view's own events
// for edits.
{
  const modules = globalThis.expo.modules;
  modules.ExpoUI ??= {};
  modules.ExpoUI.ObservableState ??= class ObservableState extends (
    globalThis.expo.SharedObject
  ) {
    constructor({ value }) {
      super();
      this.state = value;
    }
    getValue() {
      return this.state;
    }
    setValue({ value }) {
      this.state = value;
    }
    setOnChange() {}
  };
  // A pull on a `refreshable` view ends with completeRefresh(id).
  modules.ExpoUI.completeRefresh ??= async () => {};
}

// A test fails when it writes to console.error or console.warn; the failure
// carries the output. The guard puts plain functions, not spies, in place of
// the two methods, so `jest.restoreAllMocks()` cannot take it away: a spy on
// console wraps the guard, and restoring it hands the calls back to the guard.
// A test that expects output gives the method its own implementation
// (`jest.spyOn(console, "warn").mockImplementation(...)`) and asserts the
// calls. Every test starts guarded, and each test's check puts the guard
// back, so output after a check fails the next test, output after the last
// one the file. jest-circus runs a file's root afterAll hooks after this
// file's final check, so from then on a write throws (the hook fails instead
// of the output vanishing). A test fails when it replaced a method with anything but a
// spy, or left a spy without an implementation: Jest's mockReset and
// resetAllMocks drop a spy's call-through, so it would swallow the output.
// Testing Library's automatic cleanup (registered when it is first required)
// runs before the check, so the warnings of an unmount count for the test
// that rendered.
require("@testing-library/react-native");
{
  const { format } = require("node:util");
  const written = [];
  const guardOf =
    (method) =>
    (...data) => {
      written.push(`console.${method}: ${format(...data)}`);
    };
  const guards = { error: guardOf("error"), warn: guardOf("warn") };
  const guard = () => {
    Object.assign(console, guards);
  };
  const removed = () =>
    Object.entries(guards).flatMap(([method, own]) => {
      const current = Reflect.get(console, method);
      if (current === own) return [];
      if (!jest.isMockFunction(current))
        return [`console.${method} replaced by something other than a spy`];
      if (current.getMockImplementation() === undefined)
        return [`console.${method} is a spy without an implementation`];
      return [];
    });
  const check = (when) => {
    const lost = removed();
    const found = written.splice(0);
    guard();
    if (lost.length > 0)
      throw new Error(
        `A test removed the console guard ${when}: ${lost.join(", ")}`,
      );
    if (found.length > 0)
      throw new Error(
        `Unexpected console output ${when}:\n${found.join("\n")}`,
      );
  };
  guard();
  beforeEach(() => {
    guard();
  });
  afterEach(() => {
    check("during or before this test");
  });
  const lateGuardOf =
    (method) =>
    (...data) => {
      throw new Error(
        `Unexpected console output after the last test: console.${method}: ${format(...data)}`,
      );
    };
  afterAll(() => {
    check("after the last test");
    Object.assign(console, {
      error: lateGuardOf("error"),
      warn: lateGuardOf("warn"),
    });
  });
}
