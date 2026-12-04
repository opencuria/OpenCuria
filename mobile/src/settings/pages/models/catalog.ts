import {
  formatEffort,
  providerDisplayName,
  resolveCatalogModel,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import type { NativeFormOptionGroup } from "../../../ui/NativeForm.types";
import type { SettingsChoice } from "../../SettingsContext";

/** The catalog name of a model, its raw id, or `empty` when none is set. */
export function modelLabel(
  models: ProviderModel[],
  id: string,
  empty: string,
): string {
  if (!id.trim()) return empty;
  return resolveCatalogModel(models, id)?.name ?? id;
}

/**
 * A searchable choice of catalog models grouped by provider, optionally led
 * by a "no model" entry such as "Inherit" or "None".
 */
export function modelChoice({
  title,
  models,
  value,
  onSelect,
  none,
}: {
  title: string;
  models: Pick<ProviderModel, "id" | "name" | "provider">[];
  value: string;
  onSelect: (id: string) => void;
  /** Label of the empty choice; omitted when a model is required. */
  none?: string | undefined;
}): SettingsChoice {
  const groups = new Map<string, SettingsChoice["groups"][number]>();
  for (const model of models) {
    const provider = providerDisplayName(model.provider) || "Other";
    const group = groups.get(provider) ?? { title: provider, options: [] };
    group.options.push({
      value: model.id,
      label: model.name,
      subtitle: model.id,
    });
    groups.set(provider, group);
  }
  return {
    title,
    value,
    onSelect,
    searchPlaceholder: "Search models",
    emptyText: "No models are available. Connect a provider account first.",
    groups: [
      ...(none ? [{ options: [{ value: "", label: none }] }] : []),
      ...groups.values(),
    ],
  };
}

/** "Provider default" (or `empty`) and the reasoning efforts of a model. */
export function effortGroups(
  model: ProviderModel | undefined,
  empty = "Provider default",
): NativeFormOptionGroup[] {
  return [
    {
      options: [
        { value: "", label: empty },
        ...(model?.reasoning_efforts ?? []).map((effort) => ({
          value: effort,
          label: formatEffort(effort),
        })),
      ],
    },
  ];
}
