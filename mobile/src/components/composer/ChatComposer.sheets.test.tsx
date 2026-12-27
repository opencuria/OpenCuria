import React, { useState } from "react";
import { Text } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
} from "@opencuria/chat-core/harness";
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import { ChatComposer } from "./ChatComposer";
import { ChatLayout, useChatLayout } from "../ChatLayout";
import type { ComposerGates } from "./ComposerSheets.types";
import { prop } from "../../ui/testing.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";

/** Joins multi-select answers; the backend splits on NUL (harnessQuestion.ts). */
const NUL = String.fromCharCode(0);

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconViews(),
);
jest.mock("react-native-safe-area-context", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").noSafeAreaInsets(),
);

const permission: HarnessPermissionRequest = {
  request_id: "permission-1",
  session_id: "session-1",
  workspace_id: "workspace-1",
  tool: "bash",
  pattern: "pwd",
  title: "Run command",
};
const question: HarnessQuestionRequest = {
  request_id: "question-1",
  session_id: "session-1",
  workspace_id: "workspace-1",
  questions: [
    {
      question: "Choose outputs",
      multiple: true,
      options: [{ label: "Text" }, { label: "Images" }],
    },
  ],
};

function gates(overrides: Partial<ComposerGates> = {}): ComposerGates {
  return {
    questions: [],
    permissions: [],
    onSubmitQuestion: jest.fn(),
    onSkipQuestion: jest.fn(),
    onResolvePermission: jest.fn(),
    ...overrides,
  };
}

function Composer({
  gates: pending,
  proposals,
}: {
  gates: ComposerGates;
  proposals?: MentionCandidate[] | undefined;
}): React.JSX.Element {
  const [draft, setDraft] = useState("");
  return (
    <ChatComposer
      draft={draft}
      onDraftChange={(value) => {
        setDraft(value);
      }}
      onSend={jest.fn()}
      proposals={proposals}
      gates={pending}
    />
  );
}

function renderComposer(
  pending: ComposerGates,
  proposals?: MentionCandidate[],
) {
  const view = render(
    <ThemeProvider>
      <Composer gates={pending} proposals={proposals} />
    </ThemeProvider>,
  );
  return {
    ...view,
    rerenderGates: (next: ComposerGates) => {
      view.rerender(
        <ThemeProvider>
          <Composer gates={next} proposals={proposals} />
        </ThemeProvider>,
      );
    },
  };
}

describe("ComposerSheetStack", () => {
  it("puts the question on top and lets the permission peek beneath it", () => {
    renderComposer(gates({ questions: [question], permissions: [permission] }));

    expect(screen.getByTestId("composer-question-sheet")).toBeTruthy();
    expect(screen.queryByTestId("composer-permission-sheet")).toBeNull();
    expect(screen.getAllByTestId("composer-sheet-peek")).toHaveLength(1);
  });

  it("submits multi-select choices and an own answer NUL-joined", async () => {
    const onSubmitQuestion = jest.fn().mockResolvedValue(undefined);
    renderComposer(gates({ questions: [question], onSubmitQuestion }));

    expect(screen.getByText("Select all that apply")).toBeTruthy();
    fireEvent.press(screen.getByRole("checkbox", { name: "Text" }));
    fireEvent.press(screen.getByRole("checkbox", { name: "Images" }));
    fireEvent.changeText(
      screen.getByLabelText("Your answer for Choose outputs"),
      "Audio",
    );
    fireEvent.press(screen.getByRole("button", { name: "Continue" }));

    await waitFor(() => {
      expect(onSubmitQuestion).toHaveBeenCalledWith("question-1", [
        `Text${NUL}Images${NUL}Audio`,
      ]);
    });
  });

  it("continues only with an answer; own text replaces a single choice", async () => {
    const onSubmitQuestion = jest.fn().mockResolvedValue(undefined);
    const single: HarnessQuestionRequest = {
      ...question,
      questions: [
        {
          header: "Next step",
          question: "What next?",
          options: [
            { label: "Change code", description: "Fix a bug." },
            { label: "Explain code" },
          ],
        },
      ],
    };
    renderComposer(gates({ questions: [single], onSubmitQuestion }));

    expect(screen.getByText("Next step")).toBeTruthy();
    // Radio circles say "one"; only multi-select spells out its rule.
    expect(screen.queryByText(/Select/)).toBeNull();
    expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();

    fireEvent.press(screen.getByRole("radio", { name: "Explain code" }));
    expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled();

    fireEvent.changeText(
      screen.getByLabelText("Your answer for What next?"),
      "Write tests",
    );
    expect(
      prop(
        screen.getByRole("radio", { name: "Explain code" }),
        "accessibilityState",
      ),
    ).toMatchObject({ checked: false });
    fireEvent.press(screen.getByRole("button", { name: "Continue" }));

    await waitFor(() => {
      expect(onSubmitQuestion).toHaveBeenCalledWith("question-1", [
        "Write tests",
      ]);
    });
  });

  it("resolves permissions and stays open after a failed decision", async () => {
    const onResolvePermission = jest
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(undefined);
    renderComposer(gates({ permissions: [permission], onResolvePermission }));

    expect(screen.getByText("pwd")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Approve once" }));
    await waitFor(() => {
      expect(onResolvePermission).toHaveBeenCalledWith("permission-1", "once");
    });

    fireEvent.press(screen.getByRole("button", { name: "Always allow" }));
    await waitFor(() => {
      expect(onResolvePermission).toHaveBeenLastCalledWith(
        "permission-1",
        "always",
      );
    });
  });
});

function DockOffset(): React.JSX.Element {
  return <Text testID="dock-offset">{useChatLayout().dockOffset}</Text>;
}

describe("ComposerSheetStack in the chat layout", () => {
  function renderLayout(pending: ComposerGates) {
    const tree = (next: ComposerGates) => (
      <ThemeProvider>
        <ChatLayout composer={<Composer gates={next} />}>
          <DockOffset />
        </ChatLayout>
      </ThemeProvider>
    );
    const view = render(tree(pending));
    return {
      rerenderGates: (next: ComposerGates) => {
        view.rerender(tree(next));
      },
    };
  }

  it("keeps the transcript clear of the sheets until they resolve", () => {
    const { rerenderGates } = renderLayout(gates({ questions: [question] }));
    // Estimated composer (104) and resting inset (12).
    expect(screen.getByTestId("dock-offset")).toHaveTextContent("116");

    fireEvent(screen.getByTestId("composer-sheet-stack"), "layout", {
      nativeEvent: { layout: { x: 0, y: 0, width: 360, height: 224 } },
    });
    // The sheet's lower 14 points run under the composer.
    expect(screen.getByTestId("dock-offset")).toHaveTextContent("326");

    rerenderGates(gates());
    expect(screen.getByTestId("dock-offset")).toHaveTextContent("116");
  });
});

describe("ComposerSheetStack outgoing messages", () => {
  function outgoing(
    overrides: Partial<React.ComponentProps<typeof ChatComposer>["queue"]> = {},
  ) {
    return {
      steers: [
        {
          id: "steer-1",
          content: "Use\npnpm",
          skill_ids: [],
          client_message_ids: [],
          created_at: "2099-01-01T00:00:00Z",
        },
      ],
      scheduled: [
        buildScheduledMessage({
          id: "later-1",
          content: "Check the deploy",
          send_at: "2099-01-05T09:00:00.000Z",
          created_at: "2099-01-01T00:00:00.000Z",
        }),
        buildScheduledMessage({
          id: "failed-1",
          content: "Run the migration",
          send_at: "2099-01-04T09:00:00.000Z",
          status: "failed",
          error: "Workspace is no longer available",
          created_at: "2099-01-01T00:00:00.000Z",
        }),
        buildScheduledMessage({
          id: "sending-1",
          content: "Summarize",
          send_at: "2099-01-03T09:00:00.000Z",
          status: "sending",
          created_at: "2099-01-01T00:00:00.000Z",
        }),
      ],
      onWithdrawSteer: jest.fn(),
      onSendNow: jest.fn(),
      onReschedule: jest.fn(),
      onEdit: jest.fn(),
      onDelete: jest.fn(),
      ...overrides,
    };
  }

  function renderQueue(queue: ReturnType<typeof outgoing>) {
    return render(
      <ThemeProvider>
        <ChatComposer
          draft=""
          onDraftChange={jest.fn()}
          onSend={jest.fn()}
          queue={queue}
        />
      </ThemeProvider>,
    );
  }

  it("lists queued steers before scheduled messages with their state", () => {
    renderQueue(outgoing());
    expect(screen.getByTestId("composer-queue-sheet")).toBeTruthy();
    expect(screen.getByText("Use pnpm")).toBeTruthy();
    expect(screen.getByText("Queued for the next step")).toBeTruthy();
    expect(screen.getAllByTestId("composer-scheduled-row")).toHaveLength(3);
    expect(screen.getByText("Sending…")).toBeTruthy();
    expect(
      screen.getByText("Not sent · Workspace is no longer available"),
    ).toBeTruthy();
    // A message on its way has no actions.
    expect(
      screen.queryByTestId("composer-scheduled-menu-sending-1"),
    ).toBeNull();
  });

  it("withdraws steers and runs scheduled message actions", async () => {
    const queue = outgoing({ canSendNow: false });
    renderQueue(queue);

    fireEvent.press(screen.getByTestId("composer-queue-withdraw"));
    await waitFor(() => {
      expect(queue.onWithdrawSteer).toHaveBeenCalledWith("steer-1");
    });

    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    expect(screen.getByRole("button", { name: "Send now" })).toBeDisabled();
    fireEvent.press(screen.getByRole("button", { name: "Edit" }));
    await waitFor(() => {
      expect(queue.onEdit).toHaveBeenCalledWith("later-1");
    });

    fireEvent.press(screen.getByTestId("composer-scheduled-menu-failed-1"));
    fireEvent.press(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(queue.onDelete).toHaveBeenCalledWith("failed-1");
    });
  });

  it("retries a failed message now when the chat can take it", async () => {
    const queue = outgoing({ canSendNow: true });
    renderQueue(queue);
    fireEvent.press(screen.getByTestId("composer-scheduled-menu-failed-1"));
    fireEvent.press(screen.getByRole("button", { name: "Try again now" }));
    await waitFor(() => {
      expect(queue.onSendNow).toHaveBeenCalledWith("failed-1");
    });
  });
});

describe("ComposerSheetStack run notice", () => {
  function renderNotice(
    notice: React.ComponentProps<typeof ChatComposer>["notice"],
    pending?: ComposerGates,
  ) {
    return render(
      <ThemeProvider>
        <ChatComposer
          draft=""
          onDraftChange={jest.fn()}
          onSend={jest.fn()}
          gates={pending}
          notice={notice}
        />
      </ThemeProvider>,
    );
  }

  it("reports a failed run above the composer and dismisses it", async () => {
    const onDismiss = jest
      .fn()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(undefined);
    renderNotice({
      notice: { messageId: "msg-1", text: "Rate limited", tone: "error" },
      onDismiss,
    });

    expect(screen.getByTestId("composer-notice-sheet")).toBeTruthy();
    expect(screen.getByText("Run failed")).toBeTruthy();
    expect(screen.getByText("Rate limited")).toBeTruthy();

    // A failed dismissal leaves the notice for another try.
    fireEvent.press(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalledWith("msg-1");
    });
    fireEvent.press(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalledTimes(2);
    });
  });
});
