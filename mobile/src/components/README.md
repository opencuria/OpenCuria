# Native chat UI

Presentation only. Components use `@opencuria/chat-core` types and helpers; the app
owns navigation, transport, permissions, persistence and settings. Components never
create clients, sockets or services. Copy is English; controls have accessibility
labels and stable `testID`s. Use the `src/ui/` controls instead of drawing custom ones.

- `ChatLayout`: keyboard choreography; the composer dock follows the keyboard.
- `messages/`: the transcript. Work between texts is grouped by the shared
  `harnessActivity` builder; finished turns fold into "Worked for". Part details
  load only on expansion.
- `composer/`: the controlled composer. It clears on send and restores the draft
  when `onSend` rejects; `contextKey` discards late picker, search and send results.
  The field shows file mentions by name while the draft keeps their tokens
  (`composerDisplay`). Its sheet stack follows the shared `composerSheets` order
  (mentions, questions, permissions); only the top sheet is interactive.

## Rules

- `resolveMedia` returns a URI or `{ uri, release }` lease; release it when hidden.
  Its `describe` gives size and blurred preview: embedded media above 5 MB wait for
  a tap (`MediaPlaceholder`), opened media always load.
- Never attach auth headers to external fetches; only credential-free `http(s)` links
  open externally, workspace links go through `onOpenFile`.
- Undefined callbacks hide their actions.
