"use client";

import { Badge } from "@ccr/ui/components/badge";
import { Button } from "@ccr/ui/components/button";
import { Input } from "@ccr/ui/components/input";
import { Spinner } from "@ccr/ui/components/misc";
import { BotIcon, CheckIcon, SparklesIcon, XIcon } from "lucide-react";
import { useCallback, useEffect, useState, useTransition } from "react";
import { toast } from "sonner";
import { useI18n } from "@/i18n/client";
import { latestAgentRunAction, resumeAgentRunAction, startAgentRunAction } from "@/server/actions/agent";
import type { AgentRunView } from "@/server/services/agent-runs";

/** How often the panel refreshes while the agent works. */
const POLL_MS = 3_000;

/**
 * The tumor board preparation agent on one agenda item (Handout 4, Bài 31): a start button, the
 * steps the agent took with its reasons, an approval card for proposed tasks (titles editable,
 * Approve / Reject) and the draft report. Everything here is a draft, not a clinical decision.
 */
export function AgentPanel({ agendaItemId, initialRun }: { agendaItemId: string; initialRun: AgentRunView | null }) {
  const { t } = useI18n();
  const [run, setRun] = useState<AgentRunView | null>(initialRun);
  const [pending, startTransition] = useTransition();

  /** Fetch the latest run of this agenda item. */
  const refresh = useCallback(async () => {
    const result = await latestAgentRunAction(agendaItemId);
    if (result.ok) setRun(result.data);
  }, [agendaItemId]);

  useEffect(() => {
    if (run?.status !== "RUNNING") return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [run?.status, refresh]);

  /** Start a new run; the panel then polls until it finishes or waits for approval. */
  function start() {
    startTransition(async () => {
      const result = await startAgentRunAction(agendaItemId);
      if (!result.ok) toast.error(result.error);
      await refresh();
    });
  }

  const active = run?.status === "RUNNING" || run?.status === "AWAITING_APPROVAL";
  return (
    <div className="space-y-2">
      {!active && (
        <Button variant="ai-outline" size="sm" disabled={pending} onClick={start}>
          {pending ? <Spinner /> : <SparklesIcon />}
          {t("agent.start")}
        </Button>
      )}
      {run && (
        <section className="space-y-2 rounded-md border border-ai-border bg-ai-soft/30 px-3 py-2 text-[13px]">
          <div className="flex flex-wrap items-center gap-2">
            <BotIcon className="size-4 text-ai" />
            <span className="font-medium">{t("agent.title")}</span>
            <Badge variant={run.status === "DONE" ? "approved" : run.status === "FAILED" || run.status === "STOPPED" ? "danger" : "ai"}>{t(`agent.status.${run.status}`)}</Badge>
            {run.status === "RUNNING" && <Spinner />}
            <span className="text-xs text-muted-foreground">{t("agent.meta", { steps: run.stepCount, cost: run.costUsd.toFixed(3), name: run.requesterName })}</span>
          </div>
          <p className="text-xs text-muted-foreground">{t("agent.draftNotice")}</p>
          {run.trail.length > 0 && (
            <ol className="space-y-0.5 text-xs">
              {run.trail.map((entry) => (
                <li key={entry.step}>
                  <span className="font-mono">{entry.step}. {entry.action}</span>
                  <span className="text-muted-foreground"> · {entry.reason}</span>
                </li>
              ))}
            </ol>
          )}
          {run.approval && <ApprovalCard runId={run.id} approval={run.approval} onDone={refresh} />}
          {run.report && (
            <div className="space-y-1">
              <p className="whitespace-pre-line">{run.report.summary}</p>
              {run.report.missing.length > 0 && (
                <ul className="list-disc pl-5 text-xs">
                  {run.report.missing.map((item) => (
                    <li key={item.item}>
                      [{item.priority}] {item.item}: {item.reason}
                    </li>
                  ))}
                </ul>
              )}
              {run.report.proposals.map((proposal) => (
                <p key={proposal.step} className="text-xs text-muted-foreground">
                  {t(proposal.decision === "approved" ? "agent.proposalApproved" : "agent.proposalRejected", { count: proposal.executed.length || proposal.proposed.length })}
                </p>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}

/** The pending proposal: the exact tasks that will be created, titles editable, Approve or Reject. */
function ApprovalCard({ runId, approval, onDone }: { runId: string; approval: NonNullable<AgentRunView["approval"]>; onDone: () => Promise<void> }) {
  const { t } = useI18n();
  const [titles, setTitles] = useState(approval.tasks.map((task) => task.title));
  const [note, setNote] = useState("");
  const [pending, startTransition] = useTransition();

  /** Send the decision; approved tasks are created with the titles as edited here. */
  function decide(approved: boolean) {
    startTransition(async () => {
      const decision = approved ? { approved: true, editedTasks: titles.filter((title) => title.trim()).map((title) => ({ title })) } : { approved: false, note: note || undefined };
      const result = await resumeAgentRunAction(runId, decision);
      if (!result.ok) toast.error(result.error);
      else toast.success(t(approved ? "agent.approved" : "agent.rejected"));
      await onDone();
    });
  }

  return (
    <div className="space-y-2 rounded-md border bg-card p-2">
      <p className="font-medium">{t("agent.approvalTitle")}</p>
      <p className="text-xs text-muted-foreground">{approval.reason}</p>
      {titles.map((title, index) => (
        <Input
          key={index}
          value={title}
          aria-label={t("agent.taskTitle", { number: index + 1 })}
          onChange={(event) => setTitles((current) => current.map((value, i) => (i === index ? event.target.value : value)))}
        />
      ))}
      <Input value={note} placeholder={t("agent.rejectNote")} onChange={(event) => setNote(event.target.value)} />
      <div className="flex gap-2">
        <Button size="sm" disabled={pending} onClick={() => decide(true)}>
          {pending ? <Spinner /> : <CheckIcon />}
          {t("agent.approve")}
        </Button>
        <Button size="sm" variant="outline" disabled={pending} onClick={() => decide(false)}>
          <XIcon />
          {t("agent.reject")}
        </Button>
      </div>
    </div>
  );
}
