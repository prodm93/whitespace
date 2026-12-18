import { useCallback, useState } from "react";
import type { IdeationProposal, OrchestrateResult, UnmetNeed } from "@/types";
import type { JobResult } from "@/types";
import { orchestrate } from "@/lib/api";
import type { Phase } from "./_workflowTypes";

export interface AnalysisResult {
  needs: UnmetNeed[];
  setNeeds: (n: UnmetNeed[], runId: string) => void;
  proposals: IdeationProposal[];
  setProposals: (p: IdeationProposal[]) => void;
  blockedReason: string;
  ideateSubmitting: boolean;
  handleOrchestrateComplete: (result: JobResult) => void;
  handleIdeate: (selectedTitles: string[]) => Promise<void>;
  handleFreshStart: () => Promise<void>;
}

export function useAnalysis(
  setPhase: (p: Phase) => void,
  setJobId: (id: string) => void,
  setError: (msg: string) => void,
  askQuestions: boolean,
): AnalysisResult {
  const [{ needs, gapRunId }, setRun] = useState({
    needs: [] as UnmetNeed[],
    gapRunId: "",
  });
  const setNeeds = useCallback((needs: UnmetNeed[], gapRunId: string) => {
    setRun({ needs, gapRunId });
  }, []);
  const [proposals, setProposals] = useState<IdeationProposal[]>([]);
  const [blockedReason, setBlockedReason] = useState("");
  const [ideateSubmitting, setIdeateSubmitting] = useState(false);

  const handleOrchestrateComplete = useCallback(
    (result: { result: Record<string, unknown> | null }) => {
      const data = result.result as OrchestrateResult | null;
      if (!data) {
        setBlockedReason("No result returned from the analysis.");
        setPhase("blocked");
        return;
      }
      if (data.status === "awaiting_selection") {
        if (!data.gap_run_id) {
          setBlockedReason("Reload the saved run before selecting gaps.");
          setPhase("blocked");
          return;
        }
        setNeeds(data.needs, data.gap_run_id);
        setPhase("gap-results");
      } else if (data.status === "done" && data.proposals.length > 0) {
        setProposals(data.proposals);
        setPhase("ideation-results");
      } else if (data.status === "blocked") {
        setBlockedReason(data.reason ?? "Analysis could not complete.");
        setPhase("blocked");
      } else {
        setBlockedReason("Analysis complete with no results. Check the logs.");
        setPhase("blocked");
      }
    },
    [setPhase, setNeeds],
  );

  const handleIdeate = useCallback(
    async (selectedTitles: string[]) => {
      setIdeateSubmitting(true);
      try {
        const job = await orchestrate(
          "Run ideation on my selected gaps.",
          selectedTitles,
          false,
          undefined,
          { askQuestions, gapRunId },
        );
        setJobId(job.job_id);
        setPhase("orchestrating");
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "Failed to start ideation.",
        );
      } finally {
        setIdeateSubmitting(false);
      }
    },
    [setJobId, setPhase, setError, askQuestions, gapRunId],
  );

  const handleFreshStart = useCallback(async () => {
    try {
      const job = await orchestrate(
        "Run gap analysis again with the saved profile and domain, ignoring prior memory.",
        [],
        true,
        undefined,
        { askQuestions, gapRunId },
      );
      setJobId(job.job_id);
      setPhase("orchestrating");
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to start fresh.",
      );
    }
  }, [setJobId, setPhase, setError, askQuestions, gapRunId]);

  return {
    needs,
    setNeeds,
    proposals,
    setProposals,
    blockedReason,
    ideateSubmitting,
    handleOrchestrateComplete,
    handleIdeate,
    handleFreshStart,
  };
}
