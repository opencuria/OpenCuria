import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type RefObject,
} from "react";
import { AppState } from "react-native";
import {
  chatInputCacheKey,
  type ChatInputScope,
} from "@opencuria/chat-core/chatInputCache";
import type { VoiceClipEntry } from "@opencuria/chat-core/voiceTranscriptions";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  ComposerVoice,
  ComposerVoiceNotice,
  ComposerVoiceReceiver,
} from "./composerVoice";
import {
  heldVoiceQueue,
  sharedVoiceQueue,
  subscribeVoiceQueues,
  type SharedVoiceQueue,
  type VoiceQueueClient,
  type VoiceQueuePort,
} from "./voiceQueue";
import {
  activeRecording,
  startRecording,
  useActiveRecording,
} from "./voiceRecording";

type DraftUpdate = (current: string) => string;

/** The client calls dictation makes. */
export interface DictationClient extends VoiceQueueClient {
  voice: Pick<
    OpenCuriaClient["voice"],
    "config" | "transcribe" | "saveRecording"
  >;
}

export interface VoiceDictationOptions {
  client: DictationClient | null;
  /** `appScope` of the signed-in account; null keeps dictation off. */
  account: string | null;
  /** The session cannot reach OpenCuria. */
  offline: boolean;
  /** The chat on screen; dictation needs its workspace. */
  scope: ChatInputScope | null;
  /** Change a chat's saved draft; resolves once it is on the device. */
  editDraft: (scope: ChatInputScope, update: DraftUpdate) => Promise<void>;
  /** Save drafts edited on screen now. */
  flushDrafts: () => Promise<void>;
  /** Open the settings page that sets up voice input. */
  onOpenSettings?: (() => void) | undefined;
  /** Keep an open app's sounds playing (the companion over an app). */
  mixWithOthers?: boolean | undefined;
}

/** Dictation for the composer, and recordings started elsewhere. */
export interface VoiceDictation extends ComposerVoice {
  /** Start recording for the chat on screen; true once it records. */
  record: () => Promise<boolean>;
}

const NO_ENTRIES: readonly VoiceClipEntry<ChatInputScope>[] = [];
const noSubscription = () => () => undefined;
const noEntries = () => NO_ENTRIES;
const NO_LEVELS: readonly number[] = [];

/** What the latest render saw, for callbacks that run later. */
interface LatestDictation {
  options: VoiceDictationOptions;
  scopeKey: string | null;
  shared: SharedVoiceQueue | null;
}

type Latest = RefObject<LatestDictation>;
type Notify = (notice: ComposerVoiceNotice | null) => void;
type Receiver = RefObject<{ receive: ComposerVoiceReceiver } | null>;

/** The notice of the chat on screen; another chat starts without one. */
function useNotice(
  scopeKey: string | null,
): [ComposerVoiceNotice | null, Notify] {
  const [shown, setShown] = useState<{
    key: string | null;
    notice: ComposerVoiceNotice | null;
  }>({ key: scopeKey, notice: null });
  if (shown.key !== scopeKey) setShown({ key: scopeKey, notice: null });
  const notify = useCallback<Notify>((notice) => {
    setShown((current) => ({ key: current.key, notice }));
  }, []);
  return [shown.key === scopeKey ? shown.notice : null, notify];
}

/** This root as the shared queue sees it. */
function useQueuePort(
  latest: Latest,
  receiver: Receiver,
  notify: Notify,
): VoiceQueuePort {
  return useMemo<VoiceQueuePort>(
    () => ({
      client: () => latest.current.options.client,
      shownKey: () => latest.current.scopeKey,
      receiver: () => receiver.current?.receive ?? null,
      editDraft: (target, update) =>
        latest.current.options.editDraft(target, update),
      flushDrafts: () => latest.current.options.flushDrafts(),
      notify,
    }),
    [latest, receiver, notify],
  );
}

/**
 * One queue per account for every React root, so each recording is
 * transcribed and delivered once, to whichever root shows its chat.
 */
function useSharedQueue(
  account: string | null,
  port: VoiceQueuePort,
  offline: boolean,
): SharedVoiceQueue | null {
  const held = useCallback(
    () => (account ? heldVoiceQueue(account, port) : null),
    [account, port],
  );
  const shared = useSyncExternalStore(subscribeVoiceQueues, held, held);
  useEffect(
    () => (account ? sharedVoiceQueue(account).acquire(port) : undefined),
    [account, port],
  );
  useEffect(() => {
    shared?.connectivity.setServerReachable(!offline);
  }, [shared, offline]);
  return shared;
}

/**
 * Another chat or the background finishes a recording, so nothing is lost;
 * a recording never outlives the root that started it.
 */
function useRecordingLifecycle(owner: symbol, scopeKey: string | null): void {
  useEffect(() => {
    const current = activeRecording();
    if (current?.owner === owner && current.key !== scopeKey)
      void current.finish(false);
  }, [owner, scopeKey]);
  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "background") void activeRecording()?.finish(false);
    });
    return () => {
      subscription.remove();
    };
  }, []);
  useEffect(
    () => () => {
      const current = activeRecording();
      if (current?.owner === owner) current.cancel();
    },
    [owner],
  );
}

/** The composer on screen registers itself to take transcripts. */
function useReceiver(): [Receiver, ComposerVoice["receive"]] {
  const receiver = useRef<{ receive: ComposerVoiceReceiver } | null>(null);
  const receive = useCallback((receive: ComposerVoiceReceiver) => {
    const entry = { receive };
    receiver.current = entry;
    return () => {
      if (receiver.current === entry) receiver.current = null;
    };
  }, []);
  return [receiver, receive];
}

/** Recording and clip controls; they act on the chat on screen. */
function useDictationActions(latest: Latest, owner: symbol, notify: Notify) {
  const record = useCallback(async () => {
    const { options, shared } = latest.current;
    const target = options.scope;
    if (!target || !shared) return false;
    notify(null);
    const started = await startRecording({
      owner,
      scope: target,
      shared,
      client: options.client,
      notify,
      onOpenSettings: options.onOpenSettings,
      mixWithOthers: options.mixWithOthers,
    });
    return Boolean(started);
  }, [latest, owner, notify]);
  /** The running recording if it belongs to the chat on screen. */
  const own = useCallback(() => {
    const current = activeRecording();
    return current?.key === latest.current.scopeKey ? current : null;
  }, [latest]);
  return useMemo(
    () => ({
      record,
      start: () => void record(),
      cancel: () => {
        own()?.cancel();
      },
      // Only sent while its chat is still on screen.
      finish: (send: boolean) => void own()?.finish(send),
      retry: (id: string) => {
        latest.current.shared?.queue.retry(id);
      },
      discard: (id: string) => void latest.current.shared?.queue.discard(id),
      dismissNotice: () => {
        notify(null);
      },
    }),
    [latest, notify, own, record],
  );
}

/** The waiting recordings of the chat on screen. */
function useChatClips(
  shared: SharedVoiceQueue | null,
  scopeKey: string | null,
): ComposerVoice["clips"] {
  const queue = shared?.queue ?? null;
  const entries = useSyncExternalStore(
    queue?.subscribe ?? noSubscription,
    queue?.getSnapshot ?? noEntries,
    queue?.getSnapshot ?? noEntries,
  );
  return useMemo(
    () =>
      entries
        .filter((entry) => chatInputCacheKey(entry.clip.target) === scopeKey)
        .map((entry) => ({
          id: entry.clip.id,
          durationMs: entry.clip.durationMs,
          status: entry.status,
        })),
    [entries, scopeKey],
  );
}

/**
 * The running recording if it records the chat on screen. The bar reads time
 * and levels from the meter itself, so the chat around it does not render ten
 * times a second.
 */
function useShownRecording(
  scopeKey: string | null,
): ComposerVoice["recording"] {
  const recording = useActiveRecording();
  const mine = recording?.key === scopeKey ? recording : null;
  const current = mine ? activeRecording() : null;
  return useMemo(
    () =>
      mine && current
        ? {
            phase: mine.phase,
            elapsedMs: 0,
            levels: NO_LEVELS,
            meter: current.meter,
          }
        : null,
    [current, mine],
  );
}

/**
 * Dictation for the composer, as in the webapp. Recordings are saved on the
 * device before anything is sent and wait there through lost connections and
 * restarts; their text goes to the draft of the chat they were recorded in.
 * While one runs, images, files and an open app the user shows join it
 * (`voiceRecording.ts`). Leaving the chat or the app finishes a recording
 * instead of losing it. Every root (OpenCuria, the app companion) shares one
 * queue per account and the one running recording.
 */
export function useVoiceDictation(
  options: VoiceDictationOptions,
): VoiceDictation | undefined {
  const { account, offline, scope } = options;
  const scopeKey = scope ? chatInputCacheKey(scope) : null;
  const latest = useRef<LatestDictation>({ options, scopeKey, shared: null });
  const [notice, notify] = useNotice(scopeKey);
  const [receiver, receive] = useReceiver();
  const port = useQueuePort(latest, receiver, notify);
  const shared = useSharedQueue(account, port, offline);
  useLayoutEffect(() => {
    latest.current = { options, scopeKey, shared };
  });
  const [owner] = useState(() => Symbol("voice"));
  useRecordingLifecycle(owner, scopeKey);
  const actions = useDictationActions(latest, owner, notify);
  const clips = useChatClips(shared, scopeKey);
  const recording = useShownRecording(scopeKey);
  return useMemo(
    () =>
      scopeKey && shared
        ? { ...actions, recording, clips, notice, receive }
        : undefined,
    [actions, clips, notice, receive, recording, scopeKey, shared],
  );
}
