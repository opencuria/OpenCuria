# OpenCuria Mobile

Native iOS and Android client (Expo SDK 57, React Native 0.86.3). It talks directly
to the OpenCuria server and uses platform controls: SwiftUI/UIKit on iOS, Material
on Android (`@expo/ui`, native menus, native navigation and text editing).

## Local development

Requirements: Node.js 22.13+, Java 17, Android SDK Platform 36, Build-Tools 36.0.0
and NDK 27.1.12297006 (`ANDROID_HOME` set). iOS builds need macOS, Xcode and CocoaPods.

```sh
npm ci                      # repository root, once
export APP_VARIANT=development EXPO_PUBLIC_DEFAULT_SERVER_URL=http://10.0.2.2:8000
(cd mobile && npx expo run:android)   # build and install the dev client
npm run dev:mobile                    # Metro for the dev client, not Expo Go
```

Use `npx expo run:ios` on a Mac. Rebuild the development client after native
dependency changes.

Reanimated stays at 4.5.5, above SDK 57's 4.5.1, whose settled animations can snap
back to stale values. The root `overrides` keep one copy and `expo.install.exclude`
stops `expo install --fix` from downgrading it; drop both with the next SDK upgrade.

`react-native-enriched-markdown` is configured in `package.json` (`enriched-markdown`),
not as an Expo plugin. Its video player stays off: chat videos play through `expo-video`.

`EXPO_PUBLIC_DEFAULT_SERVER_URL` only prefills the sign-in screen and is public; never
put secrets in it. `10.0.2.2` reaches the host from the Android emulator; for a USB
device use `adb reverse tcp:8000 tcp:8000` and `adb reverse tcp:8081 tcp:8081`
with `http://127.0.0.1:8000`. Plain `http://` is accepted only for local-network
hosts; public hosts need `https://`.

Emulator recordings (API 35 image) are silent: its audio HAL drops host and
injected microphone input. To test recordings end to end, point the test user's
speech model at an OpenAI-compatible stand-in that returns fixed text.

## Repository map

- `app/`: Expo Router routes only. Screens live in `src/screens/`; never add `src/app/`.
  `index.ts` also registers `OpenCuriaAppCompanion`, a second React root drawn over
  open apps; roots share one session (`SessionScope`), chat catalogs, draft store and voice queue.
- `src/state/chat/`: the chat controller (REST hydration, live subscriptions,
  immutable snapshots), layered `chatStore` → `chatSync` → `chatEvents` →
  `chatTurns` → `chatController`.
- `src/workspaceChat/`: `WorkspaceChatView`, `useWorkspaceChat` and its hooks
  (overview, catalogs, model selection, composer actions, media), used by
  `MainScreen` and `AppCompanionScreen`.
- `src/components/`: chat presentation; `messages/` (transcript), `composer/`
  (composer, its sheets and editor). `src/ui/`: native controls, one entry per
  control: `X.tsx` (iOS, the default Metro and TypeScript resolve) and
  `X.android.tsx` export the same values, shared props live in `X.types.ts`;
  helpers only one platform uses are `.ios`/`.android` modules
  (`ui/nativeForm/` holds the form rows).
- `src/tools/`: workspace tools sheet (Git, desktop, terminal, files).
- `src/settings/`: settings sheet and pages.
- `src/apps/`: installing and opening published apps; `src/apps/companion/` holds
  the companion over an open app. After adding or upgrading a native dependency
  run `node mobile/scripts/sync-app-runtime.mjs`.
- `src/voice/`: dictation and recordings (saved on the device first, transcribed by
  the queue from `@opencuria/chat-core/voiceTranscriptions`).
- `src/scheduledTasks/`, `src/notifications/`, `src/widgets/`, `src/offline/`,
  `src/platform/` (secure storage, pickers, uploads, media cache).
- `modules/`: local Expo modules (app runtime, terminal, highlighter, PDF, toolbar,
  push decryption keys).
- `plugins/`: local config plugins (app extensions take the app's version and build
  number; the iOS notification service extension).

## Invariants

- Rules shared with the webapp live in `@opencuria/chat-core`; import its modules
  directly. Chat snapshots are immutable.
- One design language: ink on a white/black canvas (`theme.primary` is the text
  color), color only for status (`ui/statusColors.ts`) and destructive actions,
  shared list states in `ui/formStates.ts`. Content on liquid glass takes its
  colors from `useInk()` (`ui/ink.tsx`).
- Offline data (opened chats, their pictures, composer drafts) is cached per account
  in `src/offline/`, never in AsyncStorage, which installed apps share; sign out
  deletes it together with saved recordings.
- Every message goes through the account's `MessageOutbox` (`src/state/messageOutbox.ts`):
  noted on the device before it leaves and sent again under the same
  `client_message_id`, so it arrives exactly once even if the app is ended meanwhile.
  Text that is not sent (refused, or taken out of the chat's queue by stopping or
  withdrawing) stays there until it is back in the draft of its chat.
- The app works with every server of its own major version. `OPENCURIA_VERSION`
  (default `0.0-local`: works with any) names the release at build time;
  `src/state/session/serverVersion.ts` compares it at sign-in and after each reconnect.
- Push notifications and Live Activities arrive only through the push proxy fixed in
  `app.config.ts` ([`push-proxy/`](../push-proxy/README.md)), end-to-end encrypted
  and decrypted on the device ([`modules/opencuria-push`](modules/opencuria-push/README.md)).
  Servers must use the same proxy; builds with their own bundle IDs and push
  credentials need their own. A development backend sends pushes only with
  `PUSH_PROXY_URL` and its own `DJANGO_SECRET_KEY` set in `backend/.env`.

## Checks

From the repository root:

```sh
npm run type-check
npm run test:mobile        # Vitest (*.test.ts), Jest iOS and Android (*.android.test.tsx)
npm run export -w mobile    # JS bundle for both platforms, not a signed build
```

Native modules, as CI checks them: every `modules/<name>/android` is compiled and
its JVM tests (`src/test`) run, after
`npm run prebuild -w mobile -- --platform android`:

```sh
cd mobile/android
tasks=()
for module in ../modules/*/android; do
  name="$(basename "$(dirname "${module}")")"
  tasks+=(":${name}:assembleDebug")
  if [[ -d "${module}/src/test" ]]; then tasks+=(":${name}:testDebugUnitTest"); fi
done
./gradlew -PreactNativeArchitectures=x86_64 "${tasks[@]}"
```

## TestFlight

`.github/workflows/testflight-dev.yml` uploads `dev` nightly when the app changed,
or on demand (Actions → TestFlight (dev) → Run workflow). It uses the `production`
profile of `eas.json` with credentials and build numbers stored on EAS; the
secrets it needs are listed at the top of the workflow. Every app extension needs
a provisioning profile on EAS (`<bundle id>.ExpoWidgetsTarget`,
`<bundle id>.NotificationService`, both in the app group); create missing ones once
with an interactive `eas build -p ios` or `eas credentials`.
