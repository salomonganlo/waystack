import { useState } from "react";
import { useLocation } from "react-router";
import { useGetProfile, useListRoadmaps } from "../../api/generated";
import type { ProfileOut, RoadmapOut } from "../../api/generated/model";
import { buttonClass, Loaded, muted, Page } from "../../ui";
import { GoalCard } from "./GoalCard";
import { RoadmapsCard } from "./RoadmapsCard";
import { SkillsCard } from "./SkillsCard";

export function ProfilePage() {
  const profile = useGetProfile();
  const roadmaps = useListRoadmaps();
  return (
    <Page title="Skill profile">
      <Loaded query={profile}>
        {(profile) => (
          <Loaded query={roadmaps}>
            {(roadmaps) => <Profile profile={profile} roadmaps={roadmaps} />}
          </Loaded>
        )}
      </Loaded>
    </Page>
  );
}

function Profile({ profile, roadmaps }: { profile: ProfileOut; roadmaps: RoadmapOut[] }) {
  // Without skills, they come first, as numbered steps (#191). It stays so until the page is
  // opened again: the first skill added must not move the form it was typed in.
  const [firstSteps] = useState(profile.skills.length === 0);
  return (
    <>
      {firstSteps && <SkillsCard title="1 · Your skills" skills={profile.skills} />}
      <GoalCard active={roadmaps.find(({ is_active }) => is_active)} isSecondStep={firstSteps} />
      {roadmaps.length > 0 && <RoadmapsCard roadmaps={roadmaps} />}
      {!firstSteps && <SkillsCard title="Skill profile" skills={profile.skills} />}
      <Settings />
    </>
  );
}

/** Domains, runway, AI model and allowance. `ProfileSettings.tsx` (#301) takes this place, with the
 * `?open=runway#runway` and `?open=model#model-picker` that links to this page use. */
function Settings() {
  const { search, hash } = useLocation();
  return (
    <section aria-labelledby="settings-heading">
      <h2 id="settings-heading" className="mb-4 text-lg font-semibold text-slate-900">
        Settings
      </h2>
      <p className={`mb-3 ${muted}`}>
        Domain experience, runway, preferred model and AI allowance are not in the new website yet.
      </p>
      <a
        href={`/profile${search}${hash || "#settings-heading"}`}
        className={`inline-block ${buttonClass("secondary")}`}
      >
        Open your settings in the current pages
      </a>
    </section>
  );
}
