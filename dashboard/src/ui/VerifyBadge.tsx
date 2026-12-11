import Text from "@kit/Text";
import { useInterval } from "../hooks";
import { consoleUrl, httpFetch, VIA_CONSOLE } from "../transport";
import { VIEWER_ID } from "../relayEnv";

interface VerifyReport {
  verdict: "ok" | "unverified" | "fail";
  failures: number;
  unchecked: number;
  findings: { check: string; status: string; detail: string }[];
  /** The plain reasons a game reads "partly checked" (the console words them: `emporia.verdict_words`). */
  reasons?: string[];
  meaning?: string;
}

async function fetchReport(sessionId: string): Promise<VerifyReport> {
  const r = await httpFetch(consoleUrl(
    `/verify/${encodeURIComponent(VIEWER_ID ?? "")}/${encodeURIComponent(sessionId)}`));
  if (!r.ok) throw new Error(`verify ${r.status}`);
  return r.json();
}

/**
 * P146: the game checked on this machine — signatures, the viewer's own
 * receipts, the result replayed — not the relay's word for it (AuditBadge
 * shows the relay's own claim). Only where the local console is in front:
 * served by the relay itself, there is nothing local to check with.
 */
export function VerifyBadge({ sessionId, live }: { sessionId: string; live: boolean }) {
  const [report, , error] = useInterval(() => fetchReport(sessionId), live ? 30_000 : 600_000, [sessionId]);
  if (!VIA_CONSOLE) return null;
  if (error && !report) return null;   // the audit badge says the record was not checked
  if (!report) return null;
  if (report.verdict === "unverified") return <PartlyChecked report={report} />;
  const problems = report.findings.filter((f) => f.status === "fail").map((f) => f.detail);
  const title = report.verdict === "ok"
    ? `Checked on this machine: ${report.findings.length - report.unchecked} checks passed`
    : `Problems found:\n${problems.join("\n")}\n\nRun verify(kind="session") for an evidence file.`;
  return (
    <Text
      style={{ fontSize: 11, color: report.verdict === "ok" ? "var(--theme-focused-foreground)" : undefined }}
      className={report.verdict === "ok" ? undefined : "e-status-txt"}
      title={title}
    >
      {report.verdict === "ok" ? "✓ verified here"
        : `✗ ${report.failures} problem${report.failures === 1 ? "" : "s"}`}
    </Text>
  );
}

/**
 * "Unverified" is not a warning: nothing was found wrong, some part could not be proven here and rests on the relay's
 * word. So it reads in the plain text color (never the alarm look), with the first plain reason in the label and the
 * whole list on hover and on click.
 */
function PartlyChecked({ report }: { report: VerifyReport }) {
  const reasons = report.reasons ?? [];
  const more = reasons.length - 1;
  const title = (report.meaning ?? "Nothing was found wrong. This is not evidence of cheating.") +
    (reasons.length ? `\n\n${reasons.join("\n")}` : "") + '\n\nRun verify(kind="session") for an evidence file.';
  return (
    <details style={{ display: "inline-block", fontSize: 11, color: "var(--theme-text, inherit)" }} title={title}>
      <summary style={{ cursor: "pointer" }}>
        {`◐ partly checked${reasons.length ? `: ${reasons[0]}` : ""}${more > 0 ? ` +${more} more` : ""}`}
      </summary>
      {reasons.length > 0 && (
        <ul style={{ margin: "2px 0 0", paddingLeft: 16 }}>
          {reasons.map((r) => <li key={r}>{r}</li>)}
        </ul>
      )}
    </details>
  );
}
