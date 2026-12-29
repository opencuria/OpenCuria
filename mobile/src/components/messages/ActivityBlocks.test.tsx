import React from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import type { HarnessPart, HarnessTodo } from "@opencuria/chat-core/harness";
import {
  summarizeActivity,
  type ActivityMessageBlock,
} from "@opencuria/chat-core/harnessActivity";
import { ThemeProvider } from "../../ui/theme";
import { BlockView } from "./ActivityBlocks";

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

const step = (
  id: string,
  overrides: Partial<HarnessPart> = {},
): HarnessPart => ({
  id,
  session_id: "s1",
  type: "tool",
  tool: "bash",
  title: "",
  state: "completed",
  output: "",
  ...overrides,
});

type Props = Partial<React.ComponentProps<typeof BlockView>>;

function show(block: ActivityMessageBlock, props: Props = {}) {
  return render(
    <ThemeProvider>
      <BlockView
        block={block}
        elapsedLabel=""
        streaming={false}
        mediaVisible
        {...props}
      />
    </ThemeProvider>,
  );
}

const button = (name: string | RegExp) => screen.getByRole("button", { name });
const header = (parts: HarnessPart[]) => {
  const summary = summarizeActivity(parts);
  return button([summary.title, summary.detail].filter(Boolean).join(" "));
};

beforeEach(() => {
  mockMarkdown.length = 0;
});

describe("BlockView content blocks", () => {
  it("renders the agent's text with the chat's media", () => {
    const resolveMedia = jest.fn();
    show(
      { kind: "text", part: step("t1", { type: "text", output: "Done." }) },
      { streaming: true, resolveMedia, mediaScopeKey: "chat-1" },
    );
    expect(screen.getByTestId("chat-part-t1")).toHaveTextContent("Done.");
    expect(mockMarkdown.at(-1)).toMatchObject({
      markdown: "Done.",
      streaming: true,
      resolveMedia,
      mediaScopeKey: "chat-1",
    });
  });

  it("shows a steer, an answered question, the to-do list and a desktop request", () => {
    const todos: HarnessTodo[] = [
      {
        id: "a",
        content: "Ship",
        status: "pending",
        priority: "high",
        order: 1,
      },
    ];
    show({ kind: "steer", part: step("s1", { output: "Use pnpm" }) });
    expect(screen.getByText("Sent while working")).toBeTruthy();
    show({ kind: "question", part: step("q1", { tool: "question" }) });
    expect(screen.getByTestId("chat-question-q1")).toBeTruthy();
    show({ kind: "todos", part: step("w1") }, { todos });
    expect(screen.getByTestId("chat-todos")).toBeTruthy();
    show({
      kind: "desktop_control",
      part: step("d1", {
        tool: "desktop",
        state: "running",
        display: { desktop_control: { reason: "Solve the captcha" } },
      }),
    });
    expect(screen.getByTestId("chat-desktop-control-d1")).toHaveTextContent(
      /Solve the captcha/,
    );
  });

  it("shows no to-do card without to-dos", () => {
    show({ kind: "todos", part: step("w1") }, { todos: [] });
    expect(screen.queryByTestId("chat-todos")).toBeNull();
    show({ kind: "activity", parts: [] });
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("BlockView activity", () => {
  it("folds a run of work into its summary and pages through the steps", () => {
    const parts = Array.from({ length: 85 }, (_, index) =>
      step(`p${String(index)}`, { title: `Step ${String(index)}` }),
    );
    show({ kind: "activity", parts });
    expect(screen.queryByTestId("chat-work-row-p0")).toBeNull();
    fireEvent.press(header(parts));
    expect(screen.getByTestId("chat-work-row-p79")).toBeTruthy();
    expect(screen.queryByTestId("chat-work-row-p80")).toBeNull();
    fireEvent.press(button("Show 5 more"));
    expect(screen.getByTestId("chat-work-row-p84")).toBeTruthy();
    expect(screen.queryByText(/^Show \d+ more$/)).toBeNull();
    fireEvent.press(header(parts));
    expect(screen.queryByTestId("chat-work-row-p0")).toBeNull();
  });

  it("pages at most one page at a time and stops at the end", () => {
    const parts = Array.from({ length: 170 }, (_, index) =>
      step(`p${String(index)}`),
    );
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    fireEvent.press(button("Show 80 more"));
    expect(screen.getByTestId("chat-work-row-p159")).toBeTruthy();
    fireEvent.press(button("Show 10 more"));
    expect(screen.getByTestId("chat-work-row-p169")).toBeTruthy();
    expect(screen.queryByText(/^Show \d+ more$/)).toBeNull();
  });

  it("lists the steps of a run that starts with a thought", () => {
    const parts = [
      step("r1", { type: "reasoning", output: "Hmm" }),
      step("p1"),
    ];
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    expect(screen.getByTestId("chat-work-row-r1")).toBeTruthy();
    expect(screen.getByTestId("chat-work-row-p1")).toBeTruthy();
    expect(screen.queryByText("Hmm")).toBeNull();
  });

  it("marks a running run as busy", () => {
    const parts = [step("p1", { state: "running" })];
    show({ kind: "activity", parts });
    expect(header(parts)).toBeBusy();
  });

  it("shows a step's input, output and attachments when expanded", () => {
    const onOpenFile = jest.fn();
    show(
      {
        kind: "activity",
        parts: [
          step("p1", {
            input: { tool: "bash", arguments: '{"command":"ls"}' },
            output: "file.txt",
            meta: {
              attachments: [
                {
                  type: "file",
                  mime: "text/plain",
                  path: "/workspace/notes.txt",
                  filename: "notes.txt",
                },
              ],
            },
          }),
          step("p2"),
        ],
      },
      { onOpenFile },
    );
    fireEvent.press(header([step("p1"), step("p2")]));
    const row = within(screen.getByTestId("chat-work-row-p1"));
    fireEvent.press(row.getByRole("button"));
    expect(row.getByText("Input")).toBeTruthy();
    expect(row.getByText('{\n  "command": "ls"\n}')).toBeTruthy();
    expect(mockMarkdown.at(-1)).toMatchObject({
      markdown: "file.txt",
      variant: "quiet",
    });
    fireEvent.press(
      row.getByRole("button", { name: "Open attachment notes.txt" }),
    );
    expect(onOpenFile).toHaveBeenCalledWith("/workspace/notes.txt");

    const empty = within(screen.getByTestId("chat-work-row-p2"));
    fireEvent.press(empty.getByRole("button"));
    expect(empty.getByText("No additional details.")).toBeTruthy();
  });

  it("shows a patch's diff, its preview lines or a note", () => {
    const preview = [
      { type: "add" as const, oldNo: null, newNo: 1, content: "new" },
      { type: "del" as const, oldNo: 1, newNo: null, content: "old" },
      { type: "context" as const, oldNo: 2, newNo: 2, content: "same" },
    ];
    const parts = [
      step("d1", { type: "patch", output: "@@ diff @@\n\n" }),
      step("d2", { type: "patch", display: { preview } }),
      step("d3", { type: "patch" }),
    ];
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    for (const part of parts) {
      fireEvent.press(
        within(screen.getByTestId(`chat-work-row-${part.id}`)).getByRole(
          "button",
        ),
      );
    }
    // Exact text: the queries' default normalizer trims as well.
    expect(
      screen.getByText("@@ diff @@", { normalizer: (value) => value }),
    ).toBeTruthy();
    expect(screen.getByText("+new\n−old\n same")).toBeTruthy();
    expect(screen.getByText("No diff preview available.")).toBeTruthy();
  });

  it("opens a subtask's conversation when it has one", () => {
    const onOpenSubtask = jest.fn();
    const parts = [
      step("t1", {
        type: "subtask",
        title: "Find the bug",
        state: "running",
        meta: { agent: "explore", child_session_id: " child-1 " },
      }),
      step("t2", { type: "subtask", state: "error" }),
    ];
    show({ kind: "activity", parts }, { onOpenSubtask });
    fireEvent.press(header(parts));
    fireEvent.press(
      button("Find the bug, explore, Working, open subtask conversation"),
    );
    expect(onOpenSubtask).toHaveBeenCalledWith("child-1");
    expect(button("Subtask, Agent, Failed")).toBeDisabled();
  });

  it("names a finished subtask completed with its shown agent", () => {
    const parts = [
      step("t1", {
        type: "subtask",
        title: "Plan",
        display: { agent: "plan" },
      }),
    ];
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    expect(button("Plan, plan, Completed")).toBeTruthy();
  });
});

describe("BlockView part details", () => {
  const thought = (overrides: Partial<HarnessPart> = {}) =>
    step("r1", { type: "reasoning", output: "Short", ...overrides });

  it("expands a lone thought straight to its text", () => {
    const parts = [thought({ output: "Considering options" })];
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    expect(screen.getByText("Considering options")).toBeTruthy();
    expect(screen.queryByTestId("chat-work-row-r1")).toBeNull();
  });

  it("shows a compaction's summary when it has no output", () => {
    const parts = [
      step("c1", {
        type: "compaction",
        display: { summary: "Earlier work" },
        input: { arguments: '{"keep":true}' },
      }),
    ];
    show({ kind: "activity", parts });
    fireEvent.press(header(parts));
    expect(mockMarkdown.at(-1)).toMatchObject({
      markdown: "Earlier work",
      variant: "quiet",
    });
    // Only tools show their input.
    expect(screen.queryByText("Input")).toBeNull();
  });

  it("loads an omitted detail once, on first expansion", async () => {
    const onRequestPartDetail = jest.fn(() =>
      Promise.resolve(
        thought({ output: "The full thought", detail_loaded: true }),
      ),
    );
    const parts = [thought({ output: "", detail_loaded: false })];
    show({ kind: "activity", parts }, { onRequestPartDetail });
    expect(onRequestPartDetail).not.toHaveBeenCalled();
    fireEvent.press(header(parts));
    expect(screen.getByText("Loading details…")).toBeTruthy();
    expect(await screen.findByText("The full thought")).toBeTruthy();
    expect(onRequestPartDetail).toHaveBeenCalledWith("s1", "r1");
    fireEvent.press(header(parts));
    fireEvent.press(header(parts));
    expect(onRequestPartDetail).toHaveBeenCalledTimes(1);
  });

  it("asks once while a detail is on its way", async () => {
    let answer: (part: HarnessPart) => void = () => undefined;
    const onRequestPartDetail = jest.fn(
      () =>
        new Promise<HarnessPart>((resolve) => {
          answer = resolve;
        }),
    );
    const parts = [thought({ output: "", detail_loaded: false })];
    show({ kind: "activity", parts }, { onRequestPartDetail });
    fireEvent.press(header(parts));
    fireEvent.press(header(parts));
    fireEvent.press(header(parts));
    expect(onRequestPartDetail).toHaveBeenCalledTimes(1);
    answer(thought({ output: "Done thinking" }));
    expect(await screen.findByText("Done thinking")).toBeTruthy();
  });

  it("offers a retry when a detail cannot load", async () => {
    const onRequestPartDetail = jest
      .fn<Promise<HarnessPart | undefined>, [string, string]>()
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(undefined);
    const parts = [thought({ output: "Partial", detail_loaded: false })];
    show({ kind: "activity", parts }, { onRequestPartDetail });
    fireEvent.press(header(parts));
    expect(await screen.findByText("Could not load this detail.")).toBeTruthy();
    fireEvent.press(button("Retry"));
    await waitFor(() => {
      expect(onRequestPartDetail).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText("Could not load this detail.")).toBeTruthy();
    // Folding asks nothing; opening the thought again tries again.
    fireEvent.press(header(parts));
    expect(onRequestPartDetail).toHaveBeenCalledTimes(2);
    fireEvent.press(header(parts));
    // Nothing came back: the part as it was stays.
    expect(await screen.findByText("Partial")).toBeTruthy();
    expect(onRequestPartDetail).toHaveBeenCalledTimes(3);
  });

  it("loads a step's omitted detail when the step opens", async () => {
    const onRequestPartDetail = jest.fn(() =>
      Promise.resolve(step("p1", { output: "Loaded output" })),
    );
    const parts = [step("p1", { detail_loaded: false }), step("p2")];
    show({ kind: "activity", parts }, { onRequestPartDetail });
    fireEvent.press(header(parts));
    expect(onRequestPartDetail).not.toHaveBeenCalled();
    fireEvent.press(
      within(screen.getByTestId("chat-work-row-p1")).getByRole("button"),
    );
    await waitFor(() => {
      expect(screen.getByText("Loaded output")).toBeTruthy();
    });
    // A loaded part is not requested again; one without a host is never.
    fireEvent.press(
      within(screen.getByTestId("chat-work-row-p2")).getByRole("button"),
    );
    expect(onRequestPartDetail).toHaveBeenCalledTimes(1);
  });
});

describe("BlockView finished work", () => {
  const text = (
    id: string,
  ): Extract<ActivityMessageBlock, { kind: "text" }> => ({
    kind: "text",
    part: step(id, { type: "text", output: `Text ${id}` }),
  });

  it("folds a finished turn under its working time", () => {
    show(
      { kind: "workedFor", blocks: [text("a"), text("b")] },
      {
        elapsedLabel: "2m 5s",
      },
    );
    expect(screen.queryByText("Text a")).toBeNull();
    fireEvent.press(button("Worked for 2m 5s"));
    expect(screen.getByText("Text a")).toBeTruthy();
    expect(screen.getByText("Text b")).toBeTruthy();
    expect(button("Worked for 2m 5s")).toHaveProp("accessibilityState", {
      expanded: true,
    });
  });

  it("says only that it worked without a time and pages long turns", () => {
    const blocks = Array.from({ length: 81 }, (_, index) =>
      text(String(index)),
    );
    show({ kind: "workedFor", blocks });
    fireEvent.press(button("Worked"));
    expect(screen.queryByText("Text 80")).toBeNull();
    fireEvent.press(button("Show 1 more"));
    expect(screen.getByText("Text 80")).toBeTruthy();
  });
});
