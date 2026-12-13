import React from "react";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { sendLaterOptions } from "@opencuria/chat-core/sendLater";
import { ThemeProvider } from "../../ui/theme";
import { ComposerToolbar, WorkspacePicker } from "./ComposerControls";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

type ToolbarProps = React.ComponentProps<typeof ComposerToolbar>;

function toolbar(overrides: Partial<ToolbarProps> = {}) {
  const props: ToolbarProps = {
    sources: ["camera", "photos", "files"],
    attachDisabled: false,
    onAttach: jest.fn(),
    busy: false,
    steering: false,
    hasDraft: true,
    stopping: false,
    onStop: jest.fn(),
    sendDisabled: false,
    missingModel: false,
    onSend: jest.fn(),
    schedulable: false,
    onSendLater: jest.fn(),
    ...overrides,
  };
  render(
    <ThemeProvider>
      <ComposerToolbar {...props} />
    </ThemeProvider>,
  );
  return props;
}

const button = (name: string) => screen.getByRole("button", { name });
const noButton = (name: string) => screen.queryByRole("button", { name });

describe("ComposerToolbar attachments and settings", () => {
  it("offers the host's pickers and reports the chosen one", () => {
    const { onAttach } = toolbar({ sources: ["files", "camera"] });
    fireEvent.press(button("Add attachment"));
    expect(button("Take a photo")).toBeEnabled();
    expect(noButton("Choose photos")).toBeNull();
    fireEvent.press(button("Choose files"));
    expect(onAttach).toHaveBeenCalledWith("files");
  });

  it("keeps the pickers closed while attaching is not possible", () => {
    const { onAttach } = toolbar({ attachDisabled: true });
    fireEvent.press(button("Add attachment"));
    expect(button("Take a photo")).toBeDisabled();
    fireEvent.press(button("Take a photo"));
    expect(onAttach).not.toHaveBeenCalled();
  });

  it("hides the attachment menu without pickers", () => {
    toolbar({ sources: [] });
    expect(noButton("Add attachment")).toBeNull();
  });

  it("summarizes the chat settings and opens them", () => {
    const onSettings = jest.fn();
    toolbar({
      settings: { harness: "Native", mode: "plan", model: "GPT-5" },
      onSettings,
    });
    expect(screen.getByText("Plan · ")).toBeTruthy();
    expect(screen.getByText("GPT-5")).toBeTruthy();
    fireEvent.press(button("Chat settings: Native, plan, GPT-5"));
    expect(onSettings).toHaveBeenCalled();
  });

  it("asks for a model and shows the effort beside it", () => {
    toolbar({
      settings: { mode: "build", effort: "high" },
      onSettings: jest.fn(),
    });
    expect(screen.getByText("Choose model")).toBeTruthy();
    expect(screen.getByText(" high")).toBeTruthy();
    expect(screen.queryByText("Plan · ")).toBeNull();
  });

  it("has no settings pill without a way to change them", () => {
    toolbar({ settings: { model: "GPT-5" } });
    expect(screen.queryByTestId("chat-composer-settings")).toBeNull();
  });
});

describe("ComposerToolbar primary action", () => {
  it("sends the draft", () => {
    const { onSend } = toolbar();
    fireEvent.press(button("Send message"));
    expect(onSend).toHaveBeenCalled();
    expect(noButton("Stop OpenCuria")).toBeNull();
    expect(button("Send message")).not.toHaveProp("accessibilityHint");
  });

  it("offers the microphone for an empty draft and Send once written", () => {
    const onDictate = jest.fn();
    toolbar({ hasDraft: false, onDictate });
    expect(noButton("Send message")).toBeNull();
    fireEvent.press(button("Dictate a message"));
    expect(onDictate).toHaveBeenCalled();
  });

  it("sends a written draft even where dictation is offered", () => {
    toolbar({ hasDraft: true, onDictate: jest.fn() });
    expect(button("Send message")).toBeTruthy();
    expect(noButton("Dictate a message")).toBeNull();
  });

  it("keeps Stop primary while an empty draft could steer", () => {
    toolbar({ busy: true, steering: true, hasDraft: false });
    expect(button("Stop OpenCuria")).toBeTruthy();
    expect(noButton("Send message")).toBeNull();
  });

  it("names the missing model on the send button", () => {
    toolbar({ sendDisabled: true, missingModel: true, schedulable: true });
    expect(button("Send message")).toHaveProp(
      "accessibilityHint",
      "Choose a model first",
    );
    // Nothing to schedule while sending is not possible.
    fireEvent(button("Send message"), "longPress");
    expect(screen.queryByText("Send later")).toBeNull();
  });

  it("schedules from the send button's long press", () => {
    const { onSendLater, onSend } = toolbar({ schedulable: true });
    const send = button("Send message");
    expect(send).toHaveProp("accessibilityHint", "Hold to send later");
    fireEvent(send, "longPress");
    expect(screen.getByText("Send later")).toBeTruthy();
    const [, tomorrow] = sendLaterOptions();
    // The next hour needs no time beside it; the other presets name theirs.
    expect(button("In 1 hour")).toBeTruthy();
    expect(button(`Tomorrow, ${tomorrow?.detail ?? ""}`)).toBeTruthy();
    fireEvent.press(button("Choose date & time…"));
    expect(onSendLater).toHaveBeenCalledWith("custom");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("stops a busy run in place of Send", () => {
    const { onStop } = toolbar({ busy: true });
    expect(noButton("Send message")).toBeNull();
    fireEvent.press(button("Stop OpenCuria"));
    expect(onStop).toHaveBeenCalled();
  });

  it("does not stop twice while stopping, or without a handler", () => {
    const { onStop } = toolbar({ busy: true, stopping: true });
    expect(button("Stop OpenCuria")).toBeDisabled();
    // The primary Stop keeps its symbol; only a secondary one spins.
    expect(button("Stop OpenCuria")).not.toBeBusy();
    fireEvent.press(button("Stop OpenCuria"));
    expect(onStop).not.toHaveBeenCalled();
  });

  it("steers a draft while the agent works and keeps Stop beside it", () => {
    const { onSend, onStop } = toolbar({
      busy: true,
      steering: true,
      hasDraft: true,
      stopping: true,
    });
    fireEvent.press(button("Send message"));
    expect(onSend).toHaveBeenCalled();
    // The secondary Stop shows that it is stopping.
    expect(button("Stop OpenCuria")).toBeBusy();
    expect(onStop).not.toHaveBeenCalled();
  });

  it("dictates a steer beside Stop while the draft is empty", () => {
    const onDictate = jest.fn();
    toolbar({ busy: true, steering: true, hasDraft: false, onDictate });
    expect(button("Stop OpenCuria")).not.toBeBusy();
    fireEvent.press(button("Dictate a message"));
    expect(onDictate).toHaveBeenCalled();
    expect(noButton("Send message")).toBeNull();
  });

  it("offers no dictation beside Stop when the run cannot be steered", () => {
    toolbar({ busy: true, hasDraft: false, onDictate: jest.fn() });
    expect(button("Stop OpenCuria")).toBeTruthy();
    expect(noButton("Dictate a message")).toBeNull();
  });
});

describe("WorkspacePicker", () => {
  const actions = [
    { id: "w1", title: "api", selected: true },
    { id: "w2", title: "web" },
  ];

  function picker(sending: boolean) {
    const onSelect = jest.fn();
    render(
      <ThemeProvider>
        <WorkspacePicker
          workspace={{ name: "api", actions, onSelect }}
          sending={sending}
        />
      </ThemeProvider>,
    );
    fireEvent.press(button("Workspace: api"));
    return onSelect;
  }

  it("changes the new chat's workspace", () => {
    const onSelect = picker(false);
    fireEvent.press(button("web"));
    expect(onSelect).toHaveBeenCalledWith("w2");
  });

  it("locks the workspace while the prompt is on its way", () => {
    const onSelect = picker(true);
    expect(button("web")).toBeDisabled();
    fireEvent.press(button("web"));
    expect(onSelect).not.toHaveBeenCalled();
  });
});
