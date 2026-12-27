import { useCallback, useState } from "react";
import type { SkillRef, StepOut } from "../../api/generated/model";
import { useUnsaved } from "../../unsaved";
import { skillKey } from "./words";

/** What is typed as evidence for a step, under the API's field names. */
export interface Draft {
  text: string;
  link: string;
  ai_use: string;
}

export const NO_DRAFT: Draft = { text: "", link: "", ai_use: "" };

export interface SkillDraft {
  skill: SkillRef;
  draft: Draft;
}

type Drafts = Readonly<Record<string, SkillDraft>>;

export interface StepWork {
  draft: (skill: SkillRef) => Draft;
  type: (skill: SkillRef, change: (now: Draft) => Draft) => void;
  /** What is typed for a skill without a step to send it for. */
  unsent: SkillDraft[];
  /** Why the last click on a step did nothing. It stays until the next one. */
  refusal: Refusal | null;
  refuse: (refusal: Refusal | null) => void;
}

export interface Refusal {
  /** The `stepKey` of the step that was clicked. */
  step: string;
  text: string;
}

/** What the developer does on the steps, kept by the page. A draft is kept by skill, as only one
 * step of a skill is to do: a re-plan can take a step
 * away, with its form, and bring it back. It is gone when the page is left. */
export function useStepWork(steps: StepOut[]): StepWork {
  const [drafts, setDrafts] = useState<Drafts>({});
  const [refusal, refuse] = useState<Refusal | null>(null);
  const type = useCallback<StepWork["type"]>((skill, change) => {
    const key = skillKey(skill);
    setDrafts((now) => ({ ...now, [key]: { skill, draft: change(now[key]?.draft ?? NO_DRAFT) } }));
  }, []);
  useUnsaved(Object.values(drafts).some(({ draft }) => isTyped(draft)));
  return {
    draft: (skill) => drafts[skillKey(skill)]?.draft ?? NO_DRAFT,
    type,
    unsent: unsentDrafts(drafts, steps),
    refusal,
    refuse,
  };
}

const isTyped = (draft: Draft) => Object.values(draft).some((text) => text.trim() !== "");

export function unsentDrafts(drafts: Drafts, steps: StepOut[]): SkillDraft[] {
  const open = new Set(
    steps.filter(({ status }) => status === "pending").map(({ skill }) => skillKey(skill)),
  );
  return Object.entries(drafts)
    .filter(([key, { draft }]) => !open.has(key) && isTyped(draft))
    .map(([, typed]) => typed);
}
