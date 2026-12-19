import React from "react";
import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { HarnessPart, HarnessTodo } from "@opencuria/chat-core/harness";
import { ThemeProvider, getTheme } from "../../ui/theme";
import { imageMentionMarkdown } from "../chatGallery";
import {
  CodePanel,
  DesktopControlCard,
  PublishedAppBlock,
  QuestionCard,
  TodoCard,
  ToolAttachmentCard,
} from "./PartCards";
import { DesktopControlContext, PublishedAppContext } from "./transcriptShared";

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

const light = getTheme("light");

function show(element: React.JSX.Element) {
  return render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

beforeEach(() => {
  mockMarkdown.length = 0;
});

describe("ToolAttachmentCard", () => {
  it("shows a picture inline through the chat's media", () => {
    const resolveMedia = jest.fn();
    show(
      <ToolAttachmentCard
        attachment={{ type: "file", mime: "IMAGE/PNG", path: "/w/shot.png" }}
        resolveMedia={resolveMedia}
        mediaVisible={false}
        mediaScopeKey="chat-1"
      />,
    );
    expect(mockMarkdown.at(-1)).toEqual({
      markdown: imageMentionMarkdown("/w/shot.png", "Tool attachment"),
      resolveMedia,
      mediaVisible: false,
      mediaScopeKey: "chat-1",
    });
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("opens another file in the viewer, named by its file name", () => {
    const onOpenFile = jest.fn();
    show(
      <ToolAttachmentCard
        attachment={{
          type: "file",
          mime: "text/csv",
          path: "/w/data.csv",
          filename: "data.csv",
        }}
        onOpenFile={onOpenFile}
      />,
    );
    expect(screen.getByText("text/csv")).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", { name: "Open attachment data.csv" }),
    );
    expect(onOpenFile).toHaveBeenCalledWith("/w/data.csv");
  });

  it("names an unnamed PDF and an unnamed file by their kind", () => {
    show(
      <>
        <ToolAttachmentCard
          attachment={{ type: "file", mime: "Application/PDF", path: "/a" }}
        />
        <ToolAttachmentCard
          attachment={{
            type: "file",
            mime: "text/plain",
            path: "/b",
            filename: "",
          }}
        />
      </>,
    );
    expect(screen.getByText("PDF attachment")).toBeTruthy();
    expect(screen.getByText("Tool attachment")).toBeTruthy();
    // Without a viewer the card does nothing.
    fireEvent.press(
      screen.getByRole("button", { name: "Open attachment PDF attachment" }),
    );
  });
});

describe("PublishedAppBlock", () => {
  const app = {
    appId: "a1",
    versionId: "v1",
    name: "Todo",
    version: 2,
    versionName: "1.1.0",
  };

  it("lets the host render the install card", () => {
    const renderApp = jest.fn(() => <Text>Install Todo</Text>);
    show(
      <PublishedAppContext.Provider value={renderApp}>
        <PublishedAppBlock app={app} />
      </PublishedAppContext.Provider>,
    );
    expect(renderApp).toHaveBeenCalledWith(app);
    expect(screen.getByText("Install Todo")).toBeTruthy();
    expect(screen.queryByText("Sent Todo to your phone")).toBeNull();
  });

  it("names the app without a host renderer", () => {
    show(<PublishedAppBlock app={app} />);
    expect(screen.getByTestId("chat-app-a1")).toHaveTextContent(
      "Sent Todo to your phone",
    );
  });
});

describe("QuestionCard", () => {
  const question = (overrides: Partial<HarnessPart>): HarnessPart => ({
    id: "q1",
    session_id: "s1",
    type: "tool",
    tool: "question",
    title: "",
    state: "completed",
    output: "",
    ...overrides,
  });

  it("lists each question with its answer", () => {
    show(
      <QuestionCard
        part={question({
          display: {
            question_rows: [
              { question: "Which color?", answer: "Blue" },
              { question: "Anything else?", answer: "" },
            ],
          },
        })}
      />,
    );
    expect(screen.getByText("Which color?")).toBeTruthy();
    expect(screen.getByText("Blue")).toHaveStyle({ color: light.mutedText });
    expect(screen.getByText("Anything else?")).toBeTruthy();
    expect(screen.queryByTestId("markdown")).toBeNull();
    // No empty answer line: the header, two questions and one answer.
    expect(screen.UNSAFE_getAllByType(Text)).toHaveLength(4);
  });

  it("falls back to the output, the title and a plain note", () => {
    show(
      <QuestionCard
        part={question({ output: "**Skipped**", title: "Asked about colors" })}
      />,
    );
    show(<QuestionCard part={question({ title: "Asked about colors" })} />);
    show(<QuestionCard part={question({})} />);
    expect(mockMarkdown.map((props) => props.markdown)).toEqual([
      "**Skipped**",
      "Asked about colors",
      "Question answered",
    ]);
  });
});

describe("DesktopControlCard", () => {
  const request = (overrides: Partial<HarnessPart>): HarnessPart => ({
    id: "d1",
    session_id: "s1",
    type: "tool",
    tool: "desktop",
    title: "Desktop: waiting for you to take over",
    state: "running",
    output: "",
    display: { desktop_control: { reason: "Solve the captcha" } },
    ...overrides,
  });

  it("asks the user to take the desktop over and opens it", () => {
    const openDesktop = jest.fn();
    show(
      <DesktopControlContext.Provider value={openDesktop}>
        <DesktopControlCard part={request({})} />
      </DesktopControlContext.Provider>,
    );
    const card = screen.getByTestId("chat-desktop-control-d1");
    expect(card).toHaveTextContent(
      "The agent asks you to take over the desktopSolve the captchaOpen desktop",
    );
    fireEvent.press(screen.getByTestId("desktop-control-open"));
    expect(openDesktop).toHaveBeenCalledTimes(1);
  });

  it("offers no button where the host has no desktop", () => {
    show(
      <DesktopControlCard
        part={request({ display: { desktop_control: {} } })}
      />,
    );
    expect(screen.getByTestId("chat-desktop-control-d1")).toHaveTextContent(
      "The agent asks you to take over the desktop",
    );
    expect(screen.queryByTestId("desktop-control-open")).toBeNull();
  });

  it("leaves a quiet line once the agent no longer waits", () => {
    show(<DesktopControlCard part={request({ state: "completed" })} />);
    const done = screen.getByTestId("chat-desktop-control-d1");
    expect(done).toHaveTextContent("You gave control back");
    expect(done).toHaveStyle({ color: light.mutedText });
    show(<DesktopControlCard part={request({ id: "d2", state: "error" })} />);
    expect(screen.getByTestId("chat-desktop-control-d2")).toHaveTextContent(
      "The agent stopped waiting for you",
    );
    expect(screen.queryByTestId("desktop-control-open")).toBeNull();
  });

  it("renders nothing for other desktop calls", () => {
    show(<DesktopControlCard part={request({ display: {} })} />);
    expect(screen.queryByTestId("chat-desktop-control-d1")).toBeNull();
  });
});

describe("CodePanel", () => {
  it("shows a selectable value under its title", () => {
    show(<CodePanel title="Input" value='{"a":1}' />);
    expect(screen.getByText("Input")).toBeTruthy();
    expect(screen.getByText('{"a":1}')).toHaveProp("selectable", true);
  });
});

describe("TodoCard", () => {
  const todo = (
    id: string,
    status: HarnessTodo["status"],
    order: number,
  ): HarnessTodo => ({
    id,
    content: `Task ${id}`,
    status,
    priority: "medium",
    order,
  });
  const header = (name: RegExp) => screen.getByRole("button", { name });

  it("lists open to-dos in their order with the done count", () => {
    show(
      <TodoCard
        todos={[
          todo("c", "pending", 3),
          todo("a", "completed", 1),
          todo("b", "in_progress", 2),
        ]}
      />,
    );
    expect(header(/^To-dos, 1 of 3 done$/)).toHaveProp("accessibilityState", {
      expanded: true,
    });
    const rows = screen.getAllByTestId(/^chat-todo-/);
    ["a", "b", "c"].forEach((id, index) => {
      expect(rows[index]).toHaveProp("testID", `chat-todo-${id}`);
    });
    expect(screen.getByLabelText("Task b, in progress")).toBeTruthy();
    expect(screen.getByText("Task a")).toHaveStyle({
      textDecorationLine: "line-through",
      color: light.subtleText,
    });
    expect(screen.getByText("Task b")).toHaveStyle({
      textDecorationLine: "none",
      color: light.text,
    });
    expect(screen.getByText("Task c")).toHaveStyle({ color: light.mutedText });
  });

  it("folds a finished list until the reader opens it", () => {
    show(
      <TodoCard
        todos={[todo("a", "completed", 1), todo("b", "cancelled", 2)]}
      />,
    );
    expect(screen.queryByText("Task a")).toBeNull();
    fireEvent.press(header(/^To-dos, 1 of 2 done$/));
    expect(screen.getByText("Task b")).toHaveStyle({
      textDecorationLine: "line-through",
    });
    fireEvent.press(header(/^To-dos/));
    expect(screen.queryByText("Task a")).toBeNull();
  });

  it("can be folded while work is open", () => {
    show(<TodoCard todos={[todo("a", "pending", 1)]} />);
    fireEvent.press(header(/^To-dos, 0 of 1 done$/));
    expect(screen.queryByText("Task a")).toBeNull();
  });
});
