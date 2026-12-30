# App runtime

Local Expo module that runs apps published by agents (`app_publish`) inside
OpenCuria, like Expo Go: the JavaScript bundle comes from the installed files,
native modules from OpenCuria. Installing, updating and the Apps list live in
`mobile/src/apps/`; this module opens and closes an installed version, clears its
data and draws the Android Apps widget.

- **Separate React instance:** `AppRuntimeActivity` (Android) and
  `AppRuntimeViewController` with `AppRuntimeFactory` (iOS). OpenCuria's own React
  host is never touched; `AppRuntimeFactory` hands the Fabric component provider back
  to OpenCuria when the app closes.
- **Offline:** an app-only `ExpoUpdates` module maps asset hashes to downloaded files
  and provides the app's Expo config.
- **Sandbox:** each app has its own document, cache and SecureStore scope (own
  Keystore/Keychain namespace). Native code derives an app's directories from its
  id and never shows apps OpenCuria's own modules (`opencuria-*`, dev client,
  widgets, notifications, expo-image; `scripts/sync-app-runtime.hostModules.test.ts`).
  One file policy (`AppFileAccess`) gates Expo modules, their image loads by URL
  (`SandboxImageLoader`), React Native's networking and ImageStore, `expo/fetch`
  and WebViews (`AppWebViewPackage`, no popups; iOS `AppWebViewFiles`): an app
  reads and writes its data and cache, reads its installed files and nothing
  else of OpenCuria. `patches/expo-file-system+57.0.7.patch` checks uploads,
  watchers and (Android, built from source via `expo.autolinking`) `content:`
  URIs of OpenCuria's own providers like the file they open. On iOS the Expo
  part needs `patches/expo-modules-core+57.0.23.patch` (root `postinstall`);
  without it the runtime does not compile. It only takes effect because `app.config.ts` turns
  off Expo's precompiled frameworks (`ios.usePrecompiledModules: false`), so
  `expo-modules-core` builds from the patched sources. Do not build only some
  modules from source instead (`expo.autolinking.ios.buildFromSource`): a
  precompiled module then links `ExpoModulesCore.framework`, which the app no
  longer contains, and iOS kills the app at launch. After an Expo upgrade regenerate
  the patches with
  `npx patch-package expo-modules-core --include '^ios/FileSystemUtilities/'` and
  `npx patch-package expo-file-system --include '^(android/src/|ios/)'`.
  Not offered, as they read, copy, print, capture or share any path natively:
  expo-sqlite, Skia, expo-gl, expo-print, expo-media-library, expo-contacts,
  expo-intent-launcher, expo-mail-composer, expo-sms, expo-video-thumbnails,
  react-native-view-shot. AsyncStorage and background tasks are not scoped.
  Players and image views (React Native's Image, svg, expo-video, expo-audio)
  still open any local path they are given, and svg `toDataURL`, expo-video
  thumbnails and expo-audio sampling return what they draw or play; apps cannot
  list, watch or read OpenCuria's files to learn their names.
- **Cookies:** WebViews and React Native's networking share the process's cookie
  store with OpenCuria, so an app instance starts only after it is cleared
  (`HostCookies`). OpenCuria signs in with bearer tokens; the desktop viewer gets
  a new `desktop_auth` cookie from a ticket whenever it opens (iOS: in its own
  data store) and clears the shared store when it closes.
- **Workspace backends:** `AppGateway` rewrites `http://<process>.opencuria.local[:port]`
  to the API gateway and adds the session token, which neither the app nor a server a
  process redirects to sees. Android routes clients created through
  `OkHttpClientProvider` only.
- **App companion** (`AppCompanion`): shaking, a three-finger long press or the
  draggable menu button (`AppMenuTriggers`, `AppMenuButton`; never all off) show a
  surface of OpenCuria's own React instance (`OpenCuriaAppCompanion`). It and the
  menu button have their own window (`AppOverlayWindow`) above the app's, so they
  stay on top of its sheets, alerts and menus. Android orders an activity's
  windows by when they were added: the window is added again whenever the app
  opens another one. It takes the keyboard and Back only while the companion's
  sheet is open. While the companion exists, OpenCuria's host follows the app
  activity's lifecycle (Android), so its dialogs and pickers work over the app.
  The touch mode decides who gets touches: `none` (hidden), `all` (sheet, pointer
  mode) or `regions` (only the recording bar; the app gets the rest).
  iOS finds OpenCuria's factory through `ExpoReactNativeFactoryProvider` or the
  template's `reactNativeFactory` property; without it the native menu with Close
  app and Reload shows.
- **Recordings** (`AppRecorder`): while observed, touches on the app's windows are
  reported with the control under the finger (role, text, `testID`, bounds), and
  frames are captured as JPEG (unchanged pixels and texts are skipped). A frame is
  composed of all windows of the app from back to front, without OpenCuria's own
  (`AppScreen`; Android: `AppWindows`, `AppFramePainter`), so a new kind of dialog
  needs no code here. Not in the process and therefore never in a frame are the
  keyboard and screens of the system (permission dialogs, photo pickers, share
  sheets); the frame names them in `coveredBy`. Android toasts are missing without
  a note.
  `inspector/app-inspector.js` runs in the app's JavaScript (Android: around the
  bundle; iOS: from `host:didInitializeRuntime:`) and reports console output,
  uncaught errors and requests (no headers, bodies or query values); the latest 300
  are kept per app.
- **One app at a time.** A fatal JavaScript error shows Reload/Close instead of
  ending OpenCuria.

JavaScript API (`src/apps/appRuntime.ts`): `open(request)`, `close()`,
`clearData(appId)` and, on Android, `updateAppsWidget(snapshot)`; the companion's
functions and events are in `src/apps/companion/companionNative.ts`. Rebuild the
development client after native changes. The iOS side has not been built in CI.
