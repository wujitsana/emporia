"""Contract: every Hermes name the plugin imports, registers or calls on its `ctx` still exists in the Hermes source.

Read by AST and text, nothing of Hermes is imported or run. Skipped where Hermes's source is absent (CI): the folder is
`/opt/hermes` or the one `EMPORIA_HERMES_SRC` names. Names the plugin reads with `getattr(ctx, "name", None)` fallbacks,
and imports inside a `try` that catches ImportError, are OPTIONAL: they are listed (a warning when missing) and never
fail the test."""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import warnings
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"
HERMES = Path(os.environ.get("EMPORIA_HERMES_SRC") or "/opt/hermes")

pytestmark = pytest.mark.skipif(not (HERMES / "hermes_cli" / "plugins_context.py").is_file(),
                                reason="Hermes's source is not here (CI): nothing to check the plugin's names against")


def _plugin_files():
    return [p for p in sorted(PLUGIN.rglob("*.py")) if "node_modules" not in p.parts]


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text())


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _in_import_guard(node: ast.AST, parents: dict) -> bool:
    """Inside the body of a `try` with a handler that catches ImportError (or everything): the import is optional."""
    child, cur = node, parents.get(node)
    while cur is not None:
        if isinstance(cur, ast.Try) and child in cur.body:
            for h in cur.handlers:
                names = [h.type] if h.type is not None and not isinstance(h.type, ast.Tuple) else \
                    (list(h.type.elts) if h.type is not None else [None])
                if any(n is None or (isinstance(n, ast.Name) and n.id in ("ImportError", "ModuleNotFoundError",
                                                                          "Exception", "BaseException"))
                       for n in names):
                    return True
        child, cur = cur, parents.get(cur)
    return False


def _hermes_top_level(name: str) -> bool:
    return (HERMES / name).is_dir() or (HERMES / f"{name}.py").is_file()


# ── what the plugin imports ──────────────────────────────────────────────────────────────────────────────────────

def _plugin_imports() -> list[tuple[str, str | None, str, bool]]:
    """(module, name or None, 'file:line', optional) for every absolute import of a name Hermes owns."""
    found = []
    for path in _plugin_files():
        tree = _parse(path)
        parents = _parents(tree)
        for node in ast.walk(tree):
            where = f"{path.relative_to(REPO)}:{node.lineno}" if hasattr(node, "lineno") else str(path)
            if isinstance(node, ast.ImportFrom) and not node.level and node.module \
                    and _hermes_top_level(node.module.split(".")[0]):
                for alias in node.names:
                    found.append((node.module, alias.name, where, _in_import_guard(node, parents)))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _hermes_top_level(alias.name.split(".")[0]):
                        found.append((alias.name, None, where, _in_import_guard(node, parents)))
    return found


def _module_file(module: str) -> Path | None:
    base = HERMES.joinpath(*module.split("."))
    for cand in (base.with_suffix(".py"), base / "__init__.py"):
        if cand.is_file():
            return cand
    return None


def _top_names(tree: ast.Module) -> tuple[set[str], bool]:
    """Names a module defines at its top level (also under if/try/with), and whether it has a star import or a
    module `__getattr__` (then a name cannot be ruled out by reading)."""
    names: set[str] = set()
    open_ended = False

    def visit(stmts):
        nonlocal open_ended
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(s.name)
                open_ended |= s.name == "__getattr__"
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                for a in s.names:
                    if a.name == "*":
                        open_ended = True
                    else:
                        names.add((a.asname or a.name).split(".")[0])
            elif isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                for t in targets:
                    for n in ast.walk(t):
                        if isinstance(n, ast.Name):
                            names.add(n.id)
            elif isinstance(s, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for field in ("body", "orelse", "finalbody", "handlers"):
                    for sub in getattr(s, field, []) or []:
                        visit(sub.body if isinstance(sub, ast.ExceptHandler) else [sub])
    visit(tree.body)
    return names, open_ended


def _defines(module: str, name: str) -> str | None:
    """None when `module` has `name` (a top-level name or a submodule); else the reason it does not."""
    path = _module_file(module)
    if path is None:
        return f"module {module} is not in Hermes"
    if name == "*":
        return None
    if _module_file(f"{module}.{name}") is not None:
        return None
    names, open_ended = _top_names(_parse(path))
    if name in names:
        return None
    if open_ended and re.search(rf"\b{re.escape(name)}\b", path.read_text()):
        return None
    return f"{module} no longer defines {name}"


def test_every_hermes_import_the_plugin_makes_still_resolves():
    imports = _plugin_imports()
    assert imports, "the plugin imports nothing from Hermes: the scan found no names (is the Hermes folder right?)"
    required = [i for i in imports if not i[3]]
    assert {m for m, *_ in required} >= {"gateway.platforms.base", "gateway.config"}, "the scan missed the adapter's imports"
    missing = []
    for module, name, where, _ in required:
        why = _module_file(module) is None and f"module {module} is not in Hermes" if name is None else _defines(module, name)
        if why:
            missing.append(f"{where}: {why}")
    assert not missing, "Hermes names the plugin imports that are gone:\n" + "\n".join(missing)


def test_the_optional_imports_are_listed_and_never_fail():
    """Imports inside a `try` that catches ImportError: the plugin works without them. A name missing from Hermes only warns."""
    optional = sorted({(m, n or "", w) for m, n, w, opt in _plugin_imports() if opt})
    for module, name, where in optional:
        why = _defines(module, name) if name else (None if _module_file(module) else f"module {module} is not in Hermes")
        if why:
            warnings.warn(f"optional Hermes import not found ({where}): {why}", stacklevel=1)


# ── what the plugin calls on ctx ─────────────────────────────────────────────────────────────────────────────────

def _plugin_context_names() -> set[str]:
    """Everything `PluginContext` offers: its body (methods, attributes, class-level imports, `self.x` in __init__) and
    those of its mixins, found by class name anywhere in hermes_cli."""
    classes: dict[str, ast.ClassDef] = {}
    for path in (HERMES / "hermes_cli").glob("*.py"):
        try:
            tree = _parse(path)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                classes.setdefault(node.name, node)
    assert "PluginContext" in classes, "PluginContext is no longer a class of hermes_cli"
    names: set[str] = set()
    todo, seen = ["PluginContext"], set()
    while todo:
        cls = classes.get(todo.pop())
        if cls is None or cls.name in seen:
            continue
        seen.add(cls.name)
        todo += [b.id for b in cls.bases if isinstance(b, ast.Name)]
        inner, _ = _top_names(ast.Module(body=cls.body, type_ignores=[]))
        names |= inner
        for node in ast.walk(cls):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self" \
                    and isinstance(node.ctx, ast.Store):
                names.add(node.attr)
    return names


def _ctx_uses() -> tuple[dict[str, list[ast.Call | ast.Attribute]], dict[str, str]]:
    """({name: nodes} the plugin takes from `ctx` outright, {name: where} it reads with a getattr fallback)."""
    required: dict[str, list] = {}
    optional: dict[str, str] = {}
    for path in _plugin_files():
        tree = _parse(path)
        if any(isinstance(n, ast.ClassDef) and n.name == "Context" for n in tree.body):
            continue                     # its `ctx` is the guard's own call context (guard_judge.Context), not Hermes's
        where = str(path.relative_to(REPO))
        # strings that are looped over to build getattr(ctx, name) (session_facts.bind) are optional too
        consts = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and isinstance(node.value, ast.Tuple) and all(isinstance(e, ast.Constant) for e in node.value.elts):
                consts[node.targets[0].id] = [e.value for e in node.value.elts]
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ctx":
                required.setdefault(node.attr, []).append(node)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" \
                    and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id == "ctx":
                arg = node.args[1]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    optional[arg.value] = where
            elif isinstance(node, ast.For) and isinstance(node.iter, ast.Tuple):
                # `for name in ("a", "b", *PRESENCE): getattr(ctx, name, None)`
                if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "getattr"
                       and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "ctx"
                       and len(n.args) > 1 and isinstance(n.args[1], ast.Name) for n in ast.walk(node)):
                    for e in node.iter.elts:
                        if isinstance(e, ast.Constant):
                            optional[e.value] = where
                        elif isinstance(e, ast.Starred) and isinstance(e.value, ast.Name):
                            for v in consts.get(e.value.id, []):
                                optional[v] = where
    return required, optional


def test_every_ctx_name_the_plugin_takes_outright_is_on_hermes_plugin_context():
    have = _plugin_context_names()
    required, optional = _ctx_uses()
    taken = set(required) - set(optional)
    assert {"register_hook", "register_platform", "register_skill", "register_cli_command", "register_command"} <= taken, \
        f"the scan missed registrations the plugin makes: {sorted(taken)}"
    missing = sorted(n for n in taken if n not in have)
    assert not missing, f"ctx names the plugin calls that PluginContext no longer has: {missing}"


def test_the_ctx_names_read_with_a_fallback_are_listed_and_never_fail():
    have = _plugin_context_names()
    _, optional = _ctx_uses()
    assert {"register_redaction_patterns", "register_session_env", "current_cron_execution"} <= set(optional), sorted(optional)
    for name, where in sorted(optional.items()):
        if name not in have:
            warnings.warn(f"optional ctx name not on this Hermes ({where}): {name}", stacklevel=1)


def _valid_hooks() -> set[str]:
    tree = _parse(HERMES / "hermes_cli" / "plugins.py")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Name) and target.id == "VALID_HOOKS" and isinstance(node.value, ast.Set):
                return {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
    pytest.fail("VALID_HOOKS is no longer a set literal in hermes_cli/plugins.py: update this contract test")


def test_every_hook_the_plugin_registers_is_one_hermes_fires():
    valid = _valid_hooks()
    assert "pre_tool_call" in valid
    registered: dict[str, list[str]] = {}
    for path in _plugin_files():
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "register_hook" \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "ctx" and node.args:
                first = node.args[0]
                assert isinstance(first, ast.Constant), f"{path.name}:{node.lineno}: a hook named by a variable cannot be checked"
                registered.setdefault(first.value, []).append(f"{path.name}:{node.lineno}")
    assert len(registered) >= 5, registered
    unknown = {h: w for h, w in registered.items() if h not in valid and h not in _version_gated()}
    assert not unknown, f"hooks the plugin registers that Hermes does not know: {unknown}"


def _version_gated() -> set[str]:
    """Hooks registered only on a Hermes that fires them: `if session_facts.offers_review_hook(): ctx.register_hook(...)`."""
    tree = _parse(PLUGIN / "__init__.py")
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "offers_review_hook" in ast.unparse(node.test):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and getattr(sub.func, "attr", "") == "register_hook" and sub.args:
                    out.add(sub.args[0].value)
    return out


def test_a_version_gated_hook_is_gated_on_a_version_that_fires_it():
    assert _version_gated() == {"pre_background_review"}


def test_the_keywords_the_plugin_passes_to_ctx_registrations_are_ones_hermes_takes():
    """`ctx.register_platform(name=..., ...)`, `register_cli_command`, `register_command`, `register_skill`: a keyword
    Hermes dropped would be a TypeError at load (a method taking **kwargs accepts any)."""
    sigs: dict[str, tuple[list[str], bool]] = {}
    for path in (HERMES / "hermes_cli").glob("plugins_*.py"):
        for node in ast.walk(_parse(path)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("register_"):
                a = node.args
                params = [x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)]
                sigs.setdefault(node.name, (params, a.kwarg is not None))
    checked = 0
    problems = []
    for path in _plugin_files():
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "ctx" \
                    and node.func.attr in ("register_platform", "register_cli_command", "register_command", "register_skill"):
                assert node.func.attr in sigs, f"hermes_cli no longer defines {node.func.attr}"
                params, takes_any = sigs[node.func.attr]
                checked += 1
                bad = [k.arg for k in node.keywords if k.arg and k.arg not in params and not takes_any]
                if bad:
                    problems.append(f"{path.name}:{node.lineno} {node.func.attr}: {bad}")
                if len(node.args) > len(params) - 1:      # `self` is the first parameter
                    problems.append(f"{path.name}:{node.lineno} {node.func.attr}: too many positional arguments")
    assert checked >= 4, "the scan found too few registrations"
    assert not problems, "\n".join(problems)


# ── tool names the desktop guard's marked-session rules (F8) name ────────────────────────────────

def _tools_text() -> str:
    return "\n".join(p.read_text(errors="replace") for p in sorted((HERMES / "tools").glob("*.py")))


def _desktop_guard():
    spec = importlib.util.spec_from_file_location("emporia_desktop_guard_names", PLUGIN / "desktop_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_tools_a_marked_session_is_asked_about_or_refused_are_ones_hermes_registers():
    """`memory` and `skill_manage` (registry names), the kanban create tools (the `_TOOLS` table), `message_agent` (its
    tool-name constant), `discord` and `discord_admin` (the `_ACTIONS` table). `send_message` is NOT an agent tool on this
    Hermes (gateway/outbound/send.py says so): it stays in the guard only for a Hermes that registers it."""
    text = _tools_text()
    for name in ("memory", "skill_manage"):
        assert re.search(rf'name="{name}"', text), f"Hermes no longer registers a `{name}` tool"
    assert re.search(r'MESSAGE_AGENT_TOOL_NAME\s*=\s*"message_agent"', text)
    assert re.search(r'\("discord",\s*_CORE_ACTIONS', text) and re.search(r'\("discord_admin",\s*_ADMIN_ACTIONS', text)
    for name in ("kanban_create", "kanban_link", "kanban_unblock", "kanban_schedule"):
        assert re.search(rf'\("{name}",\s*\w+,\s*\w+,', text), f"Hermes no longer registers `{name}`"
    send = (HERMES / "gateway" / "outbound" / "send.py").read_text(errors="replace")
    assert "intentionally NOT registered as an agent-callable model tool" in send, \
        "send_message may now be an agent tool: confirm its name and arguments, then pin them here"


def test_the_third_party_sinks_are_tools_hermes_registers_under_those_names_and_arguments():
    """`image_generate` (tools/image_generation_tool.py: `prompt`, and per backend `image_url`, `reference_image_urls`) hands
    its prompt to an image service; `kanban_comment` (tools/kanban_tools_schemas.py: `task_id`, `body`) writes where the
    next worker and the board's people read. `mixture_of_agents` is NOT a tool on Hermes 1.0 (a panel of models is a model
    choice there, `moa:<preset>`): the name stays in the guard for a Hermes that registers it."""
    dg = _desktop_guard()
    assert {"image_generate", "mixture_of_agents"} <= set(dg.SERVICE_TOOLS) and "kanban_comment" in dg.ASK_TOOLS
    image = (HERMES / "tools" / "image_generation_tool.py").read_text(errors="replace")
    assert re.search(r'name="image_generate"', image), "Hermes no longer registers `image_generate`"
    for arg in ("prompt", "image_url", "reference_image_urls"):
        assert re.search(rf'"{arg}"', image), f"image_generate no longer names `{arg}`"
    text = _tools_text()
    assert re.search(r'\("kanban_comment",\s*\w+,\s*\w+,', text), "Hermes no longer registers `kanban_comment`"
    schema = re.search(r'KANBAN_COMMENT_SCHEMA = _schema\((.*?)\n\)', text, re.S)
    assert schema and '"task_id"' in schema.group(1) and '"body"' in schema.group(1)
    assert not re.search(r'name="mixture_of_agents"|"name":\s*"mixture_of_agents"', text), \
        "mixture_of_agents is a tool again: confirm its argument names, then pin them here"


#: Hermes 1.0.4's other tools that carry free text, each with the arguments its schema names (file: the schema's).
#: To whoever reads the board (asked): the kanban tools. To another service (read for a leak): speech, vision, X search.
BOARD_TEXT = {"kanban_complete": ("summary", "metadata", "result", "created_cards", "artifacts"),
              "kanban_block": ("reason", "kind"),
              "kanban_request_review": ("summary", "reviewer", "metadata", "artifacts"),
              "kanban_request_changes": ("reason",),
              "kanban_heartbeat": ("note",),
              "kanban_attach": ("filename", "content_base64", "content_type"),
              "kanban_attach_url": ("url", "filename", "content_type")}
SERVICE_TEXT = {"text_to_speech": ("tools/tts_tool.py", ("text", "output_path", "instructions", "voice_id", "find_voices")),
                "vision_analyze": ("tools/vision_tools.py", ("image_url", "question", "region")),
                "video_analyze": ("tools/vision_tools.py", ("video_url", "question")),
                "video_generate": ("tools/video_generation_tool.py", ("prompt", "duration", "aspect_ratio", "resolution")),
                "drive_preview": ("tools/drive_preview_tool.py", ("action", "ref", "selector", "text", "submit", "key",
                                                                  "allow_shortcut", "amount", "to", "max", "full")),
                "desktop_preview": ("tools/preview_tool.py", ("action", "url", "label", "start", "count")),
                "x_search": ("plugins/web/xai/x_search.py", ("query", "allowed_x_handles", "excluded_x_handles", "from_date",
                                                              "to_date"))}


@pytest.mark.parametrize("name", sorted(BOARD_TEXT))
def test_the_boards_free_text_tools_are_registered_under_those_names_and_arguments(name):
    """tools/kanban_tools_schemas.py (the schemas) and tools/kanban_tools.py (`_TOOLS`): a marked session is asked."""
    dg = _desktop_guard()
    assert name in dg.ASK_TOOLS and name not in dg.SERVICE_TOOLS
    text = _tools_text()
    assert re.search(rf'\("{name}",\s*\w+,\s*\w+,', text), f"Hermes no longer registers `{name}`"
    schema = re.search(rf'_SCHEMA = _schema\(\s*"{name}",(.*?)\n\)', text, re.S)
    assert schema, f"no schema of `{name}`"
    for arg in BOARD_TEXT[name]:
        assert f'"{arg}"' in schema.group(1), f"{name} no longer names `{arg}`"
    declared = set(re.findall(r'^        "(\w+)": ', schema.group(1), re.M)) - {"task_id"}
    assert declared == set(BOARD_TEXT[name]), f"{name}'s arguments changed: read the new one ({sorted(declared)})"


def test_an_attachment_by_address_is_also_read_for_a_leak():
    dg = _desktop_guard()
    assert set(dg.ASK_OUT_TOOLS) == {"kanban_attach_url"} and dg.ASK_OUT_TOOLS <= dg.ASK_TOOLS
    text = _tools_text()
    handler = re.search(r'def _handle_attach_url\(.*?\n\n\n', text, re.S).group(0)
    assert "_download_url_with_cap(url" in handler, "kanban_attach_url no longer fetches its address"


@pytest.mark.parametrize("name", sorted(SERVICE_TEXT))
def test_the_other_service_tools_are_registered_under_those_names_and_arguments(name):
    """`text_to_speech` hands its text to a speech service, `vision_analyze` an image address and a question to a model,
    `x_search` a query to xAI: every text argument leaves the machine, as with `image_generate`."""
    dg = _desktop_guard()
    assert name in dg.SERVICE_TOOLS and name not in dg.ASK_TOOLS
    path, args = SERVICE_TEXT[name]
    src = (HERMES / path).read_text(errors="replace")
    assert re.search(rf'"name":\s*"{name}"', src), f"Hermes no longer names a `{name}` tool in {path}"
    for arg in args:
        assert f'"{arg}"' in src, f"{name} no longer names `{arg}`"
    where = src + (HERMES / "plugins" / "web" / "xai" / "__init__.py").read_text(errors="replace")
    assert re.search(rf'name="{name}"', where), f"Hermes no longer registers `{name}`"


def test_every_kanban_tool_hermes_registers_is_one_the_guard_has_read():
    """A new or renamed kanban tool lands here: decide whether it is a read, asked, or refused."""
    dg = _desktop_guard()
    registered = set(re.findall(r'\("(kanban_\w+)",\s*\w+,\s*\w+,', _tools_text()))
    reads = {"kanban_show", "kanban_list", "kanban_attachments"}
    asked = {n for n in registered if n in dg.ASK_TOOLS}
    refused = {n for n in registered if dg.BOARD_WRITE.match(n)}
    assert asked == set(BOARD_TEXT) | {"kanban_comment"}
    assert registered == reads | asked | refused, sorted(registered - reads - asked - refused)
    assert not (asked & refused)


def test_the_guards_lists_hold_exactly_those_names_and_no_unregistered_kanban_ones():
    dg = _desktop_guard()
    assert {"memory", "skill_manage", "message_agent", "discord", "discord_admin"} <= dg.ASK_TOOLS
    text = _tools_text()
    registered = set(re.findall(r'\("(kanban_\w+)",\s*\w+,\s*\w+,', text))
    assert registered >= {"kanban_create", "kanban_link", "kanban_unblock", "kanban_schedule"}
    refused = {n for n in registered if dg.BOARD_WRITE.match(n)}
    assert refused == {"kanban_create", "kanban_link", "kanban_unblock", "kanban_schedule"}, \
        f"a kanban tool was added or renamed: decide whether a marked session may call it ({sorted(registered)})"


def test_the_connection_tools_a_marked_session_is_refused_are_registered_and_their_read_actions_are_the_ones_we_allow():
    """Hermes 1.0's `manage_connections` and `manage_catalog` (tools/connectors/) install and turn on plugins and skills
    and disable or remove MCP servers behind an approval card. Absent on Hermes 0.23 (the guard then never matches); the
    scan skips on a source without the folder. A new action must be read here and either refused or named as a read."""
    folder = HERMES / "tools" / "connectors"
    if not folder.is_dir():
        pytest.skip("this Hermes source has no tools/connectors")
    text = "\n".join(p.read_text(errors="replace") for p in sorted(folder.glob("*.py")))
    dg = _desktop_guard()
    for name in dg.CONNECTION_TOOLS:
        assert re.search(rf'name="{name}"', text), f"Hermes no longer registers `{name}`"
    for name in re.findall(r'registry\.register\(\s*name="(\w+)"', text):
        assert name in dg.CONNECTION_TOOLS, f"a new tool in tools/connectors: decide whether a marked session may call it ({name})"
    actions = re.search(r'ACTIONS = \(("search"[^)]*)\)', text)
    if actions:
        assert set(re.findall(r'"(\w+)"', actions.group(1))) <= {"search", "install"}, "manage_catalog has a new action"
    assert dg.CONNECTION_TOOLS["manage_catalog"] == {"search"} and "status" in dg.CONNECTION_TOOLS["manage_connections"]
