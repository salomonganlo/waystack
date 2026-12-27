/** What the market demand and the product needs of a roadmap have in common. */

import { type ReactNode, useEffect, useState } from "react";
import { useAddGapSkill } from "../../api/generated";
import type { AiUnavailable, ModelSwitchOut, SuggestedSkill } from "../../api/generated/model";
import { useKeptFocus } from "../../focus";
import { aiNotice, useNotify } from "../../notices";
import { Button, ErrorMessage, muted, Working } from "../../ui";

// --- Asking the market or the AI: paid, so never by reading a page again -----------------------

interface Check {
  isPending: boolean;
  error: Error | null;
  mutate: (variables: { roadmapId: number }) => void;
}

interface CheckAnswer {
  ai_unavailable: AiUnavailable | null;
  model_switch: ModelSwitchOut | null;
}

/** Says what became of the AI. An answer to a check that nobody clicked for leaves another
 * notice alone when it has nothing to say. */
export function useCheckNotice() {
  const notify = useNotify();
  const [clicked, setClicked] = useState(false);
  const onSuccess = (answer: CheckAnswer) => {
    const notice = aiNotice(answer);
    if (notice || clicked) notify(notice);
  };
  return { clicked, setClicked, onSuccess };
}

/** Checks by itself when `subject`, the parts that the result is for, has one that the last such
 * check had not: with a part less, there is nothing new to pay for. Null when there is nothing to
 * check. A check that failed is tried again only by a click, or for a new part. Whether such a
 * check is about to start. */
export function useOwnCheck(
  subject: string[] | null,
  roadmapId: number,
  mutate: Check["mutate"],
  started: () => void,
): boolean {
  const [begun, setBegun] = useState<string[]>([]);
  const isNew = subject?.some((part) => !begun.includes(part)) ?? false;
  const parts = JSON.stringify(subject);
  // biome-ignore lint/correctness/useExhaustiveDependencies: `started` only notes that it began
  useEffect(() => {
    if (!isNew) return;
    // Not at once: React's development mode runs an effect twice, and this one is paid.
    const start = setTimeout(() => {
      setBegun(JSON.parse(parts));
      started();
      mutate({ roadmapId });
    });
    return () => clearTimeout(start);
  }, [isNew, parts, roadmapId, mutate]);
  return isNew;
}

/** Told whether a check runs, is about to start, or is not known yet to be needed. */
export type OnChecking = (checking: boolean) => void;

/** Tells it before the page's own effects run: React runs those of a child first. Null: another
 * part, inside this one, says it. */
export function useSaysChecking(checking: boolean | null, onChecking: OnChecking): void {
  useEffect(() => {
    if (checking !== null) onChecking(checking);
  }, [checking, onChecking]);
}

interface CheckAgainProps {
  roadmapId: number;
  check: Check;
  onClick: () => void;
  /** What it says while it is under way. */
  working: string;
  children: ReactNode;
}

export function CheckAgain({ roadmapId, check, onClick, working, children }: CheckAgainProps) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <Button
        look="secondary"
        busy={check.isPending}
        onClick={() => {
          onClick();
          check.mutate({ roadmapId });
        }}
      >
        {children}
      </Button>
      {check.isPending && <Working>{working}</Working>}
    </div>
  );
}

// --- Skills outside the goal ------------------------------------------------------------------

interface SuggestionsProps {
  roadmapId: number;
  title: string;
  offers: { skill: SuggestedSkill; about?: string }[];
}

/** Only offers: nothing joins the gap without a click. */
export function Suggestions({ roadmapId, title, offers }: SuggestionsProps) {
  const [part, keepFocus] = useKeptFocus<HTMLDivElement>();
  return (
    <div ref={part} tabIndex={-1} className="focus:outline-none">
      {offers.length > 0 && (
        <>
          <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
          <ul className="mt-2 divide-y divide-slate-100 text-sm">
            {offers.map(({ skill, about }) => (
              <Suggestion
                key={skill.skill_id === null ? `named ${skill.name}` : skill.skill_id}
                roadmapId={roadmapId}
                skill={skill}
                about={about}
                onAdded={keepFocus}
              />
            ))}
          </ul>
          <p className={`mt-2 ${muted}`}>
            Nothing is added until you click. You can undo an addition under your adjustments.
          </p>
        </>
      )}
    </div>
  );
}

interface SuggestionProps {
  roadmapId: number;
  skill: SuggestedSkill;
  about?: string;
  onAdded: () => void;
}

function Suggestion({ roadmapId, skill, about, onAdded }: SuggestionProps) {
  const { name, skill_id } = skill;
  const add = useAddGapSkill({ mutation: { onSuccess: onAdded } });
  const named = skill_id === null ? { name } : { skill_id };
  return (
    <li className="py-2">
      <ErrorMessage error={add.error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 wrap-anywhere">
          <span className="font-medium text-slate-900">{name}</span>
          {skill_id === null && (
            <span className="ml-1 rounded-full bg-slate-100 px-2.5 py-0.5 text-xs text-slate-700">
              custom skill
            </span>
          )}
          {about && <span className={muted}> · {about}</span>}
        </span>
        <Button
          look="secondary"
          aria-label={`Add to gap at Beginner: ${name}`}
          busy={add.isPending}
          onClick={() => add.mutate({ roadmapId, data: { ...named, level: "Beginner" } })}
        >
          Add to gap at Beginner
        </Button>
      </div>
    </li>
  );
}
