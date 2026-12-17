import { act, renderHook } from "@testing-library/react-native";
import type { AuthUser } from "@opencuria/client/types/account";
import { signedIn } from "./session.fixtures";
import { useSessionState } from "./sessionState";

jest.mock("expo-secure-store", () => ({
  getItemAsync: jest.fn(() => Promise.resolve(null)),
  setItemAsync: jest.fn(() => Promise.resolve()),
  deleteItemAsync: jest.fn(() => Promise.resolve()),
}));

const user: AuthUser = {
  id: 7,
  email: "ada@example.com",
  first_name: "Ada",
  last_name: "",
  is_instance_admin: false,
  has_password: true,
  organizations: [],
};

describe("useSessionState", () => {
  it("starts booting, signed out and online", () => {
    const { result } = renderHook(() => useSessionState());
    expect(result.current.state).toEqual({
      booting: true,
      signingIn: false,
      session: null,
      client: null,
      user: null,
      organizations: [],
      error: null,
      sessionExpired: false,
      offline: false,
      reconnecting: false,
    });
  });

  it("keeps the same handles for the provider's whole life", () => {
    const { result, rerender } = renderHook(() => useSessionState());
    const { handles, state } = result.current;
    act(() => {
      handles.setError("Offline");
    });
    rerender({});
    expect(result.current.handles).toBe(handles);
    expect(result.current.state).not.toBe(state);
    expect(result.current.state.error).toBe("Offline");
  });

  it("writes the session and the offline flag to their refs ahead of the next render", () => {
    const { result } = renderHook(() => useSessionState());
    const { handles } = result.current;
    const session = signedIn();
    act(() => {
      handles.setCurrentSession(session);
      expect(handles.sessionRef.current).toBe(session);
      handles.setOffline(true);
      expect(handles.offlineRef.current).toBe(true);
    });
    expect(result.current.state).toMatchObject({ session, offline: true });
    act(() => {
      handles.setOffline(false);
    });
    expect(handles.offlineRef.current).toBe(false);
    expect(result.current.state.offline).toBe(false);
  });

  it("follows the rendered user in its ref", () => {
    const { result } = renderHook(() => useSessionState());
    const { handles } = result.current;
    act(() => {
      handles.setUser(user);
    });
    expect(handles.userRef.current).toBe(user);
    act(() => {
      handles.setUser(null);
    });
    expect(handles.userRef.current).toBeNull();
  });

  it("keeps the state object while nothing changed", () => {
    const { result, rerender } = renderHook(() => useSessionState());
    const { state } = result.current;
    rerender({});
    expect(result.current.state).toBe(state);
  });
});
