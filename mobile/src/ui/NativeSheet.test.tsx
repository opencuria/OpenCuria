import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { NativeSheet } from "./NativeSheet";

// The app's tests replace the sheet; this one checks what it asks of the
// community bottom sheet (SwiftUI on iOS), recorded by a stand-in.
jest.unmock("./NativeSheet");
const mockSheet = jest.fn<undefined, [unknown]>();
jest.mock("@expo/ui/community/bottom-sheet", () => ({
  BottomSheet: (props: { children: React.ReactNode }) => {
    mockSheet(props);
    return props.children;
  },
}));

function lastSheet(): Record<string, unknown> {
  const props: unknown = mockSheet.mock.lastCall?.[0];
  if (typeof props !== "object" || props === null) throw new Error("No sheet.");
  return { ...props };
}

beforeEach(() => mockSheet.mockClear());

describe("NativeSheet (iOS)", () => {
  it("presents its content at medium and large detents, closable by a swipe", () => {
    const onClose = jest.fn();
    render(
      <NativeSheet visible onClose={onClose} testID="sheet">
        <Text>Pick one</Text>
      </NativeSheet>,
    );
    expect(lastSheet()).toMatchObject({
      index: 0,
      snapPoints: ["60%", "94%"],
      enablePanDownToClose: true,
      onClose,
    });
    const content = screen.getByTestId("sheet");
    expect(content).toHaveTextContent("Pick one");
    expect(content).toHaveProp("accessibilityViewIsModal", true);
    expect(content).toHaveStyle({ flex: 1 });
  });

  it("closes the sheet while hidden and lets SwiftUI avoid the keyboard", () => {
    render(
      <NativeSheet visible={false} onClose={jest.fn()} keyboard testID="sheet">
        <Text>Search</Text>
      </NativeSheet>,
    );
    expect(lastSheet()).toMatchObject({ index: -1 });
    expect(screen.getByTestId("sheet")).toHaveStyle({ flex: 1 });
  });
});
