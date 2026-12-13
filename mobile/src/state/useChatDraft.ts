import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import { AppState } from "react-native";
import {
  chatInputCacheKey,
  createChatInputCache,
  type ChatInputCache,
  type ChatInputScope,
} from "@opencuria/chat-core/chatInputCache";
import {
  chatDraftStore,
  retainChatDraftStore,
  type ChatDraftStore,
  type DraftAccount,
} from "./chatDrafts";

type DraftUpdate = string | ((current: string) => string);
/** Whether the draft goes along with a change from one chat to another. */
export type DraftFollowRule = (
  from: ChatInputScope,
  to: ChatInputScope,
) => boolean;

/** The chat whose draft is on screen and the text shown. */
interface ShownDraft {
  key: string | null;
  scope: ChatInputScope | null;
  text: string;
}

/**
 * Keeps the draft on screen in step with the device's saved drafts: they
 * load after the first render, other roots edit them, and leaving the
 * foreground saves pending edits.
 */
function useDraftStoreSync({
  account,
  store,
  shown,
  latest,
  show,
}: {
  account: DraftAccount | null;
  store: ChatDraftStore;
  shown: RefObject<ShownDraft>;
  latest: RefObject<{ cache: ChatInputCache }>;
  show: (text: string) => void;
}): void {
  useEffect(() => {
    let alive = true;
    const release = retainChatDraftStore(account, store);
    // Drafts saved on the device arrive after the first render; typing wins.
    void store.ready.then(() => {
      const { scope: current, text } = shown.current;
      const saved =
        alive && current && !text && latest.current.cache.load(current);
      if (saved) show(saved);
    });
    const background = AppState.addEventListener("change", (state) => {
      if (state !== "active") void store.flush();
    });
    // Another root (the app companion or OpenCuria) edited the draft on screen.
    const unsubscribe = store.subscribe((changed) => {
      const { key: current, scope: shownScope, text } = shown.current;
      if (!alive || !shownScope || changed !== current) return;
      const next = latest.current.cache.load(shownScope);
      if (next !== text) show(next);
    });
    return () => {
      alive = false;
      background.remove();
      unsubscribe();
      release();
    };
  }, [account, store, show, shown, latest]);
}

/**
 * The composer draft of the chat on screen (`scope`), as in the webapp: each
 * chat, each workspace's new chat and each engine keeps its own draft, which
 * comes back when that chat shows again. Without a scope nothing is saved.
 */
export function useChatDraft(
  account: DraftAccount | null,
  scope: ChatInputScope | null,
): {
  draft: string;
  /** An edit of the draft on screen; it is saved for its chat. */
  setDraft: (update: DraftUpdate) => void;
  /**
   * The draft on screen moves to the next chat if `rule` allows it, instead
   * of showing that chat's own draft. Returns a function that withdraws the
   * rule; `null` withdraws any rule.
   */
  followNext: (rule: DraftFollowRule | null) => () => void;
  /**
   * Change the draft of any chat, on screen or not, e.g. when dictation for
   * it finishes later. Resolves once the drafts are saved on the device.
   */
  editDraft: (
    scope: ChatInputScope,
    update: (current: string) => string,
  ) => Promise<void>;
  /** Save edits now instead of after the typing pause. */
  flush: () => Promise<void>;
} {
  // Shared by every root of the account, so both see each other's edits.
  const store = useMemo(() => chatDraftStore(account), [account]);
  const cache = useMemo(() => createChatInputCache(() => store), [store]);
  const key = scope ? chatInputCacheKey(scope) : null;
  const [draft, setShownDraft] = useState(() =>
    scope ? cache.load(scope) : "",
  );
  // The chat whose draft is on screen; it changes with the layout effect.
  const shown = useRef<ShownDraft>({ key, scope, text: draft });
  const latest = useRef({ cache, store, scope });
  useLayoutEffect(() => {
    latest.current = { cache, store, scope };
  });
  const followRule = useRef<DraftFollowRule | null>(null);

  const show = useCallback((text: string) => {
    shown.current.text = text;
    setShownDraft(text);
  }, []);

  // `key` identifies the chat; its scope object is new on every render.
  useLayoutEffect(() => {
    const previous = shown.current;
    if (previous.key === key) return;
    const next = latest.current.scope;
    const rule = followRule.current;
    followRule.current = null;
    shown.current = { key, scope: next, text: previous.text };
    if (previous.scope && next && rule?.(previous.scope, next)) {
      cache.move(previous.scope, next, previous.text);
      return;
    }
    show(next ? cache.load(next) : "");
  }, [key, cache, show]);

  useDraftStoreSync({ account, store, shown, latest, show });

  const setDraft = useCallback(
    (update: DraftUpdate) => {
      const { scope: current, text } = shown.current;
      const next = typeof update === "function" ? update(text) : update;
      if (next === text) return;
      show(next);
      if (current) latest.current.cache.save(current, next);
    },
    [show],
  );

  const flush = useCallback(() => latest.current.store.flush(), []);

  const editDraft = useCallback(
    async (target: ChatInputScope, update: (current: string) => string) => {
      const current = latest.current.store;
      // Before the saved drafts are loaded, an edit would hide them.
      await current.ready;
      if (current !== latest.current.store) return;
      if (shown.current.key === chatInputCacheKey(target)) setDraft(update);
      else
        latest.current.cache.save(
          target,
          update(latest.current.cache.load(target)),
        );
      await current.flush();
    },
    [setDraft],
  );

  const followNext = useCallback((rule: DraftFollowRule | null) => {
    followRule.current = rule;
    return () => {
      if (rule && followRule.current === rule) followRule.current = null;
    };
  }, []);

  return { draft, setDraft, followNext, editDraft, flush };
}
