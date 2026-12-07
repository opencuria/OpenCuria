import { Text } from "react-native";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { SheetHeader, settle, useRequestPage } from "./SheetHeader";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const request = (id: string) => ({ request_id: id });

describe("useRequestPage", () => {
  it("pages through the requests and starts over for a new first request", () => {
    const hook = renderHook(
      ({ requests }: { requests: { request_id: string }[] }) =>
        useRequestPage(requests),
      {
        initialProps: { requests: [request("a"), request("b"), request("c")] },
      },
    );
    expect(hook.result.current.request).toEqual(request("a"));
    act(() => {
      hook.result.current.setPage(2);
    });
    expect(hook.result.current.request).toEqual(request("c"));
    // An answered request leaves: the page stays within the rest.
    hook.rerender({ requests: [request("a"), request("b")] });
    expect(hook.result.current).toMatchObject({
      page: 1,
      request: request("b"),
    });
    hook.rerender({ requests: [request("x"), request("b")] });
    expect(hook.result.current).toMatchObject({
      page: 0,
      request: request("x"),
    });
    // The new requests page as before.
    act(() => {
      hook.result.current.setPage(1);
    });
    expect(hook.result.current.request).toEqual(request("b"));
    hook.rerender({ requests: [] });
    expect(hook.result.current).toMatchObject({ page: 0, request: undefined });
  });
});

describe("SheetHeader", () => {
  function header(props: Partial<Parameters<typeof SheetHeader>[0]> = {}) {
    const onPage = jest.fn();
    const onToggleCollapsed = jest.fn();
    render(
      <ThemeProvider>
        <SheetHeader
          icon={<Text>?</Text>}
          title="Questions"
          noun="question"
          page={0}
          total={3}
          onPage={onPage}
          busy={false}
          collapsed={false}
          onToggleCollapsed={onToggleCollapsed}
          {...props}
        />
      </ThemeProvider>,
    );
    return { onPage, onToggleCollapsed };
  }

  it("pages between requests within their range", () => {
    const { onPage } = header({ page: 1 });
    expect(screen.getByText("2 of 3")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Previous question" }));
    fireEvent.press(screen.getByRole("button", { name: "Next question" }));
    expect(onPage.mock.calls).toEqual([[0], [2]]);
  });

  it("cannot page past the ends or while busy", () => {
    header({ page: 0 });
    expect(
      screen.getByRole("button", { name: "Previous question" }),
    ).toBeDisabled();
    header({ page: 2 });
    expect(
      screen.getAllByRole("button", { name: "Next question" }).at(-1),
    ).toBeDisabled();
    header({ page: 1, busy: true });
    expect(
      screen.getAllByRole("button", { name: "Next question" }).at(-1),
    ).toBeDisabled();
  });

  it("has no pager for a single request and shows its badge", () => {
    header({ total: 1, badge: "Plan" });
    expect(screen.queryByRole("button", { name: "Next question" })).toBeNull();
    expect(screen.getByText("Plan")).toBeTruthy();
  });

  it("folds and unfolds the sheet", () => {
    const { onToggleCollapsed } = header();
    fireEvent.press(screen.getByRole("button", { name: "Hide questions" }));
    expect(onToggleCollapsed).toHaveBeenCalled();
    header({ collapsed: true });
    expect(screen.getByRole("button", { name: "Show questions" })).toBeTruthy();
  });
});

describe("settle", () => {
  it("leaves a failed gate action to the host", async () => {
    await expect(
      settle(() => Promise.reject(new Error("Offline"))),
    ).resolves.toBeUndefined();
    const action = jest.fn();
    await settle(action);
    expect(action).toHaveBeenCalled();
  });
});
