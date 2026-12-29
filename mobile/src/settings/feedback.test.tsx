import { act, renderHook } from "@testing-library/react-native";
import { showToast } from "../ui/toast";
import {
  showFailure,
  showSuccess,
  usePageActions,
  useSavedSwitch,
} from "./feedback";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const toast = jest.mocked(showToast);

beforeEach(() => {
  toast.mockClear();
});

describe("showFailure and showSuccess", () => {
  it("report a failure with the server's reason, else the fallback", () => {
    showFailure("Rename failed", new Error("Name taken"));
    showFailure("Rename failed", new Error(""));
    showFailure("Rename failed", "offline", "Check your connection.");
    expect(toast.mock.calls).toEqual([
      [{ title: "Rename failed", message: "Name taken", tone: "error" }],
      [{ title: "Rename failed", message: "Please try again.", tone: "error" }],
      [
        {
          title: "Rename failed",
          message: "Check your connection.",
          tone: "error",
        },
      ],
    ]);
  });

  it("confirm a success with an optional message", () => {
    showSuccess("Saved");
    showSuccess("Copied", "The key is on the clipboard.");
    expect(toast.mock.calls).toEqual([
      [{ title: "Saved", tone: "success" }],
      [
        {
          title: "Copied",
          message: "The key is on the clipboard.",
          tone: "success",
        },
      ],
    ]);
    expect(toast.mock.calls[0]?.[0]).not.toHaveProperty("message");
  });
});

describe("usePageActions", () => {
  function deferred() {
    let resolve: () => void = () => undefined;
    const promise = new Promise<void>((done) => {
      resolve = done;
    });
    return { promise, resolve };
  }

  it("marks the action busy while it runs, reloads and confirms", async () => {
    const reload = jest.fn(() => Promise.resolve());
    const { result } = renderHook(() => usePageActions(reload));
    const action = deferred();
    let running: Promise<void> = Promise.resolve();
    act(() => {
      running = result.current.run("delete", () => action.promise, "Deleted");
    });
    expect(result.current.busy).toBe("delete");
    expect(reload).not.toHaveBeenCalled();
    await act(async () => {
      action.resolve();
      await running;
    });
    expect(result.current.busy).toBeNull();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(toast).toHaveBeenCalledWith({ title: "Deleted", tone: "success" });
  });

  it("reports a failed action or reload and clears the busy state", async () => {
    const reload = jest.fn(() => Promise.reject(new Error("Reload failed")));
    const { result } = renderHook(() => usePageActions(reload));
    await act(() =>
      result.current.run(
        "stop",
        () => Promise.reject(new Error("Busy")),
        "Stopped",
      ),
    );
    expect(reload).not.toHaveBeenCalled();
    await act(() =>
      result.current.run("start", () => Promise.resolve(), "Started"),
    );
    expect(toast.mock.calls).toEqual([
      [{ title: "The action failed", message: "Busy", tone: "error" }],
      [{ title: "The action failed", message: "Reload failed", tone: "error" }],
    ]);
    expect(result.current.busy).toBeNull();
  });

  it("clears the busy state of tracked work that throws and passes the error on", async () => {
    const { result } = renderHook(() =>
      usePageActions(() => Promise.resolve()),
    );
    let failure: unknown;
    await act(async () => {
      await result.current
        .track("save", () => Promise.reject(new Error("Disk full")))
        .catch((error: unknown) => {
          failure = error;
        });
    });
    expect(failure).toEqual(new Error("Disk full"));
    expect(result.current.busy).toBeNull();
    expect(toast).not.toHaveBeenCalled();
  });
});

it("shows a switch's wanted value while it is saved, then what is stored", async () => {
  let finish: () => void = () => undefined;
  const save = jest.fn(
    () =>
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
  );
  const { result } = renderHook(() => useSavedSwitch(save));
  expect(result.current(false)).toMatchObject({
    value: false,
    disabled: false,
  });
  act(() => {
    result.current(false).onChange(true);
  });
  expect(save).toHaveBeenCalledWith(true);
  expect(result.current(false)).toMatchObject({ value: true, disabled: true });
  await act(async () => {
    finish();
    await Promise.resolve();
  });
  expect(result.current(true)).toMatchObject({ value: true, disabled: false });
  expect(toast).not.toHaveBeenCalled();
});

it("puts a switch back to the stored value when saving fails", async () => {
  const save = () => Promise.reject(new Error("Not allowed."));
  const { result } = renderHook(() => useSavedSwitch(save));
  await act(async () => {
    result.current(true).onChange(false);
    await Promise.resolve();
  });
  expect(result.current(true)).toMatchObject({ value: true, disabled: false });
  expect(toast).toHaveBeenCalledWith({
    title: "Setting not saved",
    message: "Not allowed.",
    tone: "error",
  });
});
