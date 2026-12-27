import {
  useGetProductNeeds,
  useRefreshProductNeeds,
  useSetProjectDescription,
} from "../../api/generated";
import type { ProductNeedsOut } from "../../api/generated/model";
import { TypedForm } from "../../TypedForm";
import { Button, Card, ErrorMessage, Loaded, TextField, Working } from "../../ui";
import {
  CheckAgain,
  type OnChecking,
  Suggestions,
  useCheckNotice,
  useOwnCheck,
  useSaysChecking,
} from "./checks";
import { skillKey } from "./words";

interface ProductNeedsProps {
  roadmapId: number;
  onChecking: OnChecking;
}

/** What the first working version of the project can't ship without, ranked by AI. */
export function ProductNeeds({ roadmapId, onChecking }: ProductNeedsProps) {
  const needs = useGetProductNeeds(roadmapId);
  useSaysChecking(needs.data ? null : needs.isPending, onChecking);
  return (
    <Card title="Product needs" id="product-needs">
      <Loaded query={needs}>
        {(data) => <Needs roadmapId={roadmapId} needs={data} onChecking={onChecking} />}
      </Loaded>
    </Card>
  );
}

function Needs({ roadmapId, needs, onChecking }: ProductNeedsProps & { needs: ProductNeedsOut }) {
  const { description, ranked_for, needs_refresh, ranking, suggestions } = needs;
  const { clicked, setClicked, onSuccess } = useCheckNotice();
  const check = useRefreshProductNeeds({ mutation: { onSuccess } });
  const describe = useSetProjectDescription();
  const starts = useOwnCheck(needs_refresh ? [description] : null, roadmapId, check.mutate, () =>
    setClicked(false),
  );
  const byItself = starts || (check.isPending && !clicked);
  useSaysChecking(starts || check.isPending, onChecking);
  const again = (label: string) => (
    <CheckAgain
      roadmapId={roadmapId}
      check={check}
      onClick={() => setClicked(true)}
      working="Ranking what your project needs…"
    >
      {label}
    </CheckAgain>
  );
  return (
    <div className="space-y-4">
      <p className="text-sm text-slate-500">
        What the first working version of your project cannot ship without.
      </p>
      <ErrorMessage error={check.isPending ? null : check.error} />
      {byItself && <Working>Ranking what your project needs first…</Working>}
      {needs_refresh && !byItself && (
        <div className="space-y-2">
          <p className="text-sm text-slate-500">
            {ranked_for
              ? "These needs are for an earlier project description."
              : "Your project's needs could not be ranked yet."}
          </p>
          {again("Rank them again")}
        </div>
      )}
      <TypedForm
        showsStored
        onSubmit={(typed) =>
          describe.mutate({ roadmapId, data: { description: typed.description ?? "" } })
        }
        error={describe.error}
        busy={describe.isPending}
        className="flex flex-wrap items-end gap-3"
      >
        <div className="min-w-0 grow *:*:w-full">
          <TextField
            label="Your project"
            name="description"
            required
            maxLength={300}
            defaultValue={description}
          />
        </div>
        <Button type="submit" look="secondary">
          Change it
        </Button>
      </TypedForm>
      {ranking.length > 0 ? (
        <div>
          <p className="text-sm text-slate-700">
            Your path starts with these, most needed first; parents still come before their
            children.
          </p>
          <ol className="mt-2 list-decimal space-y-1 pl-6 text-sm text-slate-900">
            {ranking.map((skill) => (
              <li key={skillKey(skill)}>{skill.label}</li>
            ))}
          </ol>
        </div>
      ) : (
        !needs_refresh && (
          <p className="text-sm text-slate-700">Your path keeps the goal's priority.</p>
        )
      )}
      {!needs_refresh && again("Rank product needs again")}
      <Suggestions
        roadmapId={roadmapId}
        title="Your project also needs, outside your goal"
        offers={suggestions.map((skill) => ({ skill }))}
      />
    </div>
  );
}
