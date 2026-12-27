/** How the roadmap pages say dates, numbers and skills. */

import type { SkillRef } from "../../api/generated/model";

const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");

/** "2026-12-07" as "7 Dec 2026". */
export function day(date: string): string {
  const [year, month, number] = date.split("-").map(Number);
  return `${number} ${MONTHS[(month ?? 1) - 1]} ${year}`;
}

/** A moment of the API as "07 Dec 2026 09:05 UTC". */
export function minute(moment: string): string {
  const iso = new Date(moment).toISOString();
  return `${day(iso.slice(0, 10)).padStart(11, "0")} ${iso.slice(11, 16)} UTC`;
}

export function counted(count: number, one: string): string {
  return `${count} ${one}${count === 1 ? "" : "s"}`;
}

/** What a skill is known by. A step's ID changes with each path version, its skill does not. */
export function skillKey({ skill_id, custom_skill_id }: SkillRef): string {
  return skill_id === null ? `custom-${custom_skill_id}` : `graph-${skill_id}`;
}
