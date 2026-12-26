/** The skills a user message was sent with, as the clients show them below it. */
import type { HarnessMessage, HarnessPart } from "./harness";
import type { SelectableSkill } from "./plugins";

export type MessageSkill = Pick<SelectableSkill, "id" | "name">;

/** Names skills in the order chosen; one no longer available keeps a short id. */
function namedSkills(
  ids: readonly string[],
  skills: readonly MessageSkill[],
): MessageSkill[] {
  return ids.map((id) => ({
    id,
    name: skills.find((skill) => skill.id === id)?.name ?? id.slice(0, 8),
  }));
}

/** The skills of a user turn; answers have none. */
export function messageSkills(
  message: Pick<HarnessMessage, "role" | "skill_ids">,
  skills: readonly MessageSkill[],
): MessageSkill[] {
  if (message.role !== "user") return [];
  return namedSkills(message.skill_ids ?? [], skills);
}

/** The skills of a delivered `steer` part (`meta` live, `display` in timelines). */
export function steerSkills(
  part: Pick<HarnessPart, "meta" | "display">,
  skills: readonly MessageSkill[],
): MessageSkill[] {
  const ids = part.meta?.["skill_ids"] ?? part.display?.skill_ids;
  if (!Array.isArray(ids)) return [];
  return namedSkills(
    ids.filter((id): id is string => typeof id === "string"),
    skills,
  );
}
