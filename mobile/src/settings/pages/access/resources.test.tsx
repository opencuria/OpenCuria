import { act, waitFor } from "@testing-library/react-native";
import {
  mockClient,
  renderSettingsHook,
  testCredential,
  testService,
} from "../../testUtils";
import { key, permissions } from "./apiKeys.fixtures";
import { catalog } from "./plugins.fixtures";
import {
  invalidateActiveServices,
  useActiveServices,
  useApiKeys,
  useCredentials,
  useOrganizationServices,
  usePlugins,
} from "./resources";

function client() {
  return mockClient({
    plugins: { list: jest.fn(() => Promise.resolve(catalog)) },
    credentials: {
      list: jest.fn(() => Promise.resolve([testCredential({})])),
      listServices: jest.fn(() => Promise.resolve([testService({})])),
    },
    credentialServices: {
      list: jest.fn(() =>
        Promise.resolve([
          testService({}),
          testService({ id: "off", is_active: false }),
        ]),
      ),
    },
    apiKeys: {
      list: jest.fn(() => Promise.resolve([key()])),
      permissions: jest.fn(() => Promise.resolve(permissions)),
    },
  });
}

describe("access resources", () => {
  it("load plugins, credentials and the organization's services from the client", async () => {
    const api = client();
    const plugins = renderSettingsHook(() => usePlugins(), { client: api });
    const credentials = renderSettingsHook(() => useCredentials(), {
      client: api,
    });
    const services = renderSettingsHook(() => useOrganizationServices(), {
      client: api,
    });
    await waitFor(() => {
      expect(plugins.result.current.data).toBe(catalog);
      expect(credentials.result.current.data).toHaveLength(1);
      expect(services.result.current.data).toHaveLength(2);
    });
  });

  it("load an API key list with the permissions a key can have", async () => {
    const { result } = renderSettingsHook(() => useApiKeys(), {
      client: client(),
    });
    await waitFor(() => {
      expect(result.current.keys.data).toEqual([key()]);
      expect(result.current.permissions.data).toBe(permissions);
    });
  });

  it("share one load between pages and reload active services once invalidated", async () => {
    const api = client();
    const page = renderSettingsHook(
      () => ({ list: useActiveServices(), again: useActiveServices() }),
      { client: api },
    );
    await waitFor(() => {
      expect(page.result.current.list.data).toHaveLength(1);
    });
    expect(api.credentials.listServices).toHaveBeenCalledTimes(1);
    act(() => {
      invalidateActiveServices(page.environment.resources);
    });
    await waitFor(() => {
      expect(api.credentials.listServices).toHaveBeenCalledTimes(2);
    });
  });

  it("report a failed load", async () => {
    const api = client();
    jest
      .mocked(api.plugins.list)
      .mockRejectedValueOnce(new Error("Plugins are unavailable"));
    const { result } = renderSettingsHook(() => usePlugins(), { client: api });
    await waitFor(() => {
      expect(result.current.error).toBe("Plugins are unavailable");
    });
  });
});
