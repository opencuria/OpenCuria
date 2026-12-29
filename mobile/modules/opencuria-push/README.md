# End-to-end encrypted push

Local Expo module and extension sources that let the app read push messages
nobody else can: not the push proxy, not Apple, not Google. Servers encrypt each
message for one installation (RFC 8291, aes128gcm); the app decrypts on the
device.

- **Keys:** `getKeys(id)` creates an installation's P-256 key pair and 16-byte
  auth secret once and returns only the public half, which the app registers
  with the server. `deleteKeys(id)` runs on sign-out.
  - iOS keeps them in the keychain of the app group (`ExpoWidgetsAppGroupIdentifier`),
    readable after first unlock, never synced or restored to another device.
  - iOS Live Activities have a second pair, a file in the app group
    (`ios/Shared/OpenCuriaActivityKeys.swift`): the process that draws them is
    kept from the keychain, which only a real device enforces.
  - Android encrypts them with a non-exportable Android Keystore key.
- **iOS alerts:** `extension/NotificationService.swift` is a notification service
  extension (`plugins/withNotificationServiceExtension.js` adds the target and
  its EAS entry). It replaces the proxy's placeholder text with the decrypted
  title and body and puts the data where expo-notifications reads it
  (`userInfo.body`). An unreadable message keeps the placeholder.
- **Android alerts:** `PushMessagingService` replaces expo-notifications' FCM
  service (manifest priority 1 against -1). It decrypts the data message and
  hands expo-notifications a normal notification, so taps reach the JavaScript
  listeners as before. Messages without ciphertext, or for an account that
  signed out, are dropped.

Each device tries every stored key, one per signed-in account, so messages
carry no key ID.

## Running agents

JavaScript hands over the server's state after each sync (`configureActivity`,
`showActivity`, `stopActivity`); while the app is closed the server pushes the
same state encrypted.

- **iOS:** one Live Activity. `ios/LiveActivityCenter.swift` owns it: at most
  one is on screen, it belongs to one account, and an older state never replaces
  a newer one.
  `ios/LiveActivityReporter.swift` tells the server its push token (through the
  proxy, as a handle) or that there is none, authenticated with the activity key
  that `getKeys` derives from the private key. Both run from app launch on, also
  when iOS launches the app in the background for an activity the server started.
- **iOS views:** `extension/AgentActivity*.swift` draw the Lock Screen, Dynamic
  Island, Apple Watch and CarPlay. The config plugin compiles them into
  expo-widgets' extension in place of that package's JavaScript layouts.
- **Android:** `AgentNotifications` posts one silent, ongoing notification per
  account, from Android 16 on a Live Update. A tap goes through
  `AgentLinkActivity`, which hands the chat's link to JavaScript.

The push proxy names the attributes type `LiveActivityAttributes`, and activities
outlive app updates: do not rename it or its content state.

Tests: `./gradlew :opencuria-push:testDebugUnitTest` (RFC 8291 vectors, the
Android notification) and the backend's `tests/apps/notifications`. The Swift
code has none: CI has no macOS runner.
