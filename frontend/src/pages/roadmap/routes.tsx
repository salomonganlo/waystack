import type { RouteObject } from "react-router";
import { RoadmapPage } from "./RoadmapPage";
import { VersionPage } from "./VersionPage";

/** One roadmap: its gap, its learning path, progress, market demand and product needs. */
export const roadmapRoutes: RouteObject[] = [
  { path: "roadmaps/:roadmapId", element: <RoadmapPage /> },
  { path: "roadmaps/:roadmapId/versions/:number", element: <VersionPage /> },
];
