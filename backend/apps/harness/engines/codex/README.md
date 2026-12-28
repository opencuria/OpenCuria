# Codex engine internals

Runs the pinned **0.179.0** standalone Codex app-server inside the workspace over
private stdio and adapts its experimental internal API to OpenCuria's harness
contracts. Setup and tests: [backend README](../../../../README.md#tests).

| Module | Responsibility |
| --- | --- |
| `catalog.py`, `models.json` | Pinned ChatGPT capabilities and model routing; OpenRouter uses the shared provider catalog. |
| `auth.py` | Resolves the provider account through organization/user ACLs; secrets never become public state. |
| `configuration.py` | Startup/thread overrides and provider wire mapping. |
| `protocol.py` | Bounded JSON-RPC stdio, request deadlines, server requests, transport failure. |
| `engine.py`, `engine_base.py` | Thread/turn loop, owner lifecycle, streaming, cancellation, checkpoints. |
| `steers.py` | Delivers messages sent during a turn and knows which ones the model has read. |
| `safe_point.py`, `hold.py`, `activity.py` | Bring a turn to rest: what runs in it, and hooks in front of its next step. |
| `handover.py`, `departure.py`, `carry.py`, `continuation.py` | Take a turn that rests out of its worker, what travels with it, and the note to the model of the next worker. |
| `tools.py` | OpenCuria extension tools, dispatched through shared permissions. |
| `events.py` | Native tool projection, attachments and child timelines. |
| `media.py` | Image hydration and isolated, bounded PDF text extraction (`pypdf`). |
| `session_store.py`, `state_io.py` | Encrypted, owner-fenced checkpoints and guest snapshot/restore. |

Shared plumbing lives in `engines/external_runtime.py` (auth, refresh, state) and
`engines/runs.py` (run ownership and recovery). The runner only provisions
and transports; it makes no model, prompt, tool or permission decisions.

## Invariants

- Engine and provider are fixed per chat. Model IDs are `chatgpt/<id>` or
  `openrouter/<vendor>/<model>`.
- Only the caller's own personal account reaches the workspace; org-shared accounts
  serve the native engine only (`provider_accounts/service.py`).
- No refresh token reaches the workspace. ChatGPT tokens are refreshed centrally
  (`provider_accounts/chatgpt_credentials.py`) and passed over stdio; the OpenRouter key goes
  only into the runner's private stdin environment preamble.
- Checkpoint writes require the exact session, run, owner token and thread. Dirty,
  missing or mismatched state never falls back to an older checkpoint.
- Clear `codex_dirty` only after terminal state, confirmed process-tree closure and
  a persisted checkpoint, or when Codex refused to begin the turn.
- A turn leaves its worker only while nothing runs. `turn/interrupt` does not wait for
  a command that is about to begin and never reports the one it cuts off, so a hold
  (Codex's own `PreModelRequest` and `PreToolUse` hooks, installed only for this)
  first keeps new steps from beginning. Commands in the background and working
  subagents live in the app-server process: such a turn ends in its worker, and so
  does one whose thread is too large for a checkpoint or cannot be read.
- Before the interrupt the session forgets its thread and the checkpoint binds it
  again. A worker that dies in between leaves a session that starts a new thread with
  the chat's history, never one that refuses to run.
- The next worker resumes the thread with a note in `additionalContext`, which no
  chat, history or title shows. It lists the calls to make again and those that were
  carried out, because Codex records both as aborted. It speaks only for the calls
  since the last such note: that one stays in the thread as long as the calls it
  explains, and compaction drops both.
- A thread keeps the dynamic tools it started with; tools of plugins enabled
  later arrive with the next chat, removed ones answer with an error. Role, depth
  and policy are checked on every dispatch.
- Codex's native question tool is replaced by OpenCuria's; no duplicate file/shell
  tools are advertised. Codex runs subagents natively.
- The todo list is Codex's own plan (`update_plan`, off by default upstream): each
  `turn/plan/updated` of the main thread replaces the chat's stored list, plans of
  subagents are ignored. Threads that started with OpenCuria's `todowrite` keep it
  with `update_plan` off, so a chat never has both.
- Steering sends `turn/steer` before acknowledging delivery; uncertain transport
  fails the run instead of replaying an upstream action.
- Timeline edits come from `fileChange` items only; `turn/diff/updated` is a
  cumulative snapshot and never creates rows.

Licensing: [third-party notices](../../../../../THIRD_PARTY_NOTICES.md#openai-codex).
