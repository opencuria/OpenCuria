/** State of the editor store, shared by its tab, load and edit steps. */
import { nextTick, ref, type Ref } from 'vue'
import { disposeEditorModel } from '@/lib/editorModelLifecycle'
import type { EditorDocument, EditorTabState } from './model'

export interface EditorState {
  /** Part of every tab id, so a reset never hands an old editor model to a new tab. */
  generation: number
  workspaceId: Ref<string | null>
  allTabs: Ref<EditorTabState[]>
  /** Buffers by document key; file and working-tree diff tabs of a file share one. */
  documents: Ref<Map<string, EditorDocument>>
  activeIds: Ref<Record<string, string | null>>
  visible: Ref<Record<string, boolean>>
  pendingCloseId: Ref<string | null>
  documentLoads: Map<string, Promise<boolean>>
  documentSaves: Map<string, Promise<boolean>>
  documentControllers: Map<string, AbortController>
  tabLoads: Map<string, Promise<boolean>>
  tabControllers: Map<string, AbortController>
}

let modelGeneration = 0

export function nextGeneration(): number {
  return ++modelGeneration
}

export function createEditorState(): EditorState {
  return {
    generation: nextGeneration(),
    workspaceId: ref<string | null>(null),
    allTabs: ref<EditorTabState[]>([]),
    documents: ref(new Map<string, EditorDocument>()),
    activeIds: ref<Record<string, string | null>>({}),
    visible: ref<Record<string, boolean>>({}),
    pendingCloseId: ref<string | null>(null),
    documentLoads: new Map(),
    documentSaves: new Map(),
    documentControllers: new Map(),
    tabLoads: new Map(),
    tabControllers: new Map(),
  }
}

export function stateFor(state: EditorState, id: string): EditorTabState | undefined {
  return state.allTabs.value.find((tab) => tab.id === id)
}

export function documentFor(state: EditorState, tab: EditorTabState): EditorDocument | undefined {
  return tab.documentKey ? state.documents.value.get(tab.documentKey) : undefined
}

export function releaseClosedModels(state: EditorState, ids: string[]): void {
  // Vue first unmounts/detaches the editor. A same-tick reopen keeps its model.
  void nextTick(() => {
    for (const id of ids) {
      if (!stateFor(state, id)) disposeEditorModel(id)
    }
  })
}
