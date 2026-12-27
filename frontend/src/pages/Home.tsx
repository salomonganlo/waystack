import { Navigate } from "react-router";
import { useGetHeader } from "../api/generated";
import { Loaded, Page } from "../ui";

/** The developer's active roadmap, else their skill profile. */
export function Home() {
  const header = useGetHeader();
  return (
    <Page>
      <Loaded query={header}>
        {({ active_roadmap }) => (
          <Navigate to={active_roadmap ? `/roadmaps/${active_roadmap.id}` : "/profile"} replace />
        )}
      </Loaded>
    </Page>
  );
}
