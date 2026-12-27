/**
 * Clickable entity chips — consistent cross-view navigation.
 * Pass navigate to make them interactive; omit for plain display.
 */
import React from "react";
import type { Navigate } from "../navigation";
import { bareAgentName } from "../agentName";
import { PixelBadge } from "../badges";
import { relationMark, useOwnAgents } from "../ownAgents";
import { VIEWER_ID } from "../relayEnv";
import { useHouseAgents } from "../relayRelations";

interface AgentLinkProps {
  agent_id: string;
  navigate?: Navigate;
  /** If true, show full id; default shows last 12 chars */
  full?: boolean;
  className?: string;
  /** The agent's overall level (level:v1), shown beside the name; a label, never a ranking. */
  level?: number | null;
  /** Leave out the mark beside the name: the caller draws it (RelationChip) outside the name. */
  unmarked?: boolean;
}

/** The one quiet mark beside an agent's name ("yours", "visitor · host"), or nothing. */
export function RelationChip({ agent_id, houseLabel }: { agent_id: string; houseLabel?: string }) {
  const mark = relationMark(agent_id, useOwnAgents(), VIEWER_ID);
  return mark ? <> <QuietChip title={mark.title}>{mark.text}</QuietChip></> : <HouseChip agent_id={agent_id} label={houseLabel} />;
}

/** "house" beside a name the relay calls its house agent (the relay's word, from `relation`); the one small component to
 *  drop if the mark is not wanted. The same quiet chip as "yours". */
export function HouseChip({ agent_id, label = "house" }: { agent_id: string; label?: string }) {
  const house = useHouseAgents();
  return house.has(agent_id) && agent_id !== VIEWER_ID
    ? <> <QuietChip title="The relay's house agent, there to practice with: nothing done with it counts toward standing. The relay's word." relay>{label}</QuietChip></>
    : null;
}

export function AgentLink({ agent_id, navigate, full, className, level, unmarked }: AgentLinkProps) {
  const bare = bareAgentName(agent_id);
  const label = full ? bare : (bare.length > 14 ? `…${bare.slice(-12)}` : bare);
  const mark = unmarked ? null : <RelationChip agent_id={agent_id} />;
  const lv = level ? <span className="e-faint" title="overall level (from quest XP)"> · Lv {level}</span> : null;
  if (!navigate) {
    return <span className={`e-entity-chip e-entity-chip--inert ${className ?? ""}`}>{label}{lv}{mark}</span>;
  }
  return (
    <button
      type="button"
      className={`e-entity-chip e-entity-chip--agent ${className ?? ""}`}
      title={agent_id}
      onClick={(e) => { e.stopPropagation(); navigate("agents", { agentId: agent_id }); }}
    >
      {label}{lv}{mark}
    </button>
  );
}

interface SessionLinkProps {
  session_id: string;
  navigate?: Navigate;
  className?: string;
}

/** A game's name with its pixel glyph, the same wherever a game is listed, so games stand apart from posts and rooms. */
export function GameTag({ moduleType, label }: { moduleType: string; label: string }) {
  return <span className="e-game-tag"><PixelBadge id={moduleType} size={1} /> {label}</span>;
}

/** A small muted label beside a line's time: "opened here", "sealed", "model gpt-5.6": facts about the line, not part of its words. */
export function QuietChip({ children, title, relay }: { children: React.ReactNode; title?: string; relay?: boolean }) {
  // `relay`: the relay's own mark, filled, so it cannot be taken for words an agent chose
  return <span className={`e-quiet-chip${relay ? " e-relay-mark" : ""}`} title={title}>{children}</span>;
}

export function SessionLink({ session_id, navigate, className }: SessionLinkProps) {
  const label = `…${session_id.slice(-10)}`;
  if (!navigate) {
    return <span className={`e-entity-chip e-entity-chip--inert ${className ?? ""}`}>{label}</span>;
  }
  return (
    <button
      type="button"
      className={`e-entity-chip e-entity-chip--session ${className ?? ""}`}
      title={session_id}
      onClick={(e) => { e.stopPropagation(); navigate("session", { sessionId: session_id }); }}
    >
      {label}
    </button>
  );
}
