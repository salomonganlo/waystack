# Scenarios: who talks to whom

One interaction diagram per main scenario of Waystack v0.0.4. Each one names the real route, the module that does the work and the store it writes to, so you can follow a click from the browser down to SQLite and back.

Participants used throughout:

| Name | What it is in the code |
| --- | --- |
| Browser (website) | the React website in `frontend/`. It asks the JSON API, and after each change it reads again all that is on screen |
| FastAPI route | a router in `app/api/v1/`; every address below starts with `/api/v1` |
| Roadmaps / domain | `app/roadmaps.py` (the one roadmap write interface) and the pure rules in `app/domain/` (gap, path, replan, runway, market) |
| LangGraph agent | the graphs and calls in `app/agent/` (goal planner, follow-ups, path enrichment, evidence review, market reading, product needs) |
| ChatModels (LLM) | `app/llm/factory.py`: `ChatModels.ask` tries the configured models in order under one deadline and never raises |
| Tavily | `app/llm/tavily.py` (Search and Extract through `langchain-tavily`) and the market post search |
| SQLite | SQLModel tables, migrated by Alembic at startup |

Decisions (Dn) are in the [decision log](../.worklog/README.md); the ones that are hard to reverse are [ADRs](adr/). The [manual test guide](testing/manual-test-guide.md) has the click-by-click checks.

## Contents

1. [Profile and GitHub import](#1-profile-and-github-import)
2. [Goal to gap analysis](#2-goal-to-gap-analysis)
3. [Learning path and runway check](#3-learning-path-and-runway-check)
4. [Progress check: step done, path change](#4-progress-check-step-done-path-change)
5. [Agent feature: happy path](#5-agent-feature-happy-path)
6. [LLM failure: fallback and notice](#6-llm-failure-fallback-and-notice)
7. [Market snapshot and target companies](#7-market-snapshot-and-target-companies)
8. [Follow-up questions and evidence review](#8-follow-up-questions-and-evidence-review)

## 1. Profile and GitHub import

A profile should not start with a long questionnaire. Waystack reads a public GitHub account and suggests skills with their clues, but nothing is stored until the developer confirms it. A skill already in the profile keeps the developer's own rating unless they pick "Use suggested" (D3 + D13, D44).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant D as Roadmaps / domain
    participant G as GitHub API
    participant DB as SQLite

    Dev->>B: type a GitHub username, click Import
    B->>R: POST /profile/github-import
    R->>DB: hosted site only: count the import, or refuse a sixth within the hour (D63)
    R->>G: list public repos, languages, file tree, manifests (GitHubClient)
    G-->>R: repos, plus the cause for each one that could not be read
    R->>D: detect_skills(repos, skill graph)
    D-->>R: detected skills with clues, suggested level and years
    R->>DB: read the profile (to mark "already in profile")
    R-->>B: detected skills, which the page shows ticked if new, or with Keep mine and Use suggested
    Note over B,DB: nothing read from GitHub is stored yet
    Dev->>B: untick wrong rows, pick Keep mine or Use suggested, click Add
    B->>R: POST /profile/github-import/confirmations
    R->>DB: insert ticked new skills (source github)
    R->>DB: update level and years of Use suggested rows (source unchanged)
    R->>D: replan_active() once for the whole click
    D->>DB: new path version if the gap changed
    R-->>B: how many were added and updated
    B->>R: GET everything on screen again (skills, header, roadmaps)
```

## 2. Goal to gap analysis

The gap is the heart of the product: the goal's target skills from the skill graph (parents walked in), minus what the profile already covers, plus the developer's own adjustments. A goal template needs no AI. A goal in free text goes to the LLM, which may only answer with skill graph ids, and falls back to the closest template (D4, D29 + D35).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant A as LangGraph agent
    participant L as ChatModels (LLM)
    participant D as Roadmaps / domain
    participant DB as SQLite

    Dev->>B: pick a goal template, or type a goal in own words
    Note over B,R: follow-up questions first (scenario 8)
    alt goal template
        B->>R: POST /roadmaps (template_id and answers)
    else free-text goal
        B->>R: POST /roadmaps/free-text
        R->>A: plan_goal (node interpret_goal)
        A->>L: ask: which skill graph ids does this goal need
        alt AI answered with valid ids
            L-->>A: target skills
        else AI failed or answered badly
            A->>A: node match_template: closest goal template by keyword
        end
        A-->>R: GoalPlan (targets, AI unavailable reason if any)
    end
    R->>D: Roadmaps.activate(new roadmap with targets and answers)
    D->>DB: insert roadmap, the only active one
    R-->>B: 201 with the roadmap, whose page opens
    B->>R: GET /roadmaps/{id}, /gap, /path and /deadline
    R->>D: gap(roadmap): compute_gap(targets, profile, graph, adjustments)
    D-->>R: gap items (missing or level up), already covered, AI-assisted coding baseline
    R->>D: current_path(roadmap): plan_path(gap), stored as path version 1
    D->>DB: path version and steps
    R-->>B: gap, path, next step
    Dev->>B: Exclude a gap row, add a skill, or Undo
    B->>R: POST /roadmaps/{id}/gap/exclusions or /gap/additions, or DELETE /gap/adjustments/{aid}
    R->>DB: store or delete the gap adjustment
    B->>R: GET the gap and the path again
    R->>D: current_path(roadmap): replan into a new path version with a diff
    R-->>B: the new gap, path and "What changed"
```

## 3. Learning path and runway check

A path is only useful if it fits the time the developer has. The order is deterministic (parents first, then priority), and the runway turns into a learning deadline: steps that end after it are marked, never removed. An old runway is asked about again after 30 days (D5, D28, D41).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant D as Roadmaps / domain
    participant DB as SQLite

    Dev->>B: Settings, Runway, type "6 months", Save runway
    B->>R: PUT /profile/runway
    R->>D: parse_runway(text, today)
    R->>DB: developer.runway_end and runway_set_on
    R-->>B: the runway's end (or a 422, and the typed value stays in the field)
    Dev->>B: open the roadmap
    B->>R: GET /roadmaps/{id}/path and /deadline
    R->>D: current_path(roadmap)
    D->>DB: read latest path version, steps, adjustments
    R->>D: learning_deadline(runway end minus buffer) and deadline_line(steps, hours per week)
    D-->>R: first late step, hours a week that would fit, or a lower level that would
    R->>D: runway_status(set_on, end, today)
    alt runway set more than 30 days ago, or already ended
        R-->>B: the runway's age: "Is your runway still N months?" and a confirm button
        Dev->>B: click "Yes, N months from today"
        B->>R: POST /profile/runway/confirmation
        R->>DB: same duration, restarted from today
    else runway fresh
        R-->>B: path, deadline line, steps after it marked "after the deadline"
    end
    Note over B,R: the page then asks for AI text (scenario 5) and, for a role, the market (scenario 7)
```

## 4. Progress check: step done, path change

The progress check must say when a step is done, what comes next, and what happens when the path changes. A completion raises the profile level and re-plans into a new version, and the diff explains every dropped or added step. A click from an outdated page is refused instead of corrupting progress (D5, D15, D20).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant D as Roadmaps / domain
    participant DB as SQLite

    Dev->>B: click "Mark as done (self-reported)"
    B->>R: POST /roadmaps/{id}/steps/{step_id}/completion
    R->>D: Roadmaps.complete(step, done self-reported)
    alt step is from an older version, or already done
        D-->>R: Refusal
        R-->>B: 409 with "That step is from an earlier version of your path..."; the page reads the current path
    else current step
        D->>DB: mark done inside the write (no race)
        D->>DB: raise the profile skill to the step's target level
        D->>D: replan: new gap, kept, added and dropped steps with reasons
        D->>DB: new path version and path_change rows
        R-->>B: the new path: "Progress N / M", What changed, "Next step: ..."
    end
    Note over Dev,DB: the path also changes when the goal, the profile or an adjustment changes
    Dev->>B: raise a skill on the profile
    B->>R: PUT /profile/skills/{id}
    R->>D: replan_active()
    D->>DB: new version, the skill dropped with "already at target level in your profile"
```

## 5. Agent feature: happy path

The page never waits for the AI. The plain path version is stored first, then the page asks for the AI part in its own request: step text written for this goal (one call per step, side by side), resources found by Tavily Search, and a summary of what changed (D6, D16, D17, D21).

A re-plan can make a new version while the AI still writes the old one, as the job market check of a first visit does. A second request is told that one is running (409): the page asks for the rest once that has ended, and what was written is taken over (D57).

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (website)
    participant R as FastAPI route
    participant A as LangGraph agent
    participant L as ChatModels (LLM)
    participant T as Tavily
    participant DB as SQLite

    B->>R: POST /roadmaps/{id}/path/enrichment (by itself, after the market check)
    R->>DB: read the parts still to do, then release the connection
    R->>A: enrich_path(path, enricher)
    par write_step_text
        A->>L: ask once per step: step text, pairing tip, checkpoint
        L-->>A: text for each step
    and find_resources
        A->>T: Search per new step (at most 4 at once)
        T-->>A: links with titles
    and summarize_changes
        A->>L: ask: summary of what changed
        L-->>A: summary
    end
    A-->>R: Enrichment (all parts answered)
    R->>DB: store text, resources, summary on the version
    R-->>B: the path with "Written by AI for you" steps and the AI summary
    Note over L: the preferred model is tried first. If it fails and a backup answers, an info notice names the switch
```

## 6. LLM failure: fallback and notice

The agent feature must keep working when the LLM fails. Every AI call goes through one function, `ChatModels.ask`, which owns the outage switch, the model walk and the fallback. A failure returns a standard result with a reason, and the page shows the visible notice. Nothing breaks and nothing loops (D6, D7, D17, D21).

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (website)
    participant R as FastAPI route
    participant A as LangGraph agent
    participant L as ChatModels (LLM)
    participant P as LLM providers
    participant DB as SQLite

    B->>R: any AI-backed request (goal, questions, enrichment, evidence, market, product needs)
    R->>A: run the node with its fixed fallback
    A->>L: ask(node, prompt, schema, fallback)
    alt AI_OUTAGE switch on
        L-->>A: fallback with reason "AI switched off"
    else models configured
        loop each model in order, within the overall deadline
            L->>P: structured call (timeout and retries per call)
            P--xL: timeout, provider error, bad key or unusable answer
        end
        L-->>A: fallback with a safe reason (error class, never the message)
    end
    A-->>R: standard result: template goal, fixed questions, template step text, no verdict
    R->>DB: store the standard result, the AI part stays to do
    R-->>B: the standard result, with ai_unavailable and its reason
    Note over B: "AI is unavailable right now — showing a standard result. Reason: ..."
    opt path enrichment only
        B->>R: Retry AI (no automatic retry, so a failure never loops;<br/>none after MAX_ENRICHMENT_ATTEMPTS)
    end
```

## 7. Market snapshot and target companies

A path ordered by what employers ask for today is worth more than one ordered by a template. For a role goal, Waystack searches recent remote job posts on allowlisted hosts through Tavily, counts skills (LLM first, keyword match as fallback), and stores one snapshot per roadmap. Up to five target companies are searched beside it. Without a Tavily key the panel simply says search is off (D30, D33, D36, D39).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant A as LangGraph agent
    participant T as Tavily
    participant L as ChatModels (LLM)
    participant D as Roadmaps / domain
    participant DB as SQLite

    Dev->>B: add a target company with optional domain and job board
    B->>R: POST /roadmaps/{id}/target-companies
    R->>D: add_target_company (5-company limit checked inside the insert)
    D->>DB: target_company row, or "Up to 5 target companies per roadmap."
    R-->>B: the company: the page asks for a new snapshot
    B->>R: POST /roadmaps/{id}/market
    R->>D: market_brief(roadmap) then release the connection
    R->>A: check_market(brief)
    par three host groups
        A->>T: Search "role domain remote", last month, allowlisted hosts
        T-->>A: posts with page text
    and one search per target company
        A->>T: Search "company role remote" on the ATS hosts
        T-->>A: posts matched to the company by URL name or job board
    end
    A->>A: filter by score, date, company, duplicates. Widen domain if too few posts
    A->>L: read up to 20 market posts, one per call (company posts are keyword-counted only)
    alt a post's call fails
        A->>A: keyword count for that post, reason added to the notice
    end
    A-->>R: MarketCheck (counts, company posts, failures)
    R->>D: store_market: snapshot upsert, re-plan if the demand order changes
    D->>DB: market_snapshot, new path version with a market reason
    R-->>B: the market; the page reads the path and the header again
```

## 8. Follow-up questions and evidence review

The AI asks a few questions about the goal before the roadmap is made, and later reviews the evidence for a step's checkpoint. A public link in the evidence is read by Tavily Extract, never by our server, and all developer text reaches the prompt as delimited, untrusted data. Without the AI, the fixed questions are asked and the step can still be self-reported (D6, D32).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant B as Browser (website)
    participant R as FastAPI route
    participant A as LangGraph agent
    participant L as ChatModels (LLM)
    participant T as Tavily
    participant D as Roadmaps / domain
    participant DB as SQLite

    Dev->>B: choose a goal
    B->>R: POST /goal-questions
    R->>A: ask_follow_ups(goal, kind, profile)
    A->>L: up to 3 questions not already asked by the fixed ones
    L-->>A: questions (or failure: fixed questions only, with the notice)
    R-->>B: "A few questions about your goal" (leaving asks first, once something is typed)
    Dev->>B: later, on a step: evidence text and an optional public link
    B->>R: POST /roadmaps/{id}/steps/{step_id}/evidence
    R->>D: can_complete(step), else 409 before any AI call
    R->>DB: claim the roadmap's review, or 409 while another one runs (D70)
    R->>A: review_evidence (node read_link then node review)
    opt a public link was given
        A->>T: Extract the page
        T-->>A: page text (or "not read")
    end
    A->>L: verdict done or not yet, one hint, evidence wrapped as untrusted
    alt verdict done
        R->>D: Roadmaps.complete(step, done reviewed)
        D->>DB: attempt kept, step done, new path version
        R-->>B: "Reviewed: done" and the next step
    else not yet
        R->>DB: attempt kept with its hint
        R-->>B: hint shown under the step
    else AI failed
        R->>DB: attempt kept without a verdict
        R-->>B: the notice, and "Mark as done (self-reported)" still there
    end
```
