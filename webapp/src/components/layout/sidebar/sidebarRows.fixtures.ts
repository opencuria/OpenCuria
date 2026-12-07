/** Stand-ins for the sidebar section tests: workspace transitions and conversation rows. */
import { reactive } from 'vue'

const labels: Record<string, string> = {}

/** `vi.mock('@/stores/workspaces', …)` target; tests set the transition label per workspace. */
export const workspaceTransitions = reactive({
  labels,
  isWorkspaceTransitioning: (id: string): boolean => id in workspaceTransitions.labels,
  getWorkspaceTransitionLabel: (id: string): string | null =>
    workspaceTransitions.labels[id] ?? null,
})

/** A conversation row that shows its title and state and reports every row event. */
export const ConversationRowStub = {
  name: 'ConversationRow',
  props: ['conversation', 'actionsDisabled', 'active', 'inbox', 'showWorkspace'],
  emits: ['select', 'rename', 'delete', 'mark-read', 'mark-unread'],
  template: `<div class="conversation" :data-active="active" :data-disabled="actionsDisabled">
    {{ conversation.title }}
    <button class="select" @click="$emit('select', conversation)" />
    <button class="rename" @click="$emit('rename', conversation, 'Renamed')" />
    <button class="delete" @click="$emit('delete', conversation)" />
    <button class="read" @click="$emit('mark-read', conversation)" />
    <button class="unread" @click="$emit('mark-unread', conversation)" />
  </div>`,
}
