import React from "react";
import {
  definitionNeedsPolling,
  getDefinitionStatus,
} from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { ImageDefinition } from "@opencuria/client/types/images";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import { loadFailure, refreshError } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePolling } from "../../usePolling";
import { nativeTone } from "./images";
import { useImageDefinitions } from "./resources";

/** "Ready · Standard · ubuntu:22.04": one status across all runners. */
function definitionSubtitle(definition: ImageDefinition): string {
  return [
    getDefinitionStatus(definition).label,
    definition.is_standard ? "Standard" : "",
    definition.base_distro,
  ]
    .filter(Boolean)
    .join(" · ");
}

function definitionsSection(
  definitions: ImageDefinition[],
  push: (route: string) => void,
): NativeFormSection {
  return {
    id: "definitions",
    footer: "Build a recipe on a runner to start new workspaces from it.",
    rows: definitions.map((definition) => ({
      kind: "item",
      id: `definition-${definition.id}`,
      testID: `definition-${definition.id}`,
      title: definition.name,
      subtitle: definitionSubtitle(definition),
      subtitleTone: nativeTone(getDefinitionStatus(definition).tone),
      busy: definitionNeedsPolling(definition),
      onPress: () => {
        push(route("image-definition", definition.id));
      },
    })),
  };
}

/** Creating definitions is an admin setting. */
function createAction(isAdmin: boolean, push: (route: string) => void) {
  if (!isAdmin) return undefined;
  return {
    title: "New definition",
    symbol: "plus" as const,
    onPress: () => {
      push(route("image-definition-editor", "new"));
    },
  };
}

/** Image recipes; build them on a runner to use them for new workspaces. */
export function ImageDefinitionsPage(): React.JSX.Element {
  const { isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const definitions = useImageDefinitions();
  usePolling(
    definitions.reload,
    3000,
    (definitions.data ?? []).some(definitionNeedsPolling),
  );
  const sections: NativeFormSection[] = definitions.data?.length
    ? [definitionsSection(definitions.data, navigation.push)]
    : [];
  const failure = definitions.data
    ? undefined
    : loadFailure("image definitions", definitions);
  const create = createAction(isAdmin, navigation.push);
  return (
    <SettingsPage
      title="Image definitions"
      sections={
        failure
          ? []
          : [...refreshError("image-definitions", definitions), ...sections]
      }
      loading={!definitions.data && !definitions.error}
      onRefresh={definitions.reload}
      empty={
        failure ?? {
          title: "No image definitions yet",
          description:
            "Define a base distro and packages to build workspace images.",
          symbol: "square.stack.3d.up",
          action: create && { ...create, testID: "empty-new-image-definition" },
        }
      }
      primaryAction={create && { ...create, testID: "new-image-definition" }}
      testID="settings-image-definitions"
    />
  );
}
