# Settings

A page sheet with a native navigation stack that covers every setting of the
webapp. `SettingsScreen` owns the page path and routes (`routes.ts`, `"<page>"` or
`"<page>:<argument>"`; each group in `pages/<group>/index.tsx` resolves its own).

## Writing a page

- A page renders `<SettingsPage … />` with `NativeFormSection[]`; pages never draw
  their own chrome. Add a row kind to `ui/NativeForm.types.ts`, both platform
  renderings in `ui/nativeForm/` and `test/native-ui/` instead of custom views.
- Navigate with `useSettingsNavigation()`; read data with `useResource(resources,
  key, loader)` and share the key between a list and its detail (`resource.set` after
  a save). Autosaved settings use `useAutosave`; forms with secrets save with a
  primary action.
- States come from `ui/formStates.ts` and `sections.ts`: `loadFailure(...)` for a page
  with nothing to show (`MissingItemPage` for a detail page), `errorRows` next to
  content, and a list's empty state repeats its primary action. Confirm destructive
  actions in their own last section. Report results with `feedback.ts`.
- One-time secrets live only in the resource store of this opening (`pages/TextPage`).
- MCP OAuth finishes in the browser (the server binds that flow to a browser
  session); `useForegroundReload` reloads afterwards.

## Invariants

- Members never see settings only admins may change: no links, no read-only copies,
  no admin hints. List such pages in `ADMIN_PAGES` (`routes.ts`) and hide their links
  when `useSettings().isAdmin` is false; the server enforces every rule again.
  The installation's own page (`InstancePage`, `INSTANCE_PAGES`) is for instance
  admins, whatever their role in the organization.
- Instance runners (no organization) belong to instance admins: runner and build
  actions follow `@opencuria/chat-core/runnerAccess`, not `isAdmin` alone; others
  see a runner's status and load only.
- What a runner's or the server's update looks like is worded in
  `@opencuria/chat-core/runnerUpdate`; `runner:update_changed` and the server's return
  reload it (`useLiveRunners`, `InstancePage`).
- Workspace names are private to their owners: show image usage as counts and other
  users' workspaces by owner.
- Rules shared with the webapp live in `@opencuria/chat-core`; pages only arrange
  them as rows. Test pages with `renderSettingsPage` and `mockClient`
  (`testUtils.tsx`).
