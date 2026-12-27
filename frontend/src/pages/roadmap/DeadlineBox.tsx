import { useState } from "react";
import { Link } from "react-router";
import { useConfirmRunway, useSetBuffer } from "../../api/generated";
import type { BufferOut, DeadlineOut, RunwayOut, ShortfallOut } from "../../api/generated/model";
import { Button, ErrorMessage, Form, muted, TextField } from "../../ui";
import { counted, day } from "./words";

const NOTICE =
  "mt-2 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900";

/** The learning deadline that the runway gives, what is wrong with it, and its buffer. */
export function DeadlineBox({ roadmapId, deadline }: { roadmapId: number; deadline: DeadlineOut }) {
  const { runway, buffer, learning_deadline } = deadline;
  if (runway === null || buffer === null || learning_deadline === null) return null;
  return (
    <div
      id="learning-deadline"
      className="mb-6 rounded-md border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700"
    >
      <p>
        Learning deadline:{" "}
        <strong className="font-semibold text-slate-900">{day(learning_deadline)}</strong>, your
        runway's end minus the {buffer.kind} buffer.{" "}
        <span className="text-slate-600">Runway set on {day(runway.set_on)}.</span>
      </p>
      {deadline.learning_over && (
        <p className={NOTICE}>
          Your learning time ended on {day(learning_deadline)}: only your {buffer.kind} buffer is
          left, until your runway ends on {day(runway.end)}.
        </p>
      )}
      <RunwayCheck runway={runway} />
      <BufferForm roadmapId={roadmapId} buffer={buffer} />
      {deadline.shortfall && <Shortfall shortfall={deadline.shortfall} />}
    </div>
  );
}

/** A runway never moves by itself: once it is old or over, this asks whether it still holds. */
function RunwayCheck({ runway }: { runway: RunwayOut }) {
  const confirm = useConfirmRunway();
  if (!runway.stale && !runway.passed) return null;
  return (
    <div className="mt-2 space-y-2">
      {runway.passed && (
        <p className={NOTICE}>
          Your runway ended on <strong className="font-semibold">{day(runway.end)}</strong>, so
          every step now falls after it. Confirm or change it to measure the path again.
        </p>
      )}
      <ErrorMessage error={confirm.error} />
      <div className="flex flex-wrap items-center gap-3">
        <span>
          You set your runway on {day(runway.set_on)}.{" "}
          {runway.duration ? `Is your runway still ${runway.duration}?` : "How long is it now?"}
        </span>
        {runway.duration && (
          <Button look="secondary" busy={confirm.isPending} onClick={() => confirm.mutate()}>
            Yes, {runway.duration} from today
          </Button>
        )}
        <Link
          to="/profile?open=runway#runway"
          className="font-medium text-indigo-700 hover:underline"
        >
          Change it
        </Link>
      </div>
    </div>
  );
}

function BufferForm({ roadmapId, buffer }: { roadmapId: number; buffer: BufferOut }) {
  const save = useSetBuffer();
  const [typed, setTyped] = useState<string | null>(null); // null: as stored
  const launch = buffer.kind === "launch";
  return (
    <div className="mt-2">
      <Form
        onSubmit={({ weeks }) =>
          save.mutate(
            { roadmapId, data: { weeks: Number(weeks) } },
            { onSuccess: () => setTyped((now) => (now === weeks ? null : now)) },
          )
        }
        error={save.error}
        busy={save.isPending}
        className="flex flex-wrap items-end gap-3"
      >
        <TextField
          label={`${launch ? "Launch buffer" : "Job-search buffer"} (weeks)`}
          name="weeks"
          type="number"
          min={0}
          max={52}
          step={1}
          required
          value={typed ?? buffer.weeks}
          onChange={({ target }) => setTyped(target.value)}
        />
        <Button type="submit" look="secondary">
          Change it
        </Button>
      </Form>
      {buffer.is_default && (
        <p className={`mt-1 ${muted}`}>
          {counted(buffer.weeks, "week")} is our guess for the time you need after learning to{" "}
          {launch ? "ship and find first users" : "apply and interview"}: change it if you know
          better.
        </p>
      )}
    </div>
  );
}

function Shortfall({
  shortfall: { hours_per_week, lower_level_fits },
}: {
  shortfall: ShortfallOut;
}) {
  return (
    <p className="mt-2 font-medium text-amber-900">
      This path does not fit before your learning deadline.
      {hours_per_week !== null && ` ${hours_per_week} hours a week would fit.`}
      {lower_level_fits && " A lower target level for the steps after the line would fit too."}
      {hours_per_week === null &&
        !lower_level_fits &&
        " Neither more hours nor a lower level closes it: you need a longer runway or a smaller buffer."}
    </p>
  );
}
