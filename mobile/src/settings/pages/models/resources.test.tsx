import { waitFor } from "@testing-library/react-native";
import { ApiRequestError } from "@opencuria/client/api";
import { mockClient, renderSettingsHook } from "../../testUtils";
import { account, catalog, model } from "./models.fixtures";
import {
  useEngineModels,
  useNativeModels,
  useProviderAccounts,
  useProviderConfig,
  useVoiceSettings,
} from "./resources";

const defaults = {
  small_model: "openrouter/gpt-mini",
  small_effort: "low",
  speech_model: "",
  voice_cleanup_model: "",
};

const voice = {
  available: true,
  cleanup_model: "",
  default_model: "",
  max_audio_bytes: 1,
  max_duration_ms: 1,
  models: [],
  reason: "",
};
const firstIds = (lists: { id: string }[][] | undefined) =>
  lists?.map((list) => list[0]?.id);

function client() {
  return mockClient({
    harness: {
      listEngineModels: jest.fn((engine: string) =>
        engine === "native"
          ? Promise.resolve(catalog)
          : Promise.resolve([model(`${engine}/x`, engine)]),
      ),
      getDefaultConfig: jest.fn(() => Promise.resolve(defaults)),
    },
    providerAccounts: { list: jest.fn(() => Promise.resolve([account()])) },
    agentSettings: {
      getVoiceSettings: jest.fn(() => Promise.resolve(voice)),
    },
  });
}

describe("model resources", () => {
  it("load the native catalog, the engine catalogs and the accounts", async () => {
    const api = client();
    const native = renderSettingsHook(() => useNativeModels(), { client: api });
    const engines = renderSettingsHook(() => useEngineModels(), {
      client: api,
    });
    const accounts = renderSettingsHook(() => useProviderAccounts(), {
      client: api,
    });
    await waitFor(() => {
      expect(native.result.current.data).toBe(catalog);
      expect(firstIds(engines.result.current.data)).toEqual([
        "claude/x",
        "codex/x",
      ]);
      expect(accounts.result.current.data).toEqual([account()]);
    });
  });

  it("treat an unavailable catalog as empty, not as an error", async () => {
    const api = client();
    jest
      .mocked(api.harness.listEngineModels)
      .mockRejectedValue(new Error("No provider"));
    const native = renderSettingsHook(() => useNativeModels(), { client: api });
    const engines = renderSettingsHook(() => useEngineModels(), {
      client: api,
    });
    await waitFor(() => {
      expect(native.result.current.data).toEqual([]);
      expect(engines.result.current.data).toEqual([[], []]);
    });
    expect(native.result.current.error).toBeNull();
  });

  it("load the organization defaults and voice settings only when enabled", async () => {
    const api = client();
    const off = renderSettingsHook(
      () => ({
        config: useProviderConfig(false),
        voice: useVoiceSettings(false),
      }),
      { client: api },
    );
    const on = renderSettingsHook(() => useProviderConfig(true), {
      client: api,
    });
    const voiceSettings = renderSettingsHook(() => useVoiceSettings(true), {
      client: api,
    });
    await waitFor(() => {
      expect(on.result.current.data).toBe(defaults);
      expect(voiceSettings.result.current.data).toBe(voice);
    });
    expect(off.result.current.config.data).toBeUndefined();
    expect(api.harness.getDefaultConfig).toHaveBeenCalledTimes(1);
  });

  it("start from empty defaults on a server without stored ones", async () => {
    const empty = {
      small_model: "",
      small_effort: "",
      speech_model: "",
      voice_cleanup_model: "",
    };
    for (const missing of [
      new ApiRequestError(404, "Missing"),
      new Error("Config not found"),
    ]) {
      const api = client();
      jest.mocked(api.harness.getDefaultConfig).mockRejectedValueOnce(missing);
      const { result } = renderSettingsHook(() => useProviderConfig(true), {
        client: api,
      });
      await waitFor(() => {
        expect(result.current.data).toEqual(empty);
      });
    }
  });

  it("report other failures of the defaults", async () => {
    const api = client();
    jest
      .mocked(api.harness.getDefaultConfig)
      .mockRejectedValueOnce(new ApiRequestError(403, "Forbidden"));
    const { result } = renderSettingsHook(() => useProviderConfig(true), {
      client: api,
    });
    await waitFor(() => {
      expect(result.current.error).toBe("Forbidden");
    });
  });
});
