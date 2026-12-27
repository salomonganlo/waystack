import { useParams } from "react-router";
import { useGetDeadline, useGetGap, useGetPath, useGetRoadmap } from "../../api/generated";
import type { DeadlineOut, GapOut, PathOut, RoadmapOut } from "../../api/generated/model";
import { Loaded, Page } from "../../ui";
import { NotFound } from "../NotFound";
import { useEnrichment } from "./enrichment";
import { GapCards } from "./GapCards";
import { GoalCard } from "./GoalCard";
import { useGapChanges } from "./gapChanges";
import { useOpenSteps } from "./openSteps";
import { PathCard } from "./PathCard";
import { SummaryCard } from "./SummaryCard";
import { useUnsavedEvidence } from "./unsavedEvidence";
import { VersionHistory } from "./VersionHistory";
import { WhatChanged } from "./WhatChanged";
import { useWhatChanged } from "./whatChangedPlace";

const LOOK_AGAIN_MS = 2_000;

export function RoadmapPage() {
  const { roadmapId = "" } = useParams();
  return /^\d+$/.test(roadmapId) ? <OneRoadmap roadmapId={Number(roadmapId)} /> : <NotFound />;
}

function OneRoadmap({ roadmapId }: { roadmapId: number }) {
  const roadmap = useGetRoadmap(roadmapId);
  const gap = useGetGap(roadmapId);
  const deadline = useGetDeadline(roadmapId);
  const path = useGetPath(roadmapId, {
    query: {
      // While a request writes the steps, perhaps another tab's, look whether it is done.
      refetchInterval: ({ state }) =>
        state.data?.enrichment === "running" ? LOOK_AGAIN_MS : false,
    },
  });
  return (
    <Page title={roadmap.data?.goal ?? "Roadmap"}>
      <Loaded query={roadmap}>
        {(roadmap) => (
          <Loaded query={gap}>
            {(gap) => (
              <Loaded query={path}>
                {(path) => (
                  <Loaded query={deadline}>
                    {(deadline) => (
                      <Roadmap roadmap={roadmap} gap={gap} path={path} deadline={deadline} />
                    )}
                  </Loaded>
                )}
              </Loaded>
            )}
          </Loaded>
        )}
      </Loaded>
    </Page>
  );
}

interface RoadmapProps {
  roadmap: RoadmapOut;
  gap: GapOut;
  path: PathOut;
  deadline: DeadlineOut;
}

function Roadmap({ roadmap, gap, path, deadline }: RoadmapProps) {
  const enrichment = useEnrichment(roadmap.id, path);
  const openSteps = useOpenSteps(path.steps);
  const onUnsaved = useUnsavedEvidence();
  const { underGap, place, expect } = useWhatChanged(path.version, gap);
  const changes = useGapChanges(roadmap.id, expect);
  const next = path.steps.find(({ id }) => id === path.next_step_id) ?? null;
  const whatChanged = <WhatChanged path={path} next={next} ref={place} />;
  return (
    <>
      <GoalCard roadmap={roadmap} targets={gap.targets} />
      <SummaryCard path={path} deadline={deadline} />
      {!underGap && whatChanged}
      <GapCards gap={gap} changes={changes} />
      {underGap && whatChanged}
      <PathCard
        roadmap={roadmap}
        path={path}
        deadline={deadline}
        enrichment={enrichment}
        openSteps={openSteps}
        onUnsaved={onUnsaved}
        expect={expect}
      />
      {/* #301 puts Market.tsx here: the market demand of a role, or the product needs of a project,
          with its link in SummaryCard. A role typed as free text without a template has neither. */}
      <VersionHistory roadmapId={roadmap.id} latest={path.version} />
    </>
  );
}
