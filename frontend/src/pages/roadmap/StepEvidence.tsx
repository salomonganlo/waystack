import { keepPreviousData, useQueryClient } from "@tanstack/react-query";
import { type TextareaHTMLAttributes, useState } from "react";
import { ApiError } from "../../api/client";
import { useCompleteStep, useListEvidence, useSubmitEvidence } from "../../api/generated";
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
import type { Expect } from "./whatChangedPlace";
import { minute } from "./words";

/** What to say when the step on screen is not the one that Waystack has now. */
const CHANGED: Record<string, string> = {
  "step-already-done": "That step is already done.",
  "stale-step":
    "That step is from an earlier version of your path, so it was not marked done. This is the current version.",
};

const EMPTY = { text: "", link: "", ai_use: "" };

interface EvidenceFormProps {
  roadmapId: number;
  /** Its ID changes with the path version. This form stays, with what is typed in it. */
  step: StepOut;
  isNext: boolean;
  expect: Expect;
  onCompleted: () => void;
}

/** Prove a step's checkpoint to the AI, or mark the step done without it. */
export function EvidenceForm({ roadmapId, step, isNext, expect, onCompleted }: EvidenceFormProps) {
  const [typed, setTyped] = useState(EMPTY);
  const notify = useNotify();
  const queries = useQueryClient();

  /** The step was done or replaced meanwhile: say so above the path as it is now, as the step on
   * screen may be gone with its form. */
  async function readAgain(error: Error) {
    expect(null);
    await queries.invalidateQueries();
    const text = error instanceof ApiError ? CHANGED[error.kind] : undefined;
    if (text) notify({ tone: "error", text });
  }

  const submit = useSubmitEvidence({
    mutation: {
      onError: readAgain,
      onSuccess: (review, sent) => {
        // The attempt is kept in the list below. What was typed since then is the next one.
        setTyped((now) => (now === sent.data ? EMPTY : now));
        if (review.verdict !== "done") expect(null);
        const notice = aiNotice(review);
        if (notice === null) return;
        const partly = review.ai_unavailable !== null && review.verdict !== null;
        notify(partly ? { ...notice, title: "The AI review is incomplete." } : notice);
      },
    },
  });
  const complete = useCompleteStep({
    mutation: { onError: readAgain, onSuccess: onCompleted },
  });
  const busy = submit.isPending || complete.isPending;

  // #299's guard goes here once it is merged: useUnsaved(!submit.isPending && something is typed).

  const field = (name: keyof typeof EMPTY) => ({
    name,
    value: typed[name],
    onChange: ({ target }: { target: { value: string } }) =>
      setTyped((now) => ({ ...now, [name]: target.value })),
  });
  const error = submit.error ?? complete.error;
  const shownError = error instanceof ApiError && error.kind in CHANGED ? null : error;

  return (
    <div className="mt-3">
      <Form
        onSubmit={() => {
          complete.reset();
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
