import { fireEvent, screen } from "@testing-library/react-native";
import { Mic, Plus } from "lucide-react-native";
import { detailPage, renderSheetStack, rootPage } from "./SheetStack.fixtures";
import type { SheetStackProps } from "./SheetStack.types";
import { first, nativeViews } from "./testing.fixtures";
import { getTheme } from "./theme";

// The app's tests replace the stack; this one renders the Android pages
// (with the shared stand-ins of IconButton and NativeMenu).
jest.unmock("./SheetStack");
// Every icon is a view named after it that shows the color it was drawn in.
jest.mock("lucide-react-native", () => {
  const { createElement } = jest.requireActual<typeof import("react")>("react");
  const { View: Glyph } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return new Proxy(
    {},
    {
      get: (_, name) => (props: { color?: string }) =>
        createElement(Glyph, {
          testID: `icon-${String(name)}`,
          accessibilityHint: props.color,
        }),
    },
  );
});

const light = getTheme("light");

const root = rootPage;
const detail = detailPage;

function stack(props: Partial<SheetStackProps> = {}) {
  return renderSheetStack(props, "light");
}

/** The floating bars, each laid over its page's content. */
function bars() {
  return nativeViews({
    pointerEvents: "box-none",
    onLayout: expect.any(Function),
  });
}

describe("SheetStack (Android)", () => {
  it("floats the root page's bar above its content and publishes its height", () => {
    const { onBarHeight } = stack();
    const [bar] = bars();
    expect(bar).toHaveStyle({
      position: "absolute",
      experimental_backgroundImage: `linear-gradient(to bottom, ${light.background} 45%, ${light.background}00 100%)`,
    });
    expect(screen.getByTestId("chats-title")).toHaveProp(
      "accessibilityLabel",
      "Chats",
    );
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
    expect(screen.getByTestId("root-inset")).toHaveTextContent("0");
    fireEvent(first(bars()), "layout", {
      nativeEvent: { layout: { height: 71.6 } },
    });
    expect(onBarHeight).toHaveBeenCalledWith(72);
    expect(screen.getByTestId("root-inset")).toHaveTextContent("72");
  });

  it("slides the detail page over the root, hides the root from assistive technology and goes back", () => {
    const { onDetailShownChange } = stack({ detail, detailShown: true });
    expect(screen.getByTestId("chat")).toBeTruthy();
    expect(screen.getByTestId("chat-title")).toHaveProp(
      "accessibilityLabel",
      "Fix tests, backend",
    );
    expect(
      first(nativeViews({ importantForAccessibility: "no-hide-descendants" })),
    ).toBeTruthy();
    fireEvent.press(screen.getByTestId("chat-back"));
    expect(onDetailShownChange).toHaveBeenCalledWith(false);
  });

  it("shows only the root without a detail page or while it is hidden", () => {
    stack({ detail });
    expect(screen.queryByTestId("chat")).toBeNull();
    expect(
      nativeViews({ importantForAccessibility: "no-hide-descendants" }),
    ).toHaveLength(0);
    stack({ detailShown: true });
    expect(screen.queryByTestId("chat")).toBeNull();
  });

  it("groups the page's actions, tinted as asked, with its overflow menu", () => {
    const onRecord = jest.fn();
    const onSelect = jest.fn();
    stack({
      root: {
        ...root,
        actions: [
          {
            id: "record",
            label: "Record",
            symbol: "record.circle",
            icon: Mic,
            tint: "#FF3B30",
            accessibilityHint: "Starts a recording",
            onPress: onRecord,
          },
          {
            id: "add",
            label: "New chat",
            symbol: "plus",
            icon: Plus,
            disabled: true,
            onPress: jest.fn(),
          },
        ],
        menu: {
          label: "More",
          onSelect,
          sections: [
            { id: "view", actions: [{ id: "archived", title: "Archived" }] },
            { id: "danger", actions: [{ id: "clear", title: "Clear all" }] },
          ],
        },
      },
    });
    const record = screen.getByRole("button", { name: "Record" });
    expect(record).toHaveProp("accessibilityHint", "Starts a recording");
    fireEvent.press(record);
    expect(onRecord).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "New chat" })).toBeDisabled();
    expect(screen.getByTestId("icon-Mic")).toHaveProp(
      "accessibilityHint",
      "#FF3B30",
    );
    expect(screen.getByTestId("icon-Plus")).toHaveProp(
      "accessibilityHint",
      light.text,
    );
    fireEvent.press(screen.getByRole("button", { name: "More" }));
    fireEvent.press(screen.getByRole("button", { name: "Clear all" }));
    expect(onSelect).toHaveBeenCalledWith("clear");
    expect(screen.queryByRole("button", { name: "Archived" })).toBeNull();
  });

  it("has no action group without actions or menu entries", () => {
    const emptyMenu = {
      label: "More",
      onSelect: jest.fn(),
      sections: [{ id: "a", actions: [] }],
    };
    stack({ root: { ...root, menu: emptyMenu } });
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
    expect(
      nativeViews({
        style: expect.arrayContaining([{ flexDirection: "row" }]),
      }),
    ).toHaveLength(0);
    stack({
      root: {
        ...root,
        menu: emptyMenu,
        actions: [
          {
            id: "add",
            label: "New chat",
            symbol: "plus",
            icon: Plus,
            onPress: jest.fn(),
          },
        ],
      },
    });
    expect(
      nativeViews({
        style: expect.arrayContaining([{ flexDirection: "row" }]),
      }),
    ).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });
});
