// Android project only (jest.config.cjs), after setup.cjs.
// Expo UI's Compose Host asks its native module for the Material palette
// (getMaterialColors), which jest-expo's module stand-in lacks; the Host only
// hands the palette to its views, so an empty one serves the tests.
const path = require("node:path");

const expoUi = path.dirname(require.resolve("@expo/ui/package.json"));
const { ExpoUIModule } = require(
  path.join(expoUi, "src/jetpack-compose/ExpoUIModule"),
);
ExpoUIModule.getMaterialColors = jest.fn(() => ({}));
