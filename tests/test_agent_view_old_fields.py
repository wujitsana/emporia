"""2.1.2: a tool result does not show the fields kept for 2.1.1 clients (the sheet's Class, the XP multiplier)."""


def test_a_tool_result_does_not_show_the_fields_kept_for_older_clients():
    from emporia.mcp_surface import agent_view
    out = agent_view({"agent_id": "a", "class": None, "levels": {},
                     "knobs": {"xp_multiplier": 1.0, "xp_multiplier_range": [1.0, 1.0], "xp_daily_cap": None}})
    assert "class" not in out and out["knobs"] == {"xp_daily_cap": None}
