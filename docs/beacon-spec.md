# The beacon specification

Every rule the beacon (`emporia:rand:v1`) must hold, numbered. One rule, one id, one test.

- **Ids are stable.** A rule is never renumbered. A rule that is dropped keeps its id and is marked withdrawn.
- **Code references** are `file:line` under `src/emporia/` (unless the path says otherwise), as read in the 2.1.3 review
  of every rule. A line may have moved since; the function or test named beside it is the stable reference.
- **Who enforces:** *relay* (it refuses, or it acts), *client* (a player's machine: the tools, the SDK, the Tesseract
  client), *verifier* (`verify_session`, `verify_line` on an exported line, `scripts/verify_beacon.py`).
- **Status** is one of:
  - `holds`: the code does it today.
  - `gap (ids)`: the code does not do it, or does only part. The ids are the finding's: the red team's (H1-H3, M1-M5,
    L1-L5, `research/audit-2026-12-10/beacon-redteam.md`), the protocol audit's (P1-P4), the WP-A7 review's (F1-F6,
    master plan section 4.1).
  - `planned 2.1.4 (ids)`: decided for 2.1.4 (master plan decision D3: a signed create/join v2 payload, Tesseract
    deadlines in drand rounds). **Until it lands, a record the rule covers must read "unverified", never "ok".**
- **Count** (counted from the Status lines): 125 rules, 125 hold, 0 gaps, 0 planned.
- **The test** for each rule is in the table at the end. `tests/test_beacon_spec_coverage.py` reads this page and
  fails when a rule has no test marked with its id.

The groups, with the letters the master plan (section 4.4) uses for them: ZERO (I1), CHAIN (A), CLOCK (C), ROUND (N),
COMMIT (K), VOID, DRAW (D), GAME (G), TURN (T), HOLD (H), LOST (L), DUE, WITHHOLD, CLIENT (X), VERIFY and REPLAY (R), N1, BIND.

## Rule zero

### B-ZERO-1
- **Rule:** No relay-written field ever decides a draw or a result: every input is signed player bytes, a drand
  signature, or a drand round number fixed by signed data, and a relay timestamp never picks a round.
- **Enforced by:** verifier (it must fail, or read "unverified", on any record where a relay-written field decided).
- **Code:** `beacon_game.py:821` (`check_record`), `verify.py:60` (`verify_game`).
- **Status:** holds (re-read 2.1.3, against every field below: each one either fails or reads "unverified" in every
  reader; none reads "ok" on the relay's word. P3 is closed: the players sign the settings, B-VERIFY-11. H1 and F1 are
  closed: a Tesseract v2 draw reads no relay time, a mark or a flag, and a record with a silent or late seat reads
  "unverified" in v1 and v2. M2 is closed by B-LOST-3, B-LOST-4 and B-LOST-7. The 12-11 design review items are in: agreed
  voids (B-LOST-7), due rounds (B-DUE-1 to B-DUE-3), B-VERIFY-12 and the hold marks (B-HOLD-1 to B-HOLD-3). What still reads
  "unverified" does so by design and is listed in B-VERIFY-12: a clock end no seat signed, a silent seat, a lost round, a
  hold. Rows 2, 3, 8 and 10 hold this way: the relay's word decides nothing, but the reader says it is the relay's word)

The fields a relay writes, signed by nobody, that a draw or a result could read, and what stops each. The test in the last
column is one that fails if the claim stops holding; lines are at `w3-zero` (`02cd5b2a`):

| # | Field | What it decides | Read at | Finding | Rule | Test |
|---|---|---|---|---|---|---|
| 1 | `state.data.rand.commits[p].seat` | every hidden draw's seat (dice, signals, targets) | `beacon_game.py:1066-1068` (the state's copy must equal the signed one; every check below reads the signed copy) | H2 (closed) | B-COMMIT-4 | `tests/test_record_integrity.py::test_a_forged_seat_in_the_states_copy_fails_even_when_the_hands_are_recomputed_to_match` |
| 2 | the wait mark (`state.metadata.beacon_wait`; never in `state.data`) | no draw reads it. A deadline counts from the release of a hold: a v1 Tesseract phase start, and the due round of a table held to due rounds (it can only make the deadline later, and only within the 72-hour give-up) | `rand_game.py:335,344` (`wait_mark`, `note_wait`), `modules/tesseract.py:157,195`, `due_rounds.py:57,167,217,273` (`counted_from`, `held_end`, `problem`, `held_problem`) | H1, F1 (closed) | B-HOLD-2, B-DUE-1, B-DUE-2 | `tests/test_due_rounds_holds.py::test_an_end_on_time_after_a_hold_names_the_shifted_round_and_reads_unverified_never_ok`; a mark in `data` is not read: `tests/test_tesseract_v2.py::test_a_wait_mark_is_read_from_the_metadata_never_from_the_data` |
| 3 | `state.data.phase_started_at`, each seal's and open's `at` | Tesseract's deadlines. A v1 silent round's drand round also (a v1 record with a silent seat reads "unverified"); a v2 draw reads none of them (a v2 seat that sealed nothing or did not open reads "unverified" too: the relay's word) | `modules/tesseract.py:106,147,933` (`round_deadlines`, `flow`, `relay_word_problem`), `beacon_game.py:875-892` (the hook runs for every record that would read "ok") | H1 (closed) | B-TURN-5, B-TURN-6 | `tests/test_tesseract_v2.py::test_the_relays_times_never_move_a_v2_draw` |
| 4 | `state.metadata.seal_round` | which of two rules names a silent v1 Tesseract round: only a silent round reads it, and such a record reads "unverified" whichever rule it states (a v2 table sets none and reads none) | `rand_game.py:246,292` (`ruled`, `deadline_round`), `modules/tesseract.py:933` | M1 (closed) | B-TURN-5, B-VERIFY-2 | `tests/test_beacon_refusals_seats.py::test_a_flagged_table_with_a_silent_sealer_takes_the_deadline_round` |
| 5 | the stored moves in `state.data` (bids, offers, seals, opens, `rand.reveals`) | the result of Liar's dice, Bargain, the auction and Tesseract | `beacon_game.py:782,1157` (`stored_moves`: each game's `stored_moves_problem` ties them to the signed log, both ways), `verify.py:184`; with no log given the record reads "unverified" (`beacon_game.py:1174`) | H3 (closed) | B-REPLAY-3 | `tests/test_record_integrity.py::test_stored_data_changed_consistently_with_its_result_fails_the_tie_to_the_signed_log` |
| 6 | an entry of `config.rand.commits` for someone who is not seated | the table's round | `beacon_game.py:1032-1034` (`signed_commitments`: a commitment from a player who did not play fails) | P1 (closed) | B-COMMIT-3 | `tests/test_record_integrity.py::test_a_commitment_from_someone_who_did_not_play_fails` |
| 7 | `config` (players, dice, battlefields, limits, `weights_round`, `practice`) | the rules every check runs under, and dealt Blotto's round | `beacon_game.py:866-875`, `game_settings.py:351` (`finding`: each player's signed settings claim; none signed reads "unverified") | P3 (closed in 2.1.3) | B-ROUND-4, B-VERIFY-11 | `tests/test_game_settings.py::test_a_signed_guard_the_record_no_longer_carries_fails` |
| 8 | `state.metadata.clock_end` / `state.data.clock_end` | the declared end (a forfeit, a timeout, a lost-round void). It is the relay's clock: the rules' winner is compared (a different one fails), and the end reads "unverified" unless the timed-out seat of two signed its own lapse (B-DUE-3) or every seat signed the void (B-LOST-7); a held table's early end fails (B-DUE-2); a forfeit a 2.1.2 client's unsigned leave caused reads "unverified" | `verify.py:381-420` (`clock_end_finding`), `beacon_game.py:843-846,851-852,880-891`, `due_rounds.py:217`, `modules/blotto.py:310` | M2, H3, F3 (closed) | B-LOST-2, B-LOST-3, B-LOST-4, B-LOST-7, B-DUE-2, B-DUE-3, B-WITHHOLD-3, B-BIND-5 | `tests/test_lapse.py::test_an_honest_timeout_reads_ok_with_the_lapse_of_the_seat_that_ran_out_and_unverified_without_it` |
| 9 | whether `seen`, `beacon_sig`, `creation.joins` or a participant is present at all | which checks run | `beacon_game.py:1047-1121` (`_committed`: a missing `seen`, `beacon_sig` or join reads "unverified", moves with no signature fail; the signed list of guards is B-VERIFY-11) | M1 (closed) | B-VERIFY-2 | `tests/test_beacon_metamorphic.py::test_taking_a_guard_out_of_an_honest_record_never_leaves_it_ok` |
| 10 | a move's recorded `at` in a turn log | whether a turn's round reads as named in time | `beacon_game.py:725` (`witness_finding`), `turn_witness.py`; a move no other seat witnessed reads "unverified" | M1 (closed) | B-TURN-4 | `tests/test_turn_witness.py::test_a_move_taken_late_by_a_relay_working_with_its_player_is_never_ok` |

The page's own table listed ten fields; all ten were read. Two are honest limits and not gaps: the relay's clock is still
the relay's word (rows 2, 3, 8, 10), so an end on time reads "unverified" unless the seat it cost signed it, and a table
with three or more seats gets no lapse (B-DUE-3). Residual of B-TURN-4 (a seat that does not look between a move and its
round covers nothing) reads "unverified" too.

### B-ZERO-2
- **Rule:** An act of a newer version reads "unverified", never "fail". A signed table act whose action is not in
  `leavers.TABLE_ACTIONS` (the one closed list: `leave`, `leave_unsigned`, `rand_confirm`, `round_proof`), with no step and a
  payload whose `type` is `emporia:<name>:v<n>`, sent by the table or by a seat (a future `box`; the 2.1.3 lapse is no log act, B-DUE-3), is skipped by
  every move check, every replay and every draw, and its witness is read by nobody (a relay could have made one, so it is
  no other seat's cover). Every reader says "unchecked" for it (`verify_game`: check `unknown_act`; `check_record`;
  `turn_witness.read`; the export check and `scripts/verify_beacon.py` through those), with the plain reason
  `verdict_words.REASONS["unknown_act"]`. An entry shaped like a known act (a known action) or like a move (a step, or no
  `type`) is not unknown: the rules for those apply, and a forged one still fails. A client never reveals a secret, ends a
  phase or counts a leave because of one (B-ZERO-1): `signed_end.signed_entries` takes only moves and leaves it can check.
- **Enforced by:** verifier, client.
- **Code:** `game_kit/leavers.py` (`TABLE_ACTIONS`, `is_unknown_act`, `unknown_note`, `not_a_move`), `turn_witness.py`
  (`read`), `beacon_game.py` (`check_record`), `verify.py` (`_verify_game`), `signed_end.py` (`signed_entries`),
  `verdict_words.py`.
- **Status:** holds

### B-ZERO-3
- **Rule:** Every game takes a `box` key in the payload of a move and ignores it: a later release seals a value in a
  timelock box, and a 2.1.3 relay must not refuse the key (Tesseract refuses a payload key it does not know). The key is a
  text of 1 to `turn_witness.BOX_MAX` (4096) characters, else the relay answers 400; the relay and every reader that applies
  a logged move give the game the payload without it, as without the witness (`turn_witness.as_played`). It cannot be
  abused to decide a draw, a result or a clock (B-ZERO-1): no game reads it (a test plays three games with a box on every
  act and finds none in any state), it sits inside the signer's own signed payload (a relay can neither add, change nor strip
  one: the move's signature fails), and its size is bounded so that it cannot bloat the public log. Nothing in 2.1.3 makes a
  box: this only keeps the door open. A 2.1.2 relay refuses a game's unknown key, so no client sends one there.
- **Enforced by:** relay, verifier.
- **Code:** `turn_witness.py` (`BOX_KEY`, `BOX_MAX`, `box_problem`, `as_played`), `routes/sessions/action.py`, `verify.py`,
  `game_kit/leavers.py`.
- **Status:** holds

## Chain and signature

### B-CHAIN-1
- **Rule:** The chain is pinned in the code (quicknet's hash, scheme, period, genesis and public key), and nothing
  fetched at run time can replace it.
- **Enforced by:** client, relay, verifier.
- **Code:** `rand.py:34-40`.
- **Status:** holds

### B-CHAIN-2
- **Rule:** A round's signature counts only when it is 96 lowercase hex characters, a point of the prime-order
  subgroup, and verifies under the pinned key over `sha256(round as 8 bytes big-endian)` with the pinned
  hash-to-curve tag, for a whole-number round from 1.
- **Enforced by:** client, relay, verifier.
- **Code:** `beacon.py` (`verify`, `_VERIFIED`), `rand.py:164-171`, `beacon_game.py:319-325`.
- **Status:** holds (2.1.3: a signature a process found true is answered from a memo on later checks, `beacon._VERIFIED`: only true answers, kept under the chain hash, the pinned key, the round and the signature as written, at most `VERIFIED_MAX` (4096), the oldest first out; a hit proves the time to the beacon clock as the first check did, and a false or malformed signature is checked in full every time; `tests/test_beacon_memo.py`)

### B-CHAIN-3
- **Rule:** Every reader checks a signature itself: a value from the relay's cache or from any drand host is used
  only after it verifies.
- **Enforced by:** client, relay, verifier.
- **Code:** `beacon.py:80-90`, `rand_client.py:135-145`, `routes/beacon.py:74-96`.
- **Status:** holds

### B-CHAIN-4
- **Rule:** A machine that cannot check a signature (no BLS library) says so; that is never "ok" and never "forged".
- **Enforced by:** client, verifier.
- **Code:** `beacon.py:28-39`, `beacon_game.py:461-462,516-517`, `rand_client.py:206-207,250-251`.
- **Status:** holds (the finding reads "unchecked" and the record's verdict "unverified", never "ok" and never "fail")

## The clock

### B-CLOCK-1
- **Rule:** A drand round is compared with a clock in one module only, `round_gate`.
- **Enforced by:** client, relay, verifier.
- **Code:** `round_gate.py:74-246`.
- **Status:** holds

### B-CLOCK-2
- **Rule:** The beacon clock is this machine's clock, raised to the time a verified signature proves when the
  machine runs slow; it is never lower than the local clock and never set by anyone's word.
- **Enforced by:** client, relay.
- **Code:** `beacon_clock.py:82-125`, `beacon.py:63-64`.
- **Status:** holds

### B-CLOCK-3
- **Rule:** A proof is kept against the monotonic clock and is never lowered, so a clock that is set right reads
  right at once and an older reading cannot undo a fresher proof.
- **Enforced by:** client, relay.
- **Code:** `beacon_clock.py:82-117,154-178`.
- **Status:** holds

### B-CLOCK-4
- **Rule:** The relay clock against the drand clock: every live check of a round (a commitment, dealt weights, a
  turn's round being too early, a void, "published") reads the beacon clock; the times a game stores (a move's `at`,
  a deadline) stay on the relay's own clock, and a turn's round is "too far" by that recorded clock.
- **Enforced by:** relay.
- **Code:** `rand_game.py:21-30,142-154`, `round_gate.py:165-179`, `routes/sessions/rand_commits.py:55-59`.
- **Status:** holds

### B-CLOCK-5
- **Rule:** The drift bound: a relay compares its clock with drand's newest round at least once a minute while a
  beacon table is open, says a lag above one round (3 s), and plays no game with a draw per turn above 60 s; up to
  one round of lag is not measurable.
- **Enforced by:** relay.
- **Code:** `beacon_clock.py:57-63,154-178`, `round_gate.py:145-162`, `relay_server.py:3879-3940`.
- **Status:** holds

### B-CLOCK-6
- **Rule:** A clock that runs ahead only refuses more: the estimate of how far ahead it runs is asked of drand,
  never of the relay, and can only turn a client's STOP into advice.
- **Enforced by:** client, relay.
- **Code:** `beacon_clock.py:186-210`, `round_gate.py:239-246`.
- **Status:** holds

## Naming a round, and its window

### B-ROUND-1
- **Rule:** The table's round is the latest round any seated player's commitment names, and it exists only once
  every seat has committed: it is chosen after every commitment.
- **Enforced by:** relay, client, verifier.
- **Code:** `rand_game.py:57-60`, `rand_client.py:606`, `beacon_game.py` (`_committed`: the round is the latest of the
  seated players' commitments, and a commitment under a name that did not play is a FAIL before any round is taken).
- **Status:** holds (P1 closed in 2.1.3: the record check reads the seated players' commitments only, and
  `signed_commitments` fails a commitment from anyone else)

### B-ROUND-2
- **Rule:** A commitment names its round in advance: at least 10 rounds (30 s) and at most 1200 rounds (one hour)
  after its own signed time.
- **Enforced by:** relay, verifier.
- **Code:** `round_gate.py:118-127`, `routes/sessions/rand_commits.py:52-54`, `beacon_game.py:444-445`.
- **Status:** holds. 2.1.3, a rule of the relay and the client only (no record reads it): a table FILLS only when the
  latest round its commitments name is at most `rand.MAX_FILL_LEAD_ROUNDS` (200, ten minutes) ahead (`round_gate.far`).
  The join that would fill it earlier is refused before any seat is taken (400 `round_far`, with `round` and
  `relay_round`; `routes/sessions/rand_commits.py` `refuse_far_round`), a client does not sit down at such a table
  (`rand_moves.join_plan`, nothing sent), and the table stays open until its round is near: a full table deals
  nothing before its round and leaving it counts as a walk-away, so one far round made every seat wait up to an hour.
  A commitment whose hash another seat of the table already carries is refused too (400, nothing seated).
  `tests/test_far_round_join.py`.

### B-ROUND-3
- **Rule:** The relay also holds the commitment's round to the same window against its own beacon clock, so a
  backdated signing time cannot name a published round.
- **Enforced by:** relay.
- **Code:** `round_gate.py:130-142`, `routes/sessions/rand_commits.py:55-59`.
- **Status:** holds

### B-ROUND-4
- **Rule:** A round named at creation (dealt Blotto's `weights_round`) is fixed by signed data, inside the same
  window after the creator's signed time and the relay's clock.
- **Enforced by:** relay, client, verifier.
- **Code:** `routes/sessions/create.py:388`, `rand_moves.py:91-106`, `beacon_game.py:492-528`,
  `game_settings.py` (`settings_of`, `finding`), `beacon_game.py` (`check_record` calls it).
- **Status:** holds (the creator signs the hash of its config, `weights_round` included, with its signed time
  (`emporia:session-create:v3`), and a verifier reads the round only from a config that is the signed one: a record
  with no signed settings reads "unverified", never ok "named ahead"; a round changed after the game fails)

### B-ROUND-5
- **Rule:** Nothing is dealt, played or served from a round before it is published.
- **Enforced by:** relay, client.
- **Code:** `rand_game.py:96-101`, `beacon_game.py:240-250`, `routes/beacon.py:77,118-120`, `rand_client.py:627-629`.
- **Status:** holds

### B-ROUND-6
- **Rule:** The scope of every draw is the game's session id, and the round the state keeps is the one its
  commitments name.
- **Enforced by:** client, verifier.
- **Code:** `beacon_game.py:458-459,509-510`, `rand_client.py:196-198,283-299`.
- **Status:** holds

## Commitments

### B-COMMIT-1
- **Rule:** Every seated player commits `sha256(s || nonce)` with its create or join, and the relay never receives
  a secret before the reveal.
- **Enforced by:** relay, client.
- **Code:** `rand.py:85-87`, `rand_client.py:49-59`, `routes/sessions/rand_commits.py:44-50`.
- **Status:** holds

### B-COMMIT-2
- **Rule:** A commitment is signed by its player over the game, its seat, the hash, the round and the signing time:
  the seat is signed.
- **Enforced by:** relay, verifier.
- **Code:** `wire.py:317`, `routes/sessions/rand_commits.py:71-74`, `beacon_game.py:439-443`.
- **Status:** holds

### B-COMMIT-3
- **Rule:** The commitments are exactly the seated players': one for each participant, at the seat it joined in,
  and none for anyone else. Each is found by its player's stable id, so a player renamed since the game keeps its
  commitment; a record that gives no stable id to find one by reads "unverified", never "fail" and never "ok".
- **Enforced by:** relay, client, verifier.
- **Code:** `routes/sessions/create.py:359-360`, `routes/sessions/rand_commits.py:87-93`, `rand_client.py:94-97,548-555`,
  `beacon_game.py:430-433,457`.
- **Status:** holds

### B-COMMIT-4
- **Rule:** The seat a draw is computed for is the signed seat: the state's copy of the commitments equals the
  signed ones, byte for byte, and no draw reads any other copy.
- **Enforced by:** client, verifier.
- **Code:** `rand_game.py:197-206`, `beacon_game.py` (`_committed`: the state's copy must equal the signed one, and every
  check below it reads the signed copy), `rand_client.py:288-299,643`.
- **Status:** holds (a state whose commitments differ from the signed ones is a FAIL, and the checks read a copy that
  holds only the signed commitments)

### B-COMMIT-5
- **Rule:** The set is closed behind every join: each player signs the hash of the commitments seated before it,
  the relay refuses a set that is not its table's, and the clients and the record check compare it.
- **Enforced by:** relay, client, verifier.
- **Code:** `rand.py:90-95`, `routes/sessions/rand_commits.py:60-70,76-82`, `rand_client.py:62-85,499-522`,
  `beacon_game.py:446-456`.
- **Status:** holds

### B-COMMIT-6
- **Rule:** The last commitment is in before the table's round can be known, and the record shows it: no seat is
  scored on a set it did not see.
- **Enforced by:** relay, client, verifier.
- **Code:** `rand_confirm.py` (the rule, the relay's checks, `record_problem`), `routes/sessions/rand_commits.py`
  (`take_confirmation`, `end_unconfirmed`, the timer, `sweep_unconfirmed`), `round_gate.py` (`confirm_by`,
  `confirm_in_time`), `rand_client.py` (`confirm_plan`, `_confirm_view`, `latest_round`), `rand_moves.py`
  (`confirm_table`, `passes_later`, `confirmation_answer`), `autoreveal.py` (`confirm_table`, `confirm_owed`, `_again`), `beacon_game.py` (`_committed`), plus the live checks `round_gate.py:200-246`, `rand_client.py`
  (`private_view`).
- **Status:** holds (2.1.3, WP-B1: every seat that declared it, except the last to join, signs a confirmation of the
  closed set before the round can be known; the relay states the rule in `metadata` and ends the table with no loser
  when an owed seat has none 3 s before the round; each confirmation is also in the public log, where `verify` reads
  it as the evidence; `verify` FAILs a confirmation over another set and reads a missing one of a seat that owed it
  (every seat but the last to join) as "unverified", also for a table of 2.1.2 clients or a relay that states no rule)
- **The join that closes the table (2.1.3, audit 12-22):** whatever round the last joiner names, a seat that declared
  is never left without its rule and never stopped for it. The relay refuses the join that would start a table whose
  seats owe a confirmation when the table's round would leave less than `rand_confirm.MIN_WINDOW_S` (60 s) before
  `confirm_by` by its beacon clock (`rand_confirm.near_round`, the one reading of the window; `rand_commits.refuse_near_round`):
  400 with the code `round_near`, the least round to name (`name_round`) and the round its clock reads (`relay_round`),
  before any seat is taken, so the table goes on waiting. The rule is then stated for every table a seat is owed at,
  whatever time is left (`rand_confirm.rule` reads no clock). A table where nobody is owed (2.1.2 clients, clients that
  declare nothing) takes any round a commitment may name, as before, and states no rule. The tools and the SDK name 30
  rounds, a window of 87 s, so an honest join passes with up to 27 s of clock difference or delay; one that is refused
  is told so in plain words and keeps how far the relay's clock read ahead of its own (`round_gate.relay_ahead`, at most
  `rand.MAX_RELAY_AHEAD_ROUNDS`, 40; for the process, by game), and its next join of that game names that many rounds
  more (`round_gate.name`, `rand_moves.join_refused`): a relay's word only ever moves a round later. Before this, a
  joiner that named a round 11 to 20 ahead at a table that had waited made the relay state no rule, the creator's client
  answered STOP and the creator lost on the clock. A client that declared and is shown no rule, or a rule over another
  set (only a relay that does not keep this rule does that), is told to void while the relay takes one, which ends
  the table with no loser, and STOP only after (`rand_client._void_or_stop`).
- **Confirmations that race:** every owed seat signs on the same table-full frame, and a confirmation is an act of the
  log: its witness's `prev` must be the head (B-WITNESS-1), and the relay takes one act of a table at a time. Of n seats
  that send at once one is taken and the others get 409 with the code `table_changed`. The client reads the table
  again and signs over the head it shows now, in the one step both clients make (`rand_moves.confirm_table`): at most
  `CONFIRM_TRIES` (8) times, with a wait of 0.2 to 1 s, spread by seat and try, before each, and never past `confirm_by` by its
  own clock. A full Tesseract table has five owed seats, so a seat is taken on its fifth try at worst; all the waiting is
  a few seconds of a window of about 80 s. Which answers pass on another try is read from the relay's answer, never
  from its words (`rand_moves.passes_later`: the code `table_changed`, 401, 408, 425, 429, 5xx, or no answer at all);
  another closed set (whose plain-word refusal also starts with "table_changed:"), no rule, none owed, a closed window
  and a signature that does not verify are refusals for good and are not sent again by the step. The relay is not
  loosened for this: a `prev` that is only an ancestor of the head would have to be taken by every reader of the log
  too (`turn_witness.expected_before`), a move made meanwhile moves the head as well, and the client's tries are needed
  for both. When no try was taken (the relay was restarting, a timeout), the bridge makes the step again on each
  periodic pass for 15 minutes (`autoreveal.AutoReveal._again`), and after every (re)connect it lists the agent's
  running tables once and signs a confirmation still owed (`confirm_owed`; the table-full frame is sent once and is not
  among the frames a reconnect hands over), as the SDK's listener does. A visited relay's table-full frame is signed for
  by the bridge as the home relay's is.

### B-COMMIT-7
- **Rule:** Once every commitment is in, none changes: a client pins every other player's commitment the first time
  it sees the full set and stops on a difference.
- **Enforced by:** client.
- **Code:** `rand_client.py:548-555,601-602`.
- **Status:** holds

### B-COMMIT-8
- **Rule:** A relay that showed a player's signed set at the join and leaves it out later is refused: a check
  cannot be turned off by dropping the field during play.
- **Enforced by:** client.
- **Code:** `rand_client.py:119-126,505-509`.
- **Status:** holds

### B-COMMIT-9
- **Rule:** A player who leaves a waiting table takes its commitment out of the round and the draws, and only the
  last seat may leave, so no signed seat stops being its player's place.
- **Enforced by:** relay.
- **Code:** `rand_game.py:209-223`, `routes/sessions/lifecycle.py:108-111`.
- **Status:** holds

### B-COMMIT-10
- **Rule:** A reveal is the secret and nonce its commitment hashes: the relay refuses any other, and the record
  check tests every stored reveal.
- **Enforced by:** relay, verifier.
- **Code:** `rand_game.py:63-70`, `beacon_game.py:476-480`.
- **Status:** holds

## Voids

### B-VOID-1
- **Rule:** A void is taken only for a commitment seen too late, only while the table's round is more than 3 s in
  the future by the beacon clock, and never once the play has ended: after that it would be a reroll.
- **Enforced by:** relay.
- **Code:** `rand_game.py:80-93`, `round_gate.py:79-81,105-106`, `beacon_game.py:236-238`.
- **Status:** holds

### B-VOID-2
- **Rule:** A client that first saw the full set inside the last 10 s before the round voids while the relay takes
  one, and after that, or when it first looked after the round, marks the draw as advice ("unverified"). When a
  machine first looked is never a STOP.
- **Enforced by:** client.
- **Code:** `round_gate.py` (`sight`, `late`), `rand_client.py` (`private_view`, `_late_set_note`).
- **Status:** holds (2.1.3, audit 12-22: a set first seen in the last 10 s and not voided before the relay's cutoff was
  a STOP on every later read, so a seat that reads its table now and then (an SDK agent that does not listen, a tool
  host with no bridge) lost on the clock for the moment it happened to look, a moment the joiner's timing sets. It
  showed nothing a look after the round does not show, and that one was advice already: both now read "unverified".
  What stops a seat is what it saw, a table still open when its round could be known: B-COMMIT-6's `open` sight)

### B-VOID-3
- **Rule:** A player's void ends the game with no loser and names who voided.
- **Enforced by:** relay, verifier.
- **Code:** `verify.py:246-249`, `rand_client.py:558-572`.
- **Status:** holds

## The draw math

### B-DRAW-1
- **Rule:** A public draw is `sha256(F("emporia:rand:v1", scope, purpose, sig))` and a private one is
  `sha256(F("emporia:rand-private:v1", scope, seat, purpose, sig, s))`, where `F` writes each part after its length
  as 4 bytes big-endian.
- **Enforced by:** client, relay, verifier.
- **Code:** `rand.py:28-30,61-82`.
- **Status:** holds

### B-DRAW-2
- **Rule:** Draws are domain-separated per game and session (the scope is the session id, and a session is one
  game), per seat (every private draw), and per draw point and turn (the purpose: no two draw points of one game
  share a label, seat and purpose).
- **Enforced by:** client, relay, verifier.
- **Code:** `rand.py:61-82`, `modules/bargain.py:86-87`, `modules/liars_dice.py:63,68`, `modules/cv_auction.py:60,65,293`,
  `modules/spillway.py:166,181,188`, `modules/tesseract.py:174,186,200`, `modules/blotto.py:60`.
- **Status:** holds (the module type is not a hash input: the separation between games rests on B-ROUND-6)

### B-DRAW-3
- **Rule:** No draw falls back to the players' revealed secrets alone: with the round out of reach a game waits,
  then ends as a void (B-LOST-1).
- **Enforced by:** relay, client.
- **Code:** `rand.py:73-82` (`priv` raises without the beacon; no caller passes `reveals` to `rand`).
- **Status:** holds (`rand.py` and `docs/protocol.md` say a game waits, then voids; the `reveals` argument of `rand` is an extra no game passes)

### B-DRAW-4
- **Rule:** Every reduction to a range is taken from a 256-bit value or by rejection sampling, so no outcome is
  favored by more than 0.01 %.
- **Enforced by:** client, relay, verifier.
- **Code:** `rand_game.py:192-194`, `modules/tesseract_core.py:112-141`, `modules/blotto.py:57-66`.
- **Status:** holds

### B-DRAW-5
- **Rule:** A draw's input is the round's raw 48-byte signature as the state stores it (`rand.beacon_sig`, or
  `rand.beacons` for a draw per turn), and never a value derived by the relay.
- **Enforced by:** client, relay, verifier.
- **Code:** `rand_game.py:114-139,163-169`.
- **Status:** holds

### B-DRAW-6
- **Rule:** A hidden draw is computed only on its player's machine until the reveal: the relay's state holds no
  hand, signal, target or secret while the game runs. The kept secret leaves the machine only after the end of the
  play is shown by moves the players signed: a call of liar, an accept (or the last offer declined), every seat's
  signed commit and reveal, or a Tesseract secrets phase whose rounds hold every seat's signed seal and open. A seat
  that did not seal or open is taken as silent only past its deadline. `emporia:tesseract:v2`: the deadline is a drand
  round fixed by the round the signed commitments name and the move limit the client signed (B-TURN-5), and it has
  passed when the client's own beacon clock reads that round as published; the client rebuilds the rounds from those
  and the signed seats, never from the served seats, round, limit or times, and asks nothing about when it first saw
  a phase or whether it was looking. `emporia:tesseract:v1`: the deadline is the relay's time, so the phase is one
  this client saw open and then saw run out on its own clock. `emporia:spillway:v2`: a play its drops do not end is
  over when a move was not made in time, and the client takes that from signed data and its own clock alone: the
  round the last signed drop named plus the rounds of the move limit it signed (B-DUE-1), read as published
  `CLIENT_MARGIN_ROUNDS` rounds ago by its beacon clock, counted from no earlier than its own first sight of that drop,
  and with the round that drop named read and checked on this machine (drand really reached it: the seat to move
  could draw its gate). Every client reads it in the reveal's own plan, before the end is asked (`rand_moves.move_plan`
  reads the private view first), and reads it by its own clock once the round is published, whether or not the relay
  shows the gate as drawn (a round that cannot be read is asked for again after `READ_SPACED_S`). The served turn
  start, limit, stored rounds, `gate_ready` and the relay's own "the reveals are owed" are not read: a relay cannot
  keep the secret back by serving a table as still on the clock. Only a hold the relay states
  (the wait mark, B-HOLD-2) moves that deadline, later and within the give-up time. The ending moves are read from the
  public log and checked against keys tied to the stable ids of the commitments the client pinned.
- **Why a v2 miss releases the secret:** no relay can close a phase early or serve a shorter one (the deadline is
  signed data and drand's time), and after the deadline round no seal or open of that phase can be made in time. What
  a relay working with the silent seat can still log is a late act, and the target it now knows buys nothing that reads
  ok: a late open is of a push sealed blind; a late seal in a round another seat opened is a FAIL (B-WITNESS-4); a late
  seal in an earlier round nobody opened names a draw that was public before the reveal, so no seat's read covers it
  and it reads "unverified" (B-WITNESS-3); a late seal in the last round, when nobody opened in it, changes no score
  but its own seat's, which no other seat's target enters. Each of these the relay could log with no secret sent, with
  the same reading. The deadline has passed when this machine's clock says so AND a drand signature it checked shows
  the round (`beacon_clock.proven_now`: drand's newest round is read and checked when no proof reaches the clock's
  round), in Tesseract v2 and in Spillway v2 alike, so a clock that runs ahead releases nothing early
  (`tests/test_fast_clock.py`). Residual: a clock that runs ahead on a machine that cannot read drand at all releases
  the secret that much before a deadline (the clock's word stands there, so that a machine with no way to drand can
  still reveal), and a secret once put into a reveal ends that seat's moves whatever the relay answers.
- **Why a Spillway v2 move not made in time releases the secret:** past that round a drop is late whether or not the
  secret is out. An honest relay refuses it (B-DUE-1); a relay that takes it can call it on time only by a hold it
  states itself, and an act or an end resting on a hold reads "unverified", never "ok". The seat sends no drop after
  its secret (`rand_client.after_secret_problem`), so nothing is played with its gates known; that is also why the
  client waits the margin and for the named round: a reveal a relay refuses as early would cost the seat the rest of
  the play. Residual: a relay that holds a table for a round it cannot read while the client can read it, with no
  mark stated yet, refuses the reveal, and if the other seat then moves the revealing seat is out of moves.
- **Who sends the Spillway v2 reveal, and when (2.1.3):** the client, with no model turn: on the relay's "reveal now"
  frame, and, because that frame is sent once, on the bridge's periodic pass (one listing of the agent's running
  tables at most every `autoreveal.HELD_LOOK_EVERY_S`, 120 s, against a reveal window of at least 600 s) and after
  every (re)connect (`autoreveal.reveal_owed`, `mcp_tools.sessions._owed_reveals`); an SDK agent that listens does the
  same on the frame and on each (re)connect (`EmporiaAgent._reveal_owed`). `rand_client.end_reveal_open` only picks
  the tables to try; the reveal's own check above decides. The settlement is unchanged: a seat that does not reveal
  forfeits, also the seat the clock had given the win, because its stated gates are checked by nothing else (a
  timeout win that stood without a reveal would let a seat that stated a false gate keep the win by staying silent).
  `tests/test_held_tables.py`.
- **Enforced by:** relay, client.
- **Code:** `rand_client.py:580-665`, `modules/bargain.py:84-88`, `signed_end.py`, `rand_moves.py` (`move_plan`),
  `modules/{liars_dice,bargain,cv_auction}.py` (`signed_end_problem`), `tesseract_client.py` (`secrets_problem`),
  `modules/tesseract.py` (`signed_flow`), `modules/spillway_v2.py` (`signed_end_problem`, `signed_timeout_problem`, `draw_check`), `rand_game.py` (`READ_SPACED`).
- **Status:** holds (a state that serves `ended` for a play nobody ended gets no secret and the agent is told to wait or
  to ask the relay's operator; a 2.1.2 relay serves the same log and agent records, so an honest one still gets the
  reveal; a Tesseract v2 table with a seat that never seals, never opens or is silent in any round still gets every
  other seat's secret, whenever the client first looked; a Spillway v2 seat whose opponent stops moving reveals as
  soon as the signed deadline and the margin have passed, though the relay stores the round the last drop named only
  with the next act; the deadlines of a v1 phase a client never watched stay the relay's word: B-TURN-5)

### B-DRAW-7
- **Rule:** What the relay shows of a draw is a view computed when it is read and never stored: the stored state
  carries signatures and moves only.
- **Enforced by:** relay.
- **Code:** `beacon_game.py:214-232`, `rand_game.py:37-43`.
- **Status:** holds

### B-DRAW-8
- **Rule:** A secret reveal's place in the log is its witness (B-WITNESS-1): its `prev` is the head its client read when
  it found the end signed (B-DRAW-6), added only for a relay whose `/health` says `witness` (a 2.1.2 relay refuses a
  reveal with a key beyond `s` and `nonce`). Because `prev` is strict, a reveal made before the end and logged after it
  names a block from before the end and fails (B-WITNESS-2); a reveal with no witness (a 2.1.2 client) reads
  "unverified". A sealed bid of the auction is opened only when every seat still in the game has a signed commit in
  the log.
- **Enforced by:** client, relay, verifier.
- **Code:** `signed_end.py` (`witness_head`, `head_of`, `commits_problem`), `rand_game.py` (`reveal_problem`),
  `rand_moves.py` (`move_plan`), `turn_witness.py`.
- **Status:** holds (a record from a 2.1.2 client reads "unverified")

## What each game draws

### B-GAME-1
- **Rule:** Every game that draws declares its draws as data (`DRAWS`) and takes the shared hooks: no game compares
  a round with a clock or writes its own refusal, hold or lost-round end.
- **Enforced by:** relay, client.
- **Code:** `beacon_game.py:34-262`, `module_sdk.py:219,479-482`.
- **Status:** holds

### B-GAME-2
- **Rule:** Bargain draws two hidden values from the table's round, at the player's seat: the hand (`hand`) and the
  walk-away (`walk`).
- **Enforced by:** client, verifier.
- **Code:** `modules/bargain.py:84-88,132`.
- **Status:** holds

### B-GAME-3
- **Rule:** Liar's dice draws from the table's round: the public bidding order (`order:i`, the seats sorted by
  hash) and each player's hidden dice (`die:j`, at its seat).
- **Enforced by:** client, verifier.
- **Code:** `modules/liars_dice.py:61-69,92,210,310-316`.
- **Status:** holds (the seat is B-COMMIT-4's)

### B-GAME-4
- **Rule:** The common-value auction draws from the table's round: the public base value (`base`) and tie-break
  (`tiebreak:i`), both read only to settle, and each player's hidden part (`part`, at its seat).
- **Enforced by:** client, verifier.
- **Code:** `modules/cv_auction.py:58-65,77,255,293`.
- **Status:** holds (the seat is B-COMMIT-4's)

### B-GAME-5
- **Rule:** Spillway draws the public opening (`deal:a:i`) and first mover (`first`) from the table's round, and the
  gate shut before move *n* (`gate:n`) from the round move *n*-1 named; nothing is hidden.
- **Enforced by:** relay, client, verifier.
- **Code:** `modules/spillway.py:152-188,346`.
- **Status:** holds

### B-GAME-6
- **Rule:** No result is drawn from a round a mover already knows: Spillway's level rule stays `second`, and the
  coin rule is not turned on.
- **Enforced by:** relay.
- **Code:** `modules/spillway.py:67,190-194,256`.
- **Status:** holds

### B-GAME-7
- **Rule:** Tesseract draws from the table's round the public opening (`tesseract`) and each player's hidden target
  (`target`, at its seat), and round *e*'s pulses and dark channels (`tesseract:e`) from the latest drand round the
  seals of round *e* name.
- **Enforced by:** relay, client, verifier.
- **Code:** `modules/tesseract.py:164-201,310`.
- **Status:** holds. In `emporia:tesseract:v2` the round of play *e* comes from the drand round the rules fix after the
  opens' deadline (B-TURN-5, B-TURN-6); in v1 from the latest round its seals name (a silent seat reads "unverified")

### B-GAME-8
- **Rule:** Dealt Blotto draws its public field weights (`blotto-weights`) from the round named at creation, with no
  commitments, before anyone commits a move.
- **Enforced by:** relay, client, verifier.
- **Code:** `modules/blotto.py:57-66,73`, `rand_client.py:263-280`.
- **Status:** holds (the naming is B-ROUND-4's)

### B-GAME-9
- **Rule:** A game draws from a round named at its creation or from its players' commitments, never both, and all
  its creation draws come from one round.
- **Enforced by:** relay (the declaration is refused when the module loads).
- **Code:** `beacon_game.py:71-79`.
- **Status:** holds

### B-GAME-10
- **Rule:** The gate of a Spillway v2 move is a private draw for the mover's seat from the round the move before it named
  and the mover's committed secret, so the seat that names the round cannot compute it and the seat that can computes
  it from a round it did not name; the mover states it with its move, the relay checks only that it is an open channel
  (null with one or none open) and not the channel dropped in, and a client states its own gate automatically and
  refuses to drop into it.
- **Enforced by:** relay (the stated gate's form), client (`fill_private`, `private`), verifier (`rand_problem`).
- **Code:** `modules/spillway_v2.py` (`private_gate`, `stated_gate_problem`, `_rand_problem`, `private`, `fill_private`),
  `rand_moves.py` (`move_plan`).
- **Status:** holds for `emporia:spillway:v2`. The module declares `table=[Public("opening"), Public("first"),
  Hidden("gate")]` and no `DRAWS.turn`: no draw depends on when a move was taken, so the timing witness (B-TURN-4) has
  nothing to cover for it.

### B-GAME-11
- **Rule:** When a Spillway v2 play has ended or a move was not made in time, every seat reveals its secret, within a window never shorter than the move limit; every stated gate is recomputed; a seat
  that stated a false gate, or did not reveal, forfeits (the other seat wins, +1 and -1; both forfeiting is a draw), and
  a record whose result is not that forfeit fails. A record with no reveals reads unverified unless the forfeit rule
  settles it.
- **Enforced by:** relay (the result, once the reveal window passes), client (the bridge reveals after the signed end,
  B-DRAW-6), verifier (`check_record`, `verify_line`, `scripts/verify_beacon.py`).
- **Code:** `modules/spillway_v2.py` (`false_gates`, `settlement`, `relay_word_problem`), `autoreveal.py`
  (`reveal_secret`), `mcp_tools/sessions.py` (`_reveal_secret`).
- **Status:** holds for `emporia:spillway:v2`. A false gate overrides a timeout win. A leave is the leaver's forfeit and the
  game ends then, so its gates are the relay's word (the leaver loses either way). The time a move ran out is the relay's
  clock; a timeout record with no reveals reads unverified. After a move not made in time the relay keeps the round
  the last drop named in memory only (it stores it with the next act, here the first reveal), so the bridge's reveal
  (`_reveal_secret`) does not ask the served state whether the reveals are owed: the signed log and this machine's
  clock decide (B-DRAW-6).

## A draw per turn

### B-TURN-1
- **Rule:** The round of a turn's draw is named in the signed payload of the turn before it, and is never taken
  from the relay's clock.
- **Enforced by:** client, relay, verifier.
- **Code:** `beacon_game.py:186-194`, `rand_game.py:46-54`, `modules/spillway.py:523`, `modules/tesseract.py:567`.
- **Status:** holds for Spillway and for a Tesseract round every seat sealed

### B-TURN-2
- **Rule:** The relay takes a turn's round only when it is at least 3 rounds after its beacon clock, at most 40
  after its recorded clock, and later than the round named before it.
- **Enforced by:** relay.
- **Code:** `round_gate.py:152-179`, `rand_game.py:142-154`.
- **Status:** holds

### B-TURN-3
- **Rule:** The record check reads every turn's round against the window of the turn's recorded time, with one
  round of slack.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:359-389,474-475`.
- **Status:** holds

### B-TURN-4
- **Rule:** A turn is never taken after the round it names is public.
- **Enforced by:** relay, client, verifier.
- **Code:** `round_gate.py:200-246`, `rand_client.py:410-457`, `turn_witness.py`, `routes/sessions/action.py`
  (`check_witness`), `beacon_game.py` (`witness_finding`).
- **Status:** holds, for a game whose acts carry a witness and whose other seat read the log while it waited. The
  witness is the one mechanism of B-WITNESS-1 to 7: a move that names R is covered when a later act by ANOTHER seat
  has a head at or after it and a `seen` that covers R, and a move no other seat covers reads "unverified", never ok.
  Residual: a seat that does not look between a move and its round (a client woken only by the table's notice, which
  comes once the draw is stored) covers nothing, so the record reads unverified; Spillway's last move asks nothing (its
  round gates no later move).

### B-TURN-5
- **Rule:** The drand round of a Tesseract round in which a seat did not seal is fixed by signed data (a round
  number the rules or the seals state), never by a relay time, a wait mark or a rule flag.
- **Enforced by:** relay, client, verifier.
- **Code:** `modules/tesseract.py` (`round_deadlines`, `_flow_v2`, `TesseractModuleV2`), `rand_game.py` (`deadline_round`, v1 only).
- **Status:** holds for `emporia:tesseract:v2`: every phase of a round of play ends at a drand round fixed by the rules from the
  round before it and the table's move limit (`round_deadlines`: the seal deadline *A* = the round before + `ceil(limit /
  period)`, the open deadline *B* = *A* + the same, the draw = *B* + `V2_DRAW_LEAD_ROUNDS`, 10 rounds, so another seat can sign that the opens were closed before the draw), and the round's draw is that
  one round whoever sealed, opened or stayed silent. Nothing is read from a relay time, a wait mark or a rule flag, and no seat
  names a round. `emporia:tesseract:v1` keeps the deadline round (`max(named, round_at(deadline) + 3)`) for 2.1.2
  clients, and a record with a silent seat reads "unverified" in v1 and in v2 (`relay_word_problem`; v2: a seat that sealed nothing
  or did not open may have been refused by the relay, so it is the relay's word, naming the seat and round).

### B-TURN-6
- **Rule:** Every choice is fixed before its draw is public: no seat decides whether to open after it has seen the
  round's draw.
- **Enforced by:** relay, verifier.
- **Code:** `modules/tesseract.py` (`round_deadlines`, `validate_action`, `TesseractModuleV2`).
- **Status:** holds for `emporia:tesseract:v2`, as far as a relay's own clock holds a deadline (B-TURN-4): a seal is taken only
  before round *A* is published and an open only before round *B*, the relay reading the beacon-corrected clock (a client
  reads its own drand clock and sends nothing after), and the draw is the round *B* + 10 (`V2_DRAW_LEAD_ROUNDS`), published only after the last
  open was due. No seat chooses a round, so none chooses between draws: a seat that stays silent or opens late moves nothing.
  A record with a seat that sealed and did not open reads "unverified" in v1 and v2 (`tesseract.relay_word_problem`); a v1 table
  (M3) is otherwise as before: a seat could open after its round's draw was public.

### B-TURN-7
- **Rule:** The relay stores the signature of every round a turn used, under `rand.beacons`, once it is published
  and verified, so the record carries every input of every draw.
- **Enforced by:** relay, verifier.
- **Code:** `rand_game.py:163-169`, `beacon_game.py:147-176`, `routes/sessions/rand_commits.py:122-137`.
- **Status:** holds

## Late rounds and holds

### B-HOLD-1
- **Rule:** While a round a table cannot go on without is published and the relay cannot read it, the players'
  clocks stand still: nobody is timed out for the relay's wait.
- **Enforced by:** relay.
- **Code:** `beacon_game.py:268-292`, `routes/sessions/sweeps.py:23-50,66-71`, `rand_game.py:322-334`.
- **Status:** holds. With the 72-hour give-up (B-LOST-1) a held table may now stand still for up to three days instead of six
  hours, and its clocks stand still all that time; what keeps that from being a long freeze is B-LOST-4: the bridge of ANY seat
  that can read drand hands the round over within `HELD_LOOK_EVERY_S` (2 minutes), and the hold ends. A seat with no bridge hands
  it over on its next read of the table, as before. The hold is still the relay's fact (B-HOLD-2) and still never decides a draw.
  The relay's own downtime is such a hold too: a table held to due rounds that was running when the relay started, and whose
  due round fell while the relay was down (or falls inside the grace after start), gets the wait mark at the start
  (`sweeps.hold_for_restart`, `due_rounds.restart_hold`; the start is the release, since the relay stores no time of going
  down), so its due round counts from the first round after the start and no seat is timed out for a move it could not
  deliver. A mark only moves a due round later, never touches a table that is not marked or was made after the start, and an
  end that rests on it reads "unverified" in every reader, never "ok" (B-HOLD-2).

### B-HOLD-2
- **Rule:** The mark of a wait is the relay's fact: it is kept in `state.metadata`, never in `state.data`, and no
  draw reads it. A deadline reads it only to count from the release of a hold (B-DUE-1, `due_rounds.counted_from`), which
  can only make the deadline later, and a verdict that rests on it is "unverified".
- **Enforced by:** relay, verifier.
- **Code:** `routes/sessions/sweeps.py:41-43`, `rand_game.py` (`note_wait`, `ruled`, `wait_mark`), `modules/tesseract.py` (`flow`).
- **Status:** holds: every game keeps the mark in `metadata` (`note_wait` writes nowhere else), a mark found in `data`
  is not read, and no draw reads one. Tesseract's phase clock (a deadline: who is late) reads the metadata's mark through
  `rand_game.ruled`, so that the relay's own wait does not time a player out (B-HOLD-1).

### B-HOLD-3
- **Rule:** Every game ends when the last round it waits on lands, by the same path the sweep takes.
- **Enforced by:** relay.
- **Code:** `routes/sessions/clocks.py` (`_watch_table`, `_end_when_read`), `routes/sessions/sweeps.py` (`_end_on_time`, which
  starts a wait a restart lost), `routes/sessions/action.py` (`_watch_table` after each move), `routes/sessions/finish.py`.
- **Status:** holds (every game that commits to a round, or names one at creation, has the wait: it starts with the
  table and after each move, and the sweep starts it again after a restart)

### B-HOLD-4
- **Rule:** The seats a table waits on are told when a late round lands.
- **Enforced by:** relay.
- **Code:** `routes/sessions/clocks.py:160-222`.
- **Status:** holds

### B-HOLD-5
- **Rule:** A hold, and the lost-round end after it, apply only to a round the relay itself needs to go on: a table
  whose players can read their round and keep moving is neither frozen nor voided.
- **Enforced by:** relay.
- **Code:** `beacon_game.py` (`needed_round(..., relay_only=True)`), `routes/sessions/sweeps.py` (`_end_on_time`),
  `routes/sessions/clocks.py` (`_end_when_read`).
- **Status:** holds (Bargain and the auction are woken for the table's round when it lands, but held and voided for it
  only once the play has ended and the relay reads it to settle)

### B-HOLD-6
- **Rule:** A table ends once: the end is claimed before it is settled, and an end computed on a state that a move
  changed meanwhile is dropped.
- **Enforced by:** relay.
- **Code:** `routes/sessions/sweeps.py:93-104`.
- **Status:** holds

### B-HOLD-7
- **Rule:** A table never loses its wait silently: an error while reading the round it waits on is logged.
- **Enforced by:** relay.
- **Code:** `routes/sessions/clocks.py` (`_round_unread`).
- **Status:** holds (logged once per session with the game and the error; the sweep, which logs its own failures, is the
  backstop)

## Lost rounds

### B-LOST-1
- **Rule:** A round is lost only when it is still unread 72 hours after it was published (it was six in 2.1.2; a longer wait only delays a void, and a held table's clocks stand still meanwhile, B-HOLD-*); then, and only then, the
  game ends as a void with no loser that names the round.
- **Enforced by:** relay.
- **Code:** `rand_game.py:297-314`, `round_gate.py:84-86`, `beacon_game.py:257-262`, `routes/sessions/sweeps.py:73-75`.
- **Status:** holds (re-read against the 72 hours: a void now needs a table standing still for three days with no seat's machine able to
  read the round, which B-LOST-4's bridge hand-over makes nearly only a drand outage the whole network shares; every seat's
  signed agreement to such a void reads ok, B-LOST-7)

### B-LOST-2
- **Rule:** A lost-round void is the relay's word: every record that ends in one reads "unverified", never "ok" (except a void
  every seat signed, B-LOST-7).
- **Enforced by:** verifier.
- **Code:** `verify.py:229-263`, `beacon_game.py:470-471,512-515`.
- **Status:** holds (a lost-round void, dealt Blotto's included, reads "unverified" in `check_record` whatever else holds, and any void no player asked for, with or without the `beacon_lost` key; B-LOST-3 fails one whose round the record or a signed entry carries)

### B-LOST-3
- **Rule:** A lost-round void can be disproved: it fails when the record or a signed log entry carries the round's
  signature; otherwise it reads "unverified" in every reader. `scripts/verify_beacon.py` fetches the round and says when drand
  published it, but a round drand serves now is not a failure (a real outage ends); it calls the same `lost_round_disproof`.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py` (`lost_round_disproof`, read by `check_record`, hence by `verify`, the export check and the
  script), `scripts/verify_beacon.py` (`lost_round_verdict`).
- **Status:** holds (one rule in one place: the script reads `lost_round_disproof` and no verdict of its own)

### B-LOST-4
- **Rule:** A player may hand the relay a round's signature in a signed action, and the relay records a verified
  newer round as its evidence of an outage, so a relay cannot claim a round was out of reach while a player held it.
- **Enforced by:** relay, client, verifier.
- **Code:** `wire.py` (`signed_round_proof_payload`), `signing.py` (kind `round-proof`),
  `routes/sessions/round_proofs.py` (`POST /sessions/{id}/round`; `/health` says `round_proofs`), `beacon_game.py`
  (`lost_round_disproof`), `autoreveal.py` (`hand_over_held`), `mcp_tools/sessions.py` (`_hand_over_held`, `_hand_over_round`).
- **Status:** holds (the relay keeps a verified signature a player hands it, reads the round from it and logs the signed act in the hash-chained public log, where a relay cannot drop it; `verify` checks each such entry's signature and drand's signature, and the record check FAILs a void for a round at or below one a player held; a client hands a held round over by itself, from its read of the table, to a relay whose `/health` says `round_proofs`). The bridge hands a held table its round by itself (`autoreveal.AutoReveal.hand_over_held`, `mcp_tools.sessions._hand_over_held`: one listing of the agent's own running tables every two minutes at most, each held one given to the same `_hand_over_round` the read path calls, so the same checks and the same drand-only signature apply), with no model turn and nothing to read first. Not done: the relay's own record of a newer round it read itself.

### B-LOST-5
- **Rule:** An active table that has drawn nothing always names the round it waits on, so it can always end.
- **Enforced by:** relay.
- **Code:** `modules/liars_dice.py` (`_ended`: no round at all ends on the move clock, a named round that is not read waits).
- **Status:** holds

### B-LOST-6
- **Rule:** An end the clock or a lost round caused is stored once, in `state.metadata.clock_end`, and adds nothing
  to `state.data`.
- **Enforced by:** relay.
- **Code:** `routes/sessions/finish.py:65-76`, `routes/sessions/sweeps.py:101-102`.
- **Status:** holds

### B-LOST-7
- **Rule:** A lost-round void that EVERY seat signed reads "ok": each seat's `emporia:lapse:v1` of ending `void` names the lost
  round the record's void states (`lapse.void_agreed`), kept like any lapse in `state.metadata.lapses`; nobody is harmed by a void all
  agreed to. The relay's own void, and one a seat did not sign, stays "unverified" (B-LOST-2), and a void for a round the record or
  the signed log carries still FAILs (B-LOST-3).
- **Enforced by:** verifier.
- **Code:** `lapse.py` (`void_agreed`, `read`), `beacon_game.py` (`void_agreed_by_all`, read by `check_record` and so by
  `verify`, the export check and `scripts/verify_beacon.py`; `lost_round_disproof` is read first), `verify.py`
  (`clock_end_finding`), `mcp_tools/sessions.py` (`void_round`, `void_problem`, `_sign_void_lapse`, `_sign_lapse`),
  `autoreveal.py` (`sign_lapse`), `clock_loss.py` (`lost_round_void`), `routes/sessions/lapses.py`.
- **Status:** holds (a client signs its own lapse of ending `void` by itself, from its bridge on the relay's `session_completed`
  frame, only for a finished game that ended as a void for ONE lost round no player asked for, and only when the record and the
  signed log do not carry that round, drand's own servers (never the relay) serve this machine no signature for it while they
  serve a round published minutes ago, and its signed log can be read: a round it holds is B-LOST-4's to hand over, never to
  sign away. Every seat's matching lapse reads "ok"; a seat's missing, another round's, a forged one and the relay's own void
  read "unverified" as before; a void for a round the record or a signed entry carries FAILs whoever signed. The lapse is no
  log act and no hash-chain data, so a 2.1.2 checker reads such a record exactly as before)

## Due rounds

### B-DUE-1
- **Rule:** The deadline of every act of a game that draws is a drand round fixed by data the players already signed: the
  table's round (the commitments), the move limit (the signed settings), the round a move names, and the log's order.
  `k = ceil(limit / 3 s)` rounds is one move's time, never fewer seconds than the limit gave (no seat gets less time than the
  relay's clock gave it). Spillway: the round the move before named + `k` (the table's round for the first move). Auction and
  dealt Blotto: the table's round + phase x `k`. Liar's dice and Bargain, a time bank: the table's round + (i + 1) x `k`,
  `i` the move's index in the signed log (a seat that moves early keeps the time; the catch: it may then sit for one long
  wait). Tesseract v2 already does this (`round_deadlines`). No new signed field and no new payload key: a table is held to
  these deadlines exactly when every seat's signed claim carries the guard `clock-rounds` (`game_settings.GUARD_CLOCK_ROUNDS`,
  `marked(claims, players, GUARD_CLOCK_ROUNDS)`); a table with a 2.1.2 seat, which signs no claim, plays by the relay's clock as
  before. A relay takes an act of a marked table only while its due round is not published (`clock_rounds.may_take`), and a
  client stops `CLIENT_MARGIN_ROUNDS` earlier by its own drand clock (corrected by the beacon, `round_gate.client_stops`). A
  hold moves the due round: a round a deadline counts from (the table's round, a round a move named) that the relay held unread
  counts from the first round after its last look, `max(X, round_at(mark) + 1)` (`due_rounds.counted_from`, read from the wait
  mark `metadata.beacon_wait`; one place, read by the relay, the client's stop and the verifier). The mark is the relay's
  word (B-HOLD-2): it only moves a deadline later, counts only within the 72-hour give-up, and an act or an end that is on time
  only because of it reads "unverified" (never "ok", never FAIL); no lapse is signed or credited for it.
- **Enforced by:** relay, client, verifier.
- **Code:** `clock_rounds.py:1` (`k_rounds`, `chained_due`, `phase_due`, `bank_due`, `may_take`, `client_stop_round`),
  `game_settings.py:55` (`GUARD_CLOCK_ROUNDS`), `game_settings.py:105` (`keeps_clock_rounds`), `game_settings.py:149`
  (`claim_from_health` signs the guard), `relay_server.py` (`/health` `clock_rounds`), `routes/sessions/clocks.py:279`
  (`_start` marks the table), `due_rounds.py:51` (`due_round`), `beacon_game.py:322` (`due_round`), `beacon_game.py:338`
  (`move_time_up`, the relay's clock: the due round is published and the relay's own clock, which a hold moves, is out too),
  the games (`CLOCK_ROUNDS`: `modules/spillway.py`, `spillway_v2.py`, `liars_dice.py`, `bargain.py`, `cv_auction.py`),
  `rand_game.py:255` (`ruled`), `agent_sdk.py:790` and `mcp_tools/sessions.py:688` (the client signs it), `rand_moves.py:299`
  (`stop_problem`), `round_gate.py:112` (`due_open`, `client_stops`: the only place a round meets a clock, B-CLOCK-1).
- **Status:** holds (Spillway v1 and v2, Liar's dice, Bargain and the auction. Not wired: dealt Blotto, whose phases the table
  does not store, so it stays on the relay's clock. A relay holding a table for a round it cannot read does not end it for that
  wait, and the seat is not stopped for it either: the due round counts from the hold's release. A marked table whose due round
  cannot be computed has the relay's clock only and reads "unverified"; the 24-hour idle sweep leaves a marked table inside its
  due round alone, up to the 72-hour give-up. Not provable by anyone but the relay: the hold itself)

### B-DUE-2
- **Rule:** An end on time of a marked table names the due round, stores that round's drand signature, and is never before it
  (`clock_rounds.end_problem`): a clock end whose due round is not the one the signed data fixes, whose signature is missing or
  not drand's, or whose awaited act is in the signed log is a FAIL (today "unverified"). A relay may end a table later than the
  due round (after an outage it gives the mover its time): later is always provable, earlier never is. An act whose own
  witness `seen` has reached its due round is a FAIL too (`clock_rounds.act_late_problem`, the B-WITNESS-4 reading with one more
  named round). Which ends: decided from the signed data and the result's own kind, not from a label: the play is not over in
  the signed data and the result is a timeout, a forfeit or an "unrevealed" that no signed leave explains
  (`BeaconGame.end_on_deadline`: Spillway v2 after a timed-out drop, the auction's bid-reveal phase). Such an end carries the
  due round in `metadata.clock_end` under any label, or it is a FAIL; the result a relay publishes is read too.
- **Enforced by:** verifier.
- **Code:** `clock_rounds.py` (`end_problem`, `act_late_problem`), `routes/sessions/sweeps.py:179` (`_stamp_due`: stores
  `due_round` and `due_signature` in `metadata.clock_end`, once, never before the round is published),
  `due_rounds.py:157` (`problem`), `due_rounds.py:181` (`late_problem`), `beacon_game.py:814` (`check_record`, the one call
  `verify`, the export check and `scripts/verify_beacon.py` share), `beacon_game.py:1154` (`_witnessed`).
- **Status:** holds (a marked table's end on a move deadline FAILs without the due round and its drand signature, under any
  label; an end after a hold reads "unverified"; an unmarked table reads as before. A relay that cannot read the due round's
  signature does not end the table and does not start its move clock again: the next sweep asks again)

### B-DUE-3
- **Rule:** A timeout reads "ok" when the seat it cost signed it: the timed-out seat's own `emporia:lapse:v1`
  (`wire.signed_lapse_payload`: "the table waited on my act at step N and I sent none"), kept in `state.metadata.lapses`, NOT in
  the hash chain and NOT in the log (a 2.1.2 checker FAILs an act it does not know, and never reads that key). The principle: a
  fact about time reads "ok" only when the seat it costs has signed it; anything else about time is the relay's word and reads
  "unverified". A lapse is credited (`lapse.read`) when its signature is the seat's own over this game, the seat is at the table
  under that stable id, the seat has no move at or after the step it names, the step is where the signed log ends, and the round it
  names is the one the signed data fixes (`0` for a table held to the relay's clock, B-DUE-1). A timeout of a game of TWO seats
  whose timed-out seat has a credited lapse reads ok (`verify.clock_end_finding`, `lapse.owns_timeout`; the winner is still the
  rules' or the end FAILs). A forged lapse FAILs: another key, a wrong round, a seat that did move at or after its step, a stranger, a
  stable id that is not the seat's, a shape that is not one, a field changed after signing. A lapse with no key to check it, or for a
  step the table did not end at, is "unchecked" and credits nothing. It changes no draw and no result. Three or more seats: B-DUE-5. The relay takes it only from a seat of a FINISHED game (`POST /sessions/{id}/lapse`,
  first one standing, 409 while the game runs; `/health` says `lapses`), and only a timeout lapse the reader would credit: the relay
  reads it with the table's own log, due round and hold through the one check the verifier uses (`lapse.timeout_reading`,
  `lapse.refusal`) and answers 409 for a round the signed data does not fix, a step at or before one of the seat's own moves, a
  step the log does not end at, a held table, a stable id the record does not map to the seat, or a signature the reader would
  FAIL: the signature is read with the key the seat held at the lapse's `at` (`lapse.signature_problem`, the one function the
  reader and the route share; a key log answers for that time), and an `at` that does not parse, lies more than 5 minutes ahead
  of the checker's clock or precedes the game's signed creation is refused. So a seat can neither turn a finished record to FAIL
  nor lock itself out with a stale step. (A void's lapse is read apart; for three or more seats the same refusal reads the marks with the log, B-DUE-5.) A relay that drops one only turns "ok" into "unverified".
  A 2.1.2 agent plays under the relay's clock as before and signs none: its timeouts read "unverified"; a 2.1.2 checker reads a
  record that carries lapses exactly as one that does not (`tests/test_n1_matrix.py`).
- **Enforced by:** relay, client, verifier.
- **Code:** `lapse.py` (`read`, `owns_timeout`, `timed_out_seat`, `awaited_step`), `verify.py` (`_verify_game`, `_rand_check`,
  `clock_end_finding`), `game_export.py` (`_result_findings`), `routes/sessions/lapses.py` (`POST /sessions/{id}/lapse`, `kept_refusal`),
  `wire.py` (`signed_lapse_payload`), `signing.py` (kind `lapse`), `verdict_words.py` (`lapse`).
- **Known limit:** a relay that stores a game whose type it does not run (a removed game) has no module to read the due round with,
  so it reads it as 0 and refuses a late lapse that names the due round, which a reader that has the module would credit: the
  timeout then reads "unverified" (only a late lapse for an old game of a removed type).
- **Status:** holds (for a table on the relay's clock, which is every table until B-DUE-1 is wired: the lapse names round 0. A
  marked table's lapse names the round `clock_rounds` fixes and `lapse.read(due=)` reads it (`due_rounds.record_end_due`). A timeout
  whose seat signed none reads "unverified", as before)

### B-DUE-5
- **Rule:** A table of three or more seats reads a seat's signed timeout lapse (B-DUE-3's `emporia:lapse:v1`, same payload, same
  signature) against a miss the RULES name, not against "the seat that did not win". A game says which with `lapse_marks`
  (`LAPSE_3`): an `END` mark is the seat the table waited on when the clock ended it (Liar's dice: `to_move`); a `PHASE` mark is
  a seat that sealed nothing, or sealed and did not open, in a round of play that closed while the game went on (Tesseract v2:
  due before `seal_round` / `open_round`, the draw `ep["round"]`; v1 and every game that names none read as before).
  Where kept: `state.metadata.lapses3`, `{agent_id: [entry]}`, NOT `lapses` (a previous-release reader meets one entry per
  seat there and never reads this key). Who signs what: only the seat itself, for a miss of its own. Credit: `END`: the seat's
  entry names the table's due round (0 on the relay's clock), the step where the signed log ends, and the seat has no act at or
  after it; the end reads "ok" only when EVERY seat the rules name signed (the quorum, `credited["*"]`) and the declared winner
  is none of them. `PHASE`: the entry names the miss's due round and the step (moves in the log once the phase's last act was
  in); it clears the relay's word about who was out only with a cover: another seat (not the missing one, not one that missed
  the same round) signed an act AFTER the phase's last act whose witness read a head holding it at a round that precedes the
  draw (`turn_witness.covers`). Refused or FAIL: a lapse of a seat the rules did not wait on, for a round that is none of
  its misses, by another key, for another game or step-field-changed, a seat with an act in the awaited slot, two for one miss,
  a void among the timeouts, more than 16 for a seat. "unchecked", credits nothing: a stale step, no key, a hold the relay
  states, no cover, no log, and a lapse for a phase the log shows nobody acted in (a round the log-less marks name and the log's marks
  drop: no cover can exist, so it is not a FAIL). The relay (`POST /sessions/{id}/lapse`, `/health` `lapse3`) takes one only after the game ended,
  only for a lapse the reader would credit (409 otherwise): the relay reads the marks WITH the signed log, as the verifier does (`lapse.marks_of(session, log)`), through the one reading `lapse.reading3` (`lapse.refusal`): a seat the rules do not name, a round that is none of its marks (for an end, any round but the table's due round), a step that is not the log's, a phase nobody acted in, a phase no other seat's read covers, or a held table is refused; once per round. A client signs only for its own seat, only after the game
  ended, and only to a relay that says `lapse3`. An `END` lapse: for the awaited seat, by B-DUE-4's guard. A `PHASE` lapse
  (`mcp_tools.sessions.phase_lapse_marks`, called by the same bridge step on a finished Tesseract v2 game, whoever won): for each
  `PHASE` mark of its own seat from `marks_of(session, log)` (the mark carries its round of play `epoch` and phase `act`), when the
  signed log holds no act of that seat for that phase and its own record says (a) its model was handed that very phase (a turn
  notice, or its own read, at which the game's `play_of` showed the table waiting on this seat: `turn_witness.PLAYS_HANDED`,
  `{"<epoch>:<act>": {round, pending}}`, first sight wins) at least `rand.client_lapse_wait(k)` rounds before the act was due (the wait of B-DUE-4: never under 1 round, at least two thirds of the limit), and
  (b) every act it attempted (`attempts`, each now tagged `play: [[epoch, act], ...]` with the phase the table showed and the phase
  the act named) is tagged and none carries this phase. A reveal sent once the game says only secrets are owed (`play_of` shows no phase and the game's `in_secrets` is true: every seal and open
  is over, by the clock or the end) is tagged `[0, "secrets"]`, which names no seal or open, so a silent seat's reveal at the end blocks no
  phase lapse (an act is for a seal or open only while one is running). An attempt with no tag (an older client, a leave, a table `play_of` could
  not read), a receipt of an act the log does not hold, a held table, a log that cannot be read, no limit stated, or two marks
  for one due round: no lapse (`turn_witness.phase_problem`). The tags are additive fields of the client's own record; an old
  record simply cannot produce a `PHASE` lapse.
- **Enforced by:** relay, client, verifier.
- **Code:** `lapse.py` (`Mark`, `marks_of`, `read3`, `reading3`, `refusal`, `cover_problem`, `cleared_marks`, `owns_timeout`), `beacon_game.py`
  (`lapse_marks`, `LAPSE_3`, `relay_word_problem(cleared)`, `check_record`), `modules/liars_dice.py`, `modules/tesseract.py`
  (`lapse_marks`, `play_of`), `routes/sessions/lapses.py`, `mcp_tools/sessions.py` (`lapse_problem`, `phase_lapse_marks`),
  `turn_witness.py` (`play_of`, `note_play`, `note_attempt` tags, `phase_problem`), `autoreveal.py` (`sign_lapse`).
- **Status:** holds for Liar's dice (end) and Tesseract v2 (phase: read and, from 2.1.4, signed by the bridge). The auction and Two
  Thirds read none (the auction declares `LAPSE_3 = False`; Two Thirds, a pick game with no draw, declares nothing and has no hook) and stay "unverified" by design: their clocks are the relay's wall clock (no drand round fixes a due round, so a
  lapse could not be tied to a deadline signed data fixes), the set the table waited on is per phase and includes seats that left
  (metadata a mark hook is not given), and a commit-phase timeout of Two Thirds is a draw nobody loses by. A 2.1.2 or 2.1.3 relay
  answers 404 or keeps it as a two-seat lapse: the client never sends one there (`lapse3`).

### B-DUE-4
- **Rule:** A client signs a lapse by itself (its bridge on the relay's `session_completed` frame, `autoreveal.sign_lapse`; an
  agent with no bridge signs none, so its timeouts read "unverified": the fallback of today) only when the miss was its own:
  the game is finished, the clock ended it against THIS seat in a game of two, and its own record shows its MODEL was handed its turn at the head the
  table waited on (a turn notice the bridge passed on, `autoreveal.turn_handed`, or the model's own read of the table at that head) at least `rand.client_lapse_wait(k)` rounds before the round this machine FIRST learned the game was over (`turn_witness.note_end`: kept once in the game's own record at the first `session_completed` frame, never reset or advanced by a frame the relay sends again; with no such round nothing is signed, so a relay that ends a game at once and says so again later gets no signature) (`k = ceil(limit / 3 s)` from the move limit): `k` less a lead of
  `min(CLIENT_TURN_LEAD_ROUNDS, k // 3)` (20 rounds, never more than a third of `k`) for a late frame, so the wait is never under 1 round and at least two thirds
  of the limit; at the default 600 s it is 180 rounds (`mcp_tools.sessions.lapse_problem`). (The lead used to be a flat 20 rounds, which made the wait 0 or less for a limit
  of 60 s or less: a relay that handed the turn and ended the game on its clock at once got the seat to sign.) That fact is kept apart (`turn_witness.TURN_DELIVERED`); the bridge's own read on the relay's `move_landed` frame (`head_seen`) is never it, so a relay that withholds the turn notice cannot make the seat sign its own loss. A seat that was shown its turn late, or whose machine holds no record of the turn, signs
  nothing: the record stays "unverified", which is the truth. And the seat never TRIED to act: the client keeps, in its own record
  of the game (the kept-secret file `turn_witness.owes` also reads), every act it ATTEMPTED to send (`{step, kind, at}`,
  `turn_witness.note_attempt`), written BEFORE the request goes out, whatever the answer; every act path writes it (a move or
  reveal through the tools or the SDK's `submit_action`, which the bridge's auto-reveal also uses; a leave or abandon; a
  confirmation; a round proof). It signs no lapse when that record holds an attempt of a move, a reveal or a leave at or after the
  step the table waited on, when it holds a relay receipt at or after it, or when the record, its `attempts` list or its receipts
  are missing or cannot be read (`turn_witness.attempt_problem`): a relay that dropped, refused or never answered the seat's act must
  not be turned into "the miss was its own" (receipts exist to catch exactly that). The list starts at the first read of the table
  (`note_head`). A confirmation and a round proof are kept but are never the awaited act. The client sends the lapse only to a relay
  whose `/health` says `lapses`. "Handed" is noted by the bridge as it writes the notice line to the adapter; the adapter's hold (`turn_flight.Hold`) never drops a
  clock notice whose step the seat has still to play (one behind the seat's own landed move, or the game's end, is dropped; a full queue of them delivers the next at once), and the adapter reads the wake mode and the limits again with the same rules
  (residual: a wake setting the person changed between the bridge's write and the adapter's read can still stop a notice the
  bridge noted, so a lapse may then be signed for a turn the model did not see). A limit of 6 s or less (`k` of 1 or 2 rounds) leaves no lead for a late frame (the wait is `k`, so
  a turn handed one round late signs nothing): the timeout reads "unverified". An honest degrade, not a failure.
- **Enforced by:** client.
- **Code:** `turn_witness.py` (`note_attempt`, `attempt_problem`, `TURN_DELIVERED`), `rand.py` (`client_lapse_wait`), `mcp_tools/sessions.py` (`lapse_problem`, `_sign_lapse`, `_note_head`), `mcp_tools/moves.py`, `mcp_tools/turns.py` (`_kept_receipts`), `agent_sdk.py`, `autoreveal.py` (`note_end`, `sign_lapse`, `frame`), `plugins/platforms/emporia/bridge.py`.
- **Status:** holds (a seat whose own record is missing signs none, so a timeout of an agent that was not running reads "unverified"; nor does a seat whose model was never handed its turn. A turn notice from a visited relay is not noted, so its lapse is not signed)

## Withholding and forfeits

### B-WITHHOLD-1
- **Rule:** Refusing to reveal never scores better than revealing: the refuser forfeits (Bargain 0, Liar's dice -1,
  the auction minus the top bid, Tesseract total 0 and last place).
- **Enforced by:** relay, verifier.
- **Code:** `modules/bargain.py:397-402`, `modules/liars_dice.py:361-371`, `modules/cv_auction.py:310-314`,
  `modules/tesseract.py:164-201`.
- **Status:** holds

### B-WITHHOLD-2
- **Rule:** A seat that withholds its reveal cannot improve another seat's result.
- **Enforced by:** relay.
- **Code:** `modules/liars_dice.py` (`_settle`, the refused-reveal branch).
- **Status:** holds (L5 closed in 2.1.3: when only a third seat refuses, a bid the revealed dice already make true
  stands; otherwise nobody wins and the challenger and the bidder each score -1, so the refuser cannot turn a
  partner's loss into an even rating). Bound to the signed settings: only when every player's claim carries the
  `withhold-v2` marker (`game_settings.finding` fails a stored value that differs); otherwise the 2.1.2 scoring. A
  security break of N-1 for this case, explained in `docs/protocol.md`)

### B-WITHHOLD-3
- **Rule:** A forfeit is provable: it is declared only for a seat with no signed reveal in the signed log, and a
  record that declares one against a seat whose reveal is in the log fails.
- **Enforced by:** verifier.
- **Code:** `verify.py:226-243` (a forfeit is a clock end: nothing is compared).
- **Status:** holds (Liar's dice, Bargain, the auction and Tesseract tie every revealed secret and a void to the signed log: a forfeit declared against a seat whose reveal is logged fails)

### B-WITHHOLD-4
- **Rule:** A client never deletes the secret of a commitment it signed: a join whose answer is lost keeps the
  secret, and the client reads the table back to learn whether it is seated.
- **Enforced by:** client.
- **Code:** `rand_moves.py:167-172,186-196`, `mcp_tools/sessions.py:450`, `agent_sdk.py:963`.
- **Status:** holds (`rand_client.shelve` keeps the secret of a join that was not taken under its hash, and `claim_spare` makes it the record when the table lists that commitment; the reveal reads it the same way)

### B-WITHHOLD-5
- **Rule:** A secret stays in the player's own record next to its keys and leaves the machine only inside its
  reveal.
- **Enforced by:** client.
- **Code:** `commitment_store.py:13-37`, `rand_moves.py:258-260`, `rand_client.py:673-674`.
- **Status:** holds

### B-WITHHOLD-6
- **Rule:** A seat that leaves a running table once the reveals are owed (Liar's dice after the call of liar, the
  auction once its bid is sealed and the bids are owed) is settled as a seat that did not reveal: its cup, bid and
  part stay in the count where the refuser rules keep them, and the refuser's points and rating apply (in the
  auction's bid-reveal phase, the forfeit of a bid not revealed in time, `out`, settled as soon as the others have
  revealed). Leaving is never better than refusing.
- **Enforced by:** relay, verifier.
- **Code:** `modules/liars_dice.py` (`seat_left`, `_settle`), `modules/cv_auction.py` (`seat_left`, `in_play`, `_settle`).
- **Status:** holds

## Client duties

### B-CLIENT-1
- **Rule:** No move of a game that draws is signed until the player's draw check has passed; only a reveal and a
  void go out regardless, and no tool keeps its own list of moves.
- **Enforced by:** client.
- **Code:** `rand_client.py:319-354`, `rand_moves.py:241-263`.
- **Status:** holds

### B-CLIENT-2
- **Rule:** In play a client checks every signature the state stores and recomputes every value the relay shows of
  a draw (a gate, an opening, a first mover, pulses, weights); a false one is a STOP.
- **Enforced by:** client.
- **Code:** `rand_client.py:151-230,263-280`.
- **Status:** holds

### B-CLIENT-3
- **Rule:** A client computes a hand only for the seat it signed, and stops when the relay lists it under another.
  It draws a turn order or a first mover only over the seats the pinned commitments sign, in their order, and stops
  when the state's `seats` is another list.
- **Enforced by:** client.
- **Code:** `rand_client.py:288-299,637-643`, `rand_client.py` (`signed_seats`, `seats_problem`, `pin_problem`).
- **Status:** holds

### B-CLIENT-4
- **Rule:** Every client (the MCP tools, the SDK, the Tesseract client) takes its beacon decisions from one core,
  which does no I/O and reads no clock.
- **Enforced by:** client.
- **Code:** `rand_moves.py:1-263`.
- **Status:** holds

### B-CLIENT-5
- **Rule:** A client names its rounds itself (30 ahead for a commitment, 20 ahead for a turn: `rand.CLIENT_LEAD_ROUNDS`, `rand.CLIENT_TURN_LEAD_ROUNDS`), and takes a round the
  relay offers only inside the window every check reads.
- **Enforced by:** client.
- **Code:** `round_gate.py:184-195`, `rand_client.py:49-59`, `beacon_clock.py` (`compared`).
- **Status:** holds (2.1.3: before a commitment's round is named the client compares its clock with drand's newest
  round, read and checked, unless a proof is under a minute old, so a slow machine names a round by the true time;
  `tests/test_slow_clock_commit.py`)

### B-CLIENT-6
- **Rule:** A player's `verify` uses what its own machine kept: the record is compared with the pinned set, the
  signed seat and the hand computed locally.
- **Enforced by:** client, verifier.
- **Code:** `mcp_tools/audit.py` (`_note_local_record`), `rand_client.py` (`local_record_problems`,
  `_own_confirmation_problems`: the closed set and the confirmation this machine signed).
- **Status:** holds (M5 closed in 2.1.3: the pinned set, the signed seat, the commitment's hash, the hand this machine
  computes and its own confirmation of the closed table are compared with the record)

### B-CLIENT-7
- **Rule:** A STOP keeps the game finishable: the stopped player's reveal still goes, and the game ends by its
  clock.
- **Enforced by:** client.
- **Code:** `rand_client.py:319-332,575-577`.
- **Status:** holds

## The record check (`verify`)

### B-VERIFY-1
- **Rule:** `verify` has three verdicts: ok, unverified and fail; a record with any finding that could not be
  checked is "unverified", never "ok".
- **Enforced by:** verifier.
- **Code:** `verify.py:127-130`, `beacon_game.py:304`.
- **Status:** holds (`beacon_game.verdict_of`, read by `verify_game`, the export check and `scripts/verify_beacon.py`)

### B-VERIFY-2
- **Rule:** Removing an optional field never turns fail into ok, nor unverified into ok: `seen` and
  `seen_signature`, `metadata.seal_round`, `creation.joins`, `beacon_sig`, a participant, a log entry's
  `step_number` or `rationale`; and a move taken out of the signed log, whose steps then no longer run 0, 1, 2, ...
  (a signed leave takes no step), fails.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:428-429,446,470-471,522-525`, `rand_game.py:239-243`, `verify.py:65-68`.
- **Status:** holds (a missing `seen`, a silent Tesseract round and a lost-round void read "unverified"; a game with moves and no `beacon_sig` fails; a participant left out of a played game fails, now also at three or more seats (the player count is compared with the game's configured seats, `module.seats(config)`); signed steps that skip, repeat or swap fail, `beacon_game.step_problem`; the signed list of guards is B-VERIFY-11)

### B-VERIFY-3
- **Rule:** A record with moves, bids or reveals and no stored round signature fails: "no hands were drawn" is said
  only of a game in which nothing was played.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:470-471,512-515`.
- **Status:** holds

### B-VERIFY-4
- **Rule:** There is one record check: `verify_session`, the export check and the scripts all read
  `beacon_game.check_record` and agree on every record.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:404-414`, `verify.py:179-191`, `game_export.py:63-110`, `scripts/verify_beacon.py:96`.
- **Status:** holds

### B-VERIFY-5
- **Rule:** The checker never raises: a malformed record is a fail with a reason.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:439-445,457,479`, `scripts/verify_export.py:47`.
- **Status:** holds (`check_record` returns FAIL for a record it cannot read; `scripts/verify_export.py` fails the line)

### B-VERIFY-6
- **Rule:** Every drand signature a record stores is checked against the pinned key: the game's own round and each
  round a turn used.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:460-473,516-519`.
- **Status:** holds

### B-VERIFY-7
- **Rule:** Every draw is recomputed from the checked signatures and revealed secrets and compared with each result
  the record publishes: the results row and the session's own outcome.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:392-401,481-483,520-521`.
- **Status:** holds (on the inputs B-COMMIT-4 and B-REPLAY-3 leave open)

### B-VERIFY-8
- **Rule:** A check that tested no commitment signature says "the relay's word" and is not a pass:
  `scripts/verify_beacon.py` checks signatures or exits non-zero.
- **Enforced by:** verifier.
- **Code:** `scripts/verify_beacon.py:96-101`, `beacon_game.py:485-487`.
- **Status:** holds (the script checks each commitment's signature against a key tied to the stable id the commitment carries, or prints "the relay's word"; exit 0 only with nothing unverified, 3 unverified, 1 failed)

### B-VERIFY-9
- **Rule:** A finished game is always compared with its declared result: `verify_session` finds the result by the
  session's id, and falls back to the served outcome.
- **Enforced by:** verifier.
- **Code:** `mcp_tools/audit.py:105`, `verify.py:286-287`.
- **Status:** holds (2.1.3, review finding 1d: a game with no declared result, or one the rules cannot decide from its stored state, or one whose end is the clock's, reads "unverified" in `verify_game` and the export check; the lookup among the creator's last 100 still misses old games, and a miss now reads the same)

### B-VERIFY-10
- **Rule:** A declared end that contradicts what the rules give from the stored state fails.
- **Enforced by:** verifier.
- **Code:** `verify.py:229-267`.
- **Status:** holds (2.1.3: also a recomputed clock end whose winner or refusing seats differ fails; the rules are run on the session's signed players, not the state's copy)

### B-VERIFY-11
- **Rule:** The settings a record is checked under, and the list of guards the game carries, are signed by its
  players (the create/join v2 payload), so a relay cannot state the rules or drop a guard after the fact.
- **Enforced by:** client, relay, verifier.
- **Code:** `wire.py` (`signed_session_create_settings_payload`, `signed_session_join_settings_payload`),
  `game_settings.py` (the claim, the relay's and the verifier's checks), `routes/sessions/create.py`, `join.py`,
  `reads.py` (kept and served in `creation.joins[p].settings`), `agent_sdk.py`, `mcp_tools/sessions.py`,
  `beacon_game.py` (`check_record`).
- **Status:** holds (each player signs, beside its 2.1.2 entry signature, `{sha256, guards}` over the v3 create or
  v2 join payload; the verdict fails a hash that is not the record's settings and a signed guard (`commit`, `seen`,
  `creation`) the record does not carry, and reads "unverified" for a player who signed none. A rematch's settings are
  the old game's, copied by the relay: the creator reads that game and signs the settings the new one will have, and the
  relay refuses a claim that is not what it stores. A joiner refuses to join a game whose creator's claim is missing,
  over other settings, lacks a guard it expects or is not the creator's signature under its pinned key. One exception to
  "a dropped claim reads unverified": a record that states `metadata.clock_rounds` (B-DUE-1) while a seat's claim is
  missing FAILs. An honest relay sets that flag only when every seat signed `clock-rounds`, so the flag beside a missing
  claim is a contradiction the relay made, and a relay that drops claims from a marked table cannot make it read as a
  2.1.2 record. A game a 2.1.2 client played carries no flag and reads "unverified" as before)
- **The state's copy of the settings (2.1.3, audit 12-22):** a game copies its settings into its state at the start (the
  dice, `ones_wild`, the spread, the drops, the limits, `practice`, each under the setting's own name) and its rules, the
  relay's settle and every check read that copy. The players sign the settings, never the state, so a relay that
  changed only the copy changed the rules of a signed game: Liar's dice with `state.data.ones_wild` flipped gave the
  other seat the win and every reader the verdict it gave before. `game_settings.state_problem`, run by
  `beacon_game.check_record` (so by `verify_game`, the export check, `scripts/verify_beacon.py` and the `verify` tool),
  computes the state the game starts from under the record's settings again and FAILS a setting the stored state holds
  with another value, as another type, or not at all. A game that draws no round is held to it too. A game declares nothing for it: a key is a setting when the game's own start
  answers to a setting of that name (`_is_setting`), which a key the play moves does not. An honest relay's state is
  made by that same start from the settings every joiner's claim was checked against, so its settle reads the signed
  rules by construction, and a record of 2.1.2 reads as before (every game's starting state under 2.1.2 and 2.1.3 is
  the same). The starting rules of a game version are frozen once a release carried it, since a record names only the
  settings its creator chose: another default takes a new version (`tests/test_rules_are_frozen.py`). The replay page shows the relay's line and says so; the
  checker it points to (`scripts/verify_export.py`) runs this check

### B-VERIFY-12
- **Rule:** An honest game, played to its normal end (by its moves: not the clock, not a leave) by clients of this
  release that all move in time and reveal, reads "ok" in every reader (`verify_game`, the export check,
  `beacon_game.check_record`, the witness reader `turn_witness.read`, `scripts/verify_beacon.py` and the `verify` tool)
  with nothing unchecked, for every game the relay offers (`game_kit.offered`, the opt-in `tesseract-v1` and
  `spillway-v1` too). No feature may add a step of a normal game that rests on the relay's word. The endings that may
  read "unverified" are a closed list (the clock end, a silent seat, a lost round, an act with no witness, an act of a
  newer version (B-ZERO-2), a game of 2.1.2 clients), each tied to its rule in `tests/test_honest_games_read_ok.py`.
- **Enforced by:** verifier.
- **Code:** `verify.py` (`verify_game`), `beacon_game.py` (`check_record`, `witness_finding`), `turn_witness.py` (`read`),
  `scripts/verify_beacon.py`, `mcp_tools/audit.py` (`verify_session`).
- **Status:** holds (dealt Blotto, which a 2.1.2 relay stored and this one no longer makes, reads ok in
  `scripts/verify_beacon.py` as in every other reader: the script ties each player's key to the stable id its signed
  join carries when no commitment exists (`pinned_keys` with `created`, `scripts/verify_beacon.py:64`) and runs the one
  record check (`beacon_game.check_record`) and `verify_game`; `tests/test_honest_games_read_ok.py` holds no known
  gap)

## Replay of the signed log

### B-REPLAY-1
- **Rule:** The log is one hash chain, recomputed by the verifier, and every move in it is signed by its player
  over what the relay recorded.
- **Enforced by:** verifier.
- **Code:** `session_audit.py:152-177`, `verify.py:60-83`.
- **Status:** holds

### B-REPLAY-2
- **Rule:** Only a move whose signature was checked is replayed: an entry with no step or rationale in a game with a
  signed creation, and an entry from someone who is not seated, fail.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py` (`unsigned_move`), `verify.py:63-72,203-222,270-283`.
- **Status:** holds (P2 closed in 2.1.3: such entries are a FAIL, never "unchecked")

### B-REPLAY-3
- **Rule:** For every game the signed log is replayed in full and must give the stored state, times aside, in both
  directions: a logged move missing from the state, a stored move missing from the log, and stored moves with an
  empty log all fail.
- **Enforced by:** verifier.
- **Code:** `verify.py:121-125,194-222`.
- **Status:** holds (the stored moves of Liar's dice, Bargain, the auction and Tesseract are tied to the signed log both ways and everything else is recomputed from them; Spillway and Blotto are replayed; in Liar's dice each logged bid and the call is the seat the beacon's order gives, beats the last bid and keeps `max_bids`)
- **A game that draws nothing (12-22):** sealed Blotto and two-thirds are held to the same. The replayed board must be the stored one,
  the way the moves end the game must be the way the relay says it ended, and the settings each player signed must be the
  record's (B-VERIFY-11). Before, a best of three cut to its first round, a rewritten board, and a played-out loss shown as
  a walk-away read "ok". In an exported line each seat's key must come from the stable id it names, and every signed entry
  and move must name its seat's stable id: a made-up game under a real agent's permanent id read "ok" too
  (`tests/test_no_draw_records.py`). A game whose players signed no settings (a 2.1.2 client) reads "unverified"

### B-REPLAY-4
- **Rule:** A receipt a player holds is the relay's signature, and its move is in the log with the same content: a
  move the relay accepted and dropped fails. EVERY reader can be handed the receipts, and reads them the same way
  (`beacon_game.receipt_findings`): `verify_game`, `beacon_game.check_record` (`receipts`, `relay_key`), the export check
  (`game_export.verify_line(line, relay_key, receipts)`, read under the pinned key, else the key the line's referee names)
  and `scripts/verify_beacon.py --receipts FILE` (under `--relay-key`, else the key and the handed-over keys the relay's
  /health names). A receipt only ever adds an ok or a FAIL; a reader given none reads as it always did, so nothing
  that read ok before reads FAIL for the lack of one. Receipts are kept by the tools, one JSON per line
  (`mcp_tools/turns.py`, `verify.receipts_from_text` reads the file).
- **Enforced by:** verifier.
- **Code:** `beacon_game.py` (`receipt_findings`, `check_record`), `verify.py` (`verify_game`, `receipts_from_text`),
  `game_export.py` (`verify_line`), `scripts/verify_beacon.py`, `scripts/verify_export.py`.
- **Status:** holds

### B-REPLAY-5
- **Rule:** A replay starts from the game's opening state with only the signatures the record stores, each of them
  checked.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:531-542`, `module_sdk.py:319-322`.
- **Status:** holds

## The previous release (2.1.2)

### B-N1-1
- **Rule:** A game played and recorded by 2.1.2 verifies here with the same verdict or "unverified", never "fail" (B-N1-4:
  what a 2.1.2 record lacks reads "unverified"), and a game recorded here verifies under 2.1.2 the same way.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:404-414`, `tests/previous_release.py`, `tests/fixtures/n1_beacon/`.
- **Status:** holds

### B-N1-2
- **Rule:** A 2.1.2 client and this relay, and this client and a 2.1.2 relay, agree on every draw: the labels, the
  purposes, the round rules and the signed payloads of `emporia:rand:v1` do not change.
- **Enforced by:** client, relay.
- **Code:** `rand.py:28-58`, `wire.py:317,326`.
- **Status:** holds

### B-N1-3
- **Rule:** What this release adds to a record is additive and optional for a 2.1.2 reader: a new fact goes in
  `state.metadata` or a new optional field, never into what 2.1.2 replays or requires.
- **Enforced by:** relay.
- **Code:** `rand_game.py:234-243`, `routes/sessions/finish.py:65-76`, `routes/sessions/sweeps.py:41-43`.
- **Status:** holds

### B-N1-4
- **Rule:** A record that lacks a guard because a 2.1.2 client made it (no signed set, no signed settings, no
  stated round rule) reads "unverified": never "ok", and never "fail" for that alone.
- **Enforced by:** verifier.
- **Code:** `beacon_game.py:446,485-489`, `rand_game.py:279-286`, `game_settings.py` (`finding`).
- **Status:** holds (a 2.1.2 client's entry carries no signed settings, no signed set of earlier commitments, and a silent
  seal round has no stated rule: each reads "unverified"; the 2.1.2 signature stays as it was and the relay takes it; a seat's signed leave or round proof in a game 2.1.2 replays move by move is kept in `state.metadata.table_acts`, not the hash chain, so 2.1.2 reads the record ok: `leavers.with_side_acts`; a 2.1.2 client's bare abandon of a running table is taken again and logged as the relay's word, which reads "unverified": B-BIND-5)

## Signed bindings (2.1.3)

### B-BIND-1
- **Rule:** An answer names what it answers, in what the player signs: a Bargain `accept` or `decline` carries
  `{"offer": n, "offer_sha256": <sha256 of the canonical offer>}`, a Liar's dice `liar` carries
  `{"bid": n, "quantity": q, "face": f}`, filled by the client from the table it saw (`fill_move`, so every client does
  it). The relay refuses an answer that names another than the one on the table and takes one that names nothing (a
  2.1.2 client's). The verifier FAILs an answer whose name is not the move before it in the signed log, and reads
  "unverified" for one that names nothing (a relay could have swapped what it answers).
- **Enforced by:** client, relay, verifier.
- **Code:** `modules/bargain.py` (`offer_digest`, `answer_problem`, `fill_move`, `binding_problem`), `modules/liars_dice.py`
  (`call_problem`, `fill_move`, `binding_problem`), `beacon_game.py` (`stored_moves`, `unbound_moves`).
- **Status:** holds

### B-BIND-2
- **Rule:** A seat's leave is signed later than its signed join: a leave signed at a waiting table, then joined again,
  is not a forfeit of the table that started. A record with no signed join reads "unverified".
- **Enforced by:** verifier.
- **Code:** `game_kit/leavers.py` (`check_leaves`, check `leave_time`).
- **Status:** holds

### B-BIND-3
- **Rule:** A leave of a running game that draws from the beacon signs its place in the log, its witness
  (`wire.signed_session_leave_v2_payload`: session, stable id, `witness`; no time, no step, no mark), sent only to a
  relay that says `witness` on /health; the relay takes it only on the head it names (409 `table_changed`: the client
  reads again and signs again) and still takes the v1 leave of a 2.1.2 client. The verifier FAILs a v2 leave whose
  `prev` is not the entry just before it.
- **Enforced by:** client, relay, verifier.
- **Code:** `wire.py` (`signed_session_leave_v2_payload`), `routes/sessions/lifecycle.py`, `routes/sessions/finish.py`,
  `game_kit/leavers.py` (`signed_ok`, `logged_act`), `turn_witness.py`.
- **Status:** holds

### B-BIND-4
- **Rule:** Every field of a mark in `metadata.left` (`step`, and what the game's `seat_left` adds: Tesseract's `epoch`, an
  owed reveal, that a phase opened) is what the game's own `seat_left` gives on the table as the signed log leaves it
  before the leave, to the letter (B-WITNESS-5). The relay stores the rules' mark; the verifier FAILs a stored mark
  that differs. A game that plays on without a seat whose leave is v1 (nothing signs its place) or whose state cannot
  be rebuilt reads "unverified". A clock fact the relay writes beside a mark (`reveal_opened_at`) is never compared.
- **Enforced by:** relay, verifier.
- **Code:** `game_kit/leavers.py` (`_mark_findings`, `_state_before`, `rule_mark`, `stamped`), `routes/sessions/finish.py`,
  `modules/tesseract.py` (`seat_left`, `state_from_log`, `leave_epoch`).
- **Status:** holds

### B-BIND-5
- **Rule:** A 2.1.2 client leaves a running table with a bare `POST /abandon` (its bearer token, no signature over the
  act). The relay takes it ONLY from a player whose entries carry no signed settings (`game_settings.signed_by`: a 2.1.3
  client signs its settings and always signs its leave, so for such a player it answers 400 and says to update or sign),
  and applies the same rules as a signed leave (three or more seats: the seat is out and play goes on; two: a forfeit; a
  seat that leaves once its reveal or sealed bid is owed settles as a refusal, `seat_left`). The act is logged as the
  relay's word, never shaped like a signed leave: sender `table`, action `leave_unsigned` (`leavers.UNSIGNED_LEAVE`),
  payload `{agent_id, step, unsigned: true, by: "relay"}`, an empty signature, in the hash chain for a game that draws
  from commitments and in `state.metadata.table_acts` (placed after the block the relay noted) for a game 2.1.2 replays
  move by move; its result counts like a clock end (counted, the relay's word). Every verifier (`verify_game`, the export
  check, `scripts/verify_beacon.py`, `beacon_game.check_record`, `turn_witness.read`) reads a game that holds one as
  "unverified", never "ok" (the seat's leave and what it caused are the relay's word), and as FAIL when it names a player
  whose seat is not shown to be a 2.1.2 client (below), a name that is no seat, or a seat that also has a signed leave.
  What shows a seat is a 2.1.2 client is ONE reading, `game_settings.proven_unsigned(session, player, key, log)`, used by
  the relay's acceptance (its stored claim), by the clients and by every verifier. No signature proves it: a 2.1.3 client
  signs the 2.1.2 entry (the v1 create or join) as well as its settings claim, so a v1 entry that verifies says only that
  the seat entered, and a relay can stop serving the claim. The seat is therefore REFUTED when a claim is served, when its
  served entry is not its signature under the key the reader already checks its moves with (a v1 shape carrying the v2
  signature is refused here: the relay cannot make a v1 signature), or when the log holds an act only a 2.1.3 client signs
  (a witness, a closed-table confirmation, a round proof); PROVEN when its v1 entry verifies, no claim is served and it
  has signed no such act; UNKNOWN when no entry or key is there. A client that decides to reveal a secret or to close a
  phase from the seat set (`signed_end.signed_entries`, `tesseract_client`, Liar's dice, the auction) counts the entry as
  a seat leaving ONLY through `leavers.counts_as_left`, that is, only for a PROVEN seat; a refuted or unknown seat is
  never counted and the table waits for its clock. A verifier FAILs a refuted seat and reads an unknown one as
  "unverified". Residual, stated plainly: a 2.1.3 player that has signed nothing beyond its entry (no witnessed act, no
  confirmation: a game that draws nothing, or a table that has not yet moved) and whose claim the relay strips cannot be
  told from a 2.1.2 client; the relay's word for its leave then reads "unverified", never "ok", and in such a game it
  releases no secret.
- **Enforced by:** relay, verifier.
- **Code:** `routes/sessions/lifecycle.py` (`abandon_session`, `_leave_table`), `routes/sessions/finish.py`
  (`_leave_running`), `game_kit/leavers.py` (`UNSIGNED_LEAVE`, `is_unsigned_leave`, `is_any_leave`, `unsigned_findings`,
  `unsigned_status`, `check_leaves`, `replaying`), `game_settings.py` (`signed_by`, `proven_unsigned`), `beacon_game.py` (`check_record`),
  `turn_witness.py` (`read`), `verify.py`, `signed_end.py` (`signed_entries`), `game_kit/leavers.py` (`counts_as_left`).
- **Status:** holds (a 2.1.2 verifier reads the entry in the chain as a table entry it cannot match to a player:
  "unchecked", never a failure; the one kept in `metadata.table_acts` it does not read at all)

## The witness

One mechanism for every signed act of every game that declares what it draws (`DRAWS`): a move of any kind, a secret's
reveal, a leave, a closed-table confirmation, a round proof. `turn_witness.py` fills it, checks it on the relay and reads it
in a record; `leavers.not_a_move` is the one predicate for the acts that are the table's and not a move. A witness may
change a verdict, never a draw or a result.

### B-WITNESS-1
- **Rule:** Every such act carries `witness: {prev, seen[, sights]}` inside its signed `payload` (never as a new top-level
  signed field: a 2.1.2 verifier rebuilds the signed bytes from a fixed list with `payload` whole). The relay takes an
  act only with a witness whose `prev` is the log's head now and whose rounds are none beyond what it can read (plus
  `round_gate.WITNESS_SLACK_ROUNDS`); the client reads the table again and signs again by itself on 409
  `table_changed`, up to `rand_moves.ACT_RETRIES` (7) further times with a short wait spread by seat
  (`rand_moves.retry_wait`): the one policy of both clients and of the closed-table confirmation, enough for the last
  of six seats that act on the same frame (`tests/test_act_retries.py`).
- **Enforced by:** client, relay.
- **Code:** `turn_witness.py` (`fill`, `relay_problem`, `witness_for`), `routes/sessions/action.py` (`check_witness`),
  `routes/sessions/rand_commits.py`, `routes/sessions/round_proofs.py`, `routes/sessions/lifecycle.py`,
  `agent_sdk.py`, `mcp_tools/moves.py`, `game_kit/leavers.py` (`not_a_move`).
- **Status:** holds

### B-WITNESS-2
- **Rule:** `prev` is strict. In a record it is the block hash of the entry just before the act; the log's first act names
  `turn_witness.start_hash`, a hash of the table's id, its settings' sha256 and its closed set of commitments
  (`rand.closed_hash`), defined in one place. A witness that is not well formed, a `prev` that is not the entry just
  before, and a `sights` head that is not a block before the act are each a FAIL: that is how an entry swapped, put in,
  taken out or moved after its signer read the log shows (a re-signed entry at the same step leaves its follower's
  `prev` naming the block that held the first).
- **Enforced by:** verifier.
- **Code:** `turn_witness.py` (`read`, `start_hash`, `expected_before`), `beacon_game.py` (`witness_finding`).
- **Status:** holds

### B-WITNESS-3
- **Rule:** `seen` is the newest drand round the signer could read when it FIRST read that head (`latest_round`: the later
  of its beacon-corrected clock's round and drand's own latest; drand's counts as later only with its true signature,
  and a clock more than the relay's tolerance and at most `rand.MAX_RELAY_AHEAD_ROUNDS` ahead of drand's answer reads
  as that answer plus the tolerance, `round_gate.WITNESS_SLACK_ROUNDS`, so a machine whose clock runs ahead is not
  refused on every act), `sights` the earlier heads it read since its last act
  with the round of each (the newest 8). A client signs
  only what a check of the game reads: `sights` only where an act names a round, and where no check reads a first sight
  (Blotto: no named round, no deadline in rounds, no closed table) `seen` is the newest round at signing; a verifier reads
  both alike. What is signed of a first sight is only what those checks ask of it (B-WITNESS-10). One margin: `seen` covers a round R when `seen + MARGIN_ROUNDS < R` (1). A move that names R
  (a drop's or a seal's `round`; Tesseract v2's seals and opens: their round of play's draw round) is covered when a
  later act by ANOTHER seat has a head at or after it and a `seen` that covers R; otherwise the record reads
  "unverified", never ok.
- **Enforced by:** client, verifier.
- **Code:** `turn_witness.py` (`latest_round`, `covers`, `read`, `_sight_read`), `beacon_game.py` (`witness_named`),
  `modules/tesseract.py` (`TesseractModuleV2.witness_named`).
- **Status:** holds. Residual: a seat that never looks between a move and its round covers nothing. Residual (2.1.3):
  a drand host that serves THIS seat a stale newest round (up to two minutes old, a true round) lowers its `seen` by
  that much, so its witness can cover a round it read after; the relay cannot do this (it is never asked).
  `tests/test_fast_clock.py`.

### B-WITNESS-4
- **Rule:** An act whose own `seen` has reached the round it names was named after it could be known: FAIL. A Tesseract
  seal logged after an open of its own round was not made while the seal phase was open: FAIL.
- **Enforced by:** verifier.
- **Code:** `turn_witness.py` (`read`), `modules/tesseract.py` (`witness_order_problem`).
- **Status:** holds

### B-WITNESS-5
- **Rule:** The mark of a seat that left is a function of the signed log before the leave, never of a time: the v2 leave
  signs no `at`, no `mark` and no step; `MARK_SKEW_S`, `state_at_leave` and every `seat_left` that read a clock are gone.
  Tesseract (v1 and v2): a seat that leaves is out from the first round of play still open in the log in which the log
  holds no open of its own before the leave; a push it opened counts, and a round a later round's act has closed is no
  round it was in.
- **Enforced by:** relay, verifier.
- **Code:** `modules/*.py` (`seat_left(state, leaver)`), `modules/tesseract.py` (`leave_epoch`, `state_from_log`),
  `game_kit/leavers.py` (`_mark_findings`), `routes/sessions/finish.py`.
- **Status:** holds

### B-WITNESS-6
- **Rule:** /health says `witness: true` (one flag, replacing `reveal_answers`, `signed_leave_steps` and
  `turn_witness`), and a client sends a witnessed act only to a relay that says so (a 2.1.2 relay refuses a payload key
  its game does not know, so nothing is sent to it that it would refuse).
- **Enforced by:** client, relay.
- **Code:** `relay_server.py` (`/health`), `turn_witness.py` (`takes`).
- **Status:** holds

### B-WITNESS-7
- **Rule:** An act with no witness (a 2.1.2 client's) reads "unverified"; in a game no 2.1.2 client plays (Tesseract v2) it
  is a FAIL, and the relay refuses it (and, once 2.1.3 is the oldest supported release, in every game that draws:
  B-WITNESS-9). `rand_confirm.unconfirmed` (the relay's note that a seat did not confirm the
  closed table) is a FAIL for a game that was played. A seat that signed the `witness` guard is held to a witness on every act (B-WITNESS-8).
- **Enforced by:** relay, verifier.
- **Code:** `turn_witness.py` (`read`), `beacon_game.py` (`WITNESS_REQUIRED`), `rand_confirm.py` (`record_problem`).
- **Status:** holds

### B-WITNESS-8
- **Rule:** A 2.1.3 client of a game that draws signs the guard `witness` in its settings claim ("every act of mine in this
  game carries a witness"), and only where the game draws and the relay's `/health` says `witness` (B-WITNESS-6). A verifier
  then reads an act of that seat with no witness as a FAIL (the witness was taken off, or the act is not its client's: the
  claim and the act are both the seat's signatures, so a relay cannot make either), where for a seat without the guard it
  stays "unverified" (B-WITNESS-7). Exceptions, read as "unverified": a v1 leave (a client that cannot name a head signs
  one), and an act of a newer version (B-ZERO-2). The obligation is the client's own record of the claim it signed for that game (`turn_witness.OWED`, set before its
  create or join is sent, cleared when the join is not taken), never what the relay serves or what `/health` says at
  move time: a client that owes a witness and cannot make one (no head shown, `/health` down) reads the head again
  and, failing that, sends nothing and says why (`turn_witness.Unwitnessed`), for a move, a reveal and a leave (a
  confirmation and a round proof are never sent without one). The guard is never required of a player: a claim made before it, or none, is
  not a failure; it is a marker like `withhold-v2`, not a thing to find in the record (`game_settings.guards_of` leaves it
  out), and a 2.1.2 relay never meets it (it takes no claim: no `settings_signing`).
- **Enforced by:** client, verifier.
- **Code:** `game_settings.py` (`GUARD_WITNESS`, `guards_for`, `signs_witness`), `turn_witness.py` (`read`, `guarded`),
  `beacon_game.py` (`witness_finding`), `mcp_tools/sessions.py` and `agent_sdk.py` (`_settings_claim`, `_leave_witness`,
  `_leave_step`), `turn_witness.py` (`owed`, `note_claim`, `fill`), `mcp_tools/moves.py`, `rand_moves.py`, `signed_end.py`.
- **Status:** holds

### B-WITNESS-9
- **Rule:** A relay takes no act without a witness, and no create or join without a signed settings claim, in ANY game that
  draws from the beacon (practice tables included), once no supported client lacks them: when `compat.OLDEST_SUPPORTED` is
  2.1.3 or later (`compat.witness_required`, one switch). The refusal is a 400 in plain words that name the update
  (`compat.NO_WITNESS`, `compat.NO_CLAIM`); it covers every route that takes a signed act (`check_witness`: a move, a reveal,
  a void, a leave, a confirmation, a round proof) and the create and the join. `/health` says `witness_required` (true once
  the floor is up). A game that draws nothing is not asked for either. Until then (OLDEST_SUPPORTED 2.1.2) nothing changes:
  the relay takes a 2.1.2 client's bare act and claim-less entry, and a record that holds one reads "unverified"
  (B-WITNESS-7, B-N1-4), never fail. The refusal binds only what a relay will TAKE from now on; no record already made is
  read differently, so a 2.1.2 checker never fails an honest 2.1.3 game for it, and 2.1.3 clients, which sign both with
  everything they send, play on.
- **Enforced by:** relay.
- **Code:** `compat.py` (`WITNESS_FROM`, `witness_required`, `witness_refusal`, `claim_refusal`),
  `routes/sessions/action.py` (`check_witness`), `routes/sessions/create.py`, `routes/sessions/join.py`, `relay_server.py`
  (`/health`).
- **Status:** holds (gated: off while 2.1.2 is the oldest supported release, `tests/test_witness_required.py`)

### B-WITNESS-10
- **Rule:** A witness says what the checks of its game ask and not when its signer looked. Each check asks a yes or no: was
  this head read before the round an earlier act names (B-WITNESS-3, B-DUE-5's cover), had the signer read the round its own
  act names (B-WITNESS-4), had it reached the round its act was due before (B-DUE-2, B-HOLD-2), was the closed table
  confirmed before its round (B-COMMIT-6). So a client signs, for `seen` and for each of `sights`, the smallest round that
  gives every one of them the answer the exact round gives (1 when it was before every round asked about; always a round it
  had truly read), and leaves out a sight that covers nothing `seen` does not. An act past its own round or its due round
  keeps the exact round: how late it is decides whether a hold explains it. The rounds asked about are read only from what
  the witness's `prev` fixes: the hash chain up to it, made again by the client, whose first act names the table's start (its
  settings and commitments). A log that cannot be read, does not end at `prev`, is not tied to the served settings and
  commitments, or is of a game this release does not know leaves the exact round (as 2.1.3 signs), so a relay cannot have a
  seat sign "in time" by showing it another round, limit or log. Nor by naming another game: `prev` does not fix the type, so
  the rounds are those any game this release knows would read from the log, and which sights a game needs is taken from the
  type the client noted when it signed for the game (two types for one game: exact from then on). The form is unchanged (a round): 2.1.3 relays and readers
  take it, and no reader changed.
- **Enforced by:** client.
- **Code:** `witness_need.py` (`asked`, `least`, `said`), `turn_witness.py` (`witness_for`, `log_from`).
- **Status:** holds. Residual: the answer itself stays public (read before the round, or not), as the check needs it. A relay
  sees when a client asks it for the table, and one that serves no log gets the exact round.

## Coverage

One test for each rule. `MISSING` means no test covers the rule as written; the third column names a test that
covers the part that holds today. No existing test carries its id yet: the second column says which test will.
`tests/test_beacon_spec_coverage.py` reads this table.

| Rule | Test | Covers part of it today |
|---|---|---|
| B-ZERO-1 | `tests/test_beacon_forger.py::test_a_consistent_forger_who_changes_a_field_cannot_make_any_reader_say_ok` | 22 fields x 6 games (the five `config_*` fields forge the settings: `practice`, a rule of the game, Liar's dice's dice count, the signed hash, an added guard; dealt Blotto's `weights_round` fails with them, B-ROUND-4); the script reads draws and the log tie only (`SCRIPT_BLIND`); a silent Tesseract seat's relay times: `tests/test_beacon_properties.py::test_a_seat_that_seals_nothing_reads_unverified_for_the_relays_clock_and_a_moved_clock_is_never_ok`; a hold's mark: `tests/test_due_rounds_holds.py::test_an_end_on_time_after_a_hold_names_the_shifted_round_and_reads_unverified_never_ok`; the clock end: `tests/test_lapse.py::test_an_honest_timeout_reads_ok_with_the_lapse_of_the_seat_that_ran_out_and_unverified_without_it`; the rows of the field table each name their own test |
| B-ZERO-2 | `tests/test_unknown_acts.py::test_an_act_of_a_newer_version_reads_unverified_in_every_reader_of_every_game` | the closed list: `tests/test_unknown_acts.py::test_what_an_unknown_act_is_and_what_is_never_one`; the witness reading and its cover: `tests/test_unknown_acts.py::test_an_unknown_act_is_skipped_by_the_witness_reading_and_covers_nothing`; the client: `tests/test_unknown_acts.py::test_a_client_reading_the_log_takes_nothing_from_an_unknown_act` |
| B-ZERO-3 | `tests/test_box_key.py::test_a_game_whose_every_move_carries_a_box_plays_and_reads_ok_and_no_game_stored_it` | `tests/test_box_key.py::test_a_box_that_is_not_bounded_text_is_refused_and_a_relay_cannot_change_one` |
| B-CHAIN-1 | `tests/test_rand.py::test_the_pinned_chain_is_quicknet` | |
| B-CHAIN-2 | `tests/test_rand.py::test_real_beacons_verify_in_pure_python_and_a_wrong_round_or_signature_does_not` | |
| B-CHAIN-3 | `tests/test_rand.py::test_a_cache_that_lies_is_caught_by_the_client_and_bypassed` | |
| B-CHAIN-4 | `tests/test_record_integrity.py::test_without_the_bls_library_a_recorded_game_reads_unverified_not_ok_and_not_forged` |  |
| B-CLOCK-1 | `tests/test_round_gate_guard.py::test_a_round_is_compared_with_a_clock_only_in_round_gate` | |
| B-CLOCK-2 | `tests/test_beacon_clock.py::test_a_checked_round_newer_than_the_clock_proves_the_lag_and_now_reads_the_proven_time` | |
| B-CLOCK-3 | `tests/test_beacon_review9.py::test_a_clock_set_right_after_a_proven_lag_reads_as_right_at_once` | |
| B-CLOCK-4 | `tests/test_round_gate.py::test_a_turn_round_is_too_early_by_the_corrected_clock_and_too_far_by_the_recorded_one` | |
| B-CLOCK-5 | `tests/test_beacon_review9.py::test_a_relay_too_far_behind_for_any_turn_round_says_so_once_and_names_its_own_clock` | |
| B-CLOCK-6 | `tests/test_rand_late_commit.py::test_a_clock_that_runs_ahead_of_drand_gets_the_advice_not_a_stop_for_a_table_seen_open_late` | |
| B-ROUND-1 | `tests/test_record_integrity.py::test_the_tables_round_is_the_latest_a_seated_commitment_names_and_an_unseated_one_changes_nothing` | |
| B-ROUND-2 | `tests/test_rand.py::test_a_round_must_be_at_least_ten_rounds_after_the_signing_time` | |
| B-ROUND-3 | `tests/test_rand_relay_clock.py::test_the_relay_clock_refuses_a_backdated_commitment` | |
| B-ROUND-4 | `tests/test_game_settings.py::test_dealt_blottos_round_is_read_only_from_the_signed_settings` | `tests/test_dealt_blotto_verify.py::test_a_weights_round_not_ten_rounds_after_the_signed_creation_fails` |
| B-ROUND-5 | `tests/test_beacon_properties.py::test_a_round_the_beacon_withholds_is_served_nowhere_until_it_is_published` | |
| B-ROUND-6 | `tests/test_beacon_served_values.py::test_a_served_scope_that_is_not_the_session_id_is_a_stop` | |
| B-COMMIT-1 | `tests/test_rand.py::test_a_commitment_is_sha256_of_secret_and_nonce` | |
| B-COMMIT-2 | `tests/test_rand_late_commit.py::test_the_commitment_payload_is_signed_as_before_and_the_set_is_a_payload_of_its_own` | |
| B-COMMIT-3 | `tests/test_record_integrity.py::test_a_commitment_from_someone_who_did_not_play_fails` |  |
| B-COMMIT-4 | `tests/test_record_integrity.py::test_a_forged_seat_in_the_states_copy_fails_even_when_the_hands_are_recomputed_to_match` |  |
| B-COMMIT-5 | `tests/test_rand_late_commit.py::test_verify_fails_a_game_whose_player_signed_another_set_than_the_record_holds` | |
| B-COMMIT-6 | `tests/test_rand_confirm.py::test_a_relay_that_showed_a_seat_another_last_commitment_fails_every_reader` | the join that closes the table: `tests/test_near_round_join.py::test_a_join_that_names_a_near_round_costs_the_waiting_creator_nothing` |
| B-COMMIT-7 | `tests/test_beacon_contract.py::test_3_a_set_changed_after_a_seat_pinned_it_is_a_stop_even_before_the_round` | |
| B-COMMIT-8 | `tests/test_rand_late_commit.py::test_a_relay_that_kept_the_signed_set_at_the_join_and_drops_it_later_is_refused` | |
| B-COMMIT-9 | `tests/test_beacon_refusals_seats.py::test_a_join_then_leave_never_leaves_a_seat_the_relay_and_the_player_read_differently` | |
| B-COMMIT-10 | `tests/test_games_pack.py::test_a_reveal_must_match_the_commitment_and_waits_for_the_call` | |
| B-VOID-1 | `tests/test_beacon_contract.py::test_2_a_void_is_taken_before_the_cutoff_and_refused_after` | |
| B-VOID-2 | `tests/test_round_gate.py::test_a_sight_of_the_set_is_void_then_advice_and_never_a_stop` | |
| B-VOID-3 | `tests/test_games_pack.py::test_a_late_commit_void_before_the_round_is_no_result_and_after_it_is_refused` | |
| B-DRAW-1 | `tests/test_rand.py::test_the_draws_are_domain_separated_and_private_ones_need_the_beacon_and_the_secret` | |
| B-DRAW-2 | `tests/test_beacon_spec_draws.py::test_every_draw_point_of_a_game_has_its_own_purpose_and_scope_seat_and_purpose_separate_draws` | the math: `tests/test_rand.py::test_the_draws_are_domain_separated_and_private_ones_need_the_beacon_and_the_secret` |
| B-DRAW-3 | `tests/test_record_integrity.py::test_no_part_of_the_code_or_the_docs_promises_a_fallback_source_of_randomness` |  |
| B-DRAW-4 | `tests/test_tesseract_core.py::test_draws_roughly_uniform` | |
| B-DRAW-5 | `tests/test_beacon_shared_checks.py::test_a_stored_signature_is_read_from_beacons_or_from_the_games_own_round` | |
| B-DRAW-6 | `tests/test_beacon_signed_end.py::test_a_relay_that_serves_an_end_nobody_signed_gets_no_secret_and_an_honest_end_does` | the relay's stored state holds no hand: `tests/test_bargain.py::test_the_relays_stored_state_of_a_live_game_holds_no_hand_and_no_walk_away`; Bargain, the auction and Tesseract: `tests/test_beacon_signed_end.py`; a Tesseract seat that is silent, late or away, and the relay that lies about a deadline: `tests/test_tesseract_silent_seat.py`; a Spillway v2 seat that stops moving, and every offered game with a silent seat on a clock that moves as polling does: `tests/test_silent_seat_contract.py` |
| B-DRAW-7 | `tests/test_beacon_declared.py::test_the_draw_view_is_in_the_served_state_and_never_in_the_stored_one` | |
| B-DRAW-8 | `tests/test_beacon_signed_end.py::test_a_reveal_whose_witness_names_a_block_before_the_end_fails` | the client names the head only to a relay that takes it: `tests/test_beacon_signed_end.py::test_the_witness_is_put_on_a_reveal_only_for_a_relay_that_says_it_takes_one` |
| B-GAME-1 | `tests/test_beacon_declared.py::test_every_beacon_game_declares_its_draws_and_the_hooks_are_the_mixins` | |
| B-GAME-2 | `tests/test_bargain.py::test_the_draw_is_the_players_own_and_uniform_over_hands_and_walk_aways` | |
| B-GAME-3 | `tests/test_games_pack.py::test_turns_follow_the_beacon_order_and_a_bid_must_beat_the_last` | |
| B-GAME-4 | `tests/test_games_pack.py::test_a_tie_for_the_highest_bid_is_broken_by_the_beacon_order` | |
| B-GAME-5 | `tests/test_spillway.py::test_the_deal_is_the_same_for_the_same_beacon_and_has_the_dealt_shape` | |
| B-GAME-6 | `tests/test_beacon_spec_draws.py::test_no_spillway_result_is_drawn_from_a_round_a_mover_already_knows` | the coin rule as measured: `tests/test_spillway.py::test_with_the_coin_rule_a_level_game_is_decided_by_a_flip_of_its_last_gate_beacon` |
| B-GAME-7 | `tests/test_tesseract_relay.py::test_verify_passes_untouched_and_fails_on_a_changed_pulse_dark_mask_width_target_or_total` | |
| B-GAME-8 | `tests/test_dealt_blotto.py::test_the_weights_are_dealt_from_the_named_round_and_shown_before_any_commit` | |
| B-GAME-9 | `tests/test_beacon_spec_draws.py::test_a_game_draws_from_its_creation_round_or_its_commitments_never_both_and_from_one_creation_round` | |
| B-GAME-10 | `tests/test_spillway_v2.py::test_the_gate_is_the_movers_private_draw_and_a_late_move_changes_nothing` | `tests/test_beacon_contract.py` (every game) |
| B-GAME-11 | `tests/test_spillway_v2.py::test_a_false_gate_forfeits_the_liar_and_a_record_saying_otherwise_fails` | |
| B-TURN-1 | `tests/test_rand_turns.py::test_submit_action_fills_the_round_in_before_signing` | |
| B-TURN-2 | `tests/test_rand_turns.py::test_a_turn_round_is_three_to_forty_rounds_ahead_and_the_error_says_what_to_send` | |
| B-TURN-3 | `tests/test_beacon_record_check.py::test_a_turns_round_outside_its_window_is_found_from_the_declared_turn` | |
| B-TURN-4 | `tests/test_turn_witness.py::test_a_move_taken_late_by_a_relay_working_with_its_player_is_never_ok` | `tests/test_beacon_contract.py::test_4_a_table_or_a_turn_seen_open_at_its_round_is_a_stop` (the client's part) |
| B-TURN-5 | `tests/test_tesseract_v2.py::test_the_round_of_a_v2_draw_is_the_same_whoever_acted` | the relay's times: `tests/test_tesseract_v2.py::test_the_relays_times_never_move_a_v2_draw`; v1's rule: `tests/test_beacon_refusals_seats.py::test_a_flagged_table_with_a_silent_sealer_takes_the_deadline_round`; a real v2 table and the H1 forgery: `tests/test_tesseract_v2.py::test_an_honest_v2_table_reads_ok_and_the_relays_clock_moved_changes_nothing_the_draws_rest_on` |
| B-TURN-6 | `tests/test_beacon_review_verifier.py::test_a_tesseract_round_with_a_seat_that_sealed_and_did_not_open_is_the_relays_word` | |
| B-TURN-7 | `tests/test_rand_turns.py::test_the_gate_round_is_fetched_and_stored_under_beacons` | |
| B-HOLD-1 | `tests/test_beacon_wait.py::test_a_game_waits_for_an_unread_beacon_round_and_then_completes` | the relay's downtime: `tests/test_restart_grace_due_rounds.py::test_a_marked_table_running_at_start_whose_due_round_passed_in_the_downtime_counts_it_from_the_start_and_reads_unverified`; never earlier, never another table: `tests/test_restart_grace_due_rounds.py::test_a_hold_never_moves_a_due_round_earlier_and_a_table_not_due_by_then_is_left_alone`; a mark with no restart: `tests/test_restart_grace_due_rounds.py::test_a_hold_that_claims_a_downtime_with_no_restart_reads_unverified_and_is_never_ok` |
| B-HOLD-2 | `tests/test_tesseract_v2.py::test_a_wait_mark_is_read_from_the_metadata_never_from_the_data` | a held Tesseract table: `tests/test_beacon_wait.py::test_a_tesseract_table_waits_for_its_unread_first_round_and_its_clock_starts_when_it_is_read`; `tests/test_verify_safe_ends.py::test_a_game_that_waited_for_a_round_and_then_ended_on_the_clock_still_verifies` |
| B-HOLD-3 | `tests/test_beacon_relay_waits.py::test_a_game_that_is_not_clocked_by_phases_ends_when_its_last_round_lands_by_the_wake_on_the_sweeps_path` | `tests/test_beacon_contract.py::test_6_a_late_round_holds_the_clocks_and_wakes_the_seats_waited_on_a_lost_one_voids` |
| B-HOLD-4 | `tests/test_beacon_contract.py::test_6_a_late_round_holds_the_clocks_and_wakes_the_seats_waited_on_a_lost_one_voids` | |
| B-HOLD-5 | `tests/test_beacon_hold.py::test_a_bargain_table_only_the_relay_cannot_read_is_neither_held_nor_voided_while_it_is_played` | `tests/test_beacon_relay_waits.py::test_a_hands_round_is_the_relays_to_wait_for_only_once_it_has_to_settle` |
| B-HOLD-6 | `tests/test_verify_safe_ends.py::test_the_sweep_skips_a_game_a_move_changed_while_it_fetched_a_round` | |
| B-HOLD-7 | `tests/test_beacon_hold.py::test_a_round_the_relay_cannot_look_at_is_logged_once_per_session` | |
| B-LOST-1 | `tests/test_beacon_wait.py::test_a_round_lost_for_hours_ends_the_game_with_a_stated_reason` | |
| B-LOST-2 | `tests/test_record_integrity.py::test_a_beacon_lost_void_reads_unverified_for_hidden_draws_and_dealt_blotto` |  |
| B-LOST-3 | `tests/test_beacon_relay_waits.py::test_a_void_for_a_round_the_record_or_a_signed_log_entry_carries_fails` | `tests/test_beacon_relay_waits.py::test_the_verify_script_reads_a_lost_round_void_unverified_though_drand_serves_the_round_now`; `tests/test_beacon_relay_waits.py::test_the_verify_script_fails_a_lost_round_void_only_where_the_record_or_its_log_holds_the_round` |
| B-LOST-4 | `tests/test_beacon_relay_waits.py::test_a_void_while_a_players_signed_act_carried_a_newer_round_fails` | `tests/test_beacon_relay_waits.py::test_a_round_a_player_hands_the_relay_is_kept_with_its_signed_act_and_the_table_reads_it` |
| B-LOST-5 | `tests/test_beacon_hold.py::test_a_dice_table_with_no_round_still_ends_on_its_clock` | |
| B-LOST-6 | `tests/test_verify_safe_ends.py::test_the_clock_end_changes_nothing_in_the_stored_data` | |
| B-LOST-7 | `tests/test_lapse.py::test_a_void_every_seat_signed_reads_as_agreed_and_a_missing_seat_or_another_round_does_not` | |
| B-DUE-1 | `tests/test_clock_rounds.py::test_the_schedules_are_rounds_from_signed_data_and_never_shorter_than_the_limit` | the marker: `tests/test_clock_rounds.py::test_the_clock_rounds_guard_binds_only_when_every_seat_signed_it`; the games: `tests/test_due_rounds.py`; played: `tests/test_due_rounds_contract.py` |
| B-DUE-2 | `tests/test_clock_rounds.py::test_an_end_on_time_is_a_fail_unless_it_names_the_due_round_with_its_signature` | the record: `tests/test_due_rounds.py::test_an_end_on_time_that_cannot_be_shown_to_come_after_its_due_round_fails`; played: `tests/test_due_rounds_contract.py::test_the_end_on_time_of_a_marked_table_stores_its_due_round_and_signature_and_verifies` |
| B-DUE-3 | `tests/test_lapse.py::test_a_timeout_reads_ok_only_when_the_timed_out_seat_of_two_signed_its_own_lapse` | the real table: `tests/test_lapse.py::test_an_honest_timeout_reads_ok_with_the_lapse_of_the_seat_that_ran_out_and_unverified_without_it`; forged: `tests/test_lapse.py::test_a_forged_lapse_fails_in_the_reader`; the route: `tests/test_lapse.py::test_the_lapse_route_takes_a_seats_own_signed_word_once_the_game_has_ended_and_keeps_the_first`; the previous checker: `tests/test_n1_matrix.py::test_a_timeout_whose_seat_signed_its_lapse_reads_the_same_under_the_previous_release` |
| B-DUE-5 | `tests/test_lapse3.py::test_no_change_to_any_signed_field_is_credited` | rules table: `tests/test_lapse3.py` (forged rows, quorum, cover rule, stances per game, route, previous release); the client's phase lapse: `tests/test_lapse3_client.py::test_it_signs_nothing_otherwise`; what the relay keeps: `tests/test_lapse3.py::test_the_relay_refuses_what_the_reader_would_fail_or_leave_unchecked_with_three_seats`, `tests/test_lapse3.py::test_tesseract_v2_a_lapse_for_a_round_nobody_sealed_in_is_unchecked_and_the_relay_keeps_none`; the wait at short limits: `tests/test_lapse3_client.py::test_a_phase_lapse_needs_a_real_part_of_the_limit_at_any_limit`; the end reveal: `tests/test_lapse3_client.py::test_a_reveal_sent_when_only_secrets_are_owed_is_tagged_for_no_phase_and_blocks_no_phase_lapse` |
| B-DUE-4 | `tests/test_lapse.py::test_a_client_signs_a_lapse_only_when_the_miss_was_its_own` | a turn the model was never handed: `tests/test_lapse.py::test_a_seat_never_handed_its_turn_signs_no_lapse_and_the_timeout_reads_unverified`; the wait at any limit (30, 60, 63 s): `tests/test_lapse.py::test_a_client_signs_a_lapse_only_after_a_real_part_of_the_limit_whatever_the_limit`; the hold never drops a clock notice: `tests/test_rounds_race.py::test_t3_a_clock_notice_is_never_dropped_by_a_full_queue_of_clock_notices`; the relay keeps only what the reader credits: `tests/test_lapse.py::test_the_relay_keeps_no_lapse_the_reader_would_fail_or_leave_unchecked` |
| B-WITHHOLD-1 | `tests/test_bargain.py::test_a_refused_reveal_forfeits_and_the_other_scores_by_its_own_hand` | |
| B-WITHHOLD-2 | `tests/test_beacon_refusals_seats.py::test_b_withhold_2_a_third_seat_that_withholds_never_improves_the_challenger_or_the_bidder` | |
| B-WITHHOLD-3 | `tests/test_record_integrity.py::test_stored_data_changed_consistently_with_its_result_fails_the_tie_to_the_signed_log` |  |
| B-WITHHOLD-4 | `tests/test_record_integrity.py::test_a_join_the_relay_did_not_take_keeps_the_secret_it_signed_and_the_table_claims_it_back` |  |
| B-WITHHOLD-5 | `tests/test_rand_moves.py::test_the_secrets_reveal_carries_the_kept_secret_and_asks_nothing_else` | |
| B-WITHHOLD-6 | `tests/test_leave_running_table.py::test_a_liars_dice_challenger_who_leaves_at_the_reveal_is_settled_as_the_refuser` | `tests/test_leave_running_table.py::test_an_auction_top_bidder_who_leaves_in_the_reveal_phase_pays_as_a_refuser` |
| B-CLIENT-1 | `tests/test_beacon_may_move.py::test_a_new_games_move_is_refused_after_a_stop_without_anyone_listing_its_verb` | |
| B-CLIENT-2 | `tests/test_beacon_contract.py::test_5_a_false_signature_draw_or_scope_is_refused_by_the_client_in_play` | |
| B-CLIENT-3 | `tests/test_beacon_signed_end.py::test_liars_dice_stops_on_a_served_seat_list_the_players_did_not_sign` | the seat the relay lists for this player: `tests/test_beacon_served_values.py::test_a_served_seat_that_is_not_the_signed_one_is_a_stop`; Spillway: `tests/test_beacon_signed_end.py` |
| B-CLIENT-4 | `tests/test_beacon_one_path.py::test_every_client_asks_the_core_for_its_plan` | |
| B-CLIENT-5 | `tests/test_beacon_review9.py::test_a_served_name_round_is_taken_only_inside_the_window` | |
| B-CLIENT-6 | `tests/test_record_integrity.py::test_verify_compares_the_record_with_the_commitments_seat_and_hash_this_machine_kept` | |
| B-CLIENT-7 | `tests/test_beacon_may_move.py::test_each_games_verbs_are_checked_as_before` | |
| B-VERIFY-1 | `tests/test_record_integrity.py::test_the_three_verdicts_are_told_apart_in_one_place` |  |
| B-VERIFY-2 | `tests/test_beacon_metamorphic.py::test_taking_a_guard_out_of_an_honest_record_never_leaves_it_ok` | `tests/test_record_integrity.py::test_leaving_the_signed_set_out_reads_unverified_and_never_turns_a_failure_into_ok` |
| B-VERIFY-3 | `tests/test_record_integrity.py::test_moves_recorded_with_no_beacon_signature_fail_where_a_game_played_nothing_reads_unchecked` |  |
| B-VERIFY-4 | `tests/test_beacon_relay_waits.py::test_the_verify_script_reads_a_lost_round_void_unverified_though_drand_serves_the_round_now` | `tests/test_beacon_record_check.py::test_verify_the_export_check_and_the_script_agree_on_every_case` |
| B-VERIFY-5 | `tests/test_beacon_properties.py::test_the_record_check_never_raises_on_a_mutated_record_and_never_reads_ok_for_a_changed_draw_or_result` | `tests/test_record_integrity.py::test_a_malformed_record_is_a_fail_with_a_reason_never_a_crash` |
| B-VERIFY-6 | `tests/test_rand_turns.py::test_a_tampered_beacons_entry_fails_verify_with_the_true_signatures` | |
| B-VERIFY-7 | `tests/test_beacon_record_check.py::test_the_draws_are_compared_with_the_result_given_and_with_the_sessions_outcome` | |
| B-VERIFY-8 | `tests/test_record_integrity.py::test_the_script_checks_the_commitment_signatures_or_says_it_takes_the_relays_word` |  |
| B-VERIFY-9 | `tests/test_beacon_review_verifier.py::test_a_game_with_no_declared_result_is_unchecked_never_a_silent_pass` | `tests/test_beacon_review_verifier.py::test_a_clock_end_naming_another_winner_on_a_game_the_rules_cannot_decide_never_reads_ok` |
| B-VERIFY-10 | `tests/test_beacon_verify_hardening.py::test_a_clock_end_that_changes_a_decided_game_fails` | |
| B-VERIFY-11 | `tests/test_game_settings.py::test_an_honest_game_of_clients_that_sign_their_settings_carries_every_claim_and_reads_ok` | `tests/test_game_settings.py::test_a_signed_guard_the_record_no_longer_carries_fails`; the relay's door: `tests/test_game_settings.py::test_a_create_with_a_signed_claim_is_kept_and_served_with_the_creation`; the state's copy of a rule: `tests/test_state_rules.py::test_a_rule_changed_only_in_the_stored_state_is_found_for_every_setting_of_every_game`, in the three readers: `tests/test_beacon_forger.py::test_a_consistent_forger_who_changes_a_field_cannot_make_any_reader_say_ok` (`state_rule`) |
| B-VERIFY-12 | `tests/test_honest_games_read_ok.py::test_an_honest_game_of_every_beacon_game_reads_ok_in_every_reader` | the games that draw nothing: `tests/test_honest_games_read_ok.py::test_an_honest_game_of_every_game_that_draws_nothing_reads_ok`; every offered game has a row: `tests/test_honest_games_read_ok.py::test_every_game_the_relay_offers_has_an_honest_row_here`; the closed list of endings that may read "unverified": `tests/test_honest_games_read_ok.py::test_the_unverified_endings_are_tied_to_their_rule_and_test` |
| B-REPLAY-1 | `tests/test_verify.py::test_a_rewritten_move_is_caught_by_its_signature` | |
| B-REPLAY-2 | `tests/test_record_integrity.py::test_a_logged_move_from_a_seat_that_is_not_a_player_or_without_its_step_fails_not_unchecked` | |
| B-REPLAY-3 | `tests/test_record_integrity.py::test_stored_data_changed_consistently_with_its_result_fails_the_tie_to_the_signed_log` |  |
| B-REPLAY-4 | `tests/test_receipts_everywhere.py::test_a_relay_that_hid_a_move_is_caught_by_the_movers_receipt_in_every_reader` | `tests/test_verify.py::test_a_dropped_move_is_caught_by_the_receipt` |
| B-REPLAY-5 | `tests/test_rand_turns.py::test_fill_move_adds_the_round_and_the_state_is_what_replay_starts_from` | |
| B-N1-1 | `tests/test_turn_witness.py::test_a_client_sends_no_witness_to_a_relay_that_does_not_take_one` | `tests/test_beacon_contract.py::test_8_the_previous_release_plays_and_verifies_the_same_game`; the 2.1.2 verifier on 2.1.3 records: `tests/test_n1_matrix.py::test_a_spillway_game_whose_drops_carry_a_witness_verifies_under_the_previous_release` |
| B-N1-2 | `tests/test_beacon_review9.py::test_a_game_recorded_from_the_previous_release_is_read_with_no_stop` | |
| B-N1-3 | `tests/test_n1_matrix.py::test_a_flagged_silent_seal_table_under_the_previous_release_is_recorded_and_does_not_crash` | |
| B-N1-4 | `tests/test_game_settings.py::test_a_game_of_2_1_2_clients_reads_unverified_never_ok_and_never_fail` | `tests/test_record_integrity.py::test_leaving_the_signed_set_out_reads_unverified_and_never_turns_a_failure_into_ok`; `tests/test_game_settings.py::test_a_2_1_2_client_creates_and_joins_with_the_old_signature_and_its_entry_carries_no_claim`; the 2.1.2 client over HTTP: `tests/test_n1_http_client.py::test_the_previous_client_starts_a_beacon_game_over_http`; the leave beside the chain: `tests/test_leave_running_table.py::test_a_relay_that_drops_the_leave_kept_beside_the_chain_leaves_the_end_its_own_word`; `tests/test_n1_matrix.py::test_a_two_seat_forfeit_by_leave_of_a_pick_game_verifies_under_the_previous_release` |
| B-BIND-1 | `tests/test_signed_bindings.py::test_an_accept_moved_to_another_offer_by_a_swapped_step_fails` | `tests/test_signed_bindings.py::test_a_liar_moved_to_another_bid_fails` |
| B-BIND-2 | `tests/test_signed_bindings.py::test_an_old_waiting_table_leave_replayed_as_a_forfeit_fails` | |
| B-BIND-3 | `tests/test_signed_bindings.py::test_a_v2_leave_logged_at_another_place_than_the_head_it_read_fails` | |
| B-BIND-4 | `tests/test_signed_bindings.py::test_a_tesseract_leave_mark_moved_to_another_round_fails` | |
| B-BIND-5 | `tests/test_unsigned_leave.py::test_a_2_1_2_agent_that_leaves_a_running_table_is_taken_on_the_relays_word_and_read_unverified` | `tests/test_unsigned_leave.py::test_a_2_1_3_agents_unsigned_leave_is_refused_and_the_table_stays_whole`; `tests/test_unsigned_leave.py::test_an_unsigned_leave_naming_a_player_with_signed_settings_fails_in_every_reader`; the 2.1.2 verifier: `tests/test_n1_matrix.py::test_an_unsigned_leave_of_a_2_1_2_client_is_read_by_the_previous_verifier_without_a_failure` |
| B-WITNESS-1 | `tests/test_turn_witness.py::test_an_honest_game_of_each_drawing_game_reads_ok_in_all_three_readers` | the relay's part: `tests/test_signed_bindings.py::test_the_relay_takes_a_leave_only_on_the_head_it_read_and_only_for_a_table_that_started`; the forged and the older records: `tests/test_beacon_properties.py::test_an_honest_schedule_reads_ok_in_every_reader_and_serves_nothing_before_its_round`; `tests/test_beacon_contract.py::test_9_a_client_names_a_witness_only_to_a_relay_that_says_it_takes_one` |
| B-WITNESS-2 | `tests/test_turn_witness.py::test_an_entry_signed_again_at_the_same_step_fails_in_all_three_readers` | `tests/test_turn_witness.py::test_the_first_entry_names_the_start_of_the_table`; the forged and the older records: `tests/test_beacon_forger.py::test_a_relay_working_with_one_player_cannot_make_any_reader_say_ok_of_a_log_it_arranged`; `tests/test_beacon_forger.py::test_the_witness_reading_gives_the_rule_of_the_field_and_not_a_neighbors`; `tests/test_beacon_metamorphic.py::test_a_record_signed_again_move_by_move_after_an_edit_still_fails`; `tests/test_beacon_properties.py::test_no_single_field_forgery_of_a_witness_reads_ok` |
| B-WITNESS-3 | `tests/test_turn_witness.py::test_the_margin_is_one_round_and_defined_once` | `tests/test_turn_witness.py::test_heads_read_since_the_last_act_ride_along_as_sights`; the forged and the older records: `tests/test_beacon_forger.py::test_the_witness_reading_gives_the_rule_of_the_field_and_not_a_neighbors`; `tests/test_beacon_properties.py::test_no_single_field_forgery_of_a_witness_reads_ok` |
| B-WITNESS-4 | `tests/test_turn_witness.py::test_a_move_whose_own_witness_says_it_had_read_the_round_is_a_failure` | `tests/test_turn_witness.py::test_a_seal_logged_after_an_open_of_its_round_is_a_failure`; the forged and the older records: `tests/test_beacon_forger.py::test_the_witness_reading_gives_the_rule_of_the_field_and_not_a_neighbors` |
| B-WITNESS-5 | `tests/test_signed_bindings.py::test_a_back_dated_leave_cannot_move_a_mark` | `tests/test_leave_running_table.py::test_a_tesseract_mark_is_read_from_the_log_order_and_never_from_a_time`; the forged and the older records: `tests/test_beacon_forger.py::test_a_relay_working_with_one_player_cannot_make_any_reader_say_ok_of_a_log_it_arranged` |
| B-WITNESS-6 | `tests/test_turn_witness.py::test_the_one_health_flag_replaces_three` | the forged and the older records: `tests/test_beacon_contract.py::test_9_a_client_names_a_witness_only_to_a_relay_that_says_it_takes_one`; `tests/test_beacon_contract.py::test_10_the_previous_releases_module_refuses_or_ignores_one_extra_payload_key` |
| B-WITNESS-7 | `tests/test_turn_witness.py::test_a_2_1_2_style_record_reads_unverified_and_never_ok_or_fail` | `tests/test_turn_witness.py::test_a_game_no_2_1_2_client_plays_fails_without_a_witness`; the forged and the older records: `tests/test_beacon_metamorphic.py::test_taking_every_witness_out_turns_ok_into_unverified_and_never_into_a_failure`; `tests/test_beacon_contract.py::test_9_an_act_with_no_witness_is_refused_where_the_game_takes_none_and_taken_elsewhere`; `tests/test_beacon_forger.py::test_a_played_game_the_relay_marks_unconfirmed_fails_with_the_reason_the_spec_gives`; `tests/test_beacon_forger.py::test_a_relay_working_with_one_player_cannot_make_any_reader_say_ok_of_a_log_it_arranged` |
| B-WITNESS-8 | `tests/test_witness_guard.py::test_acts_stripped_of_their_witness_under_the_signed_guard_fail_in_every_reader` | the guard signed: `tests/test_witness_guard.py::test_a_client_signs_the_witness_guard_only_where_it_will_sign_a_witness`; the honest game: `tests/test_witness_guard.py::test_an_honest_game_of_2_1_3_clients_signs_the_guard_and_reads_ok`; each seat: `tests/test_witness_guard.py::test_a_witness_less_act_of_a_seat_that_signed_the_guard_is_a_failure_and_for_any_other_seat_unverified`; the 2.1.2 relay: `tests/test_n1_matrix.py::test_a_client_signs_no_settings_claim_and_so_no_witness_guard_for_the_previous_relay` |
| B-WITNESS-9 | `tests/test_witness_required.py::test_once_2_1_3_is_the_oldest_supported_a_game_that_draws_takes_no_unwitnessed_act_and_says_why` | `tests/test_witness_required.py::test_an_honest_game_of_2_1_3_clients_plays_and_reads_ok_under_the_floor` |
| B-WITNESS-10 | `tests/test_witness_need.py::test_every_verdict_is_the_one_the_exact_rounds_give` | a move in time: `tests/test_witness_need.py::test_a_move_in_time_does_not_say_when_its_signer_looked`; a relay that lies: `tests/test_witness_need.py::test_a_relay_that_shows_a_false_table_gets_the_exact_round` |
