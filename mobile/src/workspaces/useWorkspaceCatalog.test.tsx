import { act, renderHook } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { actAsync } from "../ui/testing.fixtures";
import { useWorkspaceCatalog } from "./useWorkspaceCatalog";
import {
  asClient,
  mockClient,
  plugin,
  runner,
  token,
} from "./workspaces.fixtures";

function renderCatalog(client: OpenCuriaClient, active = true) {
  return renderHook(
    ({ current, on }: { current: OpenCuriaClient; on: boolean }) =>
      useWorkspaceCatalog(current, on),
    { initialProps: { current: client, on: active } },
  );
}

describe("useWorkspaceCatalog", () => {
  it("loads runners, plugins, credentials and images with builds per definition", async () => {
    const client = mockClient();
    const { result } = renderCatalog(asClient(client));
    expect(result.current.loading).toBe(true);
    await actAsync(() => undefined);
    expect(result.current).toMatchObject({
      runners: [runner],
      plugins: [plugin],
      credentials: [token],
      ready: true,
      loading: false,
      error: null,
      imageError: null,
    });
    expect(result.current.capturedImages.map((image) => image.id)).toEqual([
      "image-1",
    ]);
    expect(result.current.definitions.map((entry) => entry.id)).toEqual([
      "def-ubuntu",
    ]);
    expect(client.images.listRunnerBuilds).toHaveBeenCalledWith("def-ubuntu");
    expect(
      result.current.buildsByDefinition["def-ubuntu"]?.map((build) => build.id),
    ).toEqual(["build"]);
  });

  it("waits until active", async () => {
    const client = mockClient();
    const { result, rerender } = renderCatalog(asClient(client), false);
    await actAsync(() => undefined);
    expect(client.runners.list).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ ready: false, loading: false });
    rerender({ current: asClient(client), on: true });
    await actAsync(() => undefined);
    expect(result.current.ready).toBe(true);
  });

  it("blocks saving when plugins or credentials fail, until a retry", async () => {
    const client = mockClient();
    client.credentials.list.mockRejectedValueOnce(new Error("Vault sealed"));
    const { result } = renderCatalog(asClient(client));
    await actAsync(() => undefined);
    expect(result.current).toMatchObject({
      ready: false,
      error: "Vault sealed",
      imageError: null,
      credentials: [],
      plugins: [plugin],
    });
    await act(() => result.current.reload());
    expect(result.current).toMatchObject({ ready: true, error: null });
  });

  it("keeps the selection usable when only images or runners fail", async () => {
    const client = mockClient();
    // A synchronous throw rejects only its own catalog.
    client.images.listCaptured.mockImplementationOnce(() => {
      throw new Error("");
    });
    const { result } = renderCatalog(asClient(client));
    await actAsync(() => undefined);
    expect(result.current).toMatchObject({
      ready: true,
      error: null,
      imageError: "Could not load images and runners.",
      capturedImages: [],
      runners: [runner],
    });
    expect(result.current.definitions).toHaveLength(1);
  });

  it("drops the answer of a reload a newer one superseded", async () => {
    const client = mockClient();
    const { result } = renderCatalog(asClient(client));
    await actAsync(() => undefined);
    let stale: (value: unknown[]) => void = () => undefined;
    client.plugins.list.mockReturnValueOnce(
      new Promise((resolve) => {
        stale = resolve;
      }),
    );
    let older: Promise<void> = Promise.resolve();
    act(() => {
      older = result.current.reload();
    });
    client.plugins.list.mockResolvedValueOnce([]);
    await act(() => result.current.reload());
    expect(result.current.plugins).toEqual([]);
    await act(async () => {
      stale([plugin]);
      await older;
    });
    expect(result.current.plugins).toEqual([]);
  });

  it("starts over for another client", async () => {
    const first = mockClient();
    const second = mockClient();
    second.plugins.list.mockResolvedValue([]);
    const { result, rerender } = renderCatalog(asClient(first));
    await actAsync(() => undefined);
    expect(result.current.plugins).toEqual([plugin]);
    rerender({ current: asClient(second), on: true });
    expect(result.current.ready).toBe(false);
    await actAsync(() => undefined);
    expect(result.current.plugins).toEqual([]);
  });
});
