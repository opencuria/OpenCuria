import { strykerConfig } from "./stryker.shared.mjs";

// The webapp's browser storage (the only owner of localStorage and
// sessionStorage), the signed-in session kept in it, the sanitizer of the
// HTML rendered from untrusted markdown (the only v-html content), and the
// trust checks of the desktop viewer's messages (origin, source, capture
// replies).
export default strykerConfig({
  name: "webapp",
  vitestConfig: "webapp/vitest.config.ts",
  mutate: [
    "webapp/src/lib/browserStorage.ts",
    "webapp/src/lib/storedSession.ts",
    "webapp/src/lib/markdownHtml.ts",
    "webapp/src/lib/desktopSurfaceRecovery.ts",
    "webapp/src/services/desktopFrameCapture.ts",
  ],
  tests: [
    "webapp/src/lib/browserStorage{,.*}.test.ts",
    "webapp/src/lib/storedSession{,.*}.test.ts",
    "webapp/src/lib/markdownHtml{,.*}.test.ts",
    "webapp/src/lib/desktopSurfaceRecovery{,.*}.test.ts",
    "webapp/src/services/desktopFrameCapture{,.*}.test.ts",
  ],
  sandbox: ["webapp"],
  exclude: ["/webapp/dist", "/webapp/coverage"],
  floor: 95,
});
