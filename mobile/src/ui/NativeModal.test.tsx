import { Modal, Text } from "react-native";
import { fireEvent, render } from "@testing-library/react-native";
import { NativeModal } from "./NativeModal";
import { prop } from "./testing.fixtures";
import { ThemeProvider } from "./theme";

jest.mock("lucide-react-native", () => ({ X: () => null }));

it("prevents native swipe/back dismissal of unresolved gates", () => {
  const onClose = jest.fn();
  const result = render(
    <ThemeProvider>
      <NativeModal visible dismissible={false} onClose={onClose}>
        <Text>Permission required</Text>
      </NativeModal>
    </ThemeProvider>,
  );
  const modal = result.UNSAFE_getByType(Modal);
  expect(prop(modal, "allowSwipeDismissal")).toBe(false);
  fireEvent(modal, "requestClose");
  expect(onClose).not.toHaveBeenCalled();
  expect(result.queryByRole("button", { name: "Close" })).toBeNull();
});
