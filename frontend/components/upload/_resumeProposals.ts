import type { IdeaRun, IdeationProposal } from "@/types";

/**
 * The proposals of every ideation run of the newest run's job, in the order the job made
 * them. The runs arrive newest first. A run saved without a job stands on its own.
 */
export function latestJobProposals(ideaRuns: IdeaRun[]): IdeationProposal[] {
  const latest = ideaRuns[0];
  if (!latest) return [];
  if (!latest.job_id) return latest.proposals;
  return ideaRuns
    .filter((run) => run.job_id === latest.job_id)
    .reverse()
    .flatMap((run) => run.proposals);
}
