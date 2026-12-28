import { beforeEach, describe, expect, it, vi } from "vitest";
import { File } from "expo-file-system";
import {
  __directories,
  __files,
} from "../platform/test-mocks/expo-file-system";
import {
  chatInputCacheKey,
  type ChatInputScope,
} from "@opencuria/chat-core/chatInputCache";
import type { VoiceTranscriptText } from "@opencuria/chat-core/voiceTranscriptions";
import type { ComposerVoiceReceiver } from "./composerVoice";
import { buildVoiceTranscript } from "@opencuria/client/types/voice.fixtures";
import { nth } from "../platform/expectations.fixtures";
import type { VisualClipSource } from "./visualClips";
import type { ChatVoiceClip } from "./voiceClipStore";
import {
  heldVoiceQueue,
  sharedVoiceQueue,
  type VoiceQueueClient,
  type VoiceQueuePort,
} from "./voiceQueue";

vi.mock("./voiceConnectivity", () => ({
  AppVoiceConnectivity: class {
    online = () => true;
    watch = () => () => undefined;
    setServerReachable = () => undefined;
    dispose = () => undefined;
  },
}));
const attach = vi.hoisted(() =>
  vi.fn<
    (
      source: VisualClipSource,
      transcript: VoiceTranscriptText,
    ) => Promise<VoiceTranscriptText>
  >(),
);
vi.mock("./visualClips", () => ({ attachVisualClip: attach }));

const ACCOUNT = "https://curia.test/api/v1|org-a|7";
const CHAT: ChatInputScope = {
  workspaceId: "ws-1",
  sessionId: "chat-1",
  harnessId: "native",
};
const OTHER: ChatInputScope = {
  workspaceId: "ws-1",
  sessionId: "chat-2",
  harnessId: "native",
};

function client(text = "Make it green.") {
  return {
    files: { uploadWith: vi.fn<VoiceQueueClient["files"]["uploadWith"]>() },
    voice: {
      transcribe: vi.fn<VoiceQueueClient["voice"]["transcribe"]>(() =>
        Promise.resolve(
          buildVoiceTranscript({
            text,
            segments: [{ start_ms: 0, end_ms: 900, text, raw_text: text }],
          }),
        ),
      ),
      saveRecording: vi.fn<VoiceQueueClient["voice"]["saveRecording"]>(),
    },
  };
}

function port(
  shown: ChatInputScope | null,
  connection: VoiceQueueClient | null,
  receive: ComposerVoiceReceiver | null = null,
) {
  return {
    client: () => connection,
    shownKey: () => (shown ? chatInputCacheKey(shown) : null),
    receiver: () => receive,
    editDraft: vi.fn<VoiceQueuePort["editDraft"]>(() => Promise.resolve()),
    flushDrafts: () => Promise.resolve(),
    notify: vi.fn<VoiceQueuePort["notify"]>(),
  };
}

async function clip(
  id: string,
  extra: Partial<ChatVoiceClip> = {},
): Promise<ChatVoiceClip> {
  const shared = sharedVoiceQueue(ACCOUNT);
  const audio = new File(`file:///cache/${id}.m4a`);
  audio.create({ intermediates: true });
  audio.write("audio");
  const bytes = await shared.files.adopt(id, audio.uri);
  return {
    id,
    workspaceId: "ws-1",
    target: CHAT,
    mimeType: "audio/mp4",
    durationMs: 1500,
    bytes,
    createdAt: new Date().toISOString(),
    ...extra,
  };
}

async function settle(): Promise<void> {
  for (let index = 0; index < 50; index++) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
  for (let index = 0; index < 50; index++) await Promise.resolve();
}

beforeEach(() => {
  __files.clear();
  __directories.clear();
  attach.mockReset();
});

describe("sharedVoiceQueue", () => {
  it("only returns the active queue for its account and holder", () => {
    const main = port(CHAT, null);
    const shared = sharedVoiceQueue(ACCOUNT);
    const release = shared.acquire(main);
    expect(heldVoiceQueue(ACCOUNT, main)).toBe(shared);
    expect(
      heldVoiceQueue("https://curia.test/api/v1|org-b|7", main),
    ).toBeNull();
    expect(heldVoiceQueue(ACCOUNT, port(CHAT, null))).toBeNull();
    release();
    expect(heldVoiceQueue(ACCOUNT, main)).toBeNull();
  });

  it("transcribes once for every root and hands the text to the one showing its chat", async () => {
    const connection = client();
    const receive = vi.fn();
    const main = port(OTHER, connection);
    const companion = port(CHAT, null, receive);
    const shared = sharedVoiceQueue(ACCOUNT);
    expect(sharedVoiceQueue(ACCOUNT)).toBe(shared);
    const releaseMain = shared.acquire(main);
    const releaseCompanion = shared.acquire(companion);
    await shared.queue.add(await clip("clip-1"));
    await settle();
    expect(connection.voice.transcribe).toHaveBeenCalledTimes(1);
    expect(receive).toHaveBeenCalledWith("Make it green.", false, undefined);
    expect(main.editDraft).not.toHaveBeenCalled();
    releaseCompanion();
    releaseMain();
    // The last release ends the queue; the next user gets a new one.
    expect(sharedVoiceQueue(ACCOUNT)).not.toBe(shared);
  });

  it("references an app recording's timeline in the draft of its chat", async () => {
    attach.mockImplementation((_source, transcript) =>
      Promise.resolve({
        ...transcript,
        recording_path: "/workspace/.opencuria/recordings/r/timeline.md",
      }),
    );
    const shared = sharedVoiceQueue(ACCOUNT);
    // No composer shows the chat: the text goes into its saved draft.
    const main = port(OTHER, client("Tap here."));
    const release = shared.acquire(main);
    await shared.queue.add(
      await clip("clip-2", {
        visual: {
          kind: "app",
          recordingId: "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a",
        },
      }),
    );
    await settle();
    expect(attach).toHaveBeenCalledTimes(1);
    expect(main.editDraft).toHaveBeenCalledWith(CHAT, expect.any(Function));
    const update = nth(main.editDraft.mock.calls, 0)[1];
    expect(update("Draft")).toBe(
      "Draft\nTap here.\n\nApp recording (timeline of the transcript with timestamps, taps, screens and app logs): @file:/workspace/.opencuria/recordings/r/timeline.md",
    );
    release();
  });

  it("tells the chat on screen when no speech was recognized", async () => {
    const shared = sharedVoiceQueue(ACCOUNT);
    const companion = port(CHAT, client(" "), vi.fn());
    const release = shared.acquire(companion);
    await shared.queue.add(await clip("clip-3"));
    await settle();
    expect(companion.notify).toHaveBeenCalledWith({
      tone: "neutral",
      message: "No speech was recognized in the recording.",
    });
    expect(companion.editDraft).not.toHaveBeenCalled();
    release();
  });
});
