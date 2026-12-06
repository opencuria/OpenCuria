import { Text } from "react-native";
import { act, render, screen } from "@testing-library/react-native";
import { ResourceStore, useResource } from "./resources";
import { actAsync } from "../ui/testing.fixtures";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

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
