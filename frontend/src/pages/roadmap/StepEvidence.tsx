import { keepPreviousData, useQueryClient } from "@tanstack/react-query";
import { type TextareaHTMLAttributes, useEffect, useRef } from "react";
import { ApiError } from "../../api/client";
import {
  completeStep,
  submitEvidence,
  useCompleteStep,
  useListEvidence,
  useSubmitEvidence,
} from "../../api/generated";
import type { EvidenceOut, StepOut } from "../../api/generated/model";
import { aiNotice, useNotify } from "../../notices";
import {
  Button,
  ErrorMessage,
  Form,
  fieldClass,
  labelClass,
  TextField,
  useRefusal,
  Working,
} from "../../ui";
import { Tag } from "./parts";
import { type Draft, NO_DRAFT, type SkillDraft, type StepWork } from "./stepWork";
import type { Expect } from "./whatChangedPlace";
import { minute } from "./words";

/** What to say when the step on screen is not the one that Waystack has now. */
const CHANGED: Record<string, string> = {
  "step-already-done": "That step is already done.",
  "stale-step":
    "That step is from an earlier version of your path, so it was not marked done. This is the current version.",
};

interface EvidenceFormProps {
  roadmapId: number;
  /** Its ID changes with the path version. */
  step: StepOut;
  stepKey: string;
  work: StepWork;
  isNext: boolean;
  expect: Expect;
  onCompleted: () => void;
}

/** Prove a step's checkpoint to the AI, or mark the step done without it. */
export function EvidenceForm({
  roadmapId,
  step,
  stepKey,
  work,
  isNext,
  expect,
  onCompleted,
}: EvidenceFormProps) {
  const { skill } = step;
  const typed = work.draft(skill);
  const notify = useNotify();
  const queries = useQueryClient();

  /** The step was done or replaced meanwhile: say so on the path as it is now. Not as a notice,
   * whose place the AI's answer about the new version takes. */
  async function readAgain(error: Error) {
    expect(null);
    await queries.invalidateQueries();
    const text = error instanceof ApiError ? CHANGED[error.kind] : undefined;
    if (text) work.refuse({ step: stepKey, text });
  }

  // What was sent is let go in `mutationFn`, as soon as Waystack has it: `onSuccess` comes only
  // after the whole page was read again, and until then the text would count as unsent.
  const submit = useSubmitEvidence({
    mutation: {
      mutationFn: async ({ roadmapId, stepId, data }) => {
        const review = await submitEvidence(roadmapId, stepId, data);
        // The attempt is kept in the list below. What was typed since then is the next one.
        work.type(skill, (now) => (now === data ? NO_DRAFT : now));
        return review;
      },
      onError: readAgain,
      onSuccess: (review) => {
        if (review.verdict !== "done") expect(null);
        const notice = aiNotice(review);
        if (notice === null) return;
        const partly = review.ai_unavailable !== null && review.verdict !== null;
        notify(partly ? { ...notice, title: "The AI review is incomplete." } : notice);
      },
    },
  });
  const complete = useCompleteStep({
    mutation: {
      mutationFn: async ({ roadmapId, stepId }) => {
        const path = await completeStep(roadmapId, stepId);
        work.type(skill, () => NO_DRAFT); // done without a review, by choice
        return path;
      },
      onError: readAgain,
      onSuccess: onCompleted,
    },
  });
  const busy = submit.isPending || complete.isPending;

  const field = (name: keyof Draft) => ({
    name,
    value: typed[name],
    onChange: ({ target }: { target: { value: string } }) =>
      work.type(skill, (now) => ({ ...now, [name]: target.value })),
  });
  const error = submit.error ?? complete.error;
  const shownError = error instanceof ApiError && error.kind in CHANGED ? null : error;

  return (
    <div className="mt-3">
      <Form
        onSubmit={() => {
          complete.reset();
          work.refuse(null);
          expect("step");
          submit.mutate({ roadmapId, stepId: step.id, data: typed });
        }}
        error={shownError}
        busy={busy}
        className="space-y-2"
      >
        <TextArea
          {...field("text")}
          label="Your evidence for the checkpoint"
          rows={3}
          required
          minLength={20}
          maxLength={10_000}
          placeholder="What you built or learned, or paste your code"
        />
        <TextField
          {...field("link")}
          label="Public link (optional)"
          type="url"
          placeholder="https://…"
        />
        <TextArea
          {...field("ai_use")}
          label="How did you use AI, and what did you change? (optional)"
          rows={2}
          maxLength={2_000}
          placeholder="Which tool, what you asked it, what you rewrote or tested yourself"
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" look={isNext ? "primary" : "secondary"}>
            Submit for review
          </Button>
          <Button
            look="secondary"
            title="Mark this step done yourself, without a review"
            busy={busy}
            onClick={() => {
              submit.reset();
              work.refuse(null);
              expect("step");
              complete.mutate({ roadmapId, stepId: step.id });
            }}
          >
            Mark as done (self-reported)
          </Button>
          {submit.isPending && <Working>AI is reviewing your evidence…</Working>}
          {complete.isPending && <Working>Updating your path…</Working>}
        </div>
      </Form>
    </div>
  );
}

interface TextAreaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  label: string;
  name: string;
}

function TextArea({ label, name, ...rest }: TextAreaProps) {
  return (
    <label className={labelClass}>
      {label}
      <textarea name={name} {...useRefusal(name)} className={fieldClass} {...rest} />
    </label>
  );
}

/** Why a click on a step did nothing. When its button went with the step or its form, the keyboard
 * goes on from here. */
export function StepRefusal({ text }: { text: string }) {
  const message = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (document.activeElement === document.body) message.current?.focus();
  }, []);
  return (
    <p
      ref={message}
      role="alert"
      tabIndex={-1}
      className="my-3 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
    >
      {text}
    </p>
  );
}

/** Evidence whose step left the path, or was done elsewhere, before it was sent. */
export function UnsentEvidence({ skill, draft }: SkillDraft) {
  return (
    <section
      aria-label={`Your unsent evidence for ${skill.label}`}
      className="mb-4 rounded-md border border-amber-200 bg-amber-50 p-4 text-sm wrap-anywhere text-amber-900"
    >
      <h3 className="font-semibold">Your unsent evidence for {skill.label}</h3>
      <p className="mb-2">
        No step of your path takes it now. It comes back with the step; copy it before you leave
        this page.
      </p>
      {[draft.text, draft.link, draft.ai_use].map(
        (text, index) =>
          text.trim() && (
            // biome-ignore lint/suspicious/noArrayIndexKey: always the same three
            <p key={index} className="mt-1 whitespace-pre-wrap text-slate-700">
              {text}
            </p>
          ),
      )}
    </section>
  );
}

/** The developer's attempts at a step, the latest first. */
export function Attempts({ roadmapId, step }: { roadmapId: number; step: StepOut }) {
  // They belong to the skill, so those of the version before stay while these are read.
  const attempts = useListEvidence(roadmapId, step.id, {
    query: { placeholderData: keepPreviousData },
  });
  if (attempts.data === undefined) return <ErrorMessage error={attempts.error} />;
  const { length } = attempts.data;
  if (length === 0) return null;
  return (
    <div className="mt-3">
      <h4 className="mb-1 text-xs font-semibold tracking-wide text-slate-600 uppercase">
        Your evidence
      </h4>
      <ol className="space-y-2">
        {attempts.data.map((attempt, index) => (
          <Attempt key={attempt.id} attempt={attempt} number={length - index} />
        ))}
      </ol>
    </div>
  );
}

function Attempt({ attempt, number }: { attempt: EvidenceOut; number: number }) {
  const { verdict, hint, text, ai_use, link, link_read } = attempt;
  return (
    <li className="rounded-md border border-slate-200 bg-white p-3 text-sm wrap-anywhere">
      <p className="mb-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span>
          Attempt {number} · {minute(attempt.submitted_at)}
        </span>
        {verdict === "done" && <Tag look="done">Reviewed: done</Tag>}
        {verdict === "not_yet" && <Tag look="amber">Reviewed: not yet</Tag>}
        {verdict === null && <Tag>Not reviewed: AI unavailable</Tag>}
      </p>
      {hint && <p className="mb-1 font-medium text-amber-900">Hint: {hint}</p>}
      <p className="whitespace-pre-wrap text-slate-700">{text}</p>
      {ai_use && (
        <p className="mt-1 text-xs whitespace-pre-wrap text-slate-600">AI use: {ai_use}</p>
      )}
      {link && (
        <p className="mt-1 text-xs">
          <a
            href={link}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="text-indigo-700 underline"
          >
            {link}
          </a>
        </p>
      )}
      {link && verdict !== null && link_read === false && (
        <p className="mt-1 text-xs text-amber-800">
          Your link could not be read; the review used your text only.
        </p>
      )}
    </li>
  );
}
