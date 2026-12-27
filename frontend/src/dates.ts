/** Days as the API gives them, "2026-12-07", in words. A day is never made a `Date`,
 * which would move it to a time zone. */

const MONTHS = [
  ["Jan", "January"],
  ["Feb", "February"],
  ["Mar", "March"],
  ["Apr", "April"],
  ["May", "May"],
  ["Jun", "June"],
  ["Jul", "July"],
  ["Aug", "August"],
  ["Sep", "September"],
  ["Oct", "October"],
  ["Nov", "November"],
  ["Dec", "December"],
] as const;

function parts(day: string) {
  const [year = "", month = "", date = ""] = day.split("-");
  const [short, long] = MONTHS[Number(month) - 1] ?? ["", ""];
  return { year, short, long, date: Number(date) };
}

/** "7 Dec 2026" */
export function shortDay(day: string): string {
  const { year, short, date } = parts(day);
  return `${date} ${short} ${year}`;
}

/** The day in UTC of a moment, "2026-12-07T09:30:00Z", as "7 Dec 2026". */
export function dayOf(moment: string): string {
  return shortDay(new Date(moment).toISOString().slice(0, 10));
}

/** "7 December" */
export function dayAndMonth(day: string): string {
  const { long, date } = parts(day);
  return `${date} ${long}`;
}

/** "December 2026" */
export function monthAndYear(day: string): string {
  const { long, year } = parts(day);
  return `${long} ${year}`;
}
