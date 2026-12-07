import { act } from "@testing-library/react-native";
import {
  emptyPluginForm,
  type PluginFormModel,
} from "@opencuria/chat-core/pluginForms";
import { ResourceStore } from "../../resources";
import { mockClient, renderSettingsHook } from "../../testUtils";
import type { PluginDraft } from "./pluginDraft";
import { plugin } from "./plugins.fixtures";
import { openPluginEditor, usePluginDraft } from "./usePluginDraft";

const client = mockClient({});
const rename = (form: PluginFormModel) => ({ ...form, name: "Notes" });

function editorKey(push: jest.Mock<undefined, [string]>): string {
  const route = String(push.mock.calls.at(-1)?.[0]);
  expect(route).toMatch(/^plugin-editor:/);
  return route.slice("plugin-editor:".length);
}

describe("openPluginEditor", () => {
  it("opens the editor on a draft of the plugin", () => {
    const resources = new ResourceStore();
    const push = jest.fn<undefined, [string]>();
    const navigation = {
      push,
      pop: jest.fn(),
      replace: jest.fn(),
      popToRoot: jest.fn(),
      close: jest.fn(),
      choose: jest.fn(),
      present: jest.fn(),
    };
    openPluginEditor(resources, navigation, plugin());
    const draft = resources.get<PluginDraft>(
      `plugin-draft:${editorKey(push)}`,
    ).data;
    expect(draft?.pluginId).toBe("p1");
    expect(draft?.form.name).toBe("Browser");
    expect(draft?.form.skills.map((skill) => skill.name)).toEqual(["Basics"]);
  });

  it("opens a new, empty draft with its own key every time", () => {
    const resources = new ResourceStore();
    const push = jest.fn<undefined, [string]>();
    const navigation = {
      push,
      pop: jest.fn(),
      replace: jest.fn(),
      popToRoot: jest.fn(),
      close: jest.fn(),
      choose: jest.fn(),
      present: jest.fn(),
    };
    openPluginEditor(resources, navigation, null);
    const first = editorKey(push);
    openPluginEditor(resources, navigation, null);
    expect(editorKey(push)).not.toBe(first);
    const draft = resources.get<PluginDraft>(`plugin-draft:${first}`).data;
    expect(draft).toEqual({
      pluginId: null,
      form: { ...emptyPluginForm(), scope: draft?.form.scope },
    });
  });
});

describe("usePluginDraft", () => {
  it("reads the shared draft and changes it as a new value", () => {
    const resources = new ResourceStore();
    const original: PluginDraft = { pluginId: "p1", form: emptyPluginForm() };
    resources.set("plugin-draft:d1", original);
    const { result } = renderSettingsHook(() => usePluginDraft("d1"), {
      client,
      environment: { resources },
    });
    expect(result.current.draft).toBe(original);
    act(() => {
      result.current.update(rename);
    });
    expect(result.current.draft).toEqual({
      pluginId: "p1",
      form: { ...original.form, name: "Notes" },
    });
    expect(original.form.name).toBe("");
  });

  it("never creates a draft that does not exist", () => {
    const resources = new ResourceStore();
    const { result } = renderSettingsHook(() => usePluginDraft("gone"), {
      client,
      environment: { resources },
    });
    expect(result.current.draft).toBeUndefined();
    act(() => {
      result.current.update(rename);
    });
    expect(result.current.draft).toBeUndefined();
    expect(resources.get("plugin-draft:gone").loading).toBe(false);
  });
});
