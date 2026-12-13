import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { useAutosave, autosaveText } from "./useAutosave";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

describe("autosave", () => {
  function Form({
    value,
    save,
    valid = true,
  }: {
    value: number;
    save: (value: number) => Promise<void>;
    valid?: boolean;
  }) {
    const autosave = useAutosave(value, save, { valid, delay: 10 });
    return <Text>{autosaveText(autosave)}</Text>;
  }

  it("saves edits after the baseline, skips invalid values and retries failures", async () => {
    const save = jest
      .fn<Promise<void>, [number]>()
      .mockRejectedValueOnce(new Error("Offline"))
      .mockResolvedValue(undefined);
    const view = render(<Form value={1} save={save} />);
    expect(screen.getByText("All changes saved")).toBeTruthy();
    view.rerender(<Form value={2} save={save} valid={false} />);
    expect(screen.getByText("Check your input")).toBeTruthy();
    view.rerender(<Form value={3} save={save} />);
    expect(await screen.findByText("Changes not saved: Offline")).toBeTruthy();
    expect(save).toHaveBeenCalledWith(3);
    view.rerender(<Form value={4} save={save} />);
    // A failed save waits for an explicit retry instead of looping.
    expect(save).toHaveBeenCalledTimes(1);
  });
});
