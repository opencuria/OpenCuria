import { Keyboard, Share, Text, View } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import type { HarnessPart } from "@opencuria/chat-core/harness";
import { formatSendTime } from "@opencuria/chat-core/sendLater";
import { ThemeProvider } from "../../ui/theme";
import { prop } from "../../ui/testing.fixtures";
import {
  MentionImage,
  PromptBubble,
  SteerBubble,
  UserMessageContent,
} from "./PromptBubble";
import {
  MENU_DISMISS_MS,
  PromptSelectionContext,
  SkillsContext,
  type SelectionTouch,
} from "./transcriptShared";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconViews(),
);
jest.mock("react-native-enriched-markdown", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .enrichedMarkdownText(),
);
jest.mock(
  "remend",
  () =>
    jest.requireActual<Fixtures>("../../ui/testing.fixtures").remendUnchanged(),
  { virtual: true },
);

describe("user message context", () => {
  it("shows mentions as chips in the flow of their paragraph", () => {
    const onOpenFile = jest.fn();
    render(
      <ThemeProvider>
        <UserMessageContent
          markdown={
            "Open @file:/workspace/src/main.ts with **care**, ask @agent:explore!\n\n```\n@file:/workspace/raw.ts\n```"
          }
          onOpenFile={onOpenFile}
        />
      </ThemeProvider>,
    );
    // One paragraph: the chips flow with the words around them.
    expect(screen.getByTestId("chat-user-message-content")).toHaveTextContent(
      /Open main\.ts with care, ask @agent:explore!/,
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Open file src/main.ts" }),
    );
    expect(onOpenFile).toHaveBeenCalledWith("/workspace/src/main.ts");
    expect(screen.getByTestId("prompt-mention-agent")).toBeTruthy();
    // Code keeps a mention as typed.
    expect(screen.getByText(/@file:\/workspace\/raw\.ts/)).toBeTruthy();
    expect(screen.queryByText(/@file:\/workspace\/src/)).toBeNull();
  });
});

/** A measurable native view: the ref the bubble measures. */
function hasMeasure(value: unknown): value is { measure: jest.Mock } {
  return (
    typeof value === "object" &&
    value !== null &&
    "measure" in value &&
    jest.isMockFunction(value.measure)
  );
}

interface BubbleOptions {
  text?: string | null;
  sentAt?: string;
  onEdit?: () => void;
}

function bubble(options: BubbleOptions = {}) {
  const onCopy = jest.fn();
  const touches = new Set<SelectionTouch>();
  const selection = {
    listen: (touch: SelectionTouch) => {
      touches.add(touch);
      return () => touches.delete(touch);
    },
  };
  const view = render(
    <ThemeProvider>
      <PromptSelectionContext.Provider value={selection}>
        <PromptBubble
          messageId="u1"
          text={
            options.text === undefined
              ? "Fix @file:/workspace/a.ts"
              : options.text
          }
          sentAt={options.sentAt}
          onCopy={onCopy}
          onEdit={options.onEdit}
        >
          <Text>Prompt</Text>
        </PromptBubble>
      </PromptSelectionContext.Provider>
    </ThemeProvider>,
  );
  const openMenu = () => {
    fireEvent(screen.getByTestId("chat-message-menu-u1"), "longPress");
  };
  const choose = (title: string) => {
    openMenu();
    fireEvent.press(screen.getByRole("button", { name: title }));
  };
  return { ...view, onCopy, touches, openMenu, choose };
}

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
});
afterEach(() => {
  jest.useRealTimers();
});

describe("PromptBubble menu", () => {
  it("opens under the time it was sent with copy, edit, select and share", () => {
    const sentAt = "2099-01-01T10:00:00Z";
    const view = bubble({ sentAt, onEdit: jest.fn() });
    expect(
      screen.getByLabelText("Your message: Fix @file:/workspace/a.ts"),
    ).toBeTruthy();
    view.openMenu();
    expect(screen.getByRole("header")).toHaveTextContent(
      formatSendTime(sentAt),
    );
    for (const title of ["Copy", "Edit", "Select text", "Share"])
      expect(screen.getByRole("button", { name: title })).toBeEnabled();
    fireEvent.press(screen.getByRole("button", { name: "Copy" }));
    expect(view.onCopy).toHaveBeenCalled();
  });

  it("offers no edit without a way to edit and nothing to copy without text", () => {
    const view = bubble({ text: null });
    view.openMenu();
    expect(screen.getByRole("header")).toHaveTextContent("Your message");
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.getByRole("button", { name: "Copy" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Select text" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Share" })).toBeDisabled();
  });

  it("edits once the iOS menu is gone, not after unmounting", () => {
    const onEdit = jest.fn();
    const view = bubble({ onEdit });
    view.choose("Edit");
    act(() => {
      jest.advanceTimersByTime(MENU_DISMISS_MS - 1);
    });
    expect(onEdit).not.toHaveBeenCalled();
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(onEdit).toHaveBeenCalledTimes(1);

    view.choose("Edit");
    view.unmount();
    jest.advanceTimersByTime(MENU_DISMISS_MS);
    expect(onEdit).toHaveBeenCalledTimes(1);
  });

  it("shares the prompt and ignores a dismissed share sheet", () => {
    const share = jest
      .spyOn(Share, "share")
      .mockRejectedValue(new Error("dismissed"));
    try {
      const view = bubble();
      view.choose("Share");
      expect(share).toHaveBeenCalledWith({
        message: "Fix @file:/workspace/a.ts",
      });
    } finally {
      share.mockRestore();
    }
  });
});

type SelectionHandler = (event: {
  nativeEvent: { selection: { start: number; end: number } };
}) => void;

function isSelectionHandler(value: unknown): value is SelectionHandler {
  return typeof value === "function";
}

/**
 * Reports a native selection of the read-only field. Testing Library fires
 * no events at a field that is not editable, so its handler is called.
 */
function select(start: number, end: number) {
  const handler = prop(
    screen.getByTestId("chat-select-text-u1"),
    "onSelectionChange",
  );
  if (!isSelectionHandler(handler)) throw new Error("no selection handler");
  act(() => {
    handler({ nativeEvent: { selection: { start, end } } });
  });
}

describe("PromptBubble selection", () => {
  function selectText(view: ReturnType<typeof bubble>) {
    view.choose("Select text");
    // The text view keeps a selection only once the menu is gone.
    expect(screen.queryByTestId("chat-select-text-u1")).toBeNull();
    act(() => {
      jest.advanceTimersByTime(MENU_DISMISS_MS);
    });
    return screen.getByTestId("chat-select-text-u1");
  }

  it("selects the shown prompt in place, mentions by name", () => {
    const view = bubble();
    const field = selectText(view);
    expect(field).toHaveProp("value", "Fix a.ts");
    expect(field).toHaveProp("selection", { start: 0, end: 8 });
    expect(field).toHaveProp("editable", false);
    expect(screen.queryByTestId("chat-message-menu-u1")).toBeNull();
  });

  it("hands the selection to the handles and ends it when cleared", () => {
    const view = bubble();
    selectText(view);
    // A collapsed selection before any range is the initial focus.
    select(0, 0);
    expect(screen.getByTestId("chat-select-text-u1")).toHaveProp("selection", {
      start: 0,
      end: 8,
    });
    select(2, 5);
    expect(
      prop(screen.getByTestId("chat-select-text-u1"), "selection"),
    ).toBeUndefined();
    select(3, 3);
    expect(screen.queryByTestId("chat-select-text-u1")).toBeNull();
    expect(screen.getByTestId("chat-message-menu-u1")).toBeTruthy();
  });

  it("ends the selection on a touch beside the bubble, not on its handles", () => {
    const view = bubble();
    const field = selectText(view);
    let node = field.parent;
    while (node && !hasMeasure(node.instance)) node = node.parent;
    const instance: unknown = node?.instance;
    if (!hasMeasure(instance)) throw new Error("no measurable bubble");
    // x, y, width, height, then the page offset.
    instance.measure.mockImplementation(
      (report: (...frame: number[]) => void) => {
        report(0, 0, 200, 40, 100, 300);
      },
    );
    const touch = (x: number, y: number) => {
      act(() => {
        for (const listener of view.touches) listener(x, y);
      });
    };
    // Within reach of the handles (16 points around the bubble).
    touch(90, 290);
    touch(316, 356);
    expect(screen.getByTestId("chat-select-text-u1")).toBeTruthy();
    touch(317, 320);
    expect(screen.queryByTestId("chat-select-text-u1")).toBeNull();
    expect(view.touches.size).toBe(0);
  });

  it("ends the selection when the keyboard comes up", () => {
    const addListener = jest.spyOn(Keyboard, "addListener");
    try {
      const view = bubble();
      selectText(view);
      const call = addListener.mock.calls.find(
        ([event]) => event === "keyboardWillShow",
      );
      if (!call) throw new Error("no keyboard listener");
      act(() => {
        call[1]({
          duration: 250,
          easing: "keyboard",
          endCoordinates: { screenX: 0, screenY: 500, width: 390, height: 300 },
        });
      });
      expect(screen.queryByTestId("chat-select-text-u1")).toBeNull();
    } finally {
      addListener.mockRestore();
    }
  });

  it("caps the bubble at its share of the measured row", () => {
    bubble();
    const [row] = screen
      .UNSAFE_getAllByType(View)
      .filter((node) => "onLayout" in node.props);
    if (!row) throw new Error("no row");
    fireEvent(row, "layout", {
      nativeEvent: { layout: { x: 0, y: 0, width: 200, height: 40 } },
    });
    expect(screen.getByTestId("chat-message-menu-u1")).toHaveStyle({
      maxWidth: 164,
    });
  });
});

function steer(meta: Record<string, unknown> = {}): HarnessPart {
  return {
    id: "s1",
    session_id: "session-1",
    type: "steer",
    state: "completed",
    title: "",
    output: "Use pnpm",
    meta: { steer_id: "q1", ...meta },
  };
}

describe("SteerBubble and MentionImage", () => {
  it("shows a steer as a quieter bubble sent while working", () => {
    render(
      <ThemeProvider>
        <SteerBubble part={steer()} mediaVisible />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("chat-steer-content-s1")).toHaveTextContent(
      "Use pnpm",
    );
    expect(screen.getByText("Sent while working")).toBeTruthy();
    expect(screen.queryByTestId("chat-steer-images-s1")).toBeNull();
    expect(screen.queryByTestId("chat-steer-skills-s1")).toBeNull();
  });

  it("names the skills a steer was sent with", () => {
    render(
      <ThemeProvider>
        <SkillsContext.Provider value={[{ id: "sk1", name: "Review" }]}>
          <SteerBubble part={steer({ skill_ids: ["sk1"] })} mediaVisible />
        </SkillsContext.Provider>
      </ThemeProvider>,
    );
    expect(screen.getByTestId("chat-steer-skills-s1")).toHaveTextContent(
      "Review",
    );
  });

  it("shows a mentioned picture through the chat's markdown", () => {
    render(
      <ThemeProvider>
        <MentionImage path="/workspace/a.png" name="a.png" mediaVisible />
      </ThemeProvider>,
    );
    // Without a media resolver the picture shows its name.
    expect(screen.getByText("a.png")).toBeTruthy();
  });
});
