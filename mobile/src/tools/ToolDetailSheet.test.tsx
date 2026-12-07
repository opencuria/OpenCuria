import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { first } from "../ui/testing.fixtures";
import { ToolDetailSheet, type ToolDetailSheetProps } from "./ToolDetailSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function renderSheet(props: Partial<ToolDetailSheetProps> = {}) {
  const onClose = jest.fn();
  const tree = render(
    <ThemeProvider>
      <ToolDetailSheet
        visible
        onClose={onClose}
        title="README.md"
        testID="detail"
        {...props}
      >
        <Text>File body</Text>
      </ToolDetailSheet>
    </ThemeProvider>,
  );
  return { onClose, tree };
}

describe("ToolDetailSheet", () => {
  it("renders nothing while hidden", () => {
    const { tree } = renderSheet({ visible: false });
    expect(tree.toJSON()).toBeNull();
  });

  it("shows the content under a titled header that closes it", () => {
    const { onClose } = renderSheet();
    expect(screen.getByText("README.md")).toBeTruthy();
    expect(screen.getByTestId("detail")).toHaveTextContent("File body");
    fireEvent.press(first(screen.getAllByRole("button", { name: "Close" })));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("offers the header's actions", () => {
    const onAction = jest.fn();
    renderSheet({
      actions: [{ id: "share", title: "Share" }],
      onAction,
    });
    fireEvent.press(screen.getByRole("button", { name: "More for README.md" }));
    fireEvent.press(screen.getByRole("button", { name: "Share" }));
    expect(onAction).toHaveBeenCalledWith("share");
  });
});
