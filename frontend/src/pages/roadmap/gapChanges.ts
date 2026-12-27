import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useAddGapSkill, useExcludeGapSkill, useUndoGapAdjustment } from "../../api/generated";
import type { Level, SkillRef } from "../../api/generated/model";
import type { Expect } from "./whatChangedPlace";

/** The developer's own changes to the gap, one at a time. */
export function useGapChanges(roadmapId: number, expect: Expect) {
  const queries = useQueryClient();
  // Refused, for example because another tab changed the gap: show what is there now.
  const mutation = {
    onError: () => {
      expect(null);
      return queries.invalidateQueries();
    },
  };
  const [added, setAdded] = useState(0);
  const add = useAddGapSkill({
    mutation: { ...mutation, onSuccess: () => setAdded((count) => count + 1) },
  });
  const exclude = useExcludeGapSkill({ mutation });
  const undo = useUndoGapAdjustment({ mutation });
  const pending = add.isPending || exclude.isPending || undo.isPending;

  /** Drops what an earlier change was refused for. */
  function start() {
    expect("gap");
    for (const change of [add, exclude, undo]) change.reset();
  }

  return {
    pending,
    /** Counts the skills added, to empty the form after each. */
    added,
    addError: add.error,
    /** Why the last exclusion or undo was refused. */
    error: exclude.error ?? undo.error,
    add(name: string, level: Level) {
      start();
      add.mutate({ roadmapId, data: { name, level } });
    },
    exclude({ skill_id, custom_skill_id }: SkillRef) {
      start();
      const data = skill_id === null ? { custom_skill_id } : { skill_id };
      exclude.mutate({ roadmapId, data });
    },
    undo(adjustmentId: number) {
      start();
      undo.mutate({ roadmapId, adjustmentId });
    },
  };
}

export type GapChanges = ReturnType<typeof useGapChanges>;
