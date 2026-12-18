import { useCallback, useEffect, useState } from "react";
import type { IdeationProposal, LatestRunsResponse, UnmetNeed } from "@/types";
import { getLatestRuns } from "@/lib/api";
import { latestJobProposals } from "./_resumeProposals";
import type { Phase } from "./_workflowTypes";

interface ResumeResult {
  latestRuns: LatestRunsResponse | null;
  resumeDismissed: boolean;
  setResumeDismissed: (v: boolean) => void;
  handleResume: () => void;
}

export function useResume(
  setNeeds: (n: UnmetNeed[], runId: string) => void,
  setProposals: (p: IdeationProposal[]) => void,
  setPhase: (p: Phase) => void,
): ResumeResult {
  const [latestRuns, setLatestRuns] = useState<LatestRunsResponse | null>(null);
  const [resumeDismissed, setResumeDismissed] = useState(false);

  useEffect(() => {
    getLatestRuns()
      .then(setLatestRuns)
      .catch(() => {});
  }, []);

  const handleResume = useCallback(() => {
    if (!latestRuns?.gap_run) return;
    setNeeds(latestRuns.gap_run.needs, latestRuns.gap_run.run_id);
    if (latestRuns.idea_runs.length > 0) {
      setProposals(latestJobProposals(latestRuns.idea_runs));
      setPhase("ideation-results");
    } else {
      setPhase("gap-results");
    }
    setResumeDismissed(true);
  }, [latestRuns, setNeeds, setProposals, setPhase]);

  return { latestRuns, resumeDismissed, setResumeDismissed, handleResume };
}
