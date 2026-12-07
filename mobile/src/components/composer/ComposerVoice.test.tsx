import { ActivityIndicator, Alert, type AlertButton } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import type { VoiceClipStatus } from "@opencuria/chat-core/voiceTranscriptions";
import type {
  ComposerVoiceClip,
  ComposerVoiceMeter,
  ComposerVoiceRecording,
} from "../../voice/composerVoice";
import { statusColor } from "../../ui/statusColors";
import { ThemeProvider, getTheme } from "../../ui/theme";
import {
  RecordingLight,
  VoiceClipRows,
  VoiceRecordingBar,
  VoiceWaveform,
} from "./ComposerVoice";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const light = getTheme("light");

function renderBar(recording: ComposerVoiceRecording) {
  const onCancel = jest.fn();
  const onFinish = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <VoiceRecordingBar
        recording={recording}
        onCancel={onCancel}
        onFinish={onFinish}
      />
    </ThemeProvider>,
  );
  return { onCancel, onFinish };
}

const button = (name: string) => screen.getByRole("button", { name });

describe("VoiceRecordingBar", () => {
  it("records with its time, stops for editing or sends, or discards", () => {
    const { onCancel, onFinish } = renderBar({
      phase: "recording",
      elapsedMs: 72_500,
      levels: [0.5],
    });
    expect(screen.getByTestId("voice-elapsed")).toHaveTextContent("1:12");
    expect(screen.getByLabelText("Recording, 1:12")).toBeTruthy();
    fireEvent.press(button("Stop and edit"));
    expect(onFinish).toHaveBeenLastCalledWith(false);
    fireEvent.press(button("Stop and send"));
    expect(onFinish).toHaveBeenLastCalledWith(true);
    fireEvent.press(button("Discard recording"));
    expect(onCancel).toHaveBeenCalled();
  });

  it("waits for the microphone before it can stop", () => {
    const { onFinish, onCancel } = renderBar({
      phase: "starting",
      elapsedMs: 0,
      levels: [],
    });
    expect(screen.getByLabelText("Starting microphone")).toBeTruthy();
    expect(button("Stop and send")).toBeDisabled();
    fireEvent.press(button("Stop and edit"));
    expect(onFinish).not.toHaveBeenCalled();
    // A recording that has not started can still be discarded.
    fireEvent.press(button("Discard recording"));
    expect(onCancel).toHaveBeenCalled();
  });

  it("saves the recording without further actions", () => {
    const { onCancel } = renderBar({
      phase: "finishing",
      elapsedMs: 3_000,
      levels: [],
    });
    expect(screen.getByLabelText("Saving recording")).toBeTruthy();
    expect(screen.UNSAFE_getAllByType(ActivityIndicator)).toHaveLength(1);
    fireEvent.press(button("Discard recording"));
    expect(onCancel).not.toHaveBeenCalled();
    expect(button("Stop and send")).toBeDisabled();
  });

  it("follows a live meter instead of the recording's own numbers", () => {
    let snapshot = { elapsedMs: 1_000, levels: [0.2] as readonly number[] };
    const listeners = new Set<() => void>();
    const meter: ComposerVoiceMeter = {
      subscribe: (listener) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
      getSnapshot: () => snapshot,
    };
    renderBar({ phase: "recording", elapsedMs: 99_000, levels: [], meter });
    expect(screen.getByTestId("voice-elapsed")).toHaveTextContent("0:01");

    act(() => {
      snapshot = { elapsedMs: 5_400, levels: [0.4] };
      listeners.forEach((listener) => {
        listener();
      });
    });
    expect(screen.getByTestId("voice-elapsed")).toHaveTextContent("0:05");
    expect(screen.getByLabelText("Recording, 0:05")).toBeTruthy();
  });
});

describe("VoiceWaveform", () => {
  it("fills its width with bars, the newest level at the trailing edge", () => {
    render(<VoiceWaveform levels={[0, 0.5, 1, 2]} color="red" />);
    // Hidden from assistive technologies: the time is spoken instead.
    const waveform = screen.getByTestId("voice-waveform", {
      includeHiddenElements: true,
    });
    // The host view of each bar, beneath its React Native component.
    const bars = () =>
      waveform.children
        .flatMap((bar) => (typeof bar === "string" ? [] : bar.children))
        .flatMap((bar) => (typeof bar === "string" ? [] : [bar]));
    expect(bars()).toHaveLength(1);
    // Bars of 3 points with 3-point gaps: 27.6 points round to 28, which
    // hold 6 bars (the last one clipped).
    fireEvent(waveform, "layout", {
      nativeEvent: { layout: { x: 0, y: 0, width: 27.6, height: 28 } },
    });
    expect(bars()).toHaveLength(6);
    // Levels above 1 are capped; missing ones are silent.
    [24, 24, 14, 3, 3, 3].forEach((height, index) => {
      expect(bars()[index]).toHaveStyle({ height, backgroundColor: "red" });
    });
  });
});

describe("RecordingLight", () => {
  it("is red while recording and quiet otherwise", () => {
    const { rerender } = render(
      <ThemeProvider initialMode="light">
        <RecordingLight active />
      </ThemeProvider>,
    );
    expect(screen.root).toHaveStyle({
      backgroundColor: statusColor("critical", light),
    });
    rerender(
      <ThemeProvider initialMode="light">
        <RecordingLight active={false} />
      </ThemeProvider>,
    );
    expect(screen.root).toHaveStyle({
      backgroundColor: light.subtleText,
      opacity: 1,
    });
  });
});

describe("VoiceClipRows", () => {
  const failure = (kind: "offline" | "rejected", message: string) => ({
    kind,
    message,
  });
  const clip = (id: string, status: VoiceClipStatus): ComposerVoiceClip => ({
    id,
    durationMs: 12_000,
    status,
  });

  function renderClips(clips: ComposerVoiceClip[]) {
    const onRetry = jest.fn();
    const onDiscard = jest.fn();
    render(
      <ThemeProvider initialMode="light">
        <VoiceClipRows clips={clips} onRetry={onRetry} onDiscard={onDiscard} />
      </ThemeProvider>,
    );
    return { onRetry, onDiscard };
  }

  it("says what happens to each recording", () => {
    renderClips([
      clip("a", { kind: "queued" }),
      clip("b", { kind: "transcribing" }),
      clip("c", {
        kind: "waiting",
        failure: failure("offline", "No connection"),
        retryAt: null,
      }),
      clip("d", {
        kind: "waiting",
        failure: { kind: "timeout", message: "Slow" },
        retryAt: 5,
      }),
      clip("e", { kind: "failed", failure: failure("rejected", "Too short") }),
    ]);
    const status = (id: string) =>
      screen.getByTestId(`voice-clip-status-${id}`);
    expect(status("a")).toHaveTextContent("Transcribing…");
    expect(status("b")).toHaveTextContent("Transcribing…");
    expect(status("c")).toHaveTextContent("Saved. Transcribes when online.");
    expect(status("d")).toHaveTextContent("Saved. Trying again shortly…");
    expect(status("e")).toHaveTextContent("Too short");
    expect(status("e")).toHaveStyle({ color: light.danger });
    expect(status("a")).toHaveStyle({ color: light.mutedText });
    expect(
      screen.getByLabelText("Voice recording, 0:12. Too short"),
    ).toBeTruthy();
    // Working clips show a spinner and cannot be retried.
    expect(screen.UNSAFE_getAllByType(ActivityIndicator)).toHaveLength(2);
    expect(screen.queryByTestId("voice-clip-retry-a")).toBeNull();
    expect(screen.queryByTestId("voice-clip-retry-b")).toBeNull();
  });

  it("retries a waiting or failed recording", () => {
    const { onRetry } = renderClips([
      clip("c", {
        kind: "waiting",
        failure: failure("offline", "No connection"),
        retryAt: null,
      }),
      clip("e", { kind: "failed", failure: failure("rejected", "Too short") }),
    ]);
    fireEvent.press(screen.getByTestId("voice-clip-retry-c"));
    fireEvent.press(screen.getByTestId("voice-clip-retry-e"));
    expect(onRetry.mock.calls).toEqual([["c"], ["e"]]);
  });

  it("discards a recording only after the user confirms", () => {
    const alert = jest.spyOn(Alert, "alert").mockImplementation(jest.fn());
    try {
      const { onDiscard } = renderClips([clip("a", { kind: "queued" })]);
      fireEvent.press(screen.getByTestId("voice-clip-discard-a"));
      expect(onDiscard).not.toHaveBeenCalled();
      const [title, message, buttons] = alert.mock.calls[0] ?? [];
      expect(title).toBe("Discard recording?");
      expect(message).toBe("Its text has not reached your message yet.");
      const byText = (text: string): AlertButton | undefined =>
        buttons?.find((entry) => entry.text === text);
      expect(byText("Keep")?.onPress).toBeUndefined();
      byText("Discard")?.onPress?.();
      expect(onDiscard).toHaveBeenCalledWith("a");
    } finally {
      alert.mockRestore();
    }
  });
});
