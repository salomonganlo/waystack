/** What the skill list and the GitHub import both show of a skill. */

export function CustomBadge() {
  return (
    <>
      {" "}
      <small className="rounded bg-slate-100 px-1.5 py-0.5 text-xs font-normal text-slate-600">
        (custom)
      </small>
    </>
  );
}

/** Whole years of experience, as every years field takes them. */
export const YEARS = {
  type: "number",
  min: 0,
  max: 50,
  step: 1,
  inputMode: "numeric",
  required: true,
} as const;

export const yearsOf = (years: number) => `${years} ${years === 1 ? "year" : "years"}`;
