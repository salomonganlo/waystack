import { PrioritySource, type RoadmapOut } from "../../api/generated/model";
import { MarketDemand } from "./MarketDemand";
import { ProductNeeds } from "./ProductNeeds";

/** What this part needs of the roadmap: a `RoadmapOut` has it. */
export type OrderedRoadmap = Pick<RoadmapOut, "id" | "goal" | "target_domain" | "priority_source">;

/** What orders the roadmap's path: the job market with its target companies, or the needs of the
 * project. It checks by itself what was not checked yet. An answer that changes the order brings
 * the path and the header with it, as every change does (`api/queryClient.ts`, #208). */
export function Market({ roadmap }: { roadmap: OrderedRoadmap }) {
  return roadmap.priority_source === PrioritySource.product_needs ? (
    <ProductNeeds roadmapId={roadmap.id} />
  ) : (
    <MarketDemand roadmap={roadmap} />
  );
}
