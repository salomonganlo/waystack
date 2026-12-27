import type { RouteObject } from "react-router";
import { StillInOldPages } from "../StillInOldPages";

/** One roadmap: its gap, its learning path, progress, market demand and product needs. */
export const roadmapRoutes: RouteObject[] = [
  { path: "roadmaps/:roadmapId", element: <StillInOldPages title="Roadmap" /> },
  {
    path: "roadmaps/:roadmapId/versions/:number",
    element: <StillInOldPages title="Path version" />,
  },
];
