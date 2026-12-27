import { Link, NavLink } from "react-router";
import { useGetHeader, useLeaveDeveloper } from "../api/generated";
import type { HeaderDeadline } from "../api/generated/model";
import { useNotify } from "../notices";
import { useSession } from "../session";
import { Button, buttonClass } from "../ui";
import { useLeaving } from "../unsaved";

const ITEM =
  "whitespace-nowrap rounded px-1.5 py-1 font-medium text-slate-700 hover:bg-slate-100 hover:text-slate-900 aria-[current=page]:bg-indigo-50 aria-[current=page]:text-indigo-800";

/** The header of a signed-in developer: the active roadmap by its goal, the other pages, how long
 * they have left, and the way out. */
export function SiteHeader() {
  const { mode, developer } = useSession();
  const { data: header } = useGetHeader();
  const roadmap = header?.active_roadmap;
  const name = header?.display_name ?? developer?.display_name;
  return (
    <nav
      aria-label="Main"
      className="flex min-w-0 basis-full flex-wrap items-center gap-2 text-sm lg:flex-1 lg:flex-nowrap"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-1 lg:flex-nowrap">
        {roadmap && (
          <NavLink to={`/roadmaps/${roadmap.id}`} className={`${ITEM} flex min-w-0 gap-1`}>
            My roadmap ·{" "}
            <span
              title={roadmap.goal}
              className="min-w-0 max-w-32 truncate font-normal text-slate-600"
            >
              {roadmap.goal}
            </span>
          </NavLink>
        )}
        <NavLink to="/profile" className={ITEM}>
          Skill profile
        </NavLink>
        {header?.has_skills && (
          <NavLink to="/skill-map" className={ITEM}>
            Skill map
          </NavLink>
        )}
      </div>
      <div className="ml-auto flex flex-wrap items-center gap-x-2 gap-y-1 lg:shrink-0 lg:flex-nowrap">
        {header?.deadline && <Deadline deadline={header.deadline} roadmapId={roadmap?.id} />}
        <NavLink
          to="/account"
          title={`Your account · ${name}`}
          aria-label={`Your account: ${name}`}
          className="max-w-32 truncate rounded px-1.5 py-1 font-medium text-slate-900 underline decoration-slate-300 underline-offset-4 hover:bg-slate-100 hover:decoration-slate-500 aria-[current=page]:bg-indigo-50 aria-[current=page]:text-indigo-800"
        >
          {name}
        </NavLink>
        {mode === "hosted" ? <SignOut /> : <SwitchDeveloper />}
      </div>
    </nav>
  );
}

function Deadline({ deadline, roadmapId }: { deadline: HeaderDeadline; roadmapId?: number }) {
  const { on_track, weeks_left } = deadline;
  const day = new Date(`${deadline.date}T00:00:00`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
  });
  const left = `${weeks_left} week${weeks_left === 1 ? "" : "s"} left`;
  return (
    <Link
      // A deadline with a roadmap is that roadmap's; without one, the runway's end.
      to={
        roadmapId === undefined
          ? "/profile?open=runway#runway"
          : `/roadmaps/${roadmapId}#learning-deadline`
      }
      className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${
        on_track === false
          ? "bg-amber-50 text-amber-900 hover:bg-amber-100"
          : "bg-slate-100 text-slate-700 hover:bg-slate-200"
      }`}
    >
      {on_track === null
        ? `Runway ends ${day} · ${left}`
        : `Learning deadline ${day} · ${left} · ${on_track ? "on track" : "behind"}`}
    </Link>
  );
}

function SwitchDeveloper() {
  const notify = useNotify();
  const leaving = useLeaving();
  const leave = useLeaveDeveloper({
    mutation: { onError: (error) => notify({ tone: "error", text: error.message }) },
  });
  return (
    <Button look="small" busy={leave.isPending} onClick={() => leaving(() => leave.mutate())}>
      Switch developer
    </Button>
  );
}

/** A plain form: signing out goes on to the sign-in service, so the browser has to go there. */
function SignOut() {
  const { csrf_token } = useSession();
  return (
    <form method="post" action="/auth/logout">
      <input type="hidden" name="csrf_token" value={csrf_token} />
      <button type="submit" className={buttonClass("small")}>
        Sign out
      </button>
    </form>
  );
}
