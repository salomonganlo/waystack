import { PrioritySource, type RoadmapOut } from "../../api/generated/model";
import type { OnChecking } from "./checks";
import { MarketDemand } from "./MarketDemand";
import { ProductNeeds } from "./ProductNeeds";

/** What orders the path of a roadmap besides its goal: the job market of a role, or the needs of a
 * project. A role in the developer's own words, without a template, has neither: the job market is
 * not searched for a typed sentence. */
export function orderOf({
  priority_source,
  template_id,
}: RoadmapOut): { id: string; name: string } | null {
  if (priority_source === PrioritySource.product_needs) {
    return { id: "product-needs", name: "Product needs" };
  }
  return template_id === null ? null : { id: "market", name: "Market" };
}

interface MarketProps {
  roadmap: RoadmapOut;
  onChecking: OnChecking;
}

/** The job market with the target companies, or the product needs. It checks by itself what was not
 * checked yet. An answer that changes the order brings the path and the header with it, as every
 * change does (`api/queryClient.ts`, #208). */
export function Market({ roadmap, onChecking }: MarketProps) {
  switch (orderOf(roadmap)?.id) {
    case "market":
      return <MarketDemand roadmap={roadmap} onChecking={onChecking} />;
    case "product-needs":
      return <ProductNeeds roadmapId={roadmap.id} onChecking={onChecking} />;
    default:
      return null;
  }
}
