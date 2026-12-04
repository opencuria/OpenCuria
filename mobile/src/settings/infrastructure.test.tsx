import { Text } from "react-native";
import { act, render, screen } from "@testing-library/react-native";
import { isOrganizationAdmin } from "./profile";
import { ResourceStore, useResource } from "./resources";
import { useAutosave, autosaveText } from "./useAutosave";
import { actAsync } from "../ui/testing.fixtures";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

describe("profile", () => {
  it("derives admin from the active organization's role", () => {
    const organizations = [
      { id: "a", name: "A", slug: "a", role: "admin", created_at: "" },
      { id: "b", name: "B", slug: "b", role: "member", created_at: "" },
    ];
    expect(isOrganizationAdmin(organizations, "a")).toBe(true);
    expect(isOrganizationAdmin(organizations, "b")).toBe(false);
    expect(isOrganizationAdmin(organizations, null)).toBe(false);
  });
});

describe("resources", () => {
  it("shares one load between pages and lets a save win over a slower load", async () => {
    const store = new ResourceStore();
    let finish!: (value: string) => void;
    const loader = jest.fn(
      () => new Promise<string>((resolve) => (finish = resolve)),
    );
    void store.load("skills", loader);
    void store.load("skills", loader);
    expect(loader).toHaveBeenCalledTimes(1);
    store.set("skills", "saved");
    await actAsync(() => {
      finish("stale");
    });
    expect(store.get("skills").data).toBe("saved");
  });

  it("reloads mounted pages after an invalidation", async () => {
    const store = new ResourceStore();
    let version = 0;
    function Page() {
      const resource = useResource(store, "credentials:list", () =>
        Promise.resolve(++version),
      );
      return <Text>{`version ${String(resource.data ?? 0)}`}</Text>;
    }
    render(<Page />);
    expect(await screen.findByText("version 1")).toBeTruthy();
    act(() => {
      store.invalidate("credentials");
    });
    expect(await screen.findByText("version 2")).toBeTruthy();
  });
});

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
