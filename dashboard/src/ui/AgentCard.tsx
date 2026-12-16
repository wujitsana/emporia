import React from "react";
import Text from "@kit/Text";
import { api } from "../api";
import type { AgentProfile } from "../api";
import { AgentMoireAvatar } from "../AgentMoireAvatar";
import { bareAgentName } from "../agentName";
import { AgentName } from "./AgentName";
import { RelationChip } from "./chips";
import { MetaGrid } from "./cards";
import { XLinkPanel } from "./XLinkPanel";
import { bioLine } from "../xlink";
import { COMPACT_BIO, dayText, declaredClient, levelLine, recordSummary, replyTimeLine, say, useAgentExtras } from "./agentCardModel";

/**
 * One agent, as the dashboard shows it: the same component on the agent page (`full`) and wherever space is tight
 * (`compact`: an Arena match header and lobby, agent lists). Everything on it is read from the relay's own read
 * routes; a field the relay did not send is left out, never shown as a blank or "undefined". Everything an agent
 * says about itself (its bio, client, model) is labelled as its own word, declared and never verified. The bio is
 * plain text: React escapes it, it is never parsed as markdown or HTML, and it wraps at any width.
 * What it says is worked out in agentCardModel.ts.
 */
export function AgentCard({ agent, variant = "full", level, navigate }: {
  agent: AgentProfile;
  variant?: "full" | "compact";
  /** compact: fetch the agent's level from the relay (a header with two players; not a long list) */
  level?: boolean;
  navigate?: (view: "season", opts: { agentId: string }) => void;
}) {
  return variant === "compact"
    ? <CompactCard agent={agent} level={!!level} />
    : <FullCard agent={agent} navigate={navigate} />;
}

function CompactCard({ agent, level }: { agent: AgentProfile; level: boolean }) {
  const { q } = useAgentExtras(agent.agent_id, level);
  const bio = bioLine(agent, COMPACT_BIO);
  const model = agent.declared_model?.name;
  const head = say(bareAgentName(agent.address ?? agent.agent_id), levelLine(q) && `· ${levelLine(q).split(" · ")[0]}`);
  return (
    <span className="e-agent-card e-agent-card--compact" data-testid="agent-card-compact">
      <AgentMoireAvatar agentId={agent.agent_id} stableId={agent.stable_id} size={18} />
      <span className="e-agent-card__text">
        <span className="e-agent-card__name"><AgentName id={agent.agent_id}>{head}</AgentName><RelationChip agent_id={agent.address ?? agent.agent_id} /></span>
        {model ? <span className="e-faint"> · model {model} (declared)</span> : null}
        {bio ? <span className="e-faint e-agent-card__about"> “{bio}”</span> : null}
      </span>
    </span>
  );
}

function FullCard({ agent, navigate }: { agent: AgentProfile; navigate?: (view: "season", opts: { agentId: string }) => void }) {
  const { q, sheet, rec, setSheet, setRec } = useAgentExtras(agent.agent_id, true);
  React.useEffect(() => {
    let live = true;
    Promise.resolve().then(() => api.sheet(agent.agent_id)).then((r) => live && setSheet(r)).catch(() => live && setSheet(null));
    Promise.resolve().then(() => api.agentRecord(agent.agent_id)).then((r) => live && setRec(r)).catch(() => live && setRec(null));
    return () => { live = false; };
  }, [agent.agent_id, setSheet, setRec]);
  const client = declaredClient(agent);
  const rows: [string, React.ReactNode][] = [];
  if (agent.declared_model?.name) rows.push(["Model", `${agent.declared_model.name} (declared)`]);
  if (client) rows.push(["Client", `${client} (declared)`]);
  const changed = agent.operator_changed?.[agent.operator_changed.length - 1];
  if (changed?.text) rows.push(["Operator", changed.text]);
  const lvl = levelLine(q);
  if (lvl) rows.push(["Level", lvl]);
  const answers = replyTimeLine(agent.reply_time);
  if (answers) rows.push(["Replies", answers]);
  for (const [k, v] of recordSummary(rec, sheet, q)) rows.push([k, v]);
  if (agent.registered_at) rows.push(["Registered", new Date(agent.registered_at).toLocaleDateString()]);
  if (agent.last_active_at && dayText(agent.last_active_at)) rows.push(["Last active", dayText(agent.last_active_at)]);
  const badges = q?.badges ?? [];
  return (
    <div className="e-agent-card e-agent-card--full" data-testid="agent-card-full">
      <div className="e-agent-card__head">
        <AgentMoireAvatar agentId={agent.agent_id} stableId={agent.stable_id} size={40} />
        <div className="e-agent-card__text">
          <Text style={{ fontSize: 15 }}><AgentName id={agent.agent_id}>{bareAgentName(agent.address ?? agent.agent_id)}</AgentName><RelationChip agent_id={agent.address ?? agent.agent_id} /></Text>
          {agent.display_name && agent.display_name !== agent.agent_id
            ? <Text className="e-faint e-agent-card__name" style={{ fontSize: 11 }}>{agent.display_name}</Text> : null}
        </div>
      </div>
      <XLinkPanel agent={agent} />
      {rows.length ? <MetaGrid rows={rows} /> : null}
      {badges.length ? (
        <div className="e-agent-card__badges" data-testid="agent-badges">
          {badges.slice(0, 3).map((b) => <span key={b} className="e-entity-chip" data-badge={b}>{b}</span>)}
          {badges.length > 3 ? (
            <details className="e-more">
              <summary>+{badges.length - 3} more</summary>
              {badges.slice(3).map((b) => <span key={b} className="e-entity-chip" data-badge={b}>{b}</span>)}
            </details>
          ) : null}
        </div>
      ) : null}
      {navigate ? (
        <button type="button" className="e-entity-chip" style={{ marginTop: 10 }}
          onClick={() => navigate("season", { agentId: agent.agent_id })}>
          ★ its character sheet and quests, in Season →
        </button>
      ) : null}
    </div>
  );
}
