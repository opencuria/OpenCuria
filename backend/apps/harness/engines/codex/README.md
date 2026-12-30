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
| `engine.py`, `engine_base.py` | Thread/turn loop, owner lifecycle, streaming, cancellation. |
| `errors.py`, `rate_limits.py` | Why a turn failed, in words for the chat, and when a reached limit resets. |
| `steers.py` | Delivers messages sent during a turn and knows which ones the model has read. |
| `safe_point.py`, `hold.py`, `activity.py` | Bring a turn to rest: what runs in it, and hooks in front of its next step. |
| `handover.py`, `departure.py`, `carry.py`, `continuation.py` | Take a turn that rests out of its worker, what travels with it, and what the model is told when work goes on. |
| `tools.py` | OpenCuria extension tools, dispatched through shared permissions. |
| `events.py` | Native tool projection, attachments and child timelines. |
| `media.py` | Image hydration and isolated, bounded PDF text extraction (`pypdf`). |
| `home.py`, `skills.py` | The thread's folder in the workspace, and the selected skills in it. |

Which session a chat goes on with is decided in `engines/shared/`, the same for Codex
and Claude Code: `session.py` (go on, begin anew, a turn that broke off),
`session_files.py` (where the records lie) and `retelling.py` (what the model is told
that it does not know). Shared plumbing lives in `engines/external_runtime.py` (auth,
refresh) and `engines/runs.py` (run ownership and recovery). The runner only provisions
and transports; it makes no model, prompt, tool or permission decisions.

## Invariants

- Engine and provider are fixed per chat. Model IDs are `chatgpt/<id>` or
  `openrouter/<vendor>/<model>`.
- Only the caller's own personal account reaches the workspace; org-shared accounts
  serve the native engine only (`provider_accounts/service.py`).
- No refresh token reaches the workspace. ChatGPT tokens are refreshed centrally
  (`provider_accounts/chatgpt_credentials.py`) and passed over stdio; the OpenRouter key goes
  only into the runner's private stdin environment preamble.
- The rollout Codex writes in the workspace is the only record of a thread. It lies in
  the chat's folder, `/workspace/.opencuria/harness/codex/<chat>`, is copied nowhere and
  may grow without a limit; the folder goes with the chat (`sessions/engine_folders.py`).
- The chat stores the thread's id and whether a turn is `open` in it. Only the run that
  owns the chat writes both. `open` is cleared after the turn's end was seen and the
  process tree has ended, or when Codex refused to begin the turn. A turn that stays
  open broke off: the next message goes on in the same thread and tells the model so.
- A thread whose rollout is gone (the workspace was reset) or that Codex refuses is
  replaced by a new one that is told of the chat's history.
- Two app-servers never work in one chat. A run stores its lease before it touches the
  managed home, and the next run is admitted only after the runner confirmed that
  everything in the last one's lease has ended (`engines/runs.py`).
- A turn leaves its worker only while nothing runs. `turn/interrupt` does not wait for
  a command that is about to begin and never reports the one it cuts off, so a hold
  (Codex's own `PreModelRequest` and `PreToolUse` hooks, installed only for this)
  first keeps new steps from beginning. Commands in the background and working
  subagents live in the app-server process: such a turn ends in its worker, and so
  does one whose rollout cannot be read.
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
- The chat shows only the fixed texts of `errors.py`; Codex's own words may carry
  secrets and go redacted to the log. When a limit resets comes from
  `account/rateLimits`, never from a text, and stays unknown rather than guessed.
- Timeline edits come from `fileChange` items only; `turn/diff/updated` is a
  cumulative snapshot and never creates rows.

Licensing: [third-party notices](../../../../../THIRD_PARTY_NOTICES.md#openai-codex).
