import { useState } from "react";
import { useGetProfile, useListRoadmaps } from "../../api/generated";
import type { ProfileOut, RoadmapOut } from "../../api/generated/model";
import { Loaded, Page } from "../../ui";
import { GoalCard } from "./GoalCard";
import { ProfileSettings } from "./ProfileSettings";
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
      <ProfileSettings />
    </>
  );
}
