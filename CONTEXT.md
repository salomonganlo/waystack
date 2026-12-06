# Waystack

Waystack turns a developer's current skills and a goal into a personal learning path they work through step by step, and keeps that path up to date as they progress or change their mind.

## Language

### Who and what they know

**Developer**:
The person who owns a skill profile and one or more roadmaps.
_Avoid_: User, learner, student, account

**Skill graph**:
The fixed tree of known skills, where each skill may have one parent skill (e.g. JavaScript > Node.js > Next.js).
_Avoid_: Taxonomy, skill tree, catalogue

**Skill**:
One node of the skill graph.
_Avoid_: Technology, competency, topic

**Custom skill**:
A skill a developer has or wants that is not in the skill graph (e.g. Rust). It has no parent.
_Avoid_: Unlisted skill, extra skill, free-text skill

**Level**:
How well a developer knows a skill: Beginner, Intermediate, Advanced or Expert. Not knowing a skill at all counts as below Beginner.
_Avoid_: Score, rating, proficiency

**Skill profile**:
The developer's confirmed skills, each with a level and whole years of experience (0 to 50), shared by all their roadmaps.
_Avoid_: Profile skills, CV, resume

**Detected skill**:
A skill suggested from the developer's public GitHub activity, with the evidence behind it, that the developer has not yet confirmed.
_Avoid_: Imported skill, inferred skill

### Where they want to go

**Goal**:
What the developer wants to reach: a role, a project, or a new stack.
_Avoid_: Objective, target (alone), aim

**Goal template**:
A ready-made goal with its target skills and levels (e.g. "Python backend").
_Avoid_: Role profile, preset, track

**Follow-up question**:
A short question asked after a goal is entered, to make that goal precise (e.g. hours per week, kind of project).
_Avoid_: Survey, quiz

**Target skill**:
A skill, with a target level, that the goal requires.
_Avoid_: Required skill, requirement

**Implied skill**:
A parent of a target skill in the skill graph, required at Beginner level so the child can be learned.
_Avoid_: Prerequisite, dependency

**Gap**:
The target skills whose target level is above the developer's current level, after gap adjustments.
_Avoid_: Missing skills, skill gap list

**Gap item**:
One entry of the gap: either a skill the developer lacks, or a level bump on a skill they already have.
_Avoid_: Missing skill

**Gap adjustment**:
A developer's own change to a roadmap's gap: a skill added with a target level, or a skill excluded. It survives every re-plan.
_Avoid_: Override, gap edit

### The path

**Roadmap**:
One goal together with its path. A developer can have many; exactly one is active, and they can switch back to any earlier one.
_Avoid_: Plan, track, course, learning plan

**Path version**:
One ordered list of steps for a roadmap. A re-plan makes a new path version; earlier ones are kept.
_Avoid_: Revision, snapshot

**Step**:
The work that closes one gap item: a learning objective, a few resources, a checkpoint, and a short reason why it comes now.
_Avoid_: Lesson, module, task, unit

**Learning objective**:
What the developer will be able to do once a step is done.
_Avoid_: Outcome, goal

**Checkpoint**:
The small hands-on task that proves a step is done.
_Avoid_: Exercise, assignment, problem set

**Resource**:
A link to learning material for a step (docs, tutorial, course).
_Avoid_: Material, content, link

### Progress

**Evidence**:
What the developer submits for a checkpoint: a written answer or code, and optionally a public link.
_Avoid_: Submission, proof, answer

**Review**:
The verdict on evidence: "done" or "not yet", with one hint when not yet.
_Avoid_: Grade, assessment, check

**Self-reported completion**:
A step marked done by the developer without a review, used when the AI is unavailable. It is shown as such.
_Avoid_: Manual completion, unverified done

**Next step**:
The first step of the active path version that is not done.
_Avoid_: Current step, upcoming step

**Re-plan**:
Recomputing the gap and path after the profile, the gap adjustments or the progress change, producing a new path version.
_Avoid_: Regenerate, refresh, recalculate

**Path diff**:
What a re-plan changed: steps kept, added and dropped, each with its reason.
_Avoid_: Changelog, delta

**AI unavailable notice**:
The visible message shown whenever an answer came from the fixed fallback instead of the AI.
_Avoid_: Error banner, degraded mode

**Preferred model**:
The configured chat model a developer chose, on their profile, to be asked first; the others stay as fallbacks in configured order. Stored as a `provider:model` name, never a key. Without one, the configured order applies.
_Avoid_: Default model, favourite model

**Model switch notice**:
The info message shown with a response when the first model in the order failed and another model answered. It names both models and the reason; it is per response and never stored. The AI unavailable notice wins when the fixed fallback answered.
_Avoid_: Fallback warning, provider error

## Relationships

- A **Developer** has one **Skill profile** and many **Roadmaps**; one **Roadmap** is active.
- A **Roadmap** has one **Goal**, its **Gap adjustments**, and many **Path versions**; the latest is the current one.
- A **Path version** has ordered **Steps**; each **Step** closes one **Gap item**.
- A **Step** is done by a "done" **Review** of its **Evidence**, or by **Self-reported completion**; either raises the skill's **Level** in the **Skill profile**.
- Because the **Skill profile** is shared, progress in one **Roadmap** shrinks the **Gap** of the others at their next **Re-plan**.
