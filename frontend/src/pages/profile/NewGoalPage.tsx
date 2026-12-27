import { useListRoadmaps } from "../../api/generated";
import { Loaded, Page } from "../../ui";
import { GoalCard } from "./GoalCard";

/** Another goal, for a developer who has an active roadmap. */
export function NewGoalPage() {
  const roadmaps = useListRoadmaps();
  return (
    <Page title="New goal">
      <Loaded query={roadmaps}>
        {(roadmaps) => (
          <GoalCard active={roadmaps.find(({ is_active }) => is_active)} startsChoosing />
        )}
      </Loaded>
    </Page>
  );
}
