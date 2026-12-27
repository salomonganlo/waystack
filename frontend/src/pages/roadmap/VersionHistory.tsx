import { Link } from "react-router";
import { Card } from "../../ui";

const SHOWN = 5;

/** Links to every path version, the latest first. */
export function VersionHistory({ roadmapId, latest }: { roadmapId: number; latest: number }) {
  if (latest < 2) return null;
  const numbers = Array.from({ length: latest }, (_, index) => latest - index);
  const links = (shown: number[]) => (
    <ul className="flex flex-wrap gap-2">
      {shown.map((number) => (
        <li key={number}>
          <Link
            to={`/roadmaps/${roadmapId}/versions/${number}`}
            className={`inline-block rounded-full px-2.5 py-1 text-xs ${
              number === latest
                ? "bg-indigo-600 font-semibold text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
            }`}
          >
            version {number}
            {number === latest && " (current)"}
          </Link>
        </li>
      ))}
    </ul>
  );
  return (
    <Card id="version-history" title="Version history">
      {links(numbers.slice(0, SHOWN))}
      {latest > SHOWN && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-indigo-700 underline">
            Show all versions ({latest})
          </summary>
          <div className="mt-2">{links(numbers.slice(SHOWN))}</div>
        </details>
      )}
    </Card>
  );
}
