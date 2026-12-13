import { act, renderHook } from "@testing-library/react-native";
import { mockClient } from "../../testUtils";
import { useChatGptLogin } from "./useChatGptLogin";

const started = {
  expires_in: 900,
  flow_id: "flow-1",
  user_code: "ABCD-1234",
  verification_url: "https://auth.openai.com/device",
  interval: 2,
};

type Status = "pending" | "connected" | "cancelled" | "denied" | "expired";

function client(statuses: Status[] = []) {
  return mockClient({
    providerAccounts: {
      startChatGptOAuth: jest.fn(() => Promise.resolve(started)),
      chatGptOAuthStatus: jest.fn(() =>
        Promise.resolve({
          account_id: "",
          status: statuses.shift() ?? "pending",
        }),
      ),
      cancelChatGptOAuth: jest.fn(() => Promise.resolve()),
    },
  });
}

async function advance(seconds: number) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(seconds * 1000);
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe("useChatGptLogin", () => {
  it("shows the device code and polls at the server's interval until connected", async () => {
    const api = client(["pending", "connected"]);
    const onConnected = jest.fn();
    const { result } = renderHook(() => useChatGptLogin(api, onConnected));
    await act(() => result.current.start({ label: "Work", shared: false }));
    expect(api.providerAccounts.startChatGptOAuth).toHaveBeenCalledWith({
      label: "Work",
      shared: false,
    });
    expect(result.current).toMatchObject({
      pending: true,
      starting: false,
      userCode: "ABCD-1234",
      verificationUrl: "https://auth.openai.com/device",
    });
    await advance(1.9);
    expect(api.providerAccounts.chatGptOAuthStatus).not.toHaveBeenCalled();
    await advance(0.1);
    await advance(2);
    expect(api.providerAccounts.chatGptOAuthStatus).toHaveBeenCalledTimes(2);
    expect(onConnected).toHaveBeenCalledTimes(1);
    expect(result.current).toMatchObject({ pending: false, error: null });
    await advance(10);
    expect(api.providerAccounts.chatGptOAuthStatus).toHaveBeenCalledTimes(2);
  });

  it("explains a denied or expired code and a failed poll", async () => {
    for (const [statuses, error] of [
      [["denied"], "Authorization was denied. Try again when ready."],
      [["expired"], "The authorization code expired. Start a new connection."],
    ] as const) {
      const api = client([...statuses]);
      const { result } = renderHook(() => useChatGptLogin(api, jest.fn()));
      await act(() => result.current.start({ label: "", shared: false }));
      await advance(2);
      expect(result.current).toMatchObject({ pending: false, error });
    }
    const failingApi = client();
    jest
      .mocked(failingApi.providerAccounts.chatGptOAuthStatus)
      .mockRejectedValueOnce(new Error("Server down"));
    const failing = renderHook(() => useChatGptLogin(failingApi, jest.fn()));
    await act(() => failing.result.current.start({ label: "", shared: false }));
    await advance(2);
    expect(failing.result.current).toMatchObject({
      pending: false,
      error: "Server down",
    });
  });

  it("reports a start that fails or cannot be scoped to the account", async () => {
    const api = client();
    jest
      .mocked(api.providerAccounts.startChatGptOAuth)
      .mockRejectedValueOnce(new Error("No ChatGPT plan"))
      .mockResolvedValueOnce({ ...started, flow_id: "" });
    const { result } = renderHook(() => useChatGptLogin(api, jest.fn()));
    await act(() => result.current.start({ label: "", shared: false }));
    expect(result.current).toMatchObject({
      starting: false,
      pending: false,
      error: "No ChatGPT plan",
    });
    await act(() => result.current.start({ label: "", shared: false }));
    expect(result.current.error).toBe(
      "OAuth flow could not be scoped to this account.",
    );
  });

  it("polls at least every second", async () => {
    const api = client(["connected"]);
    jest
      .mocked(api.providerAccounts.startChatGptOAuth)
      .mockResolvedValueOnce({ ...started, interval: 0.2 });
    const { result } = renderHook(() => useChatGptLogin(api, jest.fn()));
    await act(() => result.current.start({ label: "", shared: false }));
    await advance(0.9);
    expect(api.providerAccounts.chatGptOAuthStatus).not.toHaveBeenCalled();
    await advance(0.1);
    expect(api.providerAccounts.chatGptOAuthStatus).toHaveBeenCalledTimes(1);
  });

  it("cancels the flow on the server, stops polling and drops a late answer", async () => {
    let answer: (value: { account_id: string; status: Status }) => void = () =>
      undefined;
    const api = client();
    jest.mocked(api.providerAccounts.chatGptOAuthStatus).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    const onConnected = jest.fn();
    const { result } = renderHook(() => useChatGptLogin(api, onConnected));
    await act(() => result.current.start({ label: "", shared: false }));
    await advance(2);
    act(() => {
      result.current.cancel();
    });
    expect(api.providerAccounts.cancelChatGptOAuth).toHaveBeenCalledWith(
      "flow-1",
    );
    expect(result.current).toMatchObject({ pending: false, starting: false });
    await act(async () => {
      answer({ account_id: "", status: "connected" });
      await Promise.resolve();
    });
    await advance(10);
    expect(onConnected).not.toHaveBeenCalled();
    expect(api.providerAccounts.chatGptOAuthStatus).toHaveBeenCalledTimes(1);
  });

  it("never polls a flow cancelled before its first interval", async () => {
    const api = client();
    const { result } = renderHook(() => useChatGptLogin(api, jest.fn()));
    await act(() => result.current.start({ label: "", shared: false }));
    act(() => {
      result.current.cancel();
    });
    await advance(10);
    expect(api.providerAccounts.chatGptOAuthStatus).not.toHaveBeenCalled();
  });

  it("cancels a flow that started after a newer start or once the page is gone", async () => {
    let finish: (value: typeof started) => void = () => undefined;
    const api = client();
    jest.mocked(api.providerAccounts.startChatGptOAuth).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const { result, unmount } = renderHook(() =>
      useChatGptLogin(api, jest.fn()),
    );
    let first: Promise<void> = Promise.resolve();
    act(() => {
      first = result.current.start({ label: "", shared: false });
    });
    expect(result.current.starting).toBe(true);
    await act(() => result.current.start({ label: "", shared: false }));
    await act(async () => {
      finish({ ...started, flow_id: "flow-old" });
      await first;
    });
    expect(api.providerAccounts.cancelChatGptOAuth).toHaveBeenCalledWith(
      "flow-old",
    );
    expect(result.current.userCode).toBe("ABCD-1234");
    unmount();
    expect(api.providerAccounts.cancelChatGptOAuth).toHaveBeenLastCalledWith(
      "flow-1",
    );
  });

  it("leaves a flow to expire when cancelling it fails", async () => {
    const api = client();
    jest
      .mocked(api.providerAccounts.cancelChatGptOAuth)
      .mockRejectedValue(new Error("offline"));
    const { result } = renderHook(() => useChatGptLogin(api, jest.fn()));
    await act(() => result.current.start({ label: "", shared: false }));
    act(() => {
      result.current.cancel();
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.pending).toBe(false);
  });
});
