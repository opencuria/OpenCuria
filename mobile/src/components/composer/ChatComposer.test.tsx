import React from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { ChatComposer } from "./ChatComposer";
import { ThemeProvider } from "../../ui/theme";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";

jest.mock("lucide-react-native", () => {
  const React = require("react");
  const ReactNative = require("react-native");
  const icon = (props: Record<string, unknown>) =>
    React.createElement(ReactNative.View, props);
  return new Proxy({}, { get: () => icon });
});
jest.mock("expo-image", () => {
  const React = require("react");
  const ReactNative = require("react-native");
  return {
    Image: (props: Record<string, unknown>) =>
      React.createElement(ReactNative.Image, props),
  };
});
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

function renderComposer(
  props: Partial<React.ComponentProps<typeof ChatComposer>> = {},
) {
  const {
    draft: initialDraft = "",
    onDraftChange: _providedChange,
    onSend: providedSend,
    ...composerProps
  } = props;
  const onDraftChange = jest.fn();
  const onSend = providedSend ?? jest.fn();
  function ControlledComposer({
    overrides,
  }: {
    overrides: Partial<React.ComponentProps<typeof ChatComposer>>;
  }): React.JSX.Element {
    const { useState } = require("react");
    const [draft, setDraft] = useState(initialDraft);
    return (
      <ThemeProvider>
        <ChatComposer
          {...overrides}
          draft={draft}
          onDraftChange={(value, selection) => {
            onDraftChange(value, selection);
            setDraft(value);
          }}
          onSend={onSend}
        />
      </ThemeProvider>
    );
  }
  const view = render(<ControlledComposer overrides={composerProps} />);
  return {
    ...view,
    onDraftChange,
    onSend,
    rerenderComposer: (
      overrides: Partial<React.ComponentProps<typeof ChatComposer>>,
    ) => {
      view.rerender(<ControlledComposer overrides={overrides} />);
    },
  };
}

/** The text the native field shows: plain runs and mention names. */
function shownText(input: { props: { children?: unknown } }): string {
  const collect = (node: unknown): string => {
    if (typeof node === "string") return node;
    if (Array.isArray(node)) return node.map(collect).join("");
    if (node && typeof node === "object" && "props" in node)
      return collect(
        (node as { props: { children?: unknown } }).props.children,
      );
    return "";
  };
  return collect(input.props.children);
}

describe("ChatComposer", () => {
  it("names a new chat's workspace above the input and changes it from a menu", async () => {
    const onSelect = jest.fn();
    let finishSend: () => void = () => undefined;
    const workspace = {
      name: "Study-Guru",
      actions: [
        { id: "a", title: "Study-Guru", selected: true },
        { id: "b", title: "Docs", subtitle: "Stopped", selected: false },
      ],
      onSelect,
    };
    const { rerenderComposer } = renderComposer({
      workspace,
      onSend: () => new Promise<void>((resolve) => (finishSend = resolve)),
    });
    const picker = screen.getByRole("button", {
      name: "Workspace: Study-Guru",
    });
    expect(picker).toHaveTextContent("Study-Guru");
    fireEvent.press(picker);
    fireEvent.press(screen.getByRole("button", { name: "Docs" }));
    expect(onSelect).toHaveBeenCalledWith("b");

    // A prompt on its way cannot move to another workspace.
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "ship it");
    fireEvent.press(screen.getByTestId("chat-composer-send"));
    fireEvent.press(picker);
    expect(screen.getByRole("button", { name: "Docs" })).toBeDisabled();
    await act(async () => {
      finishSend();
    });

    rerenderComposer({});
    expect(screen.queryByTestId("chat-composer-workspace")).toBeNull();
  });

  it("keeps writing possible but sending and attaching closed when it cannot send", () => {
    const { onSend } = renderComposer({ canSend: false });
    const input = screen.getByTestId("chat-composer-input");
    expect(input.props.editable).toBe(true);
    fireEvent.changeText(input, "Draft for later");
    expect(screen.getByTestId("chat-composer-send")).toBeDisabled();
    fireEvent.press(screen.getByTestId("chat-composer-send"));
    expect(onSend).not.toHaveBeenCalled();
  });

  it("keeps the draft but waits for a model before sending a new chat", () => {
    const { onSend } = renderComposer({ missingModel: true });
    fireEvent.changeText(
      screen.getByTestId("chat-composer-input"),
      "First prompt",
    );
    const send = screen.getByTestId("chat-composer-send");
    expect(send).toBeDisabled();
    expect(send.props.accessibilityHint).toBe("Choose a model first");
    fireEvent.press(send);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("sends an attachment without requiring a text draft", async () => {
    const attachment = {
      id: "document",
      uri: "file:///review.txt",
      name: "review.txt",
    };
    const { onSend } = renderComposer({ attachments: [attachment] });
    expect(screen.getByTestId("chat-composer-send")).toBeEnabled();
    fireEvent.press(screen.getByTestId("chat-composer-send"));
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith({
        text: "",
        skillIds: [],
        attachments: [attachment],
      });
    });
  });

  it("lets attachments leave with the text and gives them back when sending fails", async () => {
    const photo = {
      id: "photo",
      uri: "file:///photo.jpg",
      name: "photo.jpg",
      kind: "image" as const,
    };
    let fail: (error: Error) => void = () => undefined;
    const onSend = jest.fn(
      () => new Promise<void>((_resolve, reject) => (fail = reject)),
    );
    function Host(): React.JSX.Element {
      const [draft, setDraft] = React.useState("What is this?");
      const [files, setFiles] = React.useState([photo]);
      return (
        <ThemeProvider>
          <ChatComposer
            draft={draft}
            onDraftChange={setDraft}
            attachments={files}
            onAttachmentsChange={setFiles}
            onSend={onSend}
          />
        </ThemeProvider>
      );
    }
    render(<Host />);
    expect(screen.getByText("photo.jpg")).toBeTruthy();

    fireEvent.press(screen.getByTestId("chat-composer-send"));
    expect(onSend).toHaveBeenCalledWith({
      text: "What is this?",
      skillIds: [],
      attachments: [photo],
    });
    expect(screen.queryByText("photo.jpg")).toBeNull();
    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe("");

    await act(async () => {
      fail(new Error("upload failed"));
    });
    expect(screen.getByText("photo.jpg")).toBeTruthy();
    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe(
      "What is this?",
    );
  });

  it("stops a busy run even when the composer is disabled and empty", async () => {
    const onStop = jest.fn().mockResolvedValue(undefined);
    renderComposer({ busy: true, disabled: true, onStop });

    fireEvent.press(screen.getByTestId("chat-composer-stop"));

    await waitFor(() => {
      expect(onStop).toHaveBeenCalledTimes(1);
    });
  });

  it("inserts an @ candidate without controlling native typing selection", async () => {
    const candidate = {
      kind: "file" as const,
      label: "src/main.ts",
      insert: "file:/workspace/src/main.ts",
    };
    const { onDraftChange } = renderComposer({ proposals: [candidate] });
    const input = screen.getByTestId("chat-composer-input");

    fireEvent.changeText(input, "@");
    fireEvent.press(
      await screen.findByRole("button", { name: "Add src/main.ts" }),
    );

    expect(onDraftChange).toHaveBeenLastCalledWith(
      "@file:/workspace/src/main.ts ",
      { start: 29, end: 29 },
    );
    // The field shows the file by name; the draft keeps the token.
    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe(
      "main.ts ",
    );
    expect(screen.getByText("main.ts")).toBeTruthy();
    expect(
      screen.getByTestId("chat-composer-input").props.selection,
    ).toBeUndefined();
  });

  it("edits around a mention by its name and deletes it whole", async () => {
    const { onDraftChange } = renderComposer({
      draft: "Read @file:/workspace/src/main.ts now",
    });
    const input = screen.getByTestId("chat-composer-input");
    expect(shownText(input)).toBe("Read main.ts now");

    // "R" became "Please r": the caret follows the edited range.
    fireEvent.changeText(input, "Please read main.ts now");
    expect(onDraftChange).toHaveBeenLastCalledWith(
      "Please read @file:/workspace/src/main.ts now",
      { start: 8, end: 8 },
    );

    // Backspace at the end of the name removes the mention.
    fireEvent(input, "selectionChange", {
      nativeEvent: { selection: { start: 19, end: 19 } },
    });
    fireEvent.changeText(input, "Please read main.t now");
    expect(onDraftChange).toHaveBeenLastCalledWith("Please read  now", {
      start: 12,
      end: 12,
    });
    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe(
      "Please read  now",
    );
  });

  it("edits a sent prompt in the field below a banner that cancels it", async () => {
    const { TextInput } = require("react-native");
    // Both are shared mocks: an earlier test's frame may already have called
    // them, so clear them and wait for the caret this edit places.
    const focus = TextInput.prototype.focus as jest.Mock;
    const setSelection = TextInput.prototype.setSelection as jest.Mock;
    focus.mockClear();
    setSelection.mockClear();
    const onCancel = jest.fn();
    const onSend = jest.fn().mockResolvedValue(undefined);
    renderComposer({
      draft: "Original prompt",
      onSend,
      editing: { id: "prompt", onCancel },
    });

    expect(screen.getByTestId("chat-composer-editing")).toHaveTextContent(
      "Editing message",
    );
    // The keyboard opens with the caret after the prompt.
    await waitFor(() => {
      expect(setSelection).toHaveBeenLastCalledWith(15, 15);
    });
    expect(focus).toHaveBeenCalled();

    fireEvent.changeText(
      screen.getByTestId("chat-composer-input"),
      "Original prompt, updated",
    );
    await act(async () => {
      fireEvent.press(screen.getByTestId("chat-composer-send"));
    });
    expect(onSend).toHaveBeenCalledWith({
      text: "Original prompt, updated",
      skillIds: [],
      attachments: [],
    });

    fireEvent.press(screen.getByRole("button", { name: "Cancel editing" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("clears the draft at once and closes the keyboard while a message is sent", async () => {
    const { KeyboardController } = require("react-native-keyboard-controller");
    (KeyboardController.dismiss as jest.Mock).mockClear();
    let finishSend: () => void = () => undefined;
    const onSend = jest.fn(
      () => new Promise<void>((resolve) => (finishSend = resolve)),
    );
    renderComposer({ onSend });
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "ship it");

    fireEvent.press(screen.getByTestId("chat-composer-send"));

    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe("");
    expect(KeyboardController.dismiss).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith({
      text: "ship it",
      skillIds: [],
      attachments: [],
    });
    finishSend();
    await waitFor(() => {
      expect(screen.getByTestId("chat-composer-send")).toBeTruthy();
    });
    expect(screen.queryByTestId("chat-composer-error")).toBeNull();
  });

  it("replaces the editor when a sent draft is cleared, so a grown composer shrinks", async () => {
    renderComposer({ onSend: jest.fn().mockResolvedValue(undefined) });
    const input = screen.getByTestId("chat-composer-input");
    fireEvent.changeText(input, "line one\nline two\nline three\nline four");
    expect(screen.getByTestId("chat-composer-input")).toBe(input);

    fireEvent.press(screen.getByTestId("chat-composer-send"));

    const cleared = screen.getByTestId("chat-composer-input");
    expect(cleared).not.toBe(input);
    expect(shownText(cleared)).toBe("");
    await waitFor(() => {
      expect(screen.getByTestId("chat-composer-send")).toBeTruthy();
    });
    expect(screen.getByTestId("chat-composer-input")).toBe(cleared);
  });

  it("discards a picker result that resolves after the chat context changes", async () => {
    let resolvePicker:
      | ((
          files: { id: string; uri: string; name: string; kind: "image" }[],
        ) => void)
      | undefined;
    const onChoosePhotos = jest.fn(
      () =>
        new Promise<{ id: string; uri: string; name: string; kind: "image" }[]>(
          (resolve) => {
            resolvePicker = resolve;
          },
        ),
    );
    const onAttachmentsChange = jest.fn();
    const view = renderComposer({
      contextKey: "workspace-one",
      onChoosePhotos,
      onAttachmentsChange,
    });

    fireEvent.press(screen.getByTestId("chat-composer-attachments"));
    fireEvent.press(
      await screen.findByRole("button", { name: "Choose photos" }),
    );
    view.rerenderComposer({
      contextKey: "workspace-two",
      onChoosePhotos,
      onAttachmentsChange,
    });
    resolvePicker?.([
      { id: "late", uri: "file:///late.png", name: "late.png", kind: "image" },
    ]);

    await waitFor(() => {
      expect(onChoosePhotos).toHaveBeenCalledTimes(1);
    });
    expect(onAttachmentsChange).not.toHaveBeenCalled();
  });
});

describe("ChatComposer steering and send later", () => {
  /** A local date a few days ahead, inside the one-year scheduling window. */
  const soon = new Date();
  soon.setDate(soon.getDate() + 3);
  soon.setHours(9, 0, 0, 0);
  const scheduled = buildScheduledMessage({
    id: "later-1",
    content: "Check the deploy",
    send_at: soon.toISOString(),
    created_at: new Date().toISOString(),
  });

  function queue(
    overrides: Partial<
      NonNullable<React.ComponentProps<typeof ChatComposer>["queue"]>
    > = {},
  ) {
    return {
      steers: [],
      scheduled: [],
      onWithdrawSteer: jest.fn(),
      onSendNow: jest.fn(),
      onReschedule: jest.fn(),
      onEdit: jest.fn(),
      onDelete: jest.fn(),
      ...overrides,
    };
  }

  it("steers with a draft while the agent works and keeps Stop at hand", async () => {
    const onStop = jest.fn();
    const { onSend, rerenderComposer } = renderComposer({
      busy: true,
      steering: true,
      onStop,
    });
    expect(screen.getByTestId("chat-composer-stop")).toBeTruthy();
    expect(screen.queryByTestId("chat-composer-send")).toBeNull();

    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Use pnpm");
    expect(screen.getByTestId("chat-composer-send")).toBeEnabled();
    fireEvent.press(screen.getByTestId("chat-composer-stop"));
    expect(onStop).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByTestId("chat-composer-send"));
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith(
        expect.objectContaining({ text: "Use pnpm" }),
      );
    });

    // A send that is still on its way cannot be followed up yet.
    rerenderComposer({ busy: true, steering: false, onStop });
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Again");
    expect(screen.queryByTestId("chat-composer-send")).toBeNull();
    expect(screen.getByTestId("chat-composer-stop")).toBeTruthy();
  });

  it("schedules the draft from the send button's long-press menu", async () => {
    const onSchedule = jest.fn(async () => undefined);
    const { onDraftChange, onSend } = renderComposer({ onSchedule });
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Check CI");

    fireEvent(screen.getByTestId("chat-composer-send"), "longPress");
    fireEvent.press(screen.getByRole("button", { name: /^Tomorrow, / }));

    await waitFor(() => {
      expect(onSchedule).toHaveBeenCalledWith(
        expect.objectContaining({ text: "Check CI" }),
        expect.any(Date),
      );
    });
    const sendAt = (onSchedule.mock.calls[0] as unknown[])[1] as Date;
    expect([sendAt.getHours(), sendAt.getMinutes()]).toEqual([9, 0]);
    expect(onSend).not.toHaveBeenCalled();
    expect(onDraftChange).toHaveBeenLastCalledWith("", { start: 0, end: 0 });
  });

  it("gives the draft back when scheduling fails", async () => {
    const onSchedule = jest.fn(async () => {
      throw new Error("offline");
    });
    renderComposer({ onSchedule });
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Ship it");

    fireEvent(screen.getByTestId("chat-composer-send"), "longPress");
    fireEvent.press(screen.getByRole("button", { name: "In 1 hour" }));

    expect(await screen.findByText(/could not be scheduled/i)).toBeTruthy();
    expect(shownText(screen.getByTestId("chat-composer-input"))).toBe(
      "Ship it",
    );
  });

  it("refuses a past custom time", () => {
    renderComposer({ onSchedule: jest.fn() });
    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Report");
    fireEvent(screen.getByTestId("chat-composer-send"), "longPress");
    fireEvent.press(
      screen.getByRole("button", { name: "Choose date & time…" }),
    );
    fireEvent.changeText(screen.getByTestId("send-later-date"), "2001-03-04");
    expect(screen.getByText("Choose a time in the future.")).toBeTruthy();
    expect(screen.getByTestId("send-later-confirm")).toBeDisabled();
  });

  it("reschedules a scheduled message from its menu", async () => {
    const outgoing = queue({ scheduled: [scheduled] });
    renderComposer({ queue: outgoing });

    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    fireEvent.press(screen.getByRole("button", { name: "Change time" }));
    fireEvent.changeText(screen.getByTestId("send-later-time"), "10:30");
    fireEvent.press(screen.getByTestId("send-later-confirm"));

    await waitFor(() => {
      expect(outgoing.onReschedule).toHaveBeenCalledWith(
        "later-1",
        expect.any(Date),
      );
    });
    const sendAt = (
      outgoing.onReschedule.mock.calls[0] as unknown[]
    )[1] as Date;
    expect([sendAt.getHours(), sendAt.getMinutes()]).toEqual([10, 30]);
  });
});

describe("ChatComposer dictation", () => {
  function voice(
    overrides: Partial<
      NonNullable<React.ComponentProps<typeof ChatComposer>["voice"]>
    > = {},
  ) {
    const receivers: ((text: string, send: boolean) => void)[] = [];
    const value = {
      recording: null,
      clips: [],
      notice: null,
      start: jest.fn(),
      finish: jest.fn(),
      cancel: jest.fn(),
      retry: jest.fn(),
      discard: jest.fn(),
      dismissNotice: jest.fn(),
      receive: jest.fn((receiver: (text: string, send: boolean) => void) => {
        receivers.push(receiver);
        return () => receivers.splice(receivers.indexOf(receiver), 1);
      }),
      ...overrides,
    };
    return { value, receivers };
  }

  it("offers the microphone where Send is until something is written", () => {
    const { value } = voice();
    renderComposer({ voice: value, canSend: false });
    // Offline the message cannot be sent, but it can be dictated.
    expect(screen.queryByTestId("chat-composer-send")).toBeNull();
    fireEvent.press(screen.getByTestId("chat-composer-voice"));
    expect(value.start).toHaveBeenCalledTimes(1);

    fireEvent.changeText(screen.getByTestId("chat-composer-input"), "Hi");
    expect(screen.queryByTestId("chat-composer-voice")).toBeNull();
    expect(screen.getByTestId("chat-composer-send")).toBeTruthy();
  });

  it("adds transcripts to the end of the draft and sends when asked", async () => {
    const { value, receivers } = voice();
    const { onDraftChange, onSend } = renderComposer({
      voice: value,
      draft: "Look at this:",
    });
    expect(receivers).toHaveLength(1);
    act(() => {
      receivers[0]!("The login fails.", false);
    });
    expect(onDraftChange).toHaveBeenLastCalledWith(
      "Look at this:\nThe login fails.",
      { start: 30, end: 30 },
    );
    expect(onSend).not.toHaveBeenCalled();

    act(() => {
      receivers[0]!("Please fix it.", true);
    });
    await waitFor(() => {
      expect(onSend).toHaveBeenCalledWith(
        expect.objectContaining({
          text: "Look at this:\nThe login fails.\nPlease fix it.",
        }),
      );
    });
  });
});
