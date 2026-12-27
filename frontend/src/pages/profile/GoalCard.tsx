import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import {
  useAskGoalQuestions,
  useCreateFreeTextRoadmap,
  useCreateRoadmap,
  useListGoalTemplates,
} from "../../api/generated";
import { GoalType, type RoadmapOut } from "../../api/generated/model";
import { aiNotice, useNotify } from "../../notices";
import {
  Button,
  buttonClass,
  Card,
  Form,
  fieldClass,
  Loaded,
  labelClass,
  muted,
  useRefusal,
  Working,
} from "../../ui";
import { useUnsaved } from "../../unsaved";
import { GoalQuestions } from "./GoalQuestions";
import {
  type Answers,
  type AskedGoal,
  freeTextRoadmap,
  GOAL_WORDS,
  type Goal,
  NO_ANSWERS,
  templateRoadmap,
} from "./goal";

interface GoalCardProps {
  active?: RoadmapOut;
  /** The developer has no skills yet: the goal is the second of two numbered steps (#191). */
  isSecondStep?: boolean;
  /** Offer to choose a goal, also beside an active roadmap. */
  startsChoosing?: boolean;
}

/** The active roadmap; or choosing a goal. Which one is settled when the page opens, so that
 * nothing takes the place of what is being typed. */
export function GoalCard({ active, isSecondStep, startsChoosing }: GoalCardProps) {
  const [chooses] = useState(startsChoosing || active === undefined);
  if (active !== undefined && !chooses) return <ActiveRoadmap roadmap={active} />;
  return <ChooseGoal hasActive={active !== undefined} isSecondStep={isSecondStep} />;
}

function ActiveRoadmap({ roadmap }: { roadmap: RoadmapOut }) {
  return (
    <Card title="Active roadmap">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="min-w-0 text-lg font-semibold wrap-anywhere text-slate-900">
          {roadmap.goal}
        </span>
        <span className="flex flex-wrap gap-2">
          <Link to="/roadmaps/new" className={buttonClass("secondary")}>
            New goal
          </Link>
          <Link to={`/roadmaps/${roadmap.id}`} className={buttonClass()}>
            See the path
          </Link>
        </span>
      </div>
    </Card>
  );
}

/** Two steps on one page: the goal, then the questions about it. What was typed in one stays while
 * the other shows. */
function ChooseGoal({ hasActive, isSecondStep }: { hasActive: boolean; isSecondStep?: boolean }) {
  const navigate = useNavigate();
  const notify = useNotify();
  const [text, setText] = useState("");
  const [type, setType] = useState<GoalType>(GoalType.role);
  const [asked, setAsked] = useState<AskedGoal | null>(null);
  const [answers, setAnswers] = useState<Answers>(NO_ANSWERS);
  const [needsTemplate, setNeedsTemplate] = useState<string | null>(null);
  const saved = useUnsaved(text.trim() !== "" || answers !== NO_ANSWERS);

  const ask = useAskGoalQuestions();
  const fromTemplate = useCreateRoadmap();
  const fromText = useCreateFreeTextRoadmap();
  const building = fromTemplate.isPending || fromText.isPending;

  const step = useRef<HTMLDivElement>(null);
  const isAsked = asked !== null;
  const shown = useRef(isAsked);
  useEffect(() => {
    // The other step is another form: the keyboard and the screen reader start at its top.
    if (shown.current !== isAsked) step.current?.focus();
    shown.current = isAsked;
  }, [isAsked]);

  function open({ id }: RoadmapOut) {
    saved();
    navigate(`/roadmaps/${id}`);
  }

  function forgetErrors() {
    fromTemplate.reset();
    fromText.reset();
  }

  function choose(goal: Goal) {
    setNeedsTemplate(null);
    forgetErrors();
    const { template_id, name, goal_type } = goal;
    ask.mutate(
      { data: template_id === null ? { goal: name, goal_type } : { template_id } },
      {
        onSuccess: (answer) => {
          if (template_id !== null && answer.existing_roadmap_id !== null) {
            fromTemplate.mutate({ data: { template_id } }, { onSuccess: open });
            return;
          }
          notify(aiNotice(answer));
          setAsked({ goal, questions: answer.questions, asksPurpose: answer.asks_purpose });
        },
      },
    );
  }

  function build(asked: AskedGoal) {
    const { template_id } = asked.goal;
    if (template_id !== null) {
      const data = templateRoadmap(template_id, asked, answers);
      fromTemplate.mutate({ data }, { onSuccess: open });
      return;
    }
    fromText.mutate(
      { data: freeTextRoadmap(asked, answers) },
      {
        onSuccess: (roadmap) => {
          notify(aiNotice(roadmap), `/roadmaps/${roadmap.id}`);
          open(roadmap);
        },
        onError: (error) => {
          if (error.kind !== "goal-template-needed") return;
          setNeedsTemplate(error.message);
          setAsked(null);
          forgetErrors();
        },
      },
    );
  }

  const title = isAsked
    ? "A few questions about your goal"
    : isSecondStep
      ? "2 · Your goal"
      : hasActive
        ? "New goal"
        : "Choose a goal";
  return (
    <Card title={title}>
      <div ref={step} tabIndex={-1} className="focus:outline-none">
        {asked ? (
          <GoalQuestions
            asked={asked}
            answers={answers}
            onAnswer={(changed) => setAnswers((before) => ({ ...before, ...changed }))}
            onBuild={() => build(asked)}
            onChangeGoal={() => {
              forgetErrors();
              setAsked(null);
            }}
            busy={building}
            error={fromTemplate.error ?? fromText.error}
          />
        ) : (
          <>
            {isSecondStep && (
              <p className={`mb-2 ${muted}`}>
                Add a few skills first, so your path skips what you already know.
              </p>
            )}
            {hasActive && (
              <p className={`mb-2 ${muted}`}>
                A new goal gets its own roadmap and becomes the active one; your other roadmaps keep
                their progress. A ready-made goal you already have reopens its roadmap.
              </p>
            )}
            <p className={`mb-4 ${muted}`}>
              Pick a ready-made goal or describe your own. Next: a few questions about your time and
              format. AI may add a few about your goal before showing your gap and learning path.
            </p>
            {needsTemplate && (
              <p
                role="alert"
                className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
              >
                {needsTemplate}
              </p>
            )}
            <Form
              onSubmit={() => choose({ template_id: null, name: text, goal_type: type })}
              error={ask.error ?? fromTemplate.error}
              busy={ask.isPending || building}
              className="space-y-6"
            >
              <Templates busy={ask.isPending || building} onChoose={choose} />
              <div className="space-y-3 border-t border-slate-200 pt-6">
                <GoalText value={text} onChange={setText} />
                <div className="flex flex-wrap items-end gap-3">
                  {text.trim() !== "" && (
                    <label className={labelClass}>
                      It is a
                      <select
                        name="goal_type"
                        value={type}
                        onChange={(event) => setType(event.target.value as GoalType)}
                        className={fieldClass}
                      >
                        {Object.values(GoalType).map((type) => (
                          <option key={type}>{type}</option>
                        ))}
                      </select>
                    </label>
                  )}
                  <Button type="submit">Find the skills for this {GOAL_WORDS[type]}</Button>
                </div>
                {ask.isPending && <Working>{busyWords(ask.variables.data)}</Working>}
                {building && <Working>Opening your roadmap…</Working>}
                <p className={muted}>
                  AI picks the skills your goal needs. When AI is unavailable, the closest
                  ready-made goal is used.
                </p>
              </div>
            </Form>
          </>
        )}
      </div>
    </Card>
  );
}

const busyWords = ({ goal_type }: { goal_type?: GoalType }) =>
  `AI is reading your ${goal_type ? GOAL_WORDS[goal_type] : "goal"}…`;

function Templates({ busy, onChoose }: { busy: boolean; onChoose: (goal: Goal) => void }) {
  const templates = useListGoalTemplates();
  return (
    <Loaded query={templates}>
      {(listed) => (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {listed.map(({ id, name, goal_type }) => (
            <Button
              key={id}
              look="secondary"
              className="text-left"
              busy={busy}
              onClick={() => onChoose({ template_id: id, name, goal_type })}
            >
              {name}
            </Button>
          ))}
        </div>
      )}
    </Loaded>
  );
}

function GoalText({ value, onChange }: { value: string; onChange: (text: string) => void }) {
  return (
    <label className={labelClass}>
      Or describe your own goal
      <textarea
        name="goal"
        rows={2}
        maxLength={300}
        placeholder="e.g. Build a RAG chatbot for my team's docs"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        {...useRefusal("goal")}
        className={fieldClass}
      />
    </label>
  );
}
