import React from "react";
import { Animated } from "react-native";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { createOptimisticPrompt } from "@opencuria/chat-core/optimisticPrompts";
import type {
  HarnessMessage,
  HarnessPart,
  HarnessTodo,
} from "@opencuria/chat-core/harness";
import { ThemeProvider } from "../../ui/theme";
import { MessageRow } from "./MessageRow";
import { SkillsContext } from "./transcriptShared";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconsHidden(),
);
const mockMarkdown: { markdown: string }[] = [];
jest.mock("../ChatMarkdown", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .chatMarkdownRecorder(() => mockMarkdown),
);
// The clipboard loads through import(), which Jest cannot run: messageCopy
// has its own Vitest test.
const mockCopy = jest.fn();
jest.mock("./messageCopy", () => ({
  copyMessageText: (...args: unknown[]) => {
    mockCopy(...args);
    return Promise.resolve();
  },
}));

const text = (id: string, output: string, position: number): HarnessPart => ({
  id,
  session_id: "s1",
  type: "text",
  title: "",
  state: "completed",
  output,
  position,
});
const answer = (overrides: Partial<HarnessMessage> = {}): HarnessMessage => ({
  id: "m1",
  session_id: "s1",
  role: "assistant",
  content: "",
  parts: [text("b", "Second", 2), text("a", "First", 1)],
  ...overrides,
});
const prompt = (overrides: Partial<HarnessMessage> = {}): HarnessMessage => ({
  id: "u1",
  session_id: "s1",
  role: "user",
  content: "Fix the bug",
  parts: [],
  ...overrides,
});

type Props = Partial<React.ComponentProps<typeof MessageRow>>;

function row(message: HarnessMessage, props: Props = {}) {
  return render(
    <ThemeProvider>
      <MessageRow
        message={message}
        streaming={false}
        mediaVisible
        editing={false}
        {...props}
      />
    </ThemeProvider>,
  );
}

const button = (name: string) => screen.getByRole("button", { name });

beforeEach(() => {
  mockMarkdown.length = 0;
  mockCopy.mockClear();
  // Native animations cannot attach to React test renderer's host instances.
  jest.spyOn(Animated, "spring").mockReturnValue({
    start: jest.fn(),
    stop: jest.fn(),
    reset: jest.fn(),
  });
});

describe("MessageRow answers", () => {
  it("shows the answer's parts in their order with copy, fork and details", () => {
    row(answer(), { onFork: jest.fn() });
    expect(mockMarkdown.map((props) => props.markdown)).toEqual([
      "First",
      "Second",
    ]);
    expect(button("Copy message")).toBeEnabled();
    expect(button("Fork conversation from this answer")).toBeTruthy();
    expect(button("Message details")).toBeTruthy();
    expect(screen.queryByLabelText("OpenCuria is responding")).toBeNull();
  });

  it("shows a thinking cursor and no actions while it streams", () => {
    row(answer(), { streaming: true, onFork: jest.fn() });
    expect(screen.getByLabelText("OpenCuria is responding")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copy message" })).toBeNull();
  });

  it("renders only the growing text of a streaming answer again", () => {
    const step = (id: string, position: number): HarnessPart => ({
      ...text(id, "", position),
      type: "tool",
      tool: "bash",
    });
    const parts = [text("a", "First", 1), step("b", 2), step("c", 3)];
    const streamed = (output: string) => (
      <ThemeProvider>
        <MessageRow
          message={answer({ parts: [...parts, text("d", output, 4)] })}
          streaming
          mediaVisible
          editing={false}
        />
      </ThemeProvider>
    );
    const view = render(streamed("Sec"));
    mockMarkdown.length = 0;
    view.rerender(streamed("Second"));
    expect(mockMarkdown).toMatchObject([{ markdown: "Second" }]);
    expect(screen.getByTestId("chat-activity-b")).toHaveTextContent(
      "Ran 2 commands",
    );
    parts.push(step("e", 3.5));
    view.rerender(streamed("Second"));
    expect(screen.getByTestId("chat-activity-b")).toHaveTextContent(
      "Ran 3 commands",
    );
  });

  it("copies the answer's text", async () => {
    const onCopy = jest.fn();
    // Snapshots deliver parts in their order; the final text is copied.
    const message = answer({
      parts: [text("a", "Hello", 1), text("b", " world", 2)],
    });
    row(message, { onCopy });
    fireEvent.press(button("Copy message"));
    await waitFor(() => {
      expect(mockCopy).toHaveBeenCalledWith(message, "Hello world", onCopy);
    });
  });

  it("has nothing to copy without text", () => {
    row(answer({ parts: [] }));
    expect(button("Copy message")).toBeDisabled();
    fireEvent.press(button("Copy message"));
    expect(mockCopy).not.toHaveBeenCalled();
  });

  it("forks from the answer and leaves a failure to the host", async () => {
    const onFork = jest.fn(() => Promise.reject(new Error("offline")));
    row(answer(), { onFork });
    fireEvent.press(button("Fork conversation from this answer"));
    await waitFor(() => {
      expect(onFork).toHaveBeenCalledWith("m1");
    });
  });

  it("offers no fork while disabled or without a host", () => {
    row(answer(), { onFork: jest.fn(), disabled: true });
    expect(
      screen.queryByRole("button", {
        name: "Fork conversation from this answer",
      }),
    ).toBeNull();
    row(answer({ id: "m2" }));
    expect(screen.queryByTestId("chat-fork-m2")).toBeNull();
  });

  it("names the model, time and usage in its details and acts from them", async () => {
    const onFork = jest.fn(() => Promise.resolve());
    row(
      answer({
        model: "gpt-5",
        created_at: "2099-01-01T10:00:00Z",
        tokens: { input: 1200, output: 300 },
      }),
      { onFork },
    );
    fireEvent.press(button("Message details"));
    expect(screen.getByText("OpenCuria")).toBeTruthy();
    expect(screen.getByText("gpt-5")).toHaveProp("selectable", true);
    expect(screen.queryByText("Edit and run again")).toBeNull();
    fireEvent.press(
      screen.getAllByRole("button", {
        name: "Fork conversation from this answer",
      })[1] ?? button("missing"),
    );
    await waitFor(() => {
      expect(onFork).toHaveBeenCalledWith("m1");
    });
  });

  it("shows the session's to-dos after the message and the apps it sent", () => {
    const todos: HarnessTodo[] = [
      {
        id: "t",
        content: "Ship",
        status: "pending",
        priority: "high",
        order: 1,
      },
    ];
    row(
      answer({
        parts: [
          text("a", "Sent it", 1),
          {
            id: "p",
            session_id: "s1",
            type: "tool",
            tool: "app_publish",
            title: "",
            state: "completed",
            output: "",
            position: 2,
            display: {
              app: {
                app_id: "app-1",
                version_id: "v1",
                name: "Todo",
                version: 1,
                version_name: "1.0.0",
              },
            },
          },
        ],
      }),
      { todos, todoPartId: null },
    );
    expect(screen.getByTestId("chat-todos")).toBeTruthy();
    expect(screen.getByTestId("chat-app-app-1")).toHaveTextContent(
      "Sent Todo to your phone",
    );
  });

  it("names the time a finished turn worked", () => {
    row(
      answer({
        parts: [
          {
            id: "p",
            session_id: "s1",
            type: "tool",
            tool: "bash",
            title: "",
            state: "completed",
            output: "",
            position: 1,
          },
          text("a", "Done", 2),
        ],
        created_at: "2099-01-01T10:00:00Z",
        completed_at: "2099-01-01T10:02:05Z",
      }),
    );
    expect(screen.getByRole("button", { name: /^Worked for 2m/ })).toBeTruthy();
  });
});

describe("MessageRow prompts", () => {
  it("shows the prompt in its bubble", () => {
    row(prompt());
    expect(screen.getByTestId("chat-message-u1")).toBeTruthy();
    expect(screen.getByTestId("chat-message-markdown-u1")).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Message details" }),
    ).toBeNull();
  });

  it("names the skills the prompt was sent with, and none without", () => {
    const shown = (message: HarnessMessage) => (
      <ThemeProvider>
        <SkillsContext.Provider value={[{ id: "sk1", name: "Review" }]}>
          <MessageRow
            message={message}
            streaming={false}
            mediaVisible
            editing={false}
          />
        </SkillsContext.Provider>
      </ThemeProvider>
    );
    const view = render(shown(prompt({ skill_ids: ["sk1"] })));
    expect(screen.getByTestId("chat-message-skills-u1")).toHaveTextContent(
      "Review",
    );
    expect(screen.getByLabelText("Skill Review")).toBeTruthy();
    view.rerender(shown(prompt()));
    expect(screen.queryByTestId("chat-message-skills-u1")).toBeNull();
  });

  it("notes that editing the prompt restarts the chat", () => {
    row(prompt(), { editing: true, onEdit: jest.fn() });
    expect(screen.getByTestId("chat-edit-hint-u1")).toHaveTextContent(
      "Editing this message restarts the chat from here.",
    );
  });
});

describe("a prompt on its way", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("says so once the server takes longer than a moment", () => {
    row(createOptimisticPrompt({ sessionId: "s1", content: "Go on" }));
    expect(screen.queryByTestId("message-sending")).toBeNull();
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("message-sending")).toHaveTextContent("Sending…");
  });

  it("says nothing about one the server has", () => {
    row(prompt());
    act(() => {
      jest.advanceTimersByTime(5000);
    });
    expect(screen.queryByTestId("message-sending")).toBeNull();
  });
});
