import React, { useMemo, useState } from "react";
import { StyleSheet, Text, View } from "react-native";
import {
  formatContextLength,
  formatEffort,
  formatEffortShort,
  providerDisplayName,
  resolveCatalogModel,
  type HarnessEngine,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import type {
  HarnessId,
  HarnessSessionMode,
} from "@opencuria/chat-core/harness";
import { NativeList } from "../ui/NativeList";
import type { NativeListSection } from "../ui/NativeList.types";
import { NativeSheet } from "../ui/NativeSheet";
import { NativeTextField } from "../ui/NativeTextField";
import { PickerPill } from "../ui/PickerPill";
import { NativeSegmentedPicker } from "../ui/selection";
import { useTheme } from "../ui/theme";

/** Matches the webapp model picker: recents first, full catalog on demand. */
const QUICK_MODEL_COUNT = 6;
const MODE_LABELS: Record<HarnessSessionMode, string> = {
  build: "Build",
  plan: "Plan",
};

export interface ModelSheetEngine {
  id: HarnessId;
  name: string;
  /** Supported modes in display order. */
  modes: HarnessSessionMode[];
  disabled?: boolean;
  /** Why the engine cannot be chosen, e.g. "Not connected". */
  note?: string;
}

/** Engines as the sheet offers them; an unconnected engine stays visible but disabled. */
export function modelSheetEngines(
  engines: HarnessEngine[],
): ModelSheetEngine[] {
  return engines.map((item) => ({
    id: item.id,
    name: item.name,
    modes: (["build", "plan"] as const).filter((value) =>
      item.modes.includes(value),
    ),
    disabled: !item.connected,
    ...(item.connected ? {} : { note: "Not connected" }),
  }));
}

export interface ModelSheetProps {
  visible: boolean;
  onClose: () => void;
  models: ProviderModel[];
  /** Recently used model ids, newest first. */
  recentModelIds: string[];
  model: string;
  effort: string;
  /** Engines offered for this chat; an existing chat offers only its own. */
  engines: ModelSheetEngine[];
  engine: HarnessId;
  mode: HarnessSessionMode;
  /** Shown instead of model rows when the engine catalog is empty. */
  unavailableMessage?: string;
  /** Opens where models become available, e.g. the provider settings. */
  onUnavailablePress?: (() => void) | undefined;
  /** Title of the "no model" choice (an empty id), first in the list; unset hides it. */
  defaultOption?: string | undefined;
  onModelChange: (id: string) => void;
  onEffortChange: (effort: string) => void;
  onAgentChange: (engine: HarnessId, mode: HarnessSessionMode) => void;
}

/**
 * The full-catalog search of the sheet; it closes (and its query clears)
 * when the sheet does.
 */
function useModelSearch(visible: boolean) {
  const [showAll, setShowAll] = useState(false);
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(visible);
  if (shown !== visible) {
    setShown(visible);
    if (!visible) {
      setShowAll(false);
      setQuery("");
    }
  }
  const closeSearch = () => {
    setShowAll(false);
    setQuery("");
  };
  return { showAll, setShowAll, query, setQuery, closeSearch };
}

function matchingModels(models: ProviderModel[], term: string) {
  if (!term) return models;
  return models.filter((item) =>
    [item.name, item.id, providerDisplayName(item.provider)]
      .join(" ")
      .toLowerCase()
      .includes(term),
  );
}

type ModelRow = (item: ProviderModel) => NativeListSection["rows"][number];

/** The whole catalog with a search field and a way back to the recents. */
function ModelSearch({
  visible,
  onClose,
  models,
  search,
  modelRow,
}: {
  visible: boolean;
  onClose: () => void;
  models: ProviderModel[];
  search: ReturnType<typeof useModelSearch>;
  modelRow: ModelRow;
}): React.JSX.Element {
  const { query, setQuery, closeSearch } = search;
  const term = query.trim().toLowerCase();
  const matching = useMemo(() => matchingModels(models, term), [models, term]);
  return (
    <NativeSheet
      visible={visible}
      onClose={onClose}
      keyboard
      testID="model-sheet"
    >
      <View style={styles.search}>
        <NativeTextField
          label="Search models"
          value={query}
          onChangeText={setQuery}
          placeholder="Search models"
        />
      </View>
      <NativeList
        sections={[
          {
            id: "back",
            rows: [
              {
                id: "recent-models",
                title: "Recent models",
                symbol: "chevron.left",
                onPress: closeSearch,
              },
            ],
          },
          {
            id: "all-models",
            title: "All models",
            rows: matching.length
              ? matching.map(modelRow)
              : [
                  {
                    id: "no-models-found",
                    title: "No results",
                    subtitle: `Nothing matches “${query.trim()}”.`,
                  },
                ],
          },
        ]}
      />
    </NativeSheet>
  );
}

/** Mode and engine, each shown only when there is a choice. */
function AgentPickers({
  engines,
  engine,
  mode,
  onAgentChange,
}: Pick<
  ModelSheetProps,
  "engines" | "engine" | "mode" | "onAgentChange"
>): React.JSX.Element | null {
  const current = engines.find((item) => item.id === engine);
  const modes = current?.modes ?? [];
  if (modes.length <= 1 && engines.length <= 1) return null;
  const selectEngine = (id: string) => {
    const next = engines.find((item) => item.id === id);
    if (!next || next.disabled || next.id === engine) return;
    onAgentChange(
      next.id,
      next.modes.includes(mode) ? mode : (next.modes[0] ?? mode),
    );
  };
  const name = current?.name ?? engine;
  return (
    <View style={styles.agent}>
      {modes.length > 1 ? (
        <View style={styles.modes}>
          <NativeSegmentedPicker
            label="Mode"
            value={mode}
            options={modes.map((value) => ({
              value,
              label: MODE_LABELS[value],
            }))}
            onChange={(value) => {
              onAgentChange(engine, value as HarnessSessionMode);
            }}
            testID="model-sheet-mode"
          />
        </View>
      ) : null}
      {engines.length > 1 ? (
        <PickerPill
          value={name}
          accessibilityLabel={`Engine: ${name}`}
          menu={{
            title: "Engine",
            actions: engines.map((item) => ({
              id: item.id,
              title: item.name,
              ...(item.note === undefined ? {} : { subtitle: item.note }),
              ...(item.disabled === undefined
                ? {}
                : { disabled: item.disabled }),
              selected: item.id === engine,
            })),
            onSelect: selectEngine,
          }}
          testID="model-sheet-engine"
        />
      ) : null}
    </View>
  );
}

/** The selected model's reasoning efforts, pinned below the list. */
function EffortPicker({
  efforts,
  effort,
  onEffortChange,
}: {
  efforts: string[];
  effort: string;
  onEffortChange: (effort: string) => void;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (!efforts.length) return null;
  return (
    <View style={[styles.effort, { borderTopColor: theme.border }]}>
      <View style={styles.effortHeader}>
        <Text style={[styles.effortTitle, { color: theme.text }]}>Effort</Text>
        {effort ? (
          <Text style={[styles.effortValue, { color: theme.mutedText }]}>
            {formatEffort(effort)}
          </Text>
        ) : null}
      </View>
      <NativeSegmentedPicker
        label="Effort"
        value={effort}
        options={efforts.map((value) => ({
          value,
          label: formatEffortShort(value),
          accessibilityLabel: formatEffort(value),
        }))}
        onChange={onEffortChange}
        testID="model-sheet-effort"
      />
    </View>
  );
}

/** Recent models and All models, or why there are none. */
function modelSection(
  props: Pick<
    ModelSheetProps,
    | "models"
    | "recentModelIds"
    | "model"
    | "unavailableMessage"
    | "onUnavailablePress"
    | "defaultOption"
    | "onModelChange"
  >,
  modelRow: ModelRow,
  showAll: () => void,
): NativeListSection {
  const { models, recentModelIds, model, defaultOption, onModelChange } = props;
  if (!models.length)
    return {
      id: "model",
      rows: [
        {
          id: "models-unavailable",
          title: props.unavailableMessage ?? "No models available",
          ...(props.onUnavailablePress
            ? {
                symbol: "gearshape" as const,
                onPress: props.onUnavailablePress,
              }
            : {}),
        },
      ],
    };
  const quick = quickModels(models, recentModelIds, model);
  const hasRecent = recentModelIds.some((id) =>
    models.some((item) => item.id === id),
  );
  const more =
    models.length > quick.length
      ? [
          {
            id: "show-all-models",
            title: "All models",
            subtitle: `${String(models.length)} available`,
            symbol: "magnifyingglass" as const,
            onPress: showAll,
          },
        ]
      : [];
  const agentDefault =
    defaultOption === undefined
      ? []
      : [
          {
            id: "model-default",
            title: defaultOption,
            selected: !model,
            onPress: () => {
              onModelChange("");
            },
          },
        ];
  return {
    id: "model",
    title: hasRecent ? "Recent" : "Models",
    rows: [...agentDefault, ...quick.map(modelRow), ...more],
  };
}

/**
 * One sheet for the composer's agent, model and reasoning effort: mode and
 * engine on top, recent models in the middle and the effort pinned below, so
 * every choice is visible without scrolling. The full catalog opens as a
 * search in place.
 */
export function ModelSheet(props: ModelSheetProps): React.JSX.Element {
  const { visible, onClose, models, model, onModelChange } = props;
  const search = useModelSearch(visible);
  const modelRow: ModelRow = (item) => ({
    id: `model-${item.id}`,
    title: item.name,
    subtitle: modelDetail(item),
    selected: item.id === model,
    onPress: () => {
      onModelChange(item.id);
      search.closeSearch();
    },
  });

  if (search.showAll)
    return (
      <ModelSearch
        visible={visible}
        onClose={onClose}
        models={models}
        search={search}
        modelRow={modelRow}
      />
    );

  const section = modelSection(props, modelRow, () => {
    search.setShowAll(true);
  });
  const selected = resolveCatalogModel(models, model);
  return (
    <NativeSheet visible={visible} onClose={onClose} testID="model-sheet">
      <AgentPickers {...props} />
      <NativeList plain sections={[section]} />
      <EffortPicker
        efforts={selected?.reasoning_efforts ?? []}
        effort={props.effort}
        onEffortChange={props.onEffortChange}
      />
    </NativeSheet>
  );
}

/**
 * Recents, then catalog order, capped like the webapp picker. A selection from
 * the full catalog leads the list so the current choice is always visible.
 */
function quickModels(
  models: ProviderModel[],
  recentIds: string[],
  selectedId: string,
): ProviderModel[] {
  const byId = new Map(models.map((item) => [item.id, item]));
  const ids: string[] = [];
  for (const id of [...recentIds, ...models.map((item) => item.id)]) {
    if (ids.length >= QUICK_MODEL_COUNT) break;
    if (byId.has(id) && !ids.includes(id)) ids.push(id);
  }
  if (byId.has(selectedId) && !ids.includes(selectedId))
    ids.splice(0, ids.length, selectedId, ...ids.slice(0, -1));
  return ids.flatMap((id) => {
    const item = byId.get(id);
    return item ? [item] : [];
  });
}

function modelDetail(item: ProviderModel): string {
  const context = formatContextLength(item.context_length);
  return [
    providerDisplayName(item.provider),
    context ? `${context} context` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

const styles = StyleSheet.create({
  search: { paddingHorizontal: 16, paddingBottom: 4 },
  agent: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingHorizontal: 16,
    paddingBottom: 8,
  },
  modes: { flex: 1 },
  effort: {
    borderTopWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 16,
    paddingTop: 12,
    paddingBottom: 12,
    gap: 10,
  },
  effortHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "baseline",
    paddingHorizontal: 4,
  },
  effortTitle: { fontSize: 15, fontWeight: "600" },
  effortValue: { fontSize: 15 },
});
