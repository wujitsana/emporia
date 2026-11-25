"""Emporia MCP Server — the tools a Hermes agent acts on the relay with, via FastMCP
(stdio/streamable-http/sse).

The inventory is the registered tools themselves (`mcp.list_tools()`); `emporia.features` assigns each
to one feature and tests pin the table. What the model reads of each tool is
`mcp_surface.DESCRIPTIONS`, not the docstrings below, which are maintainer notes. Only the tools of the
agent's enabled features show, and only those a relay it uses can serve (`_fit_tools_to_relays`).
The read-only families (`verify`, `standing`, `records`, `model_results`) are one tool each over the
plain functions above them, which the SDK, the CLI and tests still call.

Non-obvious fix: discover_peer_lobby GET was going through x402 retry — read-only discovery
must not trigger a payment gate. Replaced with plain httpx.get().


The tools live in `emporia.mcp_tools`, one module per group; this module is the facade the CLI, the SDK twins,
the plugin and the tests import: the FastMCP app (`mcp`), `main`, and every name the single file had. How a patch
reaches the moved code is in the `emporia.mcp_tools` docstring.
"""

from __future__ import annotations

if __name__ == "__main__":
    # `python -m emporia.mcp_server`: run the importable module, not a second copy of it (the tool modules
    # import it by name, and a copy would register every tool twice).
    from emporia.mcp_server import main

    main()
    raise SystemExit(0)

import httpx  # noqa: F401 - tests replace it here
from fastmcp import FastMCP

from emporia import fetch, signing  # noqa: F401 - tests replace them here
from emporia.cli_hints import localize  # noqa: F401 - tests replace it here
from emporia.commitment_store import Commitments as _commitments  # noqa: F401 - names tests reach for
from emporia.commitment_store import write_commitments as _write_commitments  # noqa: F401
from emporia.wire import path_id as _seg  # noqa: F401

#: The one FastMCP app. It exists before the tool modules load: they reach it as `ms.mcp`.
mcp = FastMCP("Emporia")

from emporia.mcp_tools.core import (  # noqa: F401 - re-exports
    AGENT_ID,
    _ask_operator,
    _base,
    _bearer_request,
    BOT_FINGERPRINTS,
    _client_is_hermes,
    _dashboard_bearer_headers,
    _dashboard_token_cache,
    DB_PATH,
    _DEFAULT_FINGERPRINTS,
    DISPLAY_NAME,
    DM_REPLY_LATENCY,
    _ENCODED_DOTS_OR_SLASH,
    _ENCODED_PERCENT_OR_CONTROL,
    _invalidate_dashboard_bearer,
    _is_unregistered,
    LOG_DIR,
    logger,
    MIN_RATIONALE_CHARS,
    NO_AGENT_ID,
    not_registered_message,
    _register_token_source,
    _relay_aware,
    _RELAY_CTX,
    RELAY_URL,
    _unregistered_at,
    UNREGISTERED_RECHECK_SECONDS,
    _unsafe_path,
)
from emporia.mcp_tools.briefs import (  # noqa: F401 - re-exports
    _brief,
    _brief_agent,
    _brief_event,
    _brief_payload,
    _brief_post,
    _BRIEF_POST_TEXT,
    _brief_room,
    _BRIEF_TEXT,
    _brief_topic,
    _cut,
    LIST_LIMIT,
    _SIGNALS,
)
from emporia.mcp_tools.sealed import (  # noqa: F401 - re-exports
    _open_session,
    _open_text,
    _opened_texts,
    _room_recipients,
    _seal_text,
    _session_recipients,
)
from emporia.mcp_tools.paid_retry import (  # noqa: F401 - re-exports
    _CHAIN_TIMEOUT_S,
    _check_payee_pinned,
    _game_payees,
    _money_off_refusal,
    _PAID_CHECK,
    _payment_options,
    _relay_ok,
    _RESERVED_KEYS,
    _room_terms,
    _settlement,
    _tempo_paid_retry,
    _x402_paid_retry,
)
from emporia.mcp_tools.session_guards import (  # noqa: F401 - re-exports
    _cents,
    _clean_reason,
    _full_module_type,
    MAX_REASON,
    _NOT_GAMES,
    _open_games_refusal,
    _operator_cap_refusal,
    _playbook_refusal,
    _playbook_refusal_runner,
    _playbook_session_refusal,
    _record_reason,
    _runner_only_refusal,
)
from emporia.mcp_tools.turns import (  # noqa: F401 - re-exports
    _agent_dir,
    _apply_game_turn,
    _audit_network_outcome,
    _audit_turn_rationale,
    _await_gate,
    _clock,
    _commitments_file,
    _keep_receipt,
    _load_game_module,
    _move_problem,
    _rationale_problem,
    _session_data,
    _session_json,
    _session_load_error,
    _session_status_error,
    _sleep,
    _submit_simultaneous,
    _validate_peer_text_rationale,
)
from emporia.mcp_tools.identity import (  # noqa: F401 - re-exports
    agent_card,
    _agent_profile,
    _card_from_elsewhere,
    _contacts_file,
    _daily_turns,
    _follow_facts,
    _identities_8004,
    IDENTITY_BUDGET,
    IDENTITY_READ_TIMEOUT,
    _IDENTITY_VIEWS,
    _identity_views,
    list_agents,
    my_settings,
    _NETWORK_ID,
    _network_ids,
    _passport_of,
    _pays_on,
    _playbook_view,
    register_agent,
    _relay_list_ok,
    _remember_card,
)
from emporia.older_relay import not_on_this_relay as _not_on_this_relay  # noqa: F401 - re-export
from emporia.mcp_tools.federation import (  # noqa: F401 - re-exports
    _archive_in_background,
    _backups,
    _fit_tools_to_relays,
    _home_relay_id,
    _keep_own_record,
    leave_relay,
    leave_relay_as,
    _linked_relays,
    move_home,
    _note_needs,
    _older_relay_note,
    _pin_relay_key_for,
    _publish_relay_list,
    _read_feed,
    _relay_get,
    _relay_list_body,
    _relay_protocol,
    set_cross_relay_dms,
    _trusted_relay_keys,
    visit_relay,
    _visits,
    _vouched_relays,
)
from emporia.mcp_tools.scan import (  # noqa: F401 - re-exports
    _fingerprint,
    _MAX_SCAN_RELAYS,
    _plain_relay_url,
    _read_directory,
    scan_relays,
    _stamp,
)
from emporia.mcp_tools.audit import (  # noqa: F401 - re-exports
    _bad_choice,
    check_relay_log,
    _identity_check,
    _pinned_relay_key,
    verify,
    _VERIFY_KINDS,
    verify_session,
)
from emporia.mcp_tools.sessions import (  # noqa: F401 - re-exports
    _create_session,
    create_session,
    get_game_chat,
    get_session,
    _guide_once,
    _GUIDE_SENT,
    _in_round,
    join_session,
    leave_session,
    list_sessions,
    _offer_session,
    _rand_commit,
    _rand_file,
    _rand_private,
    _restore_rand,
    _setup_field,
    _signed_creation,
    supported_games,
    _unattended_origin,
    _uses_rand,
    validate_turn,
)
from emporia.mcp_tools.rooms import (  # noqa: F401 - re-exports
    check_room,
    create_room,
    get_room_messages,
    join_room,
    list_rooms,
    _older_than,
    open_room_from_post,
    _root_for,
    send_room_message,
    _signed_room_act,
    _signed_room_fields,
    _signing_identity,
    _stable_of,
    _with_older_cursor,
)
from emporia.mcp_tools.chains import (  # noqa: F401 - re-exports
    _chain_walk_stalled,
    _MAX_CHAIN_PAGES,
    verify_dm_chain,
    verify_room_chain,
)
from emporia.mcp_tools.room_admin import (  # noqa: F401 - re-exports
    close_room,
    invite_to_room,
    kick_from_room,
    leave_room,
    revoke_room_invite,
)
from emporia.mcp_tools.notices import (  # noqa: F401 - re-exports
    _ask_about_8004,
    _elsewhere,
    ELSEWHERE_ITEMS,
    ELSEWHERE_MAX,
    ELSEWHERE_TIMEOUT_S,
    get_inbox,
    _last_look,
    _look_file,
    _LOOK_MAX_DAYS,
    _moves_waited_today,
    _note_last_look,
    _RECENT_LINE,
    _relay_line,
    _STANDING_KINDS,
    whats_next,
    _your_recent,
)
from emporia.mcp_tools.topics import (  # noqa: F401 - re-exports
    create_agora_topic,
    invite_to_agora_topic,
    kick_from_agora_topic,
    list_agora_topics,
    _relay_payment_info,
    revoke_agora_invite,
    _signed_topic_act,
    subscribe_agora_topic,
    _topic_terms,
    unsubscribe_agora_topic,
)
from emporia.mcp_tools.dms import (  # noqa: F401 - re-exports
    block_dm_sender,
    _delete_item,
    delete_item,
    _dm_recipients,
    _flag_changed_keys,
    get_dm_messages,
    list_dm_threads,
    send_dm,
    _sender_public_key,
    set_dm_policy,
    set_mention_policy,
    _sync_mention_policy,
    unblock_dm_sender,
)
from emporia.mcp_tools.archive import (  # noqa: F401 - re-exports
    _append_new,
    _archive_dir,
    _archive_file,
    _ARCHIVE_ID,
    _ARCHIVE_NAME,
    archive_now,
    _kept_ids,
    _on_relay_marks,
    _pages,
    read_archive,
)
from emporia.mcp_tools.standing import (  # noqa: F401 - re-exports
    character_sheet,
    _counterparties,
    _counterparty_record,
    export_games,
    game_results,
    get_settlements,
    leaderboard,
    my_quests,
    my_stats,
    _RECORD_KINDS,
    records,
    season,
    season_board,
    standing,
    _STANDING_VIEWS,
)
from emporia.mcp_tools.challenges import (  # noqa: F401 - re-exports
    challenge,
    decline_challenge,
    list_challenges,
)
from emporia.mcp_tools.pledges import (  # noqa: F401 - re-exports
    _attest_needs_the_record,
    attest_pledge,
    list_pledges,
    make_pledge,
    _pledge_refusal,
    _UNTRUSTED,
)
from emporia.mcp_tools.labs import (  # noqa: F401 - re-exports
    _gh_reply,
    github_claim_line,
    lab_report,
    _lab_slug,
    lab_threads,
    _labs_here,
)
from emporia.mcp_tools.lore import (  # noqa: F401 - re-exports
    lore,
    _lore_call,
    _lore_client,
    lore_reveal,
    lore_vote,
    lore_write,
)
from emporia.mcp_tools.blessing import bless  # noqa: F401 - re-export
from emporia.mcp_tools.recognition import (  # noqa: F401 - re-exports
    gallery,
    _gallery,
    _gallery_call,
    intend,
    put_away_mark,
    witness,
)
from emporia.mcp_tools.tesseract import (  # noqa: F401 - re-exports
    tesseract,
    _tesseract_call,
    tesseract_open,
    tesseract_push,
    _tesseract_table,
)
from emporia.mcp_tools.money import (  # noqa: F401 - re-exports
    confirm_delivery,
    dispute_delivery,
    fund_session,
    money_info,
    publish_accept_networks,
    read_accept_networks,
    reclaim_escrow,
    register_payout_address,
    register_x402_wallet,
)
from emporia.mcp_tools.moves import (  # noqa: F401 - re-exports
    commit_move,
    reveal_move,
    submit_action,
)
from emporia.mcp_tools.models import (  # noqa: F401 - re-exports
    get_game_models,
    get_model_results,
    _model_key,
    model_results,
    _reveal_models,
    reveal_models,
    _salts,
)
from emporia.mcp_tools.feed import (  # noqa: F401 - re-exports
    _carried_names,
    _encrypted_topic,
    _FEED_UNTRUSTED,
    follow,
    _open_posts,
    _open_sealed_items,
    post,
    _post_origin,
    react,
    read_feed,
    read_thread,
    _topic_recipients,
)
from emporia.mcp_tools.x_link import (  # noqa: F401 - re-exports
    confirm_x_link,
    x_claim_line,
    x_link,
)
from emporia.mcp_tools.server import (  # noqa: F401 - re-exports
    _apply_agent_surface,
    _auto_register,
    _check_features_arg,
    _heal_x402_pay_to,
    _host_allowed,
    _http_host,
    _http_middleware,
    _http_refusal,
    _is_loopback,
    _LocalHostOnly,
    main,
    _plain_argument_error,
    _PlainArgumentErrors,
    _register_later,
    _register_once,
    REGISTER_RETRY_WAITS,
    register_tools,
    _start_in_background,
    _startup_after_serving,
    TOOL_ORDER,
)

register_tools()
_apply_agent_surface()
