import type { SetStateAction } from "react";
import { AppState } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { useDesktopViewer } from "./desktopSession";
import { fakeClient } from "./desktopClient.fixtures";
import { testViewport } from "./desktopViewport.fixtures";
import type { Size } from "./pointerMath";
import { PointerMirror } from "./pointerMirror";
import { useViewerPage } from "./useViewerPage";
import { pointerCommand } from "./viewerBridge";

jest.mock("expo-crypto", () => ({
  randomUUID: () => "11111111-2222-4333-8444-555555555555",
}));

async function flush() {
  for (let index = 0; index < 8; index += 1)
    await act(async () => {
      await Promise.resolve();
    });
}

function renderPage(client: OpenCuriaClient, active = true) {
  const pointer = new PointerMirror(testViewport(), { x: 30, y: 40 });
  const setFb = jest.fn<undefined, [SetStateAction<Size>]>();
  const rendered = renderHook(
    ({ on }: { on: boolean }) => {
      const viewer = useDesktopViewer(client, "ws", on);
      return useViewerPage({
        client,
        workspaceId: "ws",
        viewer,
        pointer,
        setFb,
      });
    },
    { initialProps: { on: active } },
  );
  return { ...rendered, pointer, setFb };
}

beforeEach(() => {
  jest.useFakeTimers({
    doNotFake: ["queueMicrotask", "nextTick", "setImmediate"],
  });
});
afterEach(() => {
  jest.clearAllTimers();
  jest.useRealTimers();
});

describe("useViewerPage", () => {
  it("opens the viewer page with a single-use ticket once the lease is held", async () => {
    const fake = fakeClient();
    const { result } = renderPage(fake.client);
    await flush();
    expect(result.current.proxyUrl).toBe("/ws/desktop/ws/");
    expect(fake.desktop.viewerUrl).toHaveBeenCalledWith(
      "ws",
      "/ws/desktop/ws/",
      expect.objectContaining({
        viewer_client_id: "11111111-2222-4333-8444-555555555555",
      }),
      expect.anything(),
    );
    expect(result.current.url).toBe(
      "https://curia.test/ws/desktop/ws/?intent_revision=1",
    );
    expect(result.current.viewerStatus).not.toBe("connected");
  });

  it("waits for the lease before asking for a ticket", async () => {
    const fake = fakeClient();
    const { result } = renderPage(fake.client, false);
    await flush();
    expect(result.current.proxyUrl).toBeNull();
    expect(result.current.url).toBe("");
    expect(fake.desktop.viewerUrl).not.toHaveBeenCalled();
  });

  it("puts the remote pointer where the native one is and takes the framebuffer size", async () => {
    const fake = fakeClient();
    const { result, setFb } = renderPage(fake.client);
    await flush();
    const injected: string[] = [];
    Object.assign(result.current.screenRef, {
      current: { inject: (script: string) => injected.push(script) },
    });
    act(() => {
      result.current.onMessage('{"type":"state","state":"connected"}');
    });
    expect(result.current.viewerStatus).toBe("connected");
    expect(injected).toEqual([pointerCommand(30, 40, 0)]);
    act(() => {
      result.current.onMessage(
        '{"type":"framebuffer","width":1600,"height":900}',
      );
    });
    expect(injected).toHaveLength(2);
    const update = setFb.mock.calls.at(-1)?.[0];
    if (typeof update !== "function") throw new Error("No size update.");
    const same = { width: 1600, height: 900 };
    expect(update(same)).toBe(same);
    expect(update({ width: 1, height: 1 })).toEqual(same);
  });

  it("shows the remote cursor image and ignores unknown messages", async () => {
    const fake = fakeClient();
    const { result } = renderPage(fake.client);
    await flush();
    act(() => {
      result.current.onMessage(
        '{"type":"cursor","image":"data:image/png;base64,AA","width":8,"height":8,"hotX":1,"hotY":2}',
      );
    });
    expect(result.current.cursor).toEqual({
      uri: "data:image/png;base64,AA",
      width: 8,
      height: 8,
      hotX: 1,
      hotY: 2,
    });
    act(() => {
      result.current.onMessage("not json");
      result.current.onMessage(
        '{"type":"cursor","image":null,"width":0,"height":0,"hotX":0,"hotY":0}',
      );
    });
    expect(result.current.cursor).toBeNull();
  });

  it("asks for the desktop again on retry before it has a route", async () => {
    const fake = fakeClient();
    const { result } = renderPage(fake.client, false);
    await flush();
    act(() => {
      result.current.retry();
    });
    await flush();
    expect(fake.desktop.start).toHaveBeenCalledTimes(1);
  });

  it("marks the viewer disconnected when no ticket can be had", async () => {
    const fake = fakeClient();
    fake.desktop.viewerUrl.mockRejectedValue(new Error("expired"));
    const { result } = renderPage(fake.client);
    await flush();
    expect(result.current.url).toBe("");
    expect(result.current.viewerStatus).toBe("disconnected");
  });

  it("loses a connected page that fails and connects again", async () => {
    const fake = fakeClient();
    const { result } = renderPage(fake.client);
    await flush();
    expect(result.current.viewerStatus).toBe("connecting");
    act(() => {
      result.current.onMessage('{"type":"state","state":"connected"}');
    });
    act(() => {
      result.current.onLoadError();
    });
    expect(result.current.viewerStatus).toBe("disconnected");
  });

  it("brings a lost viewer back at once when the server or its runner returns", async () => {
    Object.assign(AppState, { currentState: "active" });
    const fake = fakeClient();
    const { result } = renderPage(fake.client);
    await flush();
    const lose = () => {
      act(() => {
        result.current.onMessage('{"type":"state","state":"connected"}');
      });
      act(() => {
        result.current.onMessage('{"type":"state","state":"disconnected"}');
      });
      expect(result.current.viewerStatus).toBe("disconnected");
    };
    lose();
    const { viewerKey } = result.current;
    act(() => {
      fake.reconnect();
    });
    await flush();
    expect(result.current.viewerStatus).toBe("connecting");
    expect(result.current.viewerKey).not.toBe(viewerKey);

    lose();
    act(() => {
      fake.emit("runner:online", { workspace_id: "other" });
    });
    expect(result.current.viewerStatus).toBe("disconnected");
    act(() => {
      fake.emit("runner:online", { workspace_id: "ws" });
    });
    await flush();
    expect(result.current.viewerStatus).toBe("connecting");
  });

  it("checks the lease of a viewer that is still connected", async () => {
    const fake = fakeClient();
    const { result, unmount } = renderPage(fake.client);
    await flush();
    act(() => {
      result.current.onMessage('{"type":"state","state":"connected"}');
    });
    const renewals = fake.desktop.renew.mock.calls.length;
    act(() => {
      fake.reconnect();
    });
    await flush();
    expect(result.current.viewerStatus).toBe("connected");
    expect(fake.desktop.renew.mock.calls.length).toBeGreaterThan(renewals);
    unmount();
  });
});
