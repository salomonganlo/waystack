import { useId } from "react";
import { useListKnownDomains } from "../../api/generated";
import { type FollowUpOut, LearningFormat, Purpose } from "../../api/generated/model";
import {
  Button,
  Form,
  fieldClass,
  labelClass,
  muted,
  SelectField,
  TextField,
  useRefusal,
  Working,
} from "../../ui";
import { type Answers, type AskedGoal, asksDomain } from "./goal";

interface GoalQuestionsProps {
  asked: AskedGoal;
  answers: Answers;
  onAnswer: (changed: Partial<Answers>) => void;
  onBuild: () => void;
  onChangeGoal: () => void;
  busy: boolean;
  error: Error | null;
}

/** The AI's follow-up questions (none when it is unavailable), each optional, and the fixed ones. */
export function GoalQuestions(props: GoalQuestionsProps) {
  const { asked, answers, onAnswer, onBuild, onChangeGoal, busy, error } = props;
  const domains = useListKnownDomains();
  const domainList = useId();
  return (
    <>
      <p className="mb-4 text-lg font-semibold wrap-anywhere text-slate-900">{asked.goal.name}</p>
      <Form onSubmit={onBuild} error={error} busy={busy} className="space-y-6">
        {asked.questions.length > 0 && (
          <div className="space-y-3">
            <p className={muted}>
              AI asks about your goal so your path fits it. Every answer is optional.
            </p>
            {asked.questions.map((question, index) => (
              <FollowUp
                key={question.text}
                name={`follow_ups.${index}.answer`}
                question={question}
                answer={answers.followUps[question.text] ?? ""}
                onAnswer={(answer) =>
                  onAnswer({ followUps: { ...answers.followUps, [question.text]: answer } })
                }
              />
            ))}
          </div>
        )}
        {asked.asksPurpose && (
          <PurposeQuestion
            purpose={answers.purpose}
            onAnswer={(purpose) => onAnswer({ purpose })}
          />
        )}
        <div className="flex flex-wrap items-end gap-3">
          <TextField
            label="Hours per week"
            name="hours_per_week"
            type="number"
            min={1}
            max={60}
            required
            value={answers.hoursPerWeek}
            onChange={(event) => onAnswer({ hoursPerWeek: event.target.value })}
          />
          <TextField
            label="Target date (optional)"
            name="target_date"
            type="date"
            value={answers.targetDate}
            onChange={(event) => onAnswer({ targetDate: event.target.value })}
          />
          {asksDomain(asked, answers.purpose) && (
            <>
              <TextField
                label="Target domain (optional)"
                name="target_domain"
                list={domainList}
                maxLength={40}
                placeholder="e.g. fintech"
                autoComplete="off"
                value={answers.targetDomain}
                onChange={(event) => onAnswer({ targetDomain: event.target.value })}
              />
              <datalist id={domainList}>
                {domains.data?.map((domain) => (
                  <option key={domain} value={domain} />
                ))}
              </datalist>
            </>
          )}
          <SelectField
            label="Preferred format"
            name="preferred_format"
            options={Object.values(LearningFormat)}
            value={answers.format}
            onChange={(event) => onAnswer({ format: event.target.value as LearningFormat })}
          />
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit">Build my roadmap</Button>
          <Button look="secondary" busy={busy} onClick={onChangeGoal}>
            Change the goal
          </Button>
          {busy && <Working>Building your roadmap…</Working>}
        </div>
      </Form>
    </>
  );
}

interface FollowUpProps {
  name: string;
  question: FollowUpOut;
  answer: string;
  onAnswer: (answer: string) => void;
}

function FollowUp({ name, question: { text, options }, answer, onAnswer }: FollowUpProps) {
  const refusal = useRefusal(name);
  if (options.length === 0) {
    return (
      <TextField
        label={text}
        name={name}
        maxLength={200}
        value={answer}
        onChange={(event) => onAnswer(event.target.value)}
      />
    );
  }
  return (
    <label className={labelClass}>
      {text}
      <select
        name={name}
        value={answer}
        onChange={(event) => onAnswer(event.target.value)}
        {...refusal}
        className={fieldClass}
      >
        <option value="">Skip this question</option>
        {options.map((option) => (
          <option key={option}>{option}</option>
        ))}
      </select>
    </label>
  );
}

const PURPOSES = { [Purpose.job]: "For a job", [Purpose.build]: "To build something" };

interface PurposeQuestionProps {
  purpose: Purpose;
  onAnswer: (purpose: Purpose) => void;
}

function PurposeQuestion({ purpose, onAnswer }: PurposeQuestionProps) {
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium text-slate-700">
        For a job, or to build something?
      </legend>
      <p className={muted}>
        A job orders your path by what recent job posts ask for and keeps a job-search buffer;
        building orders it by what your first version cannot ship without and keeps a launch buffer.
      </p>
      {Object.values(Purpose).map((choice) => (
        <label key={choice} className="mr-4 inline-flex items-center gap-2 text-sm text-slate-700">
          <input
            type="radio"
            name="purpose"
            value={choice}
            checked={purpose === choice}
            onChange={() => onAnswer(choice)}
          />
          {PURPOSES[choice]}
        </label>
      ))}
    </fieldset>
  );
}
