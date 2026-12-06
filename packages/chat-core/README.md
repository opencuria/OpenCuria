# @opencuria/chat-core

Framework-neutral chat rules shared by web and mobile. Import modules directly
(`@opencuria/chat-core/<module>`); clients never re-export them
(`test/project/clientBoundaries.test.ts`). No framework or API client imports.

## Orientation

- `ChatTimelineController` owns the transcript lifecycle: request deduplication
  and freshness, busy/idle reconciliation, part details and retention. Transport,
  storage and session data come in through constructor ports; the Vue store
  supplies reactive records, the native adapter immutable snapshots. Adapters
  never implement a second cache policy.
- `optimisticPrompts.ts`: sent and edited prompts show at once and keep their
  bubble (`client_key`, `messageRenderKey`) until the server's copy arrives.
- `voiceInput.ts`, `voiceTranscriptions.ts`, `visualRecording.ts` and
  `visualRecorder.ts`: dictation and recordings with visual references, shared by
  both composers.
- `desktopViewer.ts` and `desktopSurface.ts`: KasmVNC viewer lease, URL and
  reconnect rules per workspace.

## Invariants

- A request context identifies navigation and auth ownership; `clear`, `forget`
  and invalidation revoke outstanding requests.
- Published native snapshots are never mutated; eviction writes a new transcript.
- Rows a prompt edit replaced never return from snapshots or late events
  (`isDiscarded`); a rejected edit restores them.
- With `tailLimit`, held messages must match the server's `older_count`;
  otherwise the controller reloads everything.
- Recordings stay in client storage until their text was delivered or the user
  discarded them.
