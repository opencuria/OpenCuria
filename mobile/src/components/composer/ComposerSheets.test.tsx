import React from "react";
import { Text } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import {
  buildComposerSheets,
  type ComposerSheetInput,
} from "@opencuria/chat-core/composerSheets";
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
} from "@opencuria/chat-core/harness";
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { ChatLayout, useChatLayout } from "../ChatLayout";
import { ComposerSheetStack } from "./ComposerSheets";
import type {
  ComposerGates,
  ComposerSheetStackProps,
} from "./ComposerSheets.types";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const question = (id: string): HarnessQuestionRequest => ({
  request_id: id,
  session_id: "s1",
  workspace_id: "w1",
  questions: [{ question: `Pick for ${id}`, options: [{ label: "Yes" }] }],
});
const permission: HarnessPermissionRequest = {
  request_id: "p1",
  session_id: "s1",
  workspace_id: "w1",
  tool: "bash",
  pattern: "pwd",
  title: "Run command",
};
const files = (count: number): MentionCandidate[] =>
  Array.from({ length: count }, (_, index) => ({
    kind: "file",
    label: `file-${String(index)}.ts`,
    insert: `file-${String(index)}.ts`,
  }));

function gatesFor(input: ComposerSheetInput): ComposerGates {
  return {
    questions: input.questions ?? [],
    permissions: input.permissions ?? [],
    onSubmitQuestion: jest.fn(),
    onSkipQuestion: jest.fn(),
    onResolvePermission: jest.fn(),
  };
}

type StackOptions = Partial<Omit<ComposerSheetStackProps, "sheets">>;

function DockOffset(): React.JSX.Element {
  return <Text testID="dock-offset">{useChatLayout().dockOffset}</Text>;
}

function renderStack(input: ComposerSheetInput, options: StackOptions = {}) {
  const onSelectCandidate = jest.fn();
  const tree = (next: ComposerSheetInput, changed: StackOptions) => (
    <ThemeProvider>
      <ChatLayout
        composer={
          <ComposerSheetStack
            sheets={buildComposerSheets(next)}
            gates={gatesFor(next)}
            onSelectCandidate={onSelectCandidate}
            {...options}
            {...changed}
          />
        }
      >
        <DockOffset />
      </ChatLayout>
    </ThemeProvider>
  );
  const view = render(tree(input, {}));
  return {
    onSelectCandidate,
    rerender: (next: ComposerSheetInput, changed: StackOptions = {}) => {
      view.rerender(tree(next, changed));
    },
    unmount: view.unmount,
  };
}

const layout = (height: number) => ({
  nativeEvent: { layout: { x: 0, y: 0, width: 360, height } },
});
// Estimated composer (104) and resting inset (12), without sheets.
const BARE_OFFSET = "116";

describe("ComposerSheetStack", () => {
  it("shows the top sheet and at most two peeks of the sheets beneath", () => {
    renderStack(
      {
        questions: [question("q1")],
        permissions: [permission],
        notice: { messageId: "m1", text: "Rate limited", tone: "error" },
        scheduled: [buildScheduledMessage({ content: "Later" })],
      },
      { queue: queueHandlers() },
    );
    expect(screen.getByText("Pick for q1")).toBeTruthy();
    expect(screen.queryByText("Run command")).toBeNull();
    expect(screen.getAllByTestId("composer-sheet-peek")).toHaveLength(2);
  });

  it("lists at most ten context suggestions and adds the chosen one", () => {
    const candidates = files(12);
    const { onSelectCandidate } = renderStack({
      mention: { candidates, activeIndex: -1 },
    });
    expect(screen.getByLabelText("Context suggestions")).toBeTruthy();
    expect(screen.getByText("Add context")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /^Add file-/ })).toHaveLength(
      10,
    );
    fireEvent.press(screen.getByRole("button", { name: "Add file-3.ts" }));
    expect(onSelectCandidate).toHaveBeenCalledWith(candidates[3]);
  });

  it("titles skill suggestions as skills", () => {
    renderStack({
      mention: {
        candidates: [{ kind: "skill", label: "Review", insert: "review" }],
        activeIndex: -1,
      },
    });
    expect(screen.getByLabelText("Skill suggestions")).toBeTruthy();
    expect(screen.getByText("Skills")).toBeTruthy();
  });

  it("shows nothing and adds no height for a sheet without its host", () => {
    renderStack({ questions: [question("q1")] }, { gates: undefined });
    expect(screen.queryByTestId("composer-sheet-top")).toBeNull();
    // The empty stack lays out without height.
    fireEvent(screen.getByTestId("composer-sheet-stack"), "layout", layout(0));
    expect(screen.getByTestId("dock-offset")).toHaveTextContent(BARE_OFFSET);
  });

  it("shows no queue without the host's queue actions", () => {
    renderStack({ scheduled: [buildScheduledMessage({ content: "Later" })] });
    expect(screen.queryByTestId("composer-queue-sheet")).toBeNull();
    expect(screen.queryByTestId("composer-sheet-top")).toBeNull();
  });

  it("reports its height above the composer until it unmounts", () => {
    const stack = (
      <ComposerSheetStack
        sheets={buildComposerSheets({ permissions: [permission] })}
        gates={gatesFor({ permissions: [permission] })}
        onSelectCandidate={jest.fn()}
      />
    );
    const tree = (composer: React.JSX.Element) => (
      <ThemeProvider>
        <ChatLayout composer={composer}>
          <DockOffset />
        </ChatLayout>
      </ThemeProvider>
    );
    const view = render(tree(stack));
    fireEvent(
      screen.getByTestId("composer-sheet-stack"),
      "layout",
      layout(224),
    );
    // The sheet's lower 14 points run under the composer.
    expect(screen.getByTestId("dock-offset")).toHaveTextContent("326");

    view.rerender(tree(<Text>Composer</Text>));
    expect(screen.getByTestId("dock-offset")).toHaveTextContent(BARE_OFFSET);
  });

  it("adds nothing once the last sheet is gone", () => {
    const { rerender } = renderStack({ permissions: [permission] });
    fireEvent(
      screen.getByTestId("composer-sheet-stack"),
      "layout",
      layout(224),
    );
    rerender({});
    expect(screen.getByTestId("dock-offset")).toHaveTextContent(BARE_OFFSET);
    // A late layout pass of the empty stack adds nothing either.
    fireEvent(screen.getByTestId("composer-sheet-stack"), "layout", layout(30));
    expect(screen.getByTestId("dock-offset")).toHaveTextContent(BARE_OFFSET);
  });

  it("folds a request into its header until a new request comes", () => {
    const { rerender } = renderStack({ questions: [question("q1")] });
    fireEvent.press(screen.getByRole("button", { name: "Hide questions" }));
    expect(screen.queryByText("Pick for q1")).toBeNull();

    // The same request stays folded.
    rerender({ questions: [question("q1")] });
    expect(screen.queryByText("Pick for q1")).toBeNull();
    // A new request unfolds the sheet.
    rerender({ questions: [question("q2")] });
    expect(screen.getByText("Pick for q2")).toBeTruthy();

    fireEvent.press(screen.getByRole("button", { name: "Hide questions" }));
    fireEvent.press(screen.getByRole("button", { name: "Show questions" }));
    expect(screen.getByText("Pick for q2")).toBeTruthy();
  });

  it("keeps a question's draft while a mention sheet covers it", async () => {
    const onSubmitQuestion = jest.fn(() => Promise.resolve());
    const asked = { questions: [question("q1")] };
    const gates = { ...gatesFor(asked), onSubmitQuestion };
    const { rerender } = renderStack(asked, { gates });
    fireEvent.press(screen.getByRole("radio", { name: "Yes" }));

    rerender({ ...asked, mention: { candidates: files(1), activeIndex: -1 } });
    expect(screen.queryByText("Pick for q1")).toBeNull();
    rerender(asked);
    expect(screen.getByRole("radio", { name: "Yes" })).toBeChecked();
    fireEvent.press(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      expect(onSubmitQuestion).toHaveBeenCalledWith("q1", ["Yes"]);
    });
  });
});

function queueHandlers() {
  return {
    steers: [],
    scheduled: [],
    onWithdrawSteer: jest.fn(),
    onSendNow: jest.fn(),
    onReschedule: jest.fn(),
    onEdit: jest.fn(),
    onDelete: jest.fn(),
  };
}
