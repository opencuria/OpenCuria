import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { SendLaterSheet, type SendLaterSheetProps } from "./SendLaterSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

// Monday 7 December 2026, 10:20 local time.
const NOW = new Date(2026, 11, 7, 10, 20);

function sheet(props: Partial<SendLaterSheetProps> = {}) {
  const onConfirm = jest.fn();
  const onClose = jest.fn();
  render(
    <ThemeProvider>
      <SendLaterSheet
        visible
        onClose={onClose}
        onConfirm={onConfirm}
        {...props}
      />
    </ThemeProvider>,
  );
  return { onConfirm, onClose };
}
const confirm = () => screen.getByTestId("send-later-confirm");

beforeEach(() => {
  jest.useFakeTimers({ now: NOW });
});
afterEach(() => {
  jest.useRealTimers();
});

describe("SendLaterSheet", () => {
  it("starts at the next full hour at least 15 minutes away and schedules it", () => {
    const { onConfirm } = sheet();
    expect(screen.getByLabelText("Date")).toHaveProp("value", "2026-12-07");
    expect(screen.getByLabelText("Time")).toHaveProp("value", "11:00");
    expect(screen.getByText(/^Sends Today, /)).toBeTruthy();
    fireEvent.press(confirm());
    expect(onConfirm).toHaveBeenCalledWith(new Date(2026, 11, 7, 11, 0));
  });

  it("reschedules from the time chosen before", () => {
    const { onConfirm } = sheet({
      initial: new Date(2026, 11, 8, 9, 30),
      actionTitle: "Reschedule",
    });
    expect(screen.getByLabelText("Time")).toHaveProp("value", "09:30");
    expect(screen.getByText(/^Sends Tomorrow, /)).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Reschedule" }));
    expect(onConfirm).toHaveBeenCalledWith(new Date(2026, 11, 8, 9, 30));
  });

  it("starts at the default instead of a past time", () => {
    sheet({ initial: new Date(2026, 11, 6, 9, 0) });
    expect(screen.getByLabelText("Date")).toHaveProp("value", "2026-12-07");
  });

  it("refuses a time in the past or an invalid one", () => {
    const { onConfirm } = sheet();
    fireEvent.changeText(screen.getByLabelText("Time"), "09:00");
    expect(screen.getByText("Choose a time in the future.")).toBeTruthy();
    expect(confirm()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Time"), "25:00");
    expect(screen.getByText("Choose a date and time.")).toBeTruthy();
    fireEvent.press(confirm());
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("shows nothing while hidden", () => {
    sheet({ visible: false });
    expect(screen.queryByTestId("send-later-sheet")).toBeNull();
  });
});
