import { Text, useWindowDimensions } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { NativeSheet } from "./NativeSheet";

// The app's tests replace the sheet; this one checks what it asks of the
// community bottom sheet (Material on Android), recorded by a stand-in.
jest.unmock("./NativeSheet");
const mockSheet = jest.fn<undefined, [unknown]>();
jest.mock("@expo/ui/community/bottom-sheet", () => ({
  BottomSheet: (props: { children: React.ReactNode }) => {
    mockSheet(props);
    return props.children;
  },
}));
jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: jest.fn(),
}));

beforeEach(() => {
  mockSheet.mockClear();
  jest
    .mocked(useWindowDimensions)
    .mockReturnValue({ width: 400, height: 801, scale: 2, fontScale: 1 });
});

describe("NativeSheet (Android)", () => {
  it("opens fully expanded at a fixed share of the window", () => {
    render(
      <NativeSheet visible onClose={jest.fn()} testID="sheet">
        <Text>Pick one</Text>
      </NativeSheet>,
    );
    const props: unknown = mockSheet.mock.lastCall?.[0];
    expect(props).toMatchObject({ index: 0, enablePanDownToClose: true });
    expect(props).not.toHaveProperty("snapPoints");
    expect(screen.getByTestId("sheet")).toHaveStyle({ height: 577 });
  });

  it("stays short enough for the keyboard when its content expects one", () => {
    render(
      <NativeSheet visible onClose={jest.fn()} keyboard testID="sheet">
        <Text>Search</Text>
      </NativeSheet>,
    );
    expect(screen.getByTestId("sheet")).toHaveStyle({ height: 401 });
  });
});
