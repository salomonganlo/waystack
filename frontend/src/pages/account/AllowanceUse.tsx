import type { AllowanceUseOut } from "../../api/generated/model";
import { dayAndMonth } from "../../dates";
import { useSession } from "../../session";
import { muted } from "../../ui";

const PERIODS = { day: "Today", month: "This month", year: "This year" };

/** In one line, by the period that is fullest: "40% used this month". */
export function allowanceSummary(periods: AllowanceUseOut[]): string {
  const [fullest] = periods.toSorted((one, other) => other.percent_used - one.percent_used);
  return fullest
    ? `${fullest.percent_used}% used ${PERIODS[fullest.period].toLowerCase()}`
    : "no limit";
}

/** How much of their AI allowance the developer has used, and when it starts again. */
export function AllowanceUse({ periods }: { periods: AllowanceUseOut[] }) {
  const { mode } = useSession();
  return (
    <>
      <p className={muted}>
        How much AI and search you can use. When it is used up, or too little is left for the next
        AI answer, you get standard results until it starts again.{" "}
        {mode === "hosted" &&
          "It belongs to your email address, so earlier use with it counts too. "}
        AI can also pause for everyone when the site's budget is used up.
      </p>
      <dl className="flex flex-col gap-3 text-sm">
        {periods.map(({ period, percent_used, resets_on }) => (
          <div key={period}>
            <dt className="font-medium text-slate-900">{PERIODS[period]}</dt>
            <dd>
              <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                <span>{percent_used}% used</span>
                <span className={muted}>Starts again on {dayAndMonth(resets_on)} (UTC)</span>
              </div>
              <div
                aria-hidden="true"
                className="mt-1 h-2 w-full overflow-hidden rounded-full bg-slate-100"
              >
                <div
                  className="h-full rounded-full bg-indigo-600"
                  style={{ width: `${percent_used}%` }}
                />
              </div>
            </dd>
          </div>
        ))}
      </dl>
    </>
  );
}
