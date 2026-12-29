import { act, waitFor } from "@testing-library/react-native";
import {
  buildCapturedImage,
  buildImageDefinition,
  buildListedRunnerBuild,
} from "@opencuria/client/types/images.fixtures";
import {
  buildRunner,
  buildRunnerStorage,
  buildRunnerSystemMetrics,
} from "@opencuria/client/types/runners.fixtures";
import { mockClient, renderSettingsHook } from "../../testUtils";
import {
  invalidateBuilds,
  invalidateRunnerStorage,
  useCapturedImages,
  useImageDefinitions,
  useLatestMetrics,
  useLiveRunners,
  useRunner,
  useRunnerBuilds,
  useRunnerMetrics,
  useRunnerStorage,
  useRunners,
} from "./resources";

const runners = [buildRunner({ id: "r1" }), buildRunner({ id: "r2" })];
const metrics = buildRunnerSystemMetrics({
  runner_id: "r1",
  cpu_usage_percent: 5,
});

const ids = (entries: { id: string }[] | undefined) =>
  entries?.map((entry) => entry.id);

function client() {
  return mockClient({
    images: {
      listCaptured: jest.fn(() => Promise.resolve([buildCapturedImage()])),
      listDefinitions: jest.fn(() =>
        Promise.resolve([
          buildImageDefinition({ id: "shown", status: "active" }),
          buildImageDefinition({ id: "gone", status: "deleted" }),
        ]),
      ),
      listRunnerBuilds: jest.fn(() =>
        Promise.resolve([buildListedRunnerBuild()]),
      ),
    },
    runners: {
      list: jest.fn(() => Promise.resolve(runners)),
      latestMetrics: jest.fn((id: string) =>
        id === "r1"
          ? Promise.resolve(metrics)
          : Promise.reject(new Error("none")),
      ),
      storage: jest.fn(() => Promise.resolve(buildRunnerStorage())),
    },
  });
}

describe("infrastructure resources", () => {
  it("load captured images and hide deleted image definitions", async () => {
    const api = client();
    const images = renderSettingsHook(() => useCapturedImages(), {
      client: api,
    });
    const definitions = renderSettingsHook(() => useImageDefinitions(), {
      client: api,
    });
    await waitFor(() => {
      expect(images.result.current.data).toHaveLength(1);
      expect(ids(definitions.result.current.data)).toEqual(["shown"]);
    });
  });

  it("find one runner among the loaded runners", async () => {
    const { result } = renderSettingsHook(() => useRunner("r2"), {
      client: client(),
    });
    expect(result.current.runner).toBeUndefined();
    await waitFor(() => {
      expect(result.current.runner?.id).toBe("r2");
    });
    expect(result.current.runners.data).toBe(runners);
  });

  it("keep a page's runners current: every 10 seconds and with each update step", async () => {
    jest.useFakeTimers();
    const api = client();
    let told: () => void = () => undefined;
    const off = jest.fn();
    api.realtime.on = jest.fn((event: string, listener: () => void) => {
      if (event === "runner:update_changed") told = listener;
      return off;
    });
    const page = renderSettingsHook(
      () => {
        const shown = useRunners();
        useLiveRunners(shown);
        return shown;
      },
      { client: api },
    );
    const settled = () => act(() => jest.advanceTimersByTimeAsync(0));
    await settled();
    expect(api.runners.list).toHaveBeenCalledTimes(1);
    act(told);
    await settled();
    expect(api.runners.list).toHaveBeenCalledTimes(2);
    await act(() => jest.advanceTimersByTimeAsync(10_000));
    expect(api.runners.list).toHaveBeenCalledTimes(3);
    page.unmount();
    expect(off).toHaveBeenCalled();
    jest.useRealTimers();
  });

  it("reload a definition's builds and the definition list after a build changed", async () => {
    const api = client();
    const page = renderSettingsHook(
      () => ({
        builds: useRunnerBuilds("d1"),
        definitions: useImageDefinitions(),
      }),
      { client: api },
    );
    await waitFor(() => {
      expect(page.result.current.builds.data).toHaveLength(1);
      expect(page.result.current.definitions.data).toHaveLength(1);
    });
    expect(api.images.listRunnerBuilds).toHaveBeenCalledWith("d1");
    act(() => {
      invalidateBuilds(page.environment.resources, "d1");
    });
    await waitFor(() => {
      expect(api.images.listRunnerBuilds).toHaveBeenCalledTimes(2);
      expect(api.images.listDefinitions).toHaveBeenCalledTimes(2);
    });
  });

  it("reload every runner's storage after an operation, none it does not manage", async () => {
    const api = client();
    const page = renderSettingsHook(
      () => ({
        one: useRunnerStorage("r1", true),
        two: useRunnerStorage("r2", true),
        other: useRunnerStorage("r3", false),
      }),
      { client: api },
    );
    await waitFor(() => {
      expect(page.result.current.two.data).toBeDefined();
    });
    act(() => {
      invalidateRunnerStorage(page.environment.resources);
    });
    await waitFor(() => {
      expect(api.runners.storage).toHaveBeenCalledTimes(4);
    });
    expect(api.runners.storage).not.toHaveBeenCalledWith("r3");
  });

  it("load one runner's metrics and each runner's latest sample, none where it fails", async () => {
    const api = client();
    const one = renderSettingsHook(() => useRunnerMetrics("r1"), {
      client: api,
    });
    const latest = renderSettingsHook(() => useLatestMetrics(["r1", "r2"]), {
      client: api,
    });
    await waitFor(() => {
      expect(one.result.current.data).toBe(metrics);
      expect(latest.result.current.data).toEqual({ r1: metrics, r2: null });
    });
  });

  it("load no metrics without runners", async () => {
    const api = client();
    const { result } = renderSettingsHook(() => useLatestMetrics([]), {
      client: api,
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.data).toBeUndefined();
    expect(api.runners.latestMetrics).not.toHaveBeenCalled();
  });
});
