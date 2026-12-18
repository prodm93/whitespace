import { useCallback, useEffect, useState } from "react";
import type { JobResult } from "@/types";
import { useCredentials } from "@/context/CredentialsContext";
import { orchestrate, triggerIngest } from "@/lib/api";
import type { WorkflowActions, WorkflowState } from "./_workflowTypes";
import type { Phase } from "./_workflowTypes";
import { buildIntent, submitSaaS } from "./_workflowUpload";
import { useResume } from "./_useResume";
import { supportedUpload, UNSUPPORTED_DOCUMENT } from "./_uploadFormats";
import { useFileList } from "./_useFileList";
import { useAnalysis } from "./_useAnalysis";
import { useAskQuestions, useQuestions } from "./_useQuestions";

export function useWorkflow(): WorkflowState & WorkflowActions {
  const { credentials, reset: resetCredentials, keysWaiting } = useCredentials();
  const {
    files: profileFiles,
    add: addProfile,
    remove: removeProfile,
  } = useFileList();
  const {
    files: domainFiles,
    add: addDomain,
    remove: removeDomain,
  } = useFileList();

  const [domain, setDomain] = useState("");
  const [cpcClass, setCpcClass] = useState("");
  const [keepFindings, setKeepFindings] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [phase, setPhase] = useState<Phase>("input");
  const [jobId, setJobId] = useState("");

  const [askQuestions, setAskQuestions] = useAskQuestions();
  const analysis = useAnalysis(setPhase, setJobId, setError, askQuestions);
  const { setNeeds, setProposals } = analysis;
  const questions = useQuestions(
    setNeeds,
    setPhase,
    setJobId,
    analysis.handleOrchestrateComplete,
  );
  const { refreshPending, retryOrchestrate } = questions;
  useEffect(() => {
    if (phase === "input") void refreshPending();
  }, [phase, refreshPending]);
  const { latestRuns, resumeDismissed, setResumeDismissed, handleResume } =
    useResume(setNeeds, setProposals, setPhase);

  const handleBuild = useCallback(async () => {
    setError("");
    if (!domain.trim()) {
      setError("Enter a patent domain to search.");
      return;
    }
    if (profileFiles.length === 0) {
      setError("Upload at least one professional profile document.");
      return;
    }
    if (
      !profileFiles.every((file) => supportedUpload(file, "profile")) ||
      !domainFiles.every((file) => supportedUpload(file, "domain"))
    ) {
      setError(UNSUPPORTED_DOCUMENT);
      return;
    }
    setSubmitting(true);
    try {
      if (credentials?.mode === "saas") {
        const job = await submitSaaS(
          profileFiles.map((f) => f.file),
          domainFiles.map((f) => f.file),
          domain,
          keepFindings,
        );
        setJobId(job.job_id);
        setPhase("orchestrating");
      } else {
        const result = await triggerIngest(
          domain,
          cpcClass,
          profileFiles.map((f) => f.file),
          domainFiles.map((f) => f.file),
          keepFindings,
        );
        setJobId(result.job_id);
        setPhase("ingesting");
      }
      setNeeds([], "");
      setProposals([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setSubmitting(false);
    }
  }, [
    domain,
    cpcClass,
    profileFiles,
    domainFiles,
    keepFindings,
    credentials?.mode,
    setNeeds,
    setProposals,
  ]);

  const handleIngestComplete = useCallback(async (ingest: JobResult) => {
    try {
      const job = await orchestrate(
        buildIntent(domain, keepFindings),
        [],
        false,
        undefined,
        { askQuestions, ingestJobId: ingest.job_id },
      );
      setJobId(job.job_id);
      setPhase("orchestrating");
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to start analysis.",
      );
      setPhase("input");
    }
  }, [domain, keepFindings, askQuestions]);

  const handleRetryIngest = useCallback(() => {
    setPhase("input");
    setJobId("");
  }, []);
  const handleRetryOrchestrate = useCallback(() => {
    void retryOrchestrate(() => {
      setPhase(analysis.needs.length > 0 ? "gap-results" : "input");
      setJobId("");
    });
  }, [retryOrchestrate, analysis.needs.length]);
  const goToInput = useCallback(() => {
    setPhase("input");
    setJobId("");
    setError("");
  }, []);
  const goToGapResults = useCallback(() => {
    setPhase("gap-results");
    setJobId("");
  }, []);

  const backAction =
    phase === "input"
      ? resetCredentials
      : phase === "ideation-results"
        ? goToGapResults
        : goToInput;
  const backLabel =
    phase === "input"
      ? "Credentials"
      : phase === "ideation-results"
        ? "Gap results"
        : "Back";

  return {
    profileFiles,
    domainFiles,
    domain,
    cpcClass,
    keepFindings,
    submitting,
    error,
    phase,
    jobId,
    needs: analysis.needs,
    proposals: analysis.proposals,
    blockedReason: analysis.blockedReason,
    ideateSubmitting: analysis.ideateSubmitting,
    latestRuns,
    resumeDismissed,
    backAction,
    backLabel,
    setDomain,
    setCpcClass,
    setKeepFindings,
    setResumeDismissed,
    addProfile,
    removeProfile,
    addDomain,
    removeDomain,
    handleBuild,
    handleIngestComplete,
    handleOrchestrateComplete: questions.handleOrchestrateComplete,
    handleIdeate: analysis.handleIdeate,
    handleFreshStart: analysis.handleFreshStart,
    handleRetryIngest,
    handleRetryOrchestrate,
    goToInput,
    goToGapResults,
    handleResume,
    questions: questions.questions,
    questionsEditable: questions.questionsEditable,
    askQuestions,
    setAskQuestions,
    answersSubmitting: questions.answersSubmitting,
    submitError: questions.submitError,
    hasPendingQuestions: questions.pendingRun !== null,
    keysWaiting,
    handleSubmitAnswers: questions.handleSubmitAnswers,
    handleOpenQuestions: () => questions.handleOpenQuestions(),
  };
}
