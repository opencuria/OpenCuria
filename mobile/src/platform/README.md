# Native platform adapters

Expo SDK 57 adapters for media, pickers, uploads and secure storage. They do not
own app config, permission copy or the auth lifecycle.

- `media.ts`: `MediaCache` for one workspace and server/auth/organization scope,
  over the signed links of `client.files`. Pinned files survive LRU eviction
  (32 MiB); every file is limited to 500 MB. `dispose()` when the scope ends; never
  persist its URIs. Offline pictures live in `src/offline/`, not here.
- `pickers.ts`: photos and documents become `ComposerAttachment[]` (HEIC turns into
  JPEG up to 2048 px); `uploadAttachments()` checks sizes first, then streams the
  files; the server renames instead of overwriting.
- `fileUpload.ts`: one file as a streamed `PUT`, sent again after an interruption.
- `foreground.ts`: `watchForeground()` tells whether a request may have been cut
  because the system suspended the app, and waits for its return.
  `inForegroundFor()` is a delay that only counts on screen.
- `rememberedValue.ts`: small per-workspace values (Git repository, terminal) in
  SecureStore.
- `storage.ts`: `NativeSessionStorage` keeps tokens, server URL and organization in
  one SecureStore record, never a password. `clear()` cannot be undone by an older save.
  The record is readable after the first unlock and stays on this device; older
  versions' record (readable only while unlocked) moves to it when read.
- `keychainLock.ts`: iOS starts or prewarms the app in the background on a locked
  phone, where the keychain refuses reads. `readWhenUnlocked()` reads again once
  the app is in the foreground instead of reporting the error.
