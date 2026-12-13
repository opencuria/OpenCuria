import React from "react";
import { ScrollView, View } from "react-native";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type { HarnessQuestionRequest } from "@opencuria/chat-core/harness";
import { ThemeProvider } from "../../ui/theme";
import { QuestionSheet, useQuestionDrafts } from "./QuestionSheet";

/** Joins multi-select answers; the backend splits on NUL (harnessQuestion.ts). */
const NUL = String.fromCharCode(0);

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const ask = (
  id: string,
  questions: HarnessQuestionRequest["questions"],
  overrides: Partial<HarnessQuestionRequest> = {},
): HarnessQuestionRequest => ({
  request_id: id,
  session_id: "s1",
  workspace_id: "w1",
  questions,
  ...overrides,
});
const color = ask("q1", [
  {
    question: "Which color?",
    header: "Theme",
    options: [{ label: "Red", description: "Warm" }, { label: "Blue" }],
  },
]);
const outputs = ask("q2", [
  {
    question: "Which outputs?",
    multiple: true,
    options: [{ label: "Text" }, { label: "Images" }],
  },
  { question: "Anything else?" },
]);

interface Options {
  submitting?: boolean;
  collapsed?: boolean;
  onSubmit?: jest.Mock;
  onSkip?: jest.Mock;
}

function Sheet({
  requests,
  options,
}: {
  requests: HarnessQuestionRequest[];
  options: Options;
}): React.JSX.Element {
  const drafts = useQuestionDrafts(requests);
  return (
    <QuestionSheet
      requests={requests}
      drafts={drafts}
      submitting={options.submitting ?? false}
      onSubmit={options.onSubmit ?? jest.fn()}
      onSkip={options.onSkip ?? jest.fn()}
      collapsed={options.collapsed ?? false}
      onToggleCollapsed={jest.fn()}
    />
  );
}

function renderSheet(
  requests: HarnessQuestionRequest[],
  options: Options = {},
) {
  const onSubmit = options.onSubmit ?? jest.fn(() => Promise.resolve());
  const onSkip = options.onSkip ?? jest.fn(() => Promise.resolve());
  const all = { ...options, onSubmit, onSkip };
  const view = render(
    <ThemeProvider>
      <Sheet requests={requests} options={all} />
    </ThemeProvider>,
  );
  return {
    onSubmit,
    onSkip,
    rerender: (next: HarnessQuestionRequest[], changed: Options = {}) => {
      view.rerender(
        <ThemeProvider>
          <Sheet requests={next} options={{ ...all, ...changed }} />
        </ThemeProvider>,
      );
    },
  };
}

const continueButton = () => screen.getByRole("button", { name: "Continue" });
const answerField = (question: string) =>
  screen.getByLabelText(`Your answer for ${question}`);

describe("QuestionSheet", () => {
  it("shows the header caption, the options and an own answer below them", () => {
    renderSheet([color]);
    expect(screen.getByText("Theme")).toBeTruthy();
    expect(screen.getByText("Which color?")).toBeTruthy();
    expect(screen.getByRole("radio", { name: "Red, Warm" })).toBeTruthy();
    expect(answerField("Which color?")).toHaveProp(
      "placeholder",
      "Something else…",
    );
    // One question: no number in front of it.
    expect(screen.queryByText("1. ")).toBeNull();
  });

  it("numbers several questions and asks for a free answer without options", () => {
    renderSheet([outputs]);
    expect(screen.getByText("Select all that apply")).toBeTruthy();
    expect(screen.getByText("1. ")).toBeTruthy();
    expect(screen.getByText("2. ")).toBeTruthy();
    expect(answerField("Anything else?")).toHaveProp(
      "placeholder",
      "Your answer…",
    );
  });

  it("continues only once something is answered and sends the picked option", async () => {
    const { onSubmit } = renderSheet([color]);
    expect(continueButton()).toBeDisabled();
    fireEvent.press(screen.getByRole("radio", { name: "Red, Warm" }));
    fireEvent.press(screen.getByRole("radio", { name: "Blue" }));
    expect(screen.getByRole("radio", { name: "Blue" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Red, Warm" })).not.toBeChecked();
    fireEvent.press(continueButton());
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith("q1", ["Blue"]);
    });
  });

  it("asks to select all only where there are options", () => {
    renderSheet([ask("q3", [{ question: "Notes?", multiple: true }])]);
    expect(screen.getByText("Notes?")).toBeTruthy();
    expect(screen.queryByText("Select all that apply")).toBeNull();
  });

  it("does not count blank text as an answer", () => {
    renderSheet([outputs]);
    fireEvent.changeText(answerField("Anything else?"), "   ");
    expect(continueButton()).toBeDisabled();
  });

  it("sends picked choices with the own text of every question", async () => {
    const { onSubmit } = renderSheet([outputs]);
    fireEvent.press(screen.getByRole("checkbox", { name: "Images" }));
    fireEvent.changeText(answerField("Which outputs?"), " Audio ");
    fireEvent.changeText(answerField("Anything else?"), "No");
    fireEvent.press(continueButton());
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith("q2", [`Images${NUL}Audio`, "No"]);
    });
  });

  it("skips the shown request", async () => {
    const { onSkip, onSubmit } = renderSheet([color, outputs]);
    fireEvent.press(screen.getByRole("button", { name: "Next question" }));
    fireEvent.press(screen.getByRole("button", { name: "Skip" }));
    await waitFor(() => {
      expect(onSkip).toHaveBeenCalledWith("q2");
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("keeps each request's draft while paging between them", () => {
    renderSheet([color, outputs]);
    fireEvent.press(screen.getByRole("radio", { name: "Blue" }));
    fireEvent.press(screen.getByRole("button", { name: "Next question" }));
    expect(continueButton()).toBeDisabled();
    fireEvent.press(screen.getByRole("button", { name: "Previous question" }));
    expect(screen.getByRole("radio", { name: "Blue" })).toBeChecked();
    expect(continueButton()).toBeEnabled();
  });

  it("drops the drafts of resolved requests and keeps the others", () => {
    const { rerender } = renderSheet([outputs, color]);
    fireEvent.press(screen.getByRole("checkbox", { name: "Text" }));
    fireEvent.press(screen.getByRole("button", { name: "Next question" }));
    fireEvent.press(screen.getByRole("radio", { name: "Red, Warm" }));

    // q2 is answered elsewhere; q1's pick stays.
    rerender([color]);
    expect(screen.getByRole("radio", { name: "Red, Warm" })).toBeChecked();
    // q2 asked again starts empty.
    rerender([outputs, color]);
    expect(screen.getByRole("checkbox", { name: "Text" })).not.toBeChecked();
  });

  it("answers nothing while an answer is on its way", () => {
    const { onSubmit, onSkip } = renderSheet([color], { submitting: true });
    expect(screen.getByRole("radio", { name: "Blue" })).toBeDisabled();
    expect(answerField("Which color?")).toHaveProp("editable", false);
    expect(screen.getByRole("button", { name: "Skip" })).toBeDisabled();
    fireEvent.press(screen.getByRole("button", { name: "Skip" }));
    expect(onSkip).not.toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("keeps a failed answer quiet for the host to report", async () => {
    const onSubmit = jest.fn(() => Promise.reject(new Error("Offline")));
    renderSheet([color], { onSubmit });
    fireEvent.press(screen.getByRole("radio", { name: "Blue" }));
    fireEvent.press(continueButton());
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalled();
    });
    expect(screen.getByRole("radio", { name: "Blue" })).toBeChecked();
  });

  it("folds to its header and shows nothing without requests", () => {
    const { rerender } = renderSheet([color], { collapsed: true });
    expect(screen.queryByText("Which color?")).toBeNull();
    expect(screen.getByTestId("composer-question-sheet")).toBeTruthy();
    rerender([]);
    expect(screen.queryByTestId("composer-question-sheet")).toBeNull();
  });

  it("keeps a focused answer's question in view above the keyboard", () => {
    jest.useFakeTimers();
    const scrollTo = jest.spyOn(ScrollView.prototype, "scrollTo");
    try {
      renderSheet([outputs]);
      const layout = (height: number, y = 0) => ({
        nativeEvent: { layout: { x: 0, y, width: 300, height } },
      });
      // The views of the two questions report their frames.
      const [, second] = screen
        .UNSAFE_getAllByType(View)
        .filter((node) => "onLayout" in node.props);
      if (!second) throw new Error("second question not rendered");
      fireEvent(second, "layout", layout(120, 300));
      fireEvent(screen.UNSAFE_getByType(ScrollView), "layout", layout(200));
      expect(scrollTo).not.toHaveBeenCalled();

      fireEvent(answerField("Anything else?"), "focus");
      act(() => {
        jest.advanceTimersByTime(300);
      });
      expect(scrollTo).toHaveBeenLastCalledWith({ y: 220, animated: true });

      // The sheet shrinks with the keyboard: the answer stays at its bottom.
      fireEvent(screen.UNSAFE_getByType(ScrollView), "layout", layout(100));
      expect(scrollTo).toHaveBeenLastCalledWith({ y: 320, animated: false });

      fireEvent(answerField("Anything else?"), "blur");
      scrollTo.mockClear();
      fireEvent(screen.UNSAFE_getByType(ScrollView), "layout", layout(50));
      expect(scrollTo).not.toHaveBeenCalled();
    } finally {
      scrollTo.mockRestore();
      jest.useRealTimers();
    }
  });
});
