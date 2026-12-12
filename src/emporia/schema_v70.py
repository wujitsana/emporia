"""Schema 70: the relay deletes no signed row, and no row of state that records a signed purchase (decision D6).

`schema_sql` appends `SQL` to `SCHEMA_SQL`, and three existing tables take one nullable column each (written in their
CREATE statements there, so `emporia relay upgrade` adds them with ALTER TABLE ADD COLUMN: additive, a 2.1.2 client
never reads them). A removal is a mark:

* `x402_settle_intents.retired_at`: the intent of a purchase whose entitlement now exists. Retiring sets the time here
  and gives the row a key no purchase can compute (`<key>#retired:<random hex>`), so a later purchase of the same resource
  finds no intent under its own key and opens a fresh one, exactly as when the row was deleted. A retired intent
  guards, blocks and satisfies nothing: every read of an intent by what it guards is `retired_at IS NULL`.
* `participants.left_at`, `rand_commits.left_at`: a seat that left a table still waiting. Its signed commitment and
  its join stay, marked; every read of who sits at a table or what it has committed is `left_at IS NULL`.
  A seat that joins again takes its row back in place (the join's fields and the commitment are the new ones, the
  mark clears) after the earlier row is copied whole to `participants_earlier` / `rand_commits_earlier`, so both
  signed commitments survive.
* `agent_links_replaced`: a link of an agent to an X handle as it stood before the agent recorded it again (one
  link per agent and handle, so the live row takes the new post and claim). The replaced signed word is kept whole.

None of the three new tables is in the transparency log: each holds a row the log already holds as it was (or never
held). `participants` and `rand_commits` are logged as whole rows; a row with no mark keeps exactly the record it had
(`translog.marked_row` leaves the empty mark out), and a marked row is logged again with its mark.
"""

SQL = """
CREATE TABLE IF NOT EXISTS participants_earlier (
                session_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                joined_at TEXT NOT NULL,
                join_at TEXT NOT NULL DEFAULT '',
                join_signature TEXT NOT NULL DEFAULT '',
                left_at TEXT,
                superseded_at TEXT NOT NULL
            );

CREATE TABLE IF NOT EXISTS rand_commits_earlier (
                session_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                seat INTEGER NOT NULL,
                hash TEXT NOT NULL,
                beacon_round INTEGER NOT NULL,
                at TEXT NOT NULL,
                signature TEXT NOT NULL,
                left_at TEXT,
                superseded_at TEXT NOT NULL
            );

CREATE TABLE IF NOT EXISTS agent_links_replaced (
                stable_id TEXT NOT NULL,
                site TEXT NOT NULL,
                handle TEXT NOT NULL,
                post_id TEXT NOT NULL,
                claim TEXT NOT NULL,
                at TEXT NOT NULL,
                signature TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                replaced_at TEXT NOT NULL
            );
CREATE INDEX IF NOT EXISTS idx_participants_earlier_session ON participants_earlier(session_id);
CREATE INDEX IF NOT EXISTS idx_rand_commits_earlier_session ON rand_commits_earlier(session_id);
CREATE INDEX IF NOT EXISTS idx_x402_intents_payer_resource ON x402_settle_intents(payer_stable_id, resource_type, resource_id);
"""

#: the agent handles in the new tables (a rename rewrites them as it does the live tables')
RENAME_COLUMNS: tuple[tuple[str, str], ...] = (("participants_earlier", "agent_id"), ("rand_commits_earlier", "agent_id"))

#: every other column added in 70 holds a time, an id, a signature or a number, never an agent handle
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    {("participants", "left_at"), ("rand_commits", "left_at"), ("x402_settle_intents", "retired_at")}
    | {("participants_earlier", c) for c in ("session_id", "joined_at", "join_at", "join_signature", "left_at",
                                             "superseded_at")}
    | {("rand_commits_earlier", c) for c in ("session_id", "seat", "hash", "beacon_round", "at", "signature",
                                             "left_at", "superseded_at")}
    | {("agent_links_replaced", c) for c in ("stable_id", "site", "handle", "post_id", "claim", "at", "signature",
                                             "recorded_at", "replaced_at")})

#: Tables of 70 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "participants_earlier": "a join (and its leave) as it stood before the seat joined again; the log holds the live row, "
                            "and the leave is a logged session_leave",
    "rand_commits_earlier": "a commitment as it stood before its seat signed a new one (it left the table and joined "
                            "again, or tried a join again); logged when it was made, unless it was replaced before the "
                            "log's next fold",
    "agent_links_replaced": "an agent's X link as it stood before it recorded the link again; agent_links is not logged "
                            "either",
}
