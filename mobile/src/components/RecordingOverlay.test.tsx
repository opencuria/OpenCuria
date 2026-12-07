import { act, render } from "@testing-library/react-native";
import type { RecordingSnapshot } from "../voice/voiceRecording";
import { RecordingOverlay, recordingHint } from "./RecordingOverlay";

interface BarProps {
  phase: string;
  meter: unknown;
  mode: string;
  modes: boolean;
  atTop: boolean;
  hint: string | undefined;
  bottomOffset: number | undefined;
  onModeChange: (mode: string) => void;
  onCancel: () => void;
  onFinish: () => void;
  onAtTopChange: (atTop: boolean) => void;
}
const mockBars: BarProps[] = [];
jest.mock("./RecordingBar", () => ({
  RecordingBar: (props: BarProps) => {
    mockBars.push(props);
    return null;
  },
}));
const mockRecording = {
  snapshot: null as RecordingSnapshot | null,
  active: null as { id: string; meter: unknown } | null,
  calls: [] as unknown[][],
};
jest.mock("../voice/voiceRecording", () => ({
  useActiveRecording: () => mockRecording.snapshot,
  activeRecording: () => mockRecording.active,
  setRecordingMode: (mode: string) => mockRecording.calls.push(["mode", mode]),
  cancelRecording: () => mockRecording.calls.push(["cancel"]),
  finishRecording: (send: boolean) =>
    mockRecording.calls.push(["finish", send]),
}));

function recording(surface: RecordingSnapshot["surface"]): RecordingSnapshot {
  return { id: "r1", key: "chat", phase: "recording", mode: "use", surface };
}
const lastBar = () => {
  const bar = mockBars.at(-1);
  if (!bar) throw new Error("No recording bar.");
  return bar;
};

beforeEach(() => {
  mockBars.length = 0;
  mockRecording.calls.length = 0;
  mockRecording.snapshot = null;
  mockRecording.active = null;
});

describe("recordingHint", () => {
  it("explains what a recording can do with what is on top", () => {
    expect(recordingHint(null)).toBeUndefined();
    expect(recordingHint({ kind: "image", pointable: true })).toMatch(
      /^Talk about the picture/,
    );
    expect(recordingHint({ kind: "file", pointable: true })).toMatch(
      /^Scroll and talk/,
    );
    expect(recordingHint({ kind: "app", pointable: true })).toMatch(
      /^Use the app and talk/,
    );
  });
});

describe("RecordingOverlay", () => {
  it("shows nothing while no recording runs", () => {
    render(<RecordingOverlay />);
    expect(mockBars).toHaveLength(0);
  });

  it("floats the running recording's bar with its controls", () => {
    const meter = { elapsedMs: 0 };
    mockRecording.snapshot = recording({ kind: "image", pointable: true });
    mockRecording.active = { id: "r1", meter };
    render(<RecordingOverlay atTop bottomOffset={40} />);
    expect(lastBar()).toMatchObject({
      phase: "recording",
      meter,
      mode: "use",
      modes: true,
      atTop: true,
      bottomOffset: 40,
      hint: recordingHint({ kind: "image", pointable: true }),
    });
    lastBar().onModeChange("point");
    lastBar().onCancel();
    lastBar().onFinish();
    expect(mockRecording.calls).toEqual([
      ["mode", "point"],
      ["cancel"],
      ["finish", false],
    ]);
    act(() => {
      lastBar().onAtTopChange(false);
    });
    expect(lastBar().atTop).toBe(false);
  });

  it("offers Use and Point only for a surface that takes pointers", () => {
    mockRecording.snapshot = recording(null);
    mockRecording.active = { id: "r1", meter: {} };
    render(<RecordingOverlay />);
    expect(lastBar()).toMatchObject({
      modes: false,
      atTop: false,
      hint: undefined,
    });
  });

  it("waits until the recording it shows is the running one", () => {
    mockRecording.snapshot = recording(null);
    mockRecording.active = { id: "r2", meter: {} };
    render(<RecordingOverlay />);
    expect(mockBars).toHaveLength(0);
  });
});
