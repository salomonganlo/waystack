import { type ReactNode, type RefObject, useEffect, useRef } from "react";
import { useSearchParams } from "react-router";
import {
  useAddDomain,
  useClearRunway,
  useConfirmRunway,
  useGetAiAllowance,
  useGetPreferredModel,
  useGetRunway,
  useListDomains,
  useRateDomain,
  useRemoveDomain,
  useSetPreferredModel,
  useSetRunway,
} from "../../api/generated";
import type { DomainExperienceOut, PreferredModelOut, RunwayOut } from "../../api/generated/model";
import { DomainField } from "../../DomainField";
import { shortDay } from "../../dates";
import { useKeptFocus, useNamedInAddress } from "../../focus";
import { useNothingHere } from "../../nothingHere";
import { Button, ErrorMessage, Form, fieldClass, Loaded, muted, TextField } from "../../ui";
import { AllowanceUse, allowanceSummary } from "../account/AllowanceUse";

/** The settings of the skill profile: domains, runway, AI model and allowance. It needs nothing
 * from the page around it. `?open=` with a card's `name` unfolds it and `#` with its `id` scrolls
 * to it: `?open=runway#runway` in the header, `?open=model#model-picker` in the notice about
 * another AI model. */
export function ProfileSettings() {
  return (
    <section aria-labelledby="settings-heading" className="space-y-4">
      <h2 id="settings-heading" className="mb-4 text-lg font-semibold text-slate-900">
        Settings
      </h2>
      <Domains />
      <Runway />
      <Model />
      <Allowance />
    </section>
  );
}

interface SettingsCardProps {
  id: string;
  title: string;
  /** The setting's value in one line; undefined while it loads. */
  summary: string | undefined;
  /** Its name after `?open=`. */
  name?: string;
  /** It asks for something: it unfolds by itself. */
  asks?: boolean;
  children: ReactNode;
}

/** Folded until it is opened, and then it stays open: also when its value changes. */
function SettingsCard({ id, title, summary, name, asks = false, children }: SettingsCardProps) {
  const card = useNamedInAddress<HTMLDetailsElement>(id, unfold, summary !== undefined);
  const [search] = useSearchParams();
  const open = asks || (name !== undefined && search.get("open") === name);
  useEffect(() => {
    if (open && card.current) unfold(card.current);
  }, [open, card]);
  return (
    <details
      id={id}
      ref={card}
      className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
    >
      <summary className="cursor-pointer text-base font-semibold wrap-anywhere text-slate-900">
        {title} · <span className="font-normal text-slate-600">{summary ?? "…"}</span>
      </summary>
      <div className="mt-4 flex flex-col gap-3">{children}</div>
    </details>
  );
}

function unfold(card: HTMLDetailsElement): void {
  card.open = true;
}

/** Around a form: `clear()` puts back what its fields began with, or what is stored by now. The
 * keyboard stays where it is. */
function useClearedForm<T extends HTMLElement = HTMLDivElement>(): [
  RefObject<T | null>,
  () => void,
] {
  const around = useRef<T>(null);
  return [around, () => around.current?.querySelector("form")?.reset()];
}

// --- Domain experience ----------------------------------------------------------------------

const inYears = (years: number) => `${years} year${years === 1 ? "" : "s"}`;

function Domains() {
  const domains = useListDomains();
  const [form, clearForm] = useClearedForm();
  const add = useAddDomain({ mutation: { onSuccess: clearForm } });
  const [list, keepFocus] = useKeptFocus<HTMLDivElement>();
  const summary = domains.data?.map(({ domain, years }) => `${domain} (${inYears(years)})`);
  return (
    <SettingsCard
      id="domain-experience"
      name="domains"
      title="Domain experience"
      summary={summary && (summary.join(", ") || "none yet")}
    >
      <Loaded query={domains}>
        {(rows) => (
          <div ref={list} tabIndex={-1} className="focus:outline-none">
            {rows.length === 0 ? (
              <p className={muted}>
                No domain experience yet. It is shared by all your roadmaps and never changes your
                step estimates.
              </p>
            ) : (
              <ul className="divide-y divide-slate-100">
                {rows.map((row) => (
                  <Domain key={row.id} row={row} onRemoved={keepFocus} />
                ))}
              </ul>
            )}
          </div>
        )}
      </Loaded>
      <div ref={form}>
        <Form
          onSubmit={({ domain = "", years = "" }) =>
            add.mutate({ data: { domain, years: Number(years) } })
          }
          error={add.error}
          busy={add.isPending}
          className="flex flex-wrap items-end gap-3"
        >
          <DomainField label="Domain" name="domain" required placeholder="e.g. healthtech" />
          <YearsField defaultValue={1} />
          <Button type="submit">Add domain</Button>
        </Form>
      </div>
    </SettingsCard>
  );
}

function YearsField(props: { defaultValue: number; "aria-label"?: string }) {
  return (
    <TextField
      label="Years"
      name="years"
      type="number"
      min={0}
      max={50}
      step={1}
      inputMode="numeric"
      required
      {...props}
    />
  );
}

function Domain({ row, onRemoved }: { row: DomainExperienceOut; onRemoved: () => void }) {
  const { id, domain, years } = row;
  const rate = useRateDomain();
  const remove = useRemoveDomain({ mutation: { onSuccess: onRemoved } });
  const [form, showStored] = useClearedForm<HTMLLIElement>();
  // Other years can also come from adding the domain again.
  // biome-ignore lint/correctness/useExhaustiveDependencies: when the stored years change
  useEffect(showStored, [years]);
  return (
    <li ref={form} className="py-3">
      <ErrorMessage error={remove.error} />
      <Form
        onSubmit={(typed) => rate.mutate({ domainId: id, data: { years: Number(typed.years) } })}
        error={rate.error}
        busy={rate.isPending}
        className="flex flex-wrap items-end gap-3"
      >
        <span className="min-w-40 flex-1 self-center text-sm font-medium wrap-anywhere text-slate-900">
          {domain}
        </span>
        <YearsField defaultValue={years} aria-label={`Years in ${domain}`} />
        <Button type="submit" look="secondary" aria-label={`Save ${domain}`}>
          Save
        </Button>
        <Button
          look="danger"
          aria-label={`Remove ${domain}`}
          busy={remove.isPending}
          onClick={() => remove.mutate({ domainId: id })}
        >
          Remove
        </Button>
      </Form>
    </li>
  );
}

// --- Runway ---------------------------------------------------------------------------------

function Runway() {
  const query = useGetRunway();
  const none = useNothingHere(query, "not-found");
  const runway = none ? undefined : query.data;
  const [part, keepFocus] = useKeptFocus<HTMLDivElement>();
  const [form, clearForm] = useClearedForm();
  const set = useSetRunway({ mutation: { onSuccess: clearForm } });
  const clear = useClearRunway({ mutation: { onSuccess: keepFocus } });
  return (
    <SettingsCard
      id="runway"
      name="runway"
      title="Runway"
      summary={runway ? `ends ${shortDay(runway.end)}` : none ? "not set" : undefined}
      asks={runway?.stale || runway?.passed}
    >
      <p className={muted}>
        How long you can keep going before you need income from your new path: for example 6 months
        when you are between jobs, 3 months when you are leaving a job, or 10 weeks when you are
        launching your own product. Optional; it only sets the learning deadline of your roadmaps
        and never leaves this app.
      </p>
      <div ref={part} tabIndex={-1} className="space-y-3 focus:outline-none">
        {none ? (
          <p className={muted}>No runway set.</p>
        ) : (
          <Loaded query={query}>
            {(stored) => (
              <>
                <p className="text-sm text-slate-700">
                  Your runway ends on{" "}
                  <strong className="font-semibold text-slate-900">{shortDay(stored.end)}</strong>{" "}
                  <span className={muted}>(set on {shortDay(stored.set_on)})</span>.
                </p>
                <RunwayCheck runway={stored} onConfirmed={keepFocus} />
              </>
            )}
          </Loaded>
        )}
      </div>
      <div ref={form}>
        <Form
          onSubmit={({ duration = "" }) => set.mutate({ data: { duration } })}
          error={set.error}
          busy={set.isPending}
          className="flex flex-wrap items-end gap-3"
        >
          <TextField
            label={`${runway ? "Change it" : "Runway"} (a duration from today)`}
            name="duration"
            required
            maxLength={20}
            autoComplete="off"
            placeholder="e.g. 6 months or 10 weeks"
          />
          <Button type="submit" look="secondary">
            Save runway
          </Button>
        </Form>
      </div>
      {runway && (
        <div>
          <ErrorMessage error={clear.error} />
          <Button look="danger" busy={clear.isPending} onClick={() => clear.mutate()}>
            Clear runway
          </Button>
        </div>
      )}
    </SettingsCard>
  );
}

/** A stored runway never moves: once it is old, or its end has passed, it asks whether the same
 * duration still holds (#131). */
function RunwayCheck({ runway, onConfirmed }: { runway: RunwayOut; onConfirmed: () => void }) {
  const confirm = useConfirmRunway({ mutation: { onSuccess: onConfirmed } });
  const { set_on, end, duration, stale, passed } = runway;
  if (!stale && !passed) return null;
  return (
    <>
      {passed && (
        <p className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          Your runway ended on <strong className="font-semibold">{shortDay(end)}</strong>, so every
          step now falls after it. Confirm or change it to measure the path again.
        </p>
      )}
      <ErrorMessage error={confirm.error} />
      <div className="flex flex-wrap items-center gap-3 text-sm text-slate-700">
        <span>
          You set your runway on {shortDay(set_on)}.{" "}
          {duration ? `Is your runway still ${duration}?` : "How long is it now?"}
        </span>
        {duration && (
          <Button look="secondary" busy={confirm.isPending} onClick={() => confirm.mutate()}>
            Yes, {duration} from today
          </Button>
        )}
      </div>
    </>
  );
}

// --- AI model -------------------------------------------------------------------------------

const DEFAULT_ORDER = "Default order";

/** The preferred model, unless it is no longer configured: then the default order applies. */
const preferred = ({ choices, preferred_model }: PreferredModelOut) =>
  choices.find(({ name }) => name === preferred_model);

function Model() {
  const model = useGetPreferredModel();
  // One after the other, so that the last choice wins when someone goes through the list.
  const choose = useSetPreferredModel({ mutation: { scope: { id: "preferred-model" } } });
  const save = (name = "") => choose.mutate({ data: { preferred_model: name || null } });
  return (
    <SettingsCard
      id="model-picker"
      name="model"
      title="Preferred model"
      summary={model.data && (preferred(model.data)?.label ?? DEFAULT_ORDER)}
    >
      <p className={muted}>The model that answers first; the others stay as fallbacks.</p>
      <Loaded query={model}>
        {(data) => {
          const stored = preferred(data)?.name ?? "";
          const chosen = choose.variables?.data.preferred_model ?? "";
          return (
            <Form
              onSubmit={({ preferred_model }) => save(preferred_model)}
              error={choose.error}
              busy={choose.isPending}
              className="flex flex-col items-start gap-2"
            >
              <label className="flex max-w-full flex-col gap-1 text-sm font-medium text-slate-700">
                Model
                <select
                  name="preferred_model"
                  className={fieldClass}
                  value={choose.isPending ? chosen : stored}
                  onChange={(event) => save(event.target.value)}
                >
                  <option value="">{DEFAULT_ORDER}</option>
                  {data.choices.map(({ name, label }) => (
                    <option key={name} value={name}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <Button type="submit" look="secondary">
                Save model
              </Button>
            </Form>
          );
        }}
      </Loaded>
    </SettingsCard>
  );
}

// --- AI allowance ---------------------------------------------------------------------------

/** Nothing where no allowance applies. */
function Allowance() {
  const { data } = useGetAiAllowance();
  if (data === undefined || data.periods.length === 0) return null;
  return (
    <SettingsCard id="ai-allowance" title="AI allowance" summary={allowanceSummary(data.periods)}>
      <AllowanceUse periods={data.periods} />
    </SettingsCard>
  );
}
