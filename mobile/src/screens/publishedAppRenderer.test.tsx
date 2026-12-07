import { render, renderHook, screen } from "@testing-library/react-native";
import type { PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import { appsState } from "../apps/apps.fixtures";
import type { AppsState } from "../apps/useApps";
import { usePublishedAppRenderer } from "./publishedAppRenderer";

const mockCards: { reference: PublishedAppReference; apps: unknown }[] = [];
jest.mock("../apps/PublishedAppCard", () => ({
  PublishedAppCard: (props: {
    reference: PublishedAppReference;
    apps: unknown;
  }) => {
    mockCards.push(props);
    return null;
  },
}));

const reference: PublishedAppReference = {
  appId: "todo",
  versionId: "v1",
  name: "Todo",
  version: 1,
  versionName: "1.0.0",
};

describe("usePublishedAppRenderer", () => {
  it("renders a sent app as a card with the apps state", () => {
    const apps = appsState();
    const { result } = renderHook(() => usePublishedAppRenderer(apps));
    render(<>{result.current(reference)}</>);
    expect(mockCards).toEqual([{ reference, apps }]);
    expect(screen.toJSON()).toBeNull();
  });

  it("keeps the renderer while the apps state stays the same", () => {
    const first = appsState();
    const hook = renderHook(
      ({ apps }: { apps: AppsState }) => usePublishedAppRenderer(apps),
      { initialProps: { apps: first } },
    );
    const renderer = hook.result.current;
    hook.rerender({ apps: first });
    expect(hook.result.current).toBe(renderer);
    hook.rerender({ apps: appsState() });
    expect(hook.result.current).not.toBe(renderer);
  });
});
