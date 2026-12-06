import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { ChatInputScope } from "@opencuria/chat-core/chatInputCache";
import type { ChatVoiceClip } from "./voiceClipStore";
import {
  buildVoiceSettings,
  buildVoiceTranscript,
} from "@opencuria/client/types/voice.fixtures";
import {
  useVoiceDictation,
  type VoiceDictation,
  type VoiceDictationOptions,
} from "./useVoiceDictation";
import { nth, present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";

const mockCapture = {
  sample: jest.fn(() => ({ durationMs: 0, decibels: -30, recording: true })),
  stop: jest.fn(() =>
    Promise.resolve({
      uri: "file:///cache/rec.m4a",
      durationMs: 4200,
    }),
  ),
  cancel: jest.fn(() => Promise.resolve()),
  onInterrupted: jest.fn(() => () => undefined),
};
const mockRecorder = {
  requestMicrophone: jest.fn(() => Promise.resolve("granted")),
  startVoiceCapture: jest.fn(() => Promise.resolve(mockCapture)),
};
jest.mock("./voiceRecorder", () => ({
  VOICE_MIME_TYPE: "audio/mp4",
  requestMicrophone: () => mockRecorder.requestMicrophone(),
  startVoiceCapture: () => mockRecorder.startVoiceCapture(),
}));

/** Recordings saved "on the device", shared by every store of the test. */
const mockSaved: { clips: ChatVoiceClip[]; audio: Map<string, number> } = {
  clips: [],
  audio: new Map(),
};
jest.mock("./voiceClipStore", () => ({
  voiceClipFiles: () => ({
    audioUri: (clip: { id: string }) =>
      Promise.resolve(`file:///voice/${clip.id}.m4a`),
    adopt: (id: string) => {
      mockSaved.audio.set(id, 3000);
      return Promise.resolve(3000);
    },
    load: () => Promise.resolve(mockSaved.clips),
    save: (clips: ChatVoiceClip[]) => {
      mockSaved.clips = clips;
      return Promise.resolve();
    },
    remove: (clip: { id: string }) => {
      mockSaved.audio.delete(clip.id);
      return Promise.resolve();
    },
  }),
}));
jest.mock("expo-file-system", () => ({
  File: class {
    mockUri: string;
    constructor(mockUri: string) {
      this.mockUri = mockUri;
    }
    base64() {
      return Promise.resolve(`audio:${this.mockUri}`);
    }
  },
}));
let mockIds = 0;
// Each recording takes an id first, then its saved clip one.
jest.mock("expo-crypto", () => ({
  randomUUID: () => `id-${String(++mockIds)}`,
}));
jest.mock("../platform/haptics", () => ({ lightTapHaptic: jest.fn() }));

const mockNetwork = {
  online: true,
  listeners: new Set<(online: boolean) => void>(),
  set(online: boolean) {
    this.online = online;
    for (const listener of [...this.listeners]) listener(online);
  },
};
jest.mock("./voiceConnectivity", () => ({
  AppVoiceConnectivity: class {
    online() {
      return mockNetwork.online;
    }
    setServerReachable = () => undefined;
    watch(listener: (online: boolean) => void) {
      mockNetwork.listeners.add(listener);
      return () => mockNetwork.listeners.delete(listener);
    }
    dispose = () => undefined;
  },
}));

const chatA: ChatInputScope = { workspaceId: "ws-1", sessionId: "a" };
const chatB: ChatInputScope = { workspaceId: "ws-1", sessionId: "b" };

type DictationClient = NonNullable<VoiceDictationOptions["client"]>;

function client() {
  return {
    files: {
      createUpload: jest.fn<
        ReturnType<DictationClient["files"]["createUpload"]>,
        Parameters<DictationClient["files"]["createUpload"]>
      >(),
    },
    voice: {
      config: jest.fn<
        ReturnType<DictationClient["voice"]["config"]>,
        Parameters<DictationClient["voice"]["config"]>
      >(() => Promise.resolve(buildVoiceSettings())),
      transcribe: jest.fn<
        ReturnType<DictationClient["voice"]["transcribe"]>,
        Parameters<DictationClient["voice"]["transcribe"]>
      >(() =>
        Promise.resolve(
          buildVoiceTranscript({
            text: "Fix the login.",
            timing: "approximate",
          }),
        ),
      ),
      saveRecording: jest.fn<
        ReturnType<DictationClient["voice"]["saveRecording"]>,
        Parameters<DictationClient["voice"]["saveRecording"]>
      >(),
    },
  };
}

function setup(overrides: Partial<VoiceDictationOptions> = {}) {
  const api = client();
  const editDraft = jest.fn<
    Promise<void>,
    Parameters<VoiceDictationOptions["editDraft"]>
  >(() => Promise.resolve());
  const flushDrafts = jest.fn(() => Promise.resolve());
  const onOpenSettings = jest.fn();
  const view = renderHook(
    (props: Partial<VoiceDictationOptions>) =>
      useVoiceDictation({
        client: api,
        account: "server|org|user",
        offline: false,
        scope: chatA,
        editDraft,
        flushDrafts,
        onOpenSettings,
        ...overrides,
        ...props,
      }),
    { initialProps: {} },
  );
  const received: [string, boolean][] = [];
  act(() => {
    dictation(view).receive((text, send) => received.push([text, send]));
  });
  return { view, api, editDraft, flushDrafts, onOpenSettings, received };
}

/** The dictation the hook returns; the test fails while there is none. */
function dictation(view: {
  result: { current: VoiceDictation | undefined };
}): VoiceDictation {
  return present(view.result.current, "dictation");
}

async function record(view: ReturnType<typeof setup>["view"]) {
  await actAsync(() => {
    dictation(view).start();
  });
  await waitFor(() => {
    expect(dictation(view).recording?.phase).toBe("recording");
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockIds = 0;
  mockSaved.clips = [];
  mockSaved.audio.clear();
  mockNetwork.online = true;
  mockNetwork.listeners.clear();
  mockRecorder.requestMicrophone.mockResolvedValue("granted");
});
afterEach(() => {
  jest.useRealTimers();
});

it("records, saves the file and puts the text into the draft on screen", async () => {
  jest.useFakeTimers();
  const { view, api, flushDrafts, received } = setup();
  await record(view);
  mockCapture.sample.mockReturnValue({
    durationMs: 1500,
    decibels: -20,
    recording: true,
  });
  await actAsync(() => {
    jest.advanceTimersByTime(300);
  });
  // The bar reads time and levels from the meter, not the chat's render.
  const meter = present(dictation(view).recording?.meter).getSnapshot();
  expect(meter.elapsedMs).toBe(1500);
  expect(meter.levels.length).toBe(3);

  await actAsync(() => {
    dictation(view).finish(false);
  });
  await waitFor(() => {
    expect(received).toEqual([["Fix the login.", false]]);
  });
  expect(api.voice.transcribe).toHaveBeenCalledWith(
    "ws-1",
    {
      audio_base64: "audio:file:///voice/id-2.m4a",
      mime_type: "audio/mp4",
      duration_ms: 4200,
    },
    expect.anything(),
  );
  expect(flushDrafts).toHaveBeenCalled();
  expect(dictation(view).recording).toBeNull();
  await waitFor(() => {
    expect(dictation(view).clips).toEqual([]);
  });
  expect(mockSaved.clips).toEqual([]);
  expect(mockSaved.audio.size).toBe(0);
});

it("keeps an offline recording and transcribes it once the connection is back", async () => {
  mockNetwork.online = false;
  const { view, api, received } = setup({ offline: true });
  await record(view);
  await actAsync(() => {
    dictation(view).finish(true);
  });
  await waitFor(() => {
    expect(dictation(view).clips[0]?.status).toMatchObject({
      kind: "waiting",
      failure: { kind: "offline" },
    });
  });
  expect(mockSaved.clips.map((clip) => clip.id)).toEqual(["id-2"]);
  expect(api.voice.transcribe).not.toHaveBeenCalled();

  act(() => {
    mockNetwork.set(true);
  });
  // "Stop and send" still sends: its chat is on screen.
  await waitFor(() => {
    expect(received).toEqual([["Fix the login.", true]]);
  });
  await waitFor(() => {
    expect(dictation(view).clips).toEqual([]);
  });
});

it("finishes a recording when its chat is left and gives the text to that chat's draft", async () => {
  const { view, editDraft, received } = setup();
  await record(view);
  view.rerender({ scope: chatB });
  await waitFor(() => {
    expect(editDraft).toHaveBeenCalledTimes(1);
  });
  expect(mockCapture.stop).toHaveBeenCalledTimes(1);
  expect(mockCapture.cancel).not.toHaveBeenCalled();
  expect(received).toEqual([]);
  const [scope, update] = nth(editDraft.mock.calls, 0);
  expect(scope).toEqual(chatA);
  expect(update("Earlier draft")).toBe("Earlier draft\nFix the login.");
});

it("brings recordings saved before a restart back to their chat", async () => {
  mockSaved.clips = [
    {
      id: "saved",
      workspaceId: "ws-1",
      target: chatB,
      mimeType: "audio/mp4",
      durationMs: 2000,
      bytes: 3000,
      createdAt: new Date().toISOString(),
      send: true,
    },
  ];
  mockNetwork.online = false;
  const { view, editDraft } = setup({ scope: chatB });
  await waitFor(() => {
    expect(dictation(view).clips.map((clip) => clip.id)).toEqual(["saved"]);
  });
  view.rerender({ scope: chatA });
  expect(dictation(view).clips).toEqual([]);
  act(() => {
    mockNetwork.set(true);
  });
  // A restored recording never sends; its text waits in the chat's draft.
  await waitFor(() => {
    expect(editDraft).toHaveBeenCalledTimes(1);
  });
});
