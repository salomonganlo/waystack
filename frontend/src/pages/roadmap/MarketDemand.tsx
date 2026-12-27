import {
  useAddTargetCompany,
  useGetMarket,
  useRefreshMarket,
  useRemoveTargetCompany,
  useSetMarketMinimum,
  useSetTargetDomain,
} from "../../api/generated";
import {
  CompanyStatus,
  type JobPostOut,
  type MarketOut,
  type MarketSnapshotOut,
  type RoadmapOut,
  type TargetCompanyOut,
} from "../../api/generated/model";
import { DomainField } from "../../DomainField";
import { shortDay } from "../../dates";
import { useKeptFocus } from "../../focus";
import { TypedForm } from "../../TypedForm";
import { Button, Card, ErrorMessage, Loaded, muted, TextField, Working } from "../../ui";
import {
  CheckAgain,
  type OnChecking,
  Suggestions,
  useCheckNotice,
  useOwnCheck,
  useSaysChecking,
} from "./checks";
import { skillKey } from "./words";

const MAX_COMPANIES = 5;

interface MarketDemandProps {
  roadmap: RoadmapOut;
  onChecking: OnChecking;
}

/** How often recent job posts ask for the skills of a role, and the target companies. */
export function MarketDemand({ roadmap, onChecking }: MarketDemandProps) {
  const market = useGetMarket(roadmap.id);
  useSaysChecking(market.data ? null : market.isPending, onChecking);
  return (
    <Card title="Market demand" id="market">
      <Loaded query={market}>
        {(data) => <Demand roadmap={roadmap} market={data} onChecking={onChecking} />}
      </Loaded>
    </Card>
  );
}

/** What a check is for: the target domain and the companies. All from the one answer that also says
 * whether a check is needed: the roadmap's own can come later, and would start a second one. */
function subjectOf({ target_domain, target_companies }: MarketOut): string[] {
  return [`domain ${target_domain}`, ...target_companies.map(({ id }) => `company ${id}`)];
}

function Demand({ roadmap, market, onChecking }: MarketDemandProps & { market: MarketOut }) {
  const { id: roadmapId, goal } = roadmap;
  const { search_on, needs_refresh, minimum_posts, snapshot } = market;
  const { target_domain, target_companies } = market;
  const { clicked, setClicked, onSuccess } = useCheckNotice();
  const check = useRefreshMarket({ mutation: { onSuccess } });
  const subject = search_on && needs_refresh ? subjectOf(market) : null;
  const starts = useOwnCheck(subject, roadmapId, check.mutate, () => setClicked(false));
  const byItself = starts || (check.isPending && !clicked);
  useSaysChecking(starts || check.isPending, onChecking);
  // Only the answer of the check knows that a company's own search failed.
  const failed = new Set(
    check.data?.target_companies
      .filter(({ status }) => status === CompanyStatus.failed)
      .map(({ id }) => id),
  );
  const again = (label: string) => (
    <CheckAgain
      roadmapId={roadmapId}
      check={check}
      onClick={() => setClicked(true)}
      working="Searching recent job posts…"
    >
      {label}
    </CheckAgain>
  );
  return (
    <div className="space-y-4">
      <p className={`wrap-anywhere ${muted}`}>
        Recent remote job posts for {goal}
        {target_domain && ` in ${target_domain}`}
      </p>
      {!search_on && (
        <p className={muted}>Job market search is off: set TAVILY_API_KEY to turn it on.</p>
      )}
      <ErrorMessage error={check.isPending ? null : check.error} />
      {byItself && <Working>Checking the job market…</Working>}
      {subject !== null && !byItself && (
        <div className="space-y-2">
          <p className={muted}>{whyAgain(market)}</p>
          {again(snapshot ? "Refresh market data" : "Retry market search")}
        </div>
      )}
      {snapshot && <Searched snapshot={snapshot} minimum={minimum_posts} offer={search_on} />}
      <Minimum roadmapId={roadmapId} market={market} />
      {snapshot && search_on && !needs_refresh && again("Refresh market data")}
      {snapshot && <Skills snapshot={snapshot} />}
      <Suggestions
        roadmapId={roadmapId}
        title="Often asked for, outside your goal"
        offers={market.suggestions.map(({ skill, posts, percent, companies }) => ({
          skill,
          about: [
            `in ${posts} posts`,
            `demand ${percent}%`,
            ...(companies.length ? [`asked for by ${companies.join(", ")}`] : []),
          ].join(" · "),
        }))}
      />
      {snapshot && (
        <details>
          <summary className="cursor-pointer text-sm font-medium text-indigo-700">
            The {snapshot.posts.length} posts behind the numbers
          </summary>
          <ul className="mt-2 divide-y divide-slate-100 text-sm">
            {snapshot.posts.map((post) => (
              <li key={postKey(post)} className="flex flex-wrap items-baseline gap-2 py-1.5">
                <span className="font-medium wrap-anywhere text-slate-900">{post.company}</span>
                <Post post={post} />
              </li>
            ))}
          </ul>
        </details>
      )}
      <Companies
        roadmapId={roadmapId}
        market={market}
        companies={target_companies.map((company) =>
          company.status === CompanyStatus.pending && failed.has(company.id)
            ? { ...company, status: CompanyStatus.failed }
            : company,
        )}
      />
    </div>
  );
}

function whyAgain({ snapshot, target_companies }: MarketOut): string {
  if (snapshot === null) return "The job market could not be checked yet.";
  return target_companies.some(({ status }) => status === CompanyStatus.pending)
    ? "This snapshot does not cover your new target company yet."
    : "This snapshot is for another target domain.";
}

interface SearchedProps {
  snapshot: MarketSnapshotOut;
  minimum: number;
  /** Whether an old snapshot can be refreshed. */
  offer: boolean;
}

function Searched({ snapshot, minimum, offer }: SearchedProps) {
  const { query, scope, taken_on, posts, orders_path, notice } = snapshot;
  const { is_old, age_days, margin_points, highest_minimum } = snapshot;
  return (
    <>
      <p className="text-sm wrap-anywhere text-slate-700">
        Searched <strong className="font-semibold text-slate-900">{query}</strong> ({scope}) on{" "}
        {shortDay(taken_on)}: {posts.length} posts kept.{" "}
        {orders_path
          ? "Your path follows how often each skill is asked for."
          : "Your path keeps the template's priority."}
      </p>
      {notice && (
        <p className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {notice}
        </p>
      )}
      {is_old && offer && (
        <p className="text-sm text-slate-700">
          This snapshot is {age_days} days old. Refresh it to see what employers ask for now.
        </p>
      )}
      <p className={muted}>
        At a minimum of {minimum} posts, a skill seen in half of them has a margin of about ±
        {margin_points} points (95% interval). {posts.length} posts found: the highest minimum they
        reach is {highest_minimum}.
      </p>
    </>
  );
}

function Minimum({ roadmapId, market }: { roadmapId: number; market: MarketOut }) {
  const change = useSetMarketMinimum();
  return (
    <TypedForm
      showsStored
      onSubmit={({ posts }) => change.mutate({ roadmapId, data: { posts: Number(posts) } })}
      error={change.error}
      busy={change.isPending}
      className="flex flex-wrap items-end gap-3"
    >
      <TextField
        label={`Minimum posts (10 to 50)${market.minimum_is_default ? " · our default" : ""}`}
        name="posts"
        type="number"
        min={10}
        max={50}
        step={1}
        inputMode="numeric"
        required
        defaultValue={market.minimum_posts}
      />
      <Button type="submit" look="secondary">
        Change it
      </Button>
    </TypedForm>
  );
}

function Skills({ snapshot }: { snapshot: MarketSnapshotOut }) {
  const head = "py-2 pr-3 font-medium";
  const cell = "py-2 pr-3";
  return (
    <div>
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-200 text-xs text-slate-500">
          <tr>
            <th className={head}>Skill</th>
            <th className={head}>Required</th>
            <th className={head}>Nice to have</th>
            <th className={head}>Demand</th>
            <th className="py-2 font-medium">Share</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {snapshot.skills.map(({ skill, required, nice_to_have, demand, percent }) => (
            <tr key={skillKey(skill)}>
              <td className={`${cell} font-medium wrap-anywhere text-slate-900`}>{skill.label}</td>
              <td className={cell}>{required}</td>
              <td className={cell}>{nice_to_have}</td>
              <td className={cell}>{demand}</td>
              <td className="py-2">{percent}%</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className={`mt-2 ${muted}`}>
        Demand: required counts 1, nice to have ½. Share = demand ÷ posts.
      </p>
    </div>
  );
}

/** A search keeps one post per company and title; one address can be the page of several. */
const postKey = ({ company, title }: JobPostOut) => JSON.stringify([company, title]);

/** Its words come from the web: always plain text. */
function Post({ post }: { post: JobPostOut }) {
  return (
    <span className="min-w-0 wrap-anywhere">
      <a
        href={post.url}
        rel="noopener noreferrer"
        className="text-indigo-700 underline decoration-indigo-200 hover:text-indigo-900"
      >
        {post.title}
      </a>{" "}
      <span className="text-slate-500">
        · {post.site}
        {post.published && ` · ${post.published}`}
      </span>
    </span>
  );
}

// --- Target companies -------------------------------------------------------------------------

const STATUS = {
  [CompanyStatus.pending]: "not searched yet",
  [CompanyStatus.failed]: "could not search its hiring pages",
  [CompanyStatus.none]: "no current posts found",
};

function statusOf({ status, posts }: TargetCompanyOut): string {
  if (status !== CompanyStatus.found) return STATUS[status];
  return `${posts.length} current post${posts.length === 1 ? "" : "s"}`;
}

interface CompaniesProps {
  roadmapId: number;
  market: MarketOut;
  companies: TargetCompanyOut[];
}

/** Up to five. They never set the order of the path. */
function Companies({ roadmapId, market, companies }: CompaniesProps) {
  const { search_on, shared_domain } = market;
  const add = useAddTargetCompany();
  const aim = useSetTargetDomain({ mutation: { onSuccess: () => keepFocus() } });
  const [part, keepFocus] = useKeptFocus<HTMLDivElement>();
  return (
    <div ref={part} tabIndex={-1} className="space-y-3 focus:outline-none">
      <h3 className="text-sm font-semibold text-slate-900">Your target companies ask for</h3>
      {!search_on && (
        <p className={muted}>Target company search is off: set TAVILY_API_KEY to turn it on.</p>
      )}
      {companies.length > 0 && (
        <ul className="divide-y divide-slate-100 text-sm">
          {companies.map((company) => (
            <Company
              key={company.id}
              roadmapId={roadmapId}
              company={company}
              onRemoved={keepFocus}
            />
          ))}
        </ul>
      )}
      {shared_domain && (
        <div className="space-y-2 text-sm text-slate-700">
          <ErrorMessage error={aim.error} />
          <div className="flex flex-wrap items-center gap-2">
            <span>Your target companies share {shared_domain}. Aim this roadmap at it?</span>
            <Button
              look="secondary"
              busy={aim.isPending}
              onClick={() => aim.mutate({ roadmapId, data: { target_domain: shared_domain } })}
            >
              Use {shared_domain} as target domain
            </Button>
          </div>
        </div>
      )}
      {companies.length < MAX_COMPANIES && (
        <TypedForm
          onSubmit={({ name = "", domain, board }) =>
            add.mutate(
              { roadmapId, data: { name, domain: domain || null, board: board || null } },
              { onSuccess: keepFocus },
            )
          }
          error={add.error}
          busy={add.isPending}
          className="flex flex-wrap items-end gap-3"
        >
          <TextField
            label="Company (up to 5)"
            name="name"
            required
            maxLength={60}
            autoComplete="off"
            placeholder="e.g. CareLink"
          />
          <DomainField label="Its domain (optional)" name="domain" placeholder="e.g. healthtech" />
          <TextField
            label="Its job board (optional)"
            name="board"
            maxLength={200}
            autoComplete="off"
            placeholder="e.g. boards.greenhouse.io/carelink"
          />
          <Button type="submit" look="secondary">
            Add company
          </Button>
        </TypedForm>
      )}
    </div>
  );
}

interface CompanyProps {
  roadmapId: number;
  company: TargetCompanyOut;
  onRemoved: () => void;
}

function Company({ roadmapId, company, onRemoved }: CompanyProps) {
  const { id, name, domain, board, posts, skills } = company;
  const remove = useRemoveTargetCompany({ mutation: { onSuccess: onRemoved } });
  const about = [domain, board && `job board ${board}`, statusOf(company)].filter(Boolean);
  return (
    <li className="py-2">
      <ErrorMessage error={remove.error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 wrap-anywhere">
          <span className="font-medium text-slate-900">{name}</span>{" "}
          <span className={muted}>· {about.join(" · ")}</span>
        </span>
        <Button
          look="secondary"
          aria-label={`Remove ${name}`}
          busy={remove.isPending}
          onClick={() => remove.mutate({ roadmapId, companyId: id })}
        >
          Remove
        </Button>
      </div>
      {skills.length > 0 && (
        <p className="mt-1 text-slate-700">
          Asks for: {skills.map((asked) => `${asked.skill.label} (${asked.posts})`).join(", ")}
        </p>
      )}
      {posts.length > 0 && (
        <ul className="mt-1 space-y-1">
          {posts.map((post) => (
            <li key={postKey(post)}>
              <Post post={post} />
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
