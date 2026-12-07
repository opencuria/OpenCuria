import { waitFor } from "@testing-library/react-native";
import {
  emptyPluginForm,
  emptyRequirementForm,
  type PluginFormModel,
} from "@opencuria/chat-core/pluginForms";
import {
  mockClient,
  renderSettingsHook,
  testCredential,
  testService,
} from "../../testUtils";
import {
  findEntry,
  removeSection,
  servicesErrorRows,
  useDraftErrors,
  useUsableCredentials,
} from "./pluginEntryParts";

const ids = (credentials: { id: string }[]) =>
  credentials.map((credential) => credential.id);

const personal = testCredential({ id: "mine", scope: "personal" });
const shared = testCredential({ id: "team", scope: "organization" });

function client(services = [testService({ id: "svc-env" })]) {
  return mockClient({
    credentials: {
      list: jest.fn(() => Promise.resolve([personal, shared])),
      listServices: jest.fn(() => Promise.resolve(services)),
    },
  });
}

describe("useUsableCredentials", () => {
  it("offers organization plugins only organization credentials", async () => {
    const { result } = renderSettingsHook(
      () => useUsableCredentials("organization"),
      { client: client() },
    );
    await waitFor(() => {
      expect(ids(result.current)).toEqual(["team"]);
    });
  });

  it("offers personal plugins and a draft without scope every credential", async () => {
    const api = client();
    const mine = renderSettingsHook(() => useUsableCredentials("personal"), {
      client: api,
    });
    const unknown = renderSettingsHook(() => useUsableCredentials(undefined), {
      client: api,
    });
    expect(unknown.result.current).toEqual([]);
    await waitFor(() => {
      expect(ids(mine.result.current)).toEqual(["mine", "team"]);
      expect(unknown.result.current).toHaveLength(2);
    });
  });
});

describe("useDraftErrors", () => {
  const form = (serviceId: string): PluginFormModel => ({
    ...emptyPluginForm(),
    name: "Browser",
    requirements: [{ ...emptyRequirementForm(), reqKey: "token", serviceId }],
  });

  it("validates the draft against the services that can be used here", async () => {
    const { result, rerender } = renderSettingsHook(
      (props: { draft: PluginFormModel }) => useDraftErrors(props.draft),
      { client: client(), initialProps: { draft: form("svc-gone") } },
    );
    await waitFor(() => {
      expect(result.current).toEqual([
        'Requirement "token": the credential service is not available here.',
      ]);
    });
    rerender({ draft: form("svc-env") });
    expect(result.current).toEqual([]);
  });

  it("has no errors without a draft", async () => {
    const { result, environment } = renderSettingsHook(
      () => useDraftErrors(undefined),
      { client: client() },
    );
    await waitFor(() => {
      expect(
        environment.resources.get("credential-services:available").data,
      ).toBeDefined();
    });
    expect(result.current).toEqual([]);
  });
});

describe("findEntry", () => {
  const entries = [{ uid: "a" }, { uid: "b" }];

  it("finds an entry of the draft list and its position", () => {
    expect(findEntry(entries, "b")).toEqual({ entry: { uid: "b" }, index: 1 });
  });

  it("finds nothing once the entry was removed or without a list", () => {
    expect(findEntry(entries, "c")).toBeUndefined();
    expect(findEntry(undefined, "a")).toBeUndefined();
  });
});

describe("servicesErrorRows", () => {
  it("shows why the services could not load and retries", () => {
    const reload = jest.fn(() => Promise.resolve());
    const rows = servicesErrorRows({ error: "Offline", loading: true, reload });
    expect(rows).toMatchObject([
      { kind: "note", text: "Couldn’t load credential services: Offline" },
      { kind: "button", title: "Retry", busy: true },
    ]);
    const retry = rows[1];
    if (retry?.kind === "button") retry.onPress();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("shows nothing when they loaded", () => {
    expect(
      servicesErrorRows({ error: null, loading: false, reload: jest.fn() }),
    ).toEqual([]);
  });
});

describe("removeSection", () => {
  it("is one destructive button", () => {
    const onPress = jest.fn();
    const section = removeSection("Remove skill", onPress);
    expect(section.rows).toEqual([
      expect.objectContaining({
        kind: "button",
        title: "Remove skill",
        destructive: true,
        onPress,
      }),
    ]);
  });
});
