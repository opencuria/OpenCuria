/** Web-specific Lucide icons for tool and reasoning rows. */

import type { Component } from 'vue'
import {
  FilePenLine,
  FileText,
  FolderOpen,
  Globe,
  Image,
  BookText,
  Lightbulb,
  ListTodo,
  MessageCircleQuestion,
  Monitor,
  Network,
  Search,
  Terminal,
  Wrench,
} from '@lucide/vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { isComputerUseTool, resolveToolName } from '@opencuria/chat-core/toolDisplay'

const TOOL_ICONS = new Map<string, Component>([
  ['bash', Terminal],
  ['read', FileText],
  ['write', FilePenLine],
  ['edit', FilePenLine],
  ['glob', Search],
  ['grep', Search],
  ['list', FolderOpen],
  ['task', Network],
  ['memory', BookText],
  ['image_generation', Image],
  ['websearch', Search],
  ['tool_call', Wrench],
  ['webfetch', Globe],
  ['todowrite', ListTodo],
  ['question', MessageCircleQuestion],
])

/** Lucide icon for a tool or reasoning row. */
export function toolDisplayIcon(part: HarnessPart): Component {
  if (isComputerUseTool(part)) return Monitor
  if (part.type === 'reasoning') return Lightbulb
  return TOOL_ICONS.get(resolveToolName(part).toLowerCase()) ?? Wrench
}
