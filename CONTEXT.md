# Waystack

Waystack turns a developer's current skills and a goal into a personal learning path they work through step by step, and keeps that path up to date as they progress or change their mind.

## Language

### Who and what they know

**Developer**:
The person who owns a skill profile and one or more roadmaps.
_Avoid_: User, learner, student

**Account**:
What a developer signs in with on the hosted site. It opens exactly one developer's data and nobody else's. The developer is the person; the account is their way in.
_Avoid_: Login, profile (that is the skill profile), user record

**Skill graph**:
The fixed tree of known skills, where each skill may have one parent skill (e.g. JavaScript > Node.js > Next.js).
_Avoid_: Taxonomy, skill tree, catalogue

**Skill**:
One node of the skill graph.
_Avoid_: Technology, competency, topic

**Skill map**:
The skill graph shown by where one developer stands on each skill: known, to learn, done, or not needed for the active roadmap.
_Avoid_: Skill tree view, graph view

**Custom skill**:
A skill a developer has or wants that is not in the skill graph (e.g. Rust). It has no parent. It belongs to the developer who added it, and only they see it: another developer who types the same name has a custom skill of their own.
_Avoid_: Unlisted skill, extra skill, free-text skill

**Level**:
How well a developer knows a skill: Beginner, Intermediate, Advanced or Expert. Not knowing a skill at all counts as below Beginner.
_Avoid_: Score, rating, proficiency

**Skill profile**:
The developer's confirmed skills, each with a level and whole years of experience (0 to 50), shared by all their roadmaps.
_Avoid_: Profile skills, CV, resume

**Import source**:
Where detected skills come from: a public GitHub account or a CV.
_Avoid_: Provider, connector, integration

**Detected skill**:
A skill suggested by one or more import sources, with the clues behind it, that the developer has not yet confirmed.
_Avoid_: Imported skill, inferred skill

**Clue**:
What an import source shows for a detected skill: a repo's language, topic or manifest file, or a line of a CV. A hint, never proof; not to be confused with evidence, which is submitted for a checkpoint.
_Avoid_: Evidence (that is for checkpoints), proof, signal

**Domain**:
An industry a developer works or wants to work in (e.g. fintech, healthtech).
_Avoid_: Sector, vertical, industry (alone)

**Domain experience**:
A domain the developer has worked in, with whole years; part of what they bring, shared by all their roadmaps.
_Avoid_: Background, industry knowledge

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

**Baseline skill**:
A skill Waystack adds to every goal's target skills, whatever the goal (e.g. AI-assisted coding at Beginner). Each developer has it from the start, as a custom skill of their own. It is mandatory: the developer cannot exclude it (a stored exclusion is ignored), and nothing raises its level above Beginner, a developer's own add included.
_Avoid_: Default skill, core skill

**Runway**:
The date by which a developer needs income from their new path, whatever their current situation; shared by all their roadmaps.
_Avoid_: Budget, savings, time left

**Learning deadline**:
The date a roadmap's path should be finished by: the runway's end minus the roadmap's job-search or launch buffer when a runway is set, otherwise an optional date the developer picks.
_Avoid_: Target date, due date

**Job-search buffer**:
The weeks a job-seeking roadmap keeps free at the end of the runway to apply and interview, not to learn.
_Avoid_: Margin, slack

**Launch buffer**:
The weeks a building roadmap keeps free at the end of the runway to ship its first version and find first users.
_Avoid_: Margin, slack

**Target domain**:
The one domain a roadmap aims at, if any; it narrows the market search.
_Avoid_: Preferred domain, focus

**Target company**:
A company a developer would like to work for, named on a roadmap; its current posts are shown and can suggest skills, but do not set the order.
_Avoid_: Dream company, employer (alone)

### The market

**Market demand**:
How often each target skill of a role goal appears in recent job posts for that role and domain; it sets the order of the steps.
_Avoid_: Job trends, popularity, hotness

**Product needs**:
The target skills a project goal's first working version cannot ship without; it sets the order of the steps.
_Avoid_: MVP skills, requirements

**Market suggestion**:
A skill outside the goal that many recent job posts (or the product needs) ask for, offered to the developer to add to their gap. Never added by itself.
_Avoid_: Recommended skill, auto-added skill

**Market snapshot**:
The recent job posts and per-skill counts a roadmap's order was based on, with when and how they were searched. Re-plans reuse it until it is refreshed.
_Avoid_: Cache, market data (alone)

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

**AI pairing tip**:
A short suggestion, per step, for how to use the developer's own AI assistant to learn that step rather than skip it.
_Avoid_: AI hint, prompt tip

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
The visible message shown whenever an answer came from the fixed fallback because an AI or search call was tried and failed (timeout, refused key, outage), was not made because the **AI allowance** or the **Site budget** is used up or too many requests came at once, or no AI provider is configured at all. For a limit it says which one, and when it resets. It is never shown for an optional service that is not configured, such as search without a Tavily key: that is a quiet line where the service matters.
_Avoid_: Error banner, degraded mode

**Market data notice**:
The message shown when market demand could not set the order because too few recent posts were found, or when the search was widened. Nothing failed; it is not the AI unavailable notice.
_Avoid_: Warning, low-data error

**Preferred model**:
The configured chat model a developer chose, on their profile, to be asked first; the others stay as fallbacks in configured order. Stored as a `provider:model` name, never a key. Without one, the configured order applies.
_Avoid_: Default model, favourite model

**Model switch notice**:
The info message shown with a response when the first model in the order failed and another model answered. It names both models and the reason; it is per response and never stored. The AI unavailable notice wins when the fixed fallback answered.
_Avoid_: Fallback warning, provider error

### Using Waystack

**Web session**:
One browser's signed-in time on the hosted site. It ends when the developer signs out there or signs out everywhere, after 14 days without use, or after 30 days.
_Avoid_: Login, token

**Your account**:
The page where a developer downloads their data export or deletes everything they have, in either mode. On the hosted site it also ends all their web sessions ("Sign out everywhere").
_Avoid_: Settings, account settings

**Data export**:
One file with everything Waystack holds of one developer, made when they ask for it and kept nowhere.
_Avoid_: Backup, dump, report

**Deletion record**:
What stays for some weeks after a developer deleted their account: which sign-in account it was and whether the sign-in service has removed it too. It holds no name and no email.
_Avoid_: Tombstone, soft delete

**Email fingerprint**:
What the ledger keeps, until the month ends, of the email that calls were made with, once the account has another email or is deleted, so that neither gives a new AI allowance. It is made with a secret key and is still personal data.
_Avoid_: Anonymous ID, hash

**Hosted site**:
The public Waystack, where developers need an account and the site budget applies.
_Avoid_: Production, cloud version

**Local mode**:
Waystack run from a clone by one person, without accounts and with their own AI keys.
_Avoid_: Demo mode, offline mode

**Connected assistant**:
An AI assistant a developer already has (e.g. Claude, ChatGPT) that they allow to use their Waystack data. It does its own reasoning, so it does not use the AI allowance.
_Avoid_: Plugin, bot, integration

**Approval**:
One time a developer let a **Connected assistant** in, on the sign-in service's page. Every access token of the assistant comes from one. Removing the assistant's access ends all its approvals for good; connecting it again makes a new one.
_Avoid_: Connection, consent, grant (Logto's word)

**AI allowance**:
How much AI and search one developer may use on the hosted site in a calendar day and month (UTC), in money. Nothing is carried over. It belongs to the email address: whoever has the address next starts with what was used. The developer sees the percentage they have used, never the money.
_Avoid_: Credits, tokens, quota

**Site budget**:
The most the hosted site may spend on AI and search for everyone together in a calendar day, month and year (UTC). Once it is used up, the fixed fallbacks answer until the next period. The owner is warned at 50, 80 and 100%.
_Avoid_: Credits, global quota

**Ledger**:
The list of every paid AI and search call, with its highest cost before it is made and its real cost after. It holds no text: no prompt, answer, search or link.
_Avoid_: Log, usage table

## Relationships

- On the **Hosted site**, a **Developer** has one **Account**, an **AI allowance**, and any number of **Connected assistants**, each with one or more **Approvals**.
- Deleting an **Account** deletes its **Developer** with all they own at once and leaves one **Deletion record**; the **Ledger** keeps the cost of their calls, this month's with an **Email fingerprint**.
- A **Developer** has one **Skill profile** and many **Roadmaps**; one **Roadmap** is active.
- A **Developer** has at most one **Runway** and their **Domain experience**, both shared by all their **Roadmaps**.
- A **Detected skill** comes from one or more **Import sources**, each with its **Clues**; it joins the **Skill profile** only once the developer confirms it.
- A **Roadmap** has one **Goal**, its **Gap adjustments**, and many **Path versions**; the latest is the current one.
- A **Roadmap** has its **Job-search buffer** or **Launch buffer**, its **Learning deadline**, an optional **Target domain**, up to five **Target companies**, and one **Market snapshot**.
- **Baseline skills** are among every **Goal**'s **Target skills**.
- A **Path version** has ordered **Steps**; each **Step** closes one **Gap item**.
- A **Step** is done by a "done" **Review** of its **Evidence**, or by **Self-reported completion**; either raises the skill's **Level** in the **Skill profile**.
- Because the **Skill profile** is shared, progress in one **Roadmap** shrinks the **Gap** of the others at their next **Re-plan**.
