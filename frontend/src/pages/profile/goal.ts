/** What is asked about a goal, and the request that makes its roadmap. */

import {
  type FollowUpOut,
  GoalType,
  LearningFormat,
  type NewFreeTextRoadmap,
  type NewRoadmap,
  Purpose,
} from "../../api/generated/model";

export interface Goal {
  /** Of a goal template; null for a goal in the developer's own words. */
  template_id: string | null;
  /** The template's name, or those words. */
  name: string;
  goal_type: GoalType;
}

/** A goal with the questions that the AI and Waystack ask about it. */
export interface AskedGoal {
  goal: Goal;
  questions: FollowUpOut[];
  asksPurpose: boolean;
}

/** As typed. They stay when the developer goes back to change the goal. */
export interface Answers {
  hoursPerWeek: string;
  targetDate: string;
  targetDomain: string;
  format: LearningFormat;
  purpose: Purpose;
  /** By the question's text. */
  followUps: Readonly<Record<string, string>>;
}

export const NO_ANSWERS: Answers = {
  hoursPerWeek: "10",
  targetDate: "",
  targetDomain: "",
  format: LearningFormat["hands-on"],
  purpose: Purpose.job,
  followUps: {},
};

/** How each goal type is called on a button. */
export const GOAL_WORDS: Record<GoalType, string> = {
  [GoalType.role]: "role",
  [GoalType.project]: "project",
  [GoalType.new_stack]: "stack",
};

/** A target domain counts for a job only: never for a project, nor to build something. */
export function asksDomain({ goal, asksPurpose }: AskedGoal, purpose: Purpose): boolean {
  return goal.goal_type !== GoalType.project && !(asksPurpose && purpose === Purpose.build);
}

function learningAnswers(asked: AskedGoal, answers: Answers) {
  return {
    hours_per_week: Number(answers.hoursPerWeek),
    target_date: answers.targetDate || null,
    preferred_format: answers.format,
    target_domain: (asksDomain(asked, answers.purpose) && answers.targetDomain.trim()) || null,
    follow_ups: asked.questions.map(({ text }) => ({
      question: text,
      answer: answers.followUps[text] ?? "",
    })),
  };
}

export function templateRoadmap(
  template_id: string,
  asked: AskedGoal,
  answers: Answers,
): NewRoadmap {
  return { template_id, ...learningAnswers(asked, answers) };
}

export function freeTextRoadmap(asked: AskedGoal, answers: Answers): NewFreeTextRoadmap {
  return {
    goal: asked.goal.name,
    goal_type: asked.goal.goal_type,
    purpose: asked.asksPurpose ? answers.purpose : null,
    ...learningAnswers(asked, answers),
  };
}
