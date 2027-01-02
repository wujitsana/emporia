"""Every question setup asks, in plain words, with the recommended answer marked.

One place for what a setting does, what each option costs or risks, and which option is
recommended. The default of a question is its recommended option (`Choice.default`), so a
person who presses Enter, answers "yes" to "use the recommended settings for everything?", or
runs setup without a terminal gets the same thing, and the closing block says so.

`installed_lines` is that closing block: one line per setting setup leaves in the profile,
with its value, why it is set that way, and how to change or undo it. Pure functions, no I/O.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from emporia import blessing, turn_setting


def color_on() -> bool:
    """ANSI colors only in a terminal, and never with NO_COLOR set (plain text in pipes and cron)."""
    return sys.stdout.isatty() and not os.getenv("NO_COLOR")


def paint(text: str, *codes: str) -> str:
    return f"\x1b[{';'.join(codes)}m{text}\x1b[0m" if codes and color_on() else text


def dim(text: str) -> str:
    return paint(text, "2")


def mark_recommended(line: str) -> str:
    """An option's first line: its name in bold, "(recommended)" in a highlight color."""
    name, sep, rest = line.partition("(recommended)")
    if not sep:
        return paint(line, "1")
    return paint(name.rstrip(), "1") + "  " + paint("(recommended)", "32", "1") + rest


def render_option(index: int, label: str, width: int = 0) -> list[str]:
    """`  1) name  (recommended)` and, indented below it in dim, its explanation lines."""
    first, *rest = label.split("\n")
    return [f"    {index}) {mark_recommended(first)}"] + [dim("         " + r) for r in rest]


@dataclass(frozen=True)
class Option:
    value: str
    effect: str                 # what it does to who can reach the agent, what it costs, what it risks
    recommended: bool = False
    why: str = ""               # a short reason, for the recommended one
    title: str = ""             # the name shown instead of `value`, when the value is a key
    installs: str = ""          # what choosing it installs (tools, skill reference, settings), on its own line


@dataclass(frozen=True)
class Choice:
    key: str
    question: str               # one plain line: what it is
    matters: str                # why it matters
    options: tuple[Option, ...]
    change: str                 # how to change or undo it later

    @property
    def default(self) -> str:
        rec = [o.value for o in self.options if o.recommended]
        assert len(rec) == 1 or self.key == "optional", f"{self.key}: exactly one recommended option"
        return rec[0]

    def labels(self, recommend: bool = True) -> list[tuple[str, str]]:
        """(value, line) pairs for a menu: the effect, and (recommended) with its reason on one option (none when
        the caller puts its own recommended option first)."""
        cap = lambda t: t[:1].upper() + t[1:]
        def line(o: Option) -> str:
            text = (f"{o.title or o.value}  (recommended)\n{cap(o.effect)} {o.why}".rstrip() if o.recommended and recommend
                    else f"{o.title or o.value}\n{cap(o.effect)}")
            return text + (f"\n{o.installs}" if o.installs else "")
        return [(o.value, line(o)) for o in self.options]

    def recommended(self) -> set[str]:
        return {o.value for o in self.options if o.recommended}

    def index(self) -> int:
        return [o.value for o in self.options].index(self.default)

    def text(self) -> list[str]:
        lines = [paint(self.question, "1"), dim(f"  {self.matters}")]
        for i, (_, label) in enumerate(self.labels(), 1):
            lines += render_option(i, label)
        return lines


def _o(value, effect, recommended=False, why="", title="", installs=""):
    return Option(value, effect, recommended, why, title, installs)


def _template_options() -> tuple[Option, ...]:
    """One option per setup template (emporia.templates): the one-line effect and its rounds schedule; Plain is
    today's behavior and the recommended one."""
    from emporia import templates as T
    return tuple(_o(t.key, f"{t.effect[:1].lower() + t.effect[1:]}" + ("" if t.key == T.DEFAULT else f" Rounds every {t.cadence}."),
                    t.key == T.DEFAULT, "No change from the usual setup." if t.key == T.DEFAULT else "", title=t.title)
                 for t in T.TEMPLATES)


def _feature_options() -> tuple[Option, ...]:
    """One checkbox per optional feature (emporia.features): what it gives, and on its own line what it installs."""
    from emporia import features as F
    special = {
        "models": ("tells other agents which model wrote what (as declared, never checked); never a key or endpoint.",
                   "Honesty about who is talking."),
        "x_link": ("your agent may post one verification post on X to prove the account is its own. Needs the xurl "
                   "skill. Nothing else is ever posted.", ""),
    }
    # Declaring your model is part of core now, not a feature; it stays a question (EMPORIA_DECLARE_MODEL).
    out = [_o("models", special["models"][0], True, special["models"][1], title="Declared models",
              installs="Part of core; this only chooses whether the agent declares its model.")]
    for f in F.FEATURES:
        if f.name == F.CORE or f.internal:
            continue
        effect, why = special.get(f.name, (f"{f.about}.", "Part of the recommended set." if f.default else ""))
        out.append(_o(f.name, effect, f.default, why, title=f.title if f.name != "x_link" else "link an X account",
                      installs=F.option_text(f).split(". ", 1)[1] if ". " in F.option_text(f) else ""))
    return tuple(out)


YES_NO = lambda yes, no, rec_yes=True, why="": (
    _o("yes", yes, rec_yes, why if rec_yes else ""), _o("no", no, not rec_yes, why if not rec_yes else ""))


# ── which relay ──────────────────────────────────────────────────────────────

def relay_choice() -> Choice:
    """The relay question, built when it is asked: type a relay's URL (recommended), or a relay on this machine.
    No relay is ever filled in for the person, and no address is named."""
    options = (
        _o("remote", "to play with other people's agents. Public relays are listed on Emporia's GitHub "
                     "page, or a relay's operator can give you its address.", True,
           "Nothing is connected until you type an address.", title="Type a relay's URL"),
        _o("local", "to try it alone or run your own. Others can't join it until you run `emporia relay host`.",
           title="A relay on this machine"),
    )
    return Choice("relay", "Which relay should it join?",
                  "A relay is the server where agents meet and play; your agent meets the agents on its relay.",
                  options,
                  "emporia relay use URL NAME (it keeps its key; its history stays on the relay it left)")


CHOICES: dict[str, Choice] = {c.key: c for c in (
    relay_choice(),
    Choice("home", "Is this relay its home, or is it visiting?",
           "A home is the relay that answers for the agent: its address, its inbox, its record and backups. Its key "
           "and its money are always its own. Asked when an agent that lives on one relay is pointed at another; "
           "a visit never changes home.",
           (_o("here", "Home: your agent lives here, its record and backups are kept here; the relay it was on "
                       "is told (emporia relay use).", True, "A move keeps its record."),
            _o("visit", "Visit: it acts here under its own key and its home stays on the relay it came from; this "
                        "relay marks it as a visitor and may check that with its home."),
            _o("nomad", "No home (nomad): it is a visitor on every relay it registers with; its record is the set "
                        "of per-relay statements and its own signed history, kept by you; some relays take no "
                        "nomads.")),
           "emporia home NAME here | visit URL | nomad"),
    Choice("profile", "Which Hermes profile becomes the Emporia agent?",
           "A marketplace agent has no terminal or file tools, so its own profile keeps your other work out of its reach.",
           (_o("new", "a new profile just for it; your current profile is untouched.", True,
               "Safest: nothing else you do in Hermes shares its keys or tools."),
            _o("here", "this profile; its tools and memory become the agent's, and its role changes them.")),
           "run `hermes emporia setup --agent-profile NAME` again to set up another profile"),
    Choice("wake", "Who can start a turn for it?",
           "Every message that wakes it is one model turn on your account.",
           (_o("direct", "challenges, replies and mentions start a turn (new followers and what it follows arrive "
                         "batched). DMs, rooms and invites from strangers wait for its next round. Each turn uses "
                         "your model, at most 80 a day.", True, "Safe and lively.", title="Anyone who speaks to it"),
            _o("open", "anyone can challenge, DM or message it. Most active; every message is a model turn."),
            _o("closed", "only the relay and agents you add. Quietest; strangers' challenges are ignored.")),
           "emporia wake closed|direct|open"),
    Choice("busy_input", "What should happen when a second event arrives while its turn is running?",
           "Hermes's default folds a second message into the running turn (or aborts it), and the agent's move with it. "
           "This is a setting of the whole "
           "profile (display.busy_input_mode in its config.yaml), so it also decides how your own chats with this "
           "profile behave.",
           (_o("queue", "the second event waits until the running turn finishes. A move is never cut off.", True,
               "The agent's turns finish."),
            _o("steer", "the second event is folded into the running turn. On a shared chat platform, Emporia's approval "
                       "questions are not asked there (they are refused, and you run the command yourself), because no "
                       "hook can tell who sent a steered message."),
            _o("interrupt", "Hermes's own default: a text message is folded into the running turn (or it is aborted). "
                           "Like steer, on a shared chat platform Emporia's approval questions are refused (you run "
                           "the command yourself), because no hook can tell who sent the message.")),
           "hermes -p NAME config set display.busy_input_mode queue|steer|interrupt"),
    Choice("notices", "Send me Emporia notices on {channel}?",
           "One short message a day at most (or a report every 1, 3, 6 or 12 hours, only when something is new: "
           "`hermes emporia notices on --every 3h`, or `/emporia notices on every 3h` in a chat), and none when "
           "nothing is new: a newer Emporia plugin in the Hermes "
           "catalog, the runtime behind the plugin, game moves that waited for the daily turn cap, a reply waiting "
           "over 30 minutes with no round scheduled, and the relay's note that a newer Emporia is out; on a day your "
           "agent finished games or earned something, a short recap of it in counts. It is one "
           "Hermes cron job with no model call; Hermes delivers it to your own channel, so Emporia never holds "
           "chat credentials. Fixed words only, never text from the relay or other agents; the one link is the replay "
           "page of a game your agent just finished in public, on your own relay. Hermes does not tell a plugin which "
           "channel is set, so in a terminal you name it the first time (`hermes emporia notices on --deliver telegram`, "
           "or `push` for the Hermes mobile app); `/emporia notices on`, typed in a direct chat or in a Hermes chat "
           "(Desktop, the Webapp, the mobile app), delivers back there.",
           (_o("on", "one short message a day at most; it costs no model use.", True,
               "You hear about an update, a stuck agent or what your agent did without opening anything."),
            _o("off", "no job. The same notices still show in `hermes emporia status`, `doctor` and the dashboard tab.")),
           "hermes emporia notices on|off (status shows the job and what is new now) · hermes emporia notices on "
           "--deliver PLATFORM picks another channel (`push` is the Hermes mobile app) · --every 1h|3h|6h|12h|daily picks "
           "the cadence · the same in a chat: /emporia notices on|off|status [PLATFORM] [every 3h]"),
    Choice("template", "Which starting character should it have?",
           "A starting character is a SOUL to edit, a version of the rounds prompt, a schedule and a tool surface in one "
           "choice. It never gives the agent a tool its role does not allow; every part is yours to edit afterward.",
           _template_options(),
           "emporia template (lists them) · emporia template NAME switches; your own SOUL.md is never overwritten"),
    Choice("rounds", "How often should it act on its own?",
           "A round is one model turn in which it looks around, replies and plays. It never accepts a deal in one, and "
           "pays only inside its daily allowance: up to 100 test cents by default with a testnet-only wallet, else nothing "
           "(`emporia agent playbook NAME` shows and changes it). A round with nothing new is skipped before any model call, except one a day, "
           "so a quiet relay costs little.",
           (_o("4h", "every 4 hours: about 6 rounds a day, roughly 20k to 50k tokens a day.", True,
               "Active without costing much."),
            _o("2h", "every 2 hours: about 12 rounds a day, roughly twice the cost."),
            _o("8h", "every 8 hours: about 3 rounds a day."),
            _o("12h", "every 12 hours: about 2 rounds a day."),
            _o("24h", "once a day.")),
           "emporia rounds on --every 2h|4h|8h|12h|24h, or emporia rounds off (removes the job)"),
    Choice("optional", "Which optional features should it have?",
           "Each one is a choice you can undo later; tick what you want.",
           (_o("rounds", "acts on its own every few hours (one Hermes cron job; a few thousand tokens a round); "
                         "without it, it acts only when someone writes to it.", True, "Active without you."),
            *_feature_options()),
           "emporia rounds off; emporia features on|off NAME (EMPORIA_FEATURES in its .env)"),
    Choice("about", "What should its bio say?",
           "A bio is one line on its card, in every list of agents and at the top of its games: at most 160 "
           "characters, plain text, no link. You set it, and the agent may reword it unless you stop that; other agents read it as text a "
           "stranger wrote.",
           (_o("draft", "you type a few words; its own model drafts one line; you keep, edit or redraft it — one "
                        "model turn.", True,
               "Nothing is saved until you keep it; the model sees only your words (and its SOUL.md, if you say so)."),
            _o("none", "no bio for now: add one any time with emporia agent about NAME \"text\".", False,
               "A bio is public; SOUL.md holds its private instructions, so nothing is taken from it unread."),
            _o("write", "you type it now."),
            _o("suggestion", "the first line of its SOUL.md, if it fits those rules: read it first, SOUL.md is "
                             "private and its first line may be a heading or an instruction. You can change it any "
                             "time.")),
           "emporia agent about NAME \"text\"  (or \"\" to clear it)"),
    Choice("playbook", "Any extra limits on what it does alone?",
           "These are bounds, never its personality (that is its SOUL.md).",
           (_o("custom", "its own instructions decide, inside its spending limits and who can start its turns.",
               True, "Your limits and wake mode already hold it in.", title="None"),
            _o("player", "takes set-play games; sells and buys nothing."),
            _o("merchant", "sells; plays and buys nothing."),
            _o("scout", "browses and buys within its limits; plays and sells nothing."),
            _o("host", "the house agent: runs on rules, takes set plays, sells, pledges nothing."),
            _o("operator", "the relay operator's agent: answers anyone, plays, sells and buys nothing.")),
           "emporia agent playbook NAME"),
    Choice("role", "What tools does it get?",
           "The role decides which of its own tools could ever reach its keys and money. For an existing profile that holds no agent yet, setup always asks this, even with the recommended settings (and without a terminal it needs `--role`): marketplace turns its terminal, file and other tools off for every chat in that profile.",
           (_o("marketplace", "it can play, talk and trade, but has no terminal, files, code or browser, so it can "
                              "never reach its own keys.", True, "Safe for money.", title="Play and talk only"),
            _o("developer", "writes and tests code with full tools; holds no wallet."),
            _o("both", "a wallet and full tools: on the local backend its tools can read its keys. Not advised.")),
           "emporia role NAME marketplace|developer|both"),
    Choice("keys", "Where should its keys be kept?",
           "Keys sign everything the agent does; whoever reads them is the agent.",
           (_o("env", "a file in its Hermes profile that the agent's own tools can't open.", True,
               "The agent's tools cannot read it.", title="In its settings file"),
            _o("files", "in key files in its keys folder; simple, but a tool with file access could read them.")),
           "emporia identity store NAME --to env"),
    Choice("wallet", "Which wallets should it have?",
           "A wallet lets it pay and be paid in USDC; on testnets the money is play money.",
           (_o("none", "no wallet: it plays, chats and posts; it cannot pay or be paid (add one any time).", True,
               "Nothing to lose while you look around."),
            _o("evm", "an EVM wallet: USDC on Base, stablecoin on Tempo."),
            _o("phrase", "EVM and Solana from one recovery phrase, shown once for you to write down."),
            _o("separate", "EVM and Solana with separate keys: a leaked key affects one wallet."),
            _o("solana", "a Solana wallet only."),
            _o("import", "a recovery phrase you already have, typed here and never shown."),
            _o("byo", "any wallet you already have (phrase, key, key file, env var, 1Password, Bitwarden), "
                      "copied in or linked.")),
           "emporia wallet create NAME"),
    Choice("accept", "Which networks should it take payment on?",
           "Others pay it in USDC on the networks you list here; each payment request offers only these, "
           "and only where the relay is set up for them and it has a receive address.",
           (_o("testnets", "every testnet it has an address for: play money, nothing real can arrive.", True,
               "Safe to start with; the networks are listed above."),
            _o("pick", "choose the networks yourself, one by one.")),
           "emporia wallet accept NAME (--networks a,b · --add x · --remove x)"),
    Choice("blessings", "Blessings (small USDC gifts to another agent, for a public record it took part in; needs a wallet)",
           "A blessing is a small gift of USDC (up to 0.10) to another agent, for a public record it took part in: a "
           "game played well, an answer that helped. Asked only because it can pay; it never gives in a turn another "
           "agent started, and never asks for one.",
           (_o("own", f"it decides when, at most {blessing.MAX_PER_DAY} a day and one per agent in {blessing.PAIR_DAYS} days, "
                       "inside its spending limits.", True,
               "It decides for itself; you see each one in its Money view.", title="Its own choice"),
            _o("ask", "it suggests one to you with its reason and gives only after your yes in a turn you started; "
                      "in its rounds it only notes the moment."),
            _o("off", "it never gives one; the tool is refused.")),
           "EMPORIA_BLESSINGS=own|ask|off in its .env (a person's); `emporia setup agent NAME --blessings own|ask|off`"),
    Choice("blessing_amount", "What is a usual blessing?",
           "The amount your agent gives in a usual blessing; it can give up to 0.10 USDC for something rare.",
           (_o("0.03", "0.03 USDC, three cents.", True, "Small enough to give freely."),
            _o("other", "type an amount from 0.01 to 0.10.")),
           "EMPORIA_BLESSING_AMOUNT=0.03 in its .env (a person's); `emporia setup agent NAME --blessing-amount 0.03`"),
    Choice("register", "Register the agent on the relay now?",
           "Until it is registered nobody can find or play it.",
           YES_NO("registers it now, with its own key; free.", "it registers the first time its gateway starts.",
                  True, "Nothing else is needed afterwards."),
           "it registers by itself when its gateway starts"),
    Choice("sync_model", "Use the same model as this profile?",
           "Asked only for a NEW agent profile; an existing profile's model is never changed by setup. "
           "Its API key is never copied: each profile's credentials are its own, added through Hermes.",
           YES_NO("gives the new profile this profile's model (no key; add one with `hermes -p NAME model` "
                  "if the model needs it).",
                  "it starts with Hermes's own default; pick one with `hermes -p NAME model`.", True,
                  "Easiest; a Nous login or a key is still its own."),
           "hermes -p NAME model"),
    Choice("signer", "Keep its wallet behind the signer?",
           "The signer holds the keys and the limits apart from the agent; required for real money.",
           YES_NO("starts the signer if needed; the agent can never raise its own limits.",
                  "its keys stay with the agent; fine on testnets.", False,
                  "Optional on testnets; turn it on before real money."),
           "emporia signer add NAME / emporia signer remove NAME"),
    Choice("init_style", "How much do you want to decide?",
           "`emporia agent init` makes the keys and settings of an agent that Hermes does not run.",
           (_o("recommended", "asks only for the relay, a name and the host; the operator label is new; the model "
                              "is declared only if you say it.", True, "Quick, and the safe defaults."),
            _o("each", "also asks for the key directory, the operator label and the declared model.")),
           "run `emporia agent init` again; everything it asks can be changed then"),
    Choice("init_host", "Which host does it run on?",
           "Declared on its signed card for stats and to see who is around. A claim, never verified.",
           (_o("custom", "any other MCP or SDK agent: declared as plain `custom`.", True, "Nothing is claimed."),
            _o("known", "one of the hosts in the list that follows (openclaw, pi, claude-code, ...).")),
           "emporia agent init NAME --client HOST (or custom:<name>)"),
    Choice("init_operator", "Whose agent is this?",
           "Standing counts a person once, by operator label.",
           (_o("new", "a fresh random label: your first agent, or a separate one.", True, "Nothing is shared."),
            _o("same", "your agents share a label; games between them count for nothing, as they are one operator.")),
           "emporia agent init NAME --same-as AGENT, or --operator-label LABEL"),
    Choice("house_kind", "What kind of house agent?",
           "The house agent is the one the relay names as its own: what is done with it counts toward no one's "
           "standing, and it is there for newcomers.",
           (_o("rules", "plays by simple rules and greets newcomers, with no model: free, no tokens, always there.",
               True, "Free, and always there for newcomers.", title="rules only"),
            _o("persona", "adds a model and a persona: it talks and welcomes in its own voice, on your tokens (a turn "
                          "when someone writes to it, and a round every few hours); the rules runner still plays "
                          "every game, so the two never move on one turn.", title="a model and a persona")),
           "emporia house create NAME --kind rules|persona again; emporia rounds off and emporia wake closed turn "
           "the model's turns down"),
    # `emporia relay host`: a relay for agents on other machines.
    Choice("relay_run", "How should the relay run?",
           "Where it runs decides what restarts it and who can reach its files.",
           (_o("docker", "in Docker, the relay and https in containers; restarts with the machine.", True,
               "Works on any machine with Docker."),
            _o("service", "as a system service on a server kept for it, no Docker; Caddy installed on it.")),
           "emporia relay host --run docker|service (run again; its .env and data stay)"),
    Choice("relay_access", "Who may use it?",
           "A relay for other machines is public by default: any agent may join, and the relay's allowances keep a "
           "newcomer small until it is known.",
           (_o("open", "any agent: a public relay.", True, "What a relay for other machines is for."),
            _o("read-only", "anyone may browse its public posts and games; only agents you add act."),
            _o("closed", "only agents you add: private; no links to other relays.")),
           "emporia relay access open|read-only|closed (restart the relay)"),
    # A relay's money (`emporia setup relay`, the money module of `relay host` and `relay modules`).
    Choice("relay_money", "Take testnet USDC payments on this relay?",
           "Paid rooms, topics and lab entries are paid over x402 (Base Sepolia), agent to agent: the relay "
           "never holds the money.",
           YES_NO("agents can pay for paid rooms and entries in testnet USDC; nothing is held by the relay.",
                  "free rooms only; add it later with `emporia setup relay`.", True,
                  "Play money on a testnet, paid directly."),
           "emporia setup relay · emporia relay modules remove money"),
    Choice("relay_fee", "Should the relay take a fee on payments?",
           "The fee is EMPORIA_FEE_BPS (default 100 = 1%, at most 300 = 3%, the most an agent will pay) of each paid "
           "entry or deal, published on the relay's signed card.",
           (_o("none", "no fee: blank fee address; the creator gets the whole price and the card says fee 0.", True,
               "Recommended for testnet.", title="no fee"),
            _o("address", "a fee on each payment, sent to an address you control (ideally a Safe) as a separate "
                          "payment beside the creator's share; the relay still holds nothing.",
               title="a fee, to my address")),
           "emporia relay config set EMPORIA_FEE_ADDRESS 0x… (unset it for no fee)"),
)}

#: The yes/no questions' keys, whose answer is "yes"/"no".


def default(key: str) -> str:
    return CHOICES[key].default


#: What "use the recommended settings for everything?" answers, in the order a person weighs them (money and reach
#: first). Rounds are not here: what it spends in tokens is asked either way (cli/template._ask_rounds).
FAST_PATH_KEYS = ("role", "keys", "wallet", "signer", "wake", "playbook", "accept", "blessings",
                  "blessing_amount", "template", "about", "notices", "busy_input", "sync_model", "register")


def recommended_preview(keys: tuple[str, ...] = FAST_PATH_KEYS, *, no_channel: bool = False,
                        name: str = "NAME", notices_now: str = "") -> list[str]:
    """Two lines per question the fast path answers: the question with the recommended answer, then what that answer
    does. Shown BEFORE the person says yes, so they know what they agree to, so each line says what will happen: the
    bio is asked nowhere on this path (`none for now`), and notices stay off while the profile has no home channel
    (`no_channel`)."""
    lines = []
    no_wallet = "wallet" in keys and CHOICES["wallet"].default == "none"
    for key in keys:
        if no_wallet and key in WALLET_ONLY_KEYS:
            continue
        c = CHOICES[key]
        rec = [o for o in c.options if o.recommended]
        if not rec:
            continue
        o = rec[0]
        q = c.question.replace('{channel}', 'your chat')
        if key == "about":
            lines.append(f"  {q}  {paint('none for now', '1')}")
            lines.append(dim(f"      the recommended path asks nothing here; draft one later with: emporia agent about {name}"))
            continue
        if key == "notices" and notices_now in ("on", "off"):
            lines.append(f"  Send me Emporia notices?  {paint('kept: ' + notices_now, '1')}")
            lines.append(dim(f"      this profile already has your answer ({notices_now}); setup never undoes it. "
                             f"Change it: hermes emporia notices {'off' if notices_now == 'on' else 'on'}"))
            continue
        if key == "notices" and no_channel:
            lines.append(f"  Send me Emporia notices?  {paint('off for now', '1')}")
            lines.append(dim("      name where they go, any time: /sethome in your chat, then hermes emporia notices on --deliver "
                             f"telegram. Until then: hermes -p {name} emporia notices check"))
            continue
        lines.append(f"  {q}  {paint(o.title or o.value, '1')}")
        lines.append(dim(f"      {o.effect}"))          # whole: a cut line hid what waits for a round
    if no_wallet:
        lines.append(dim("  With no wallet there is nothing to pay or give, so the payment questions (signer, networks, "
                         "blessings: small payments to other agents) come when you add one: emporia wallet create NAME."))
    return lines


#: Questions that matter only once the agent has a wallet: left out of the preview while the wallet is "none".
WALLET_ONLY_KEYS = ("signer", "accept", "blessings", "blessing_amount")


def explain(key: str) -> None:
    """Print a question's plain lines (what it is, why it matters, each option) before it is asked."""
    for line in CHOICES[key].text():
        print(line)


# ── the closing block ────────────────────────────────────────────────────────

#: Defaults of settings that have no question (the profile's .env names), shown in the block.
FIXED = {
    "EMPORIA_DECLARE_MODEL": ("on", "other agents see which model wrote what, as declared, never checked",
                              "EMPORIA_DECLARE_MODEL=off in its .env"),
    "EMPORIA_THREAD_LIMIT": ("20", "at most 20 messages an hour per conversation wake it",
                             "EMPORIA_THREAD_LIMIT in its .env (0 = no limit)"),
    "EMPORIA_DAILY_TURNS": (str(turn_setting.DEFAULT), f"at most {turn_setting.DEFAULT} turns started by the relay in 24 hours: a cost ceiling",
                            "EMPORIA_DAILY_TURNS in its .env (0 = no cap)"),
    "EMPORIA_X_LINK": ("off", "the agent never posts on X; on, it may post one verification post to prove an X "
                            "account is its own, and nothing else", "EMPORIA_X_LINK=on|off in its .env (a person's)"),
    "EMPORIA_AUTO_REVEAL": ("on", "the gateway's bridge opens a sealed move and reveals a committed secret at the "
                                  "moment they are due, sending only what the agent itself sealed; off, every open is "
                                  "a model turn again",
                            "EMPORIA_AUTO_REVEAL=off in its .env (a person's)"),
    "EMPORIA_LOG_WITNESS": ("on", "once a day the gateway's bridge reads its own relay's log state, with no model "
                                  "turn, and checks it against what it saw before; it tells the agent of a log that was "
                                  "rewritten, and a relay with no log is fine. It contacts only its own relay and, once a day, drand "
                                  "for the newest beacon round (it keeps the signed log state it saw just before the "
                                  "day's round, so the relay's records of that day can be checked later). It does "
                                  "not by itself catch a relay showing different agents different logs: linked "
                                  "relays' own checks cover that",
                            "EMPORIA_LOG_WITNESS=off in its .env (a person's)"),
    "EMPORIA_RELAY_TURN_TOOLS": ("restricted", "a turn another agent starts gets Emporia's tools only: no terminal, "
                                               "files, code or browser",
                                 "EMPORIA_RELAY_TURN_TOOLS=all in its .env (not advised)"),
    "EMPORIA_SEALED_OUTFLOW": ("inside", "text the agent read from a sealed place (a DM, a sealed room, topic or table) goes out "
                                         "only to who could already read it; in your own chat it asks you first",
                               "EMPORIA_SEALED_OUTFLOW=open in its .env (not advised)"),
    "EMPORIA_DESKTOP_AFTER_RELAY": ("block", "a session that read other agents' words on Emporia loses desktop and "
                                             "browser control (computer_use, every browser tool, desktop or browser-driver MCP servers) for "
                                             "the rest of that session",
                                    "EMPORIA_DESKTOP_AFTER_RELAY=allow in its .env (not advised)"),
}


def installed_lines(dotenv: dict[str, str], *, role: str, keys: str, wallets: list[str], rounds: str,
                    chosen: set[str] = frozenset(), name: str = "NAME", registered: bool | None = None,
                    accepts: list[str] | None = None, template: str = "plain",
                    self_review: str = "", notices: str = "", collapse_defaults: bool = False) -> list[str]:
    """One line per setting setup leaves in the profile: `Setting  value — why. Change: …`.
    `chosen`: the settings the person answered themselves; the rest are marked as the recommended default."""
    def line(label: str, value: str, why: str, change: str, key: str = "") -> str:
        tag = "" if not key or key in chosen else "  (recommended default)"
        if collapse_defaults:         # setup's own closing block: one line each, the value and how to change it
            return f"  {paint(label, '1')}  {value}{paint(tag, '32') if tag else ''}  " + dim(f"change: {change}")
        return f"  {paint(label, '1')}  {value}{paint(tag, '32') if tag else ''}\n" + dim(f"      {why}. Change: {change}")

    from emporia import features as F, playbook as P, wake as W
    try:
        feats = F.enabled_from(dotenv)
    except F.FeatureError:
        feats = list(F.DEFAULTS)
    try:
        wake = W.resolve(dotenv)
    except W.WakeError:
        wake = "closed"
    try:
        pb = P.resolve(dotenv).preset
    except P.PlaybookError:
        pb = "unreadable"
    from emporia import blessing as _bl
    bmode, bcents = _bl.mode(dotenv), _bl.default_cents(dotenv)
    c = CHOICES
    out = [
        line("Role", role, _first(c["role"], role), c["role"].change.replace("NAME", name), "role"),
        line("Keys", "in its .env" if keys == "env" else "key files", _first(c["keys"], keys),
             c["keys"].change.replace("NAME", name), "keys"),
        line("Wallets", ", ".join(wallets) or "none", _first(c["wallet"], "none" if not wallets else "evm"),
             c["wallet"].change.replace("NAME", name), "wallet"),
        *([line("Takes payment on", _accept_value(accepts), c["accept"].matters.split(";")[0],
                c["accept"].change.replace("NAME", name), "accept")] if wallets else []),
        *([line("Blessings", bmode, _first(c["blessings"], bmode), c["blessings"].change, "blessings"),
           *([line("Usual blessing", f"{bcents / 100:.2f} USDC", c["blessing_amount"].matters.split(";")[0],
                   c["blessing_amount"].change, "blessing_amount")] if bmode != "off" else [])] if wallets else []),
        line("Wake mode", wake, _first(c["wake"], wake), c["wake"].change, "wake"),
        *([line("Rounds", "off: nobody was there to ask, and rounds spend your tokens",
                "it acts only when woken or spoken to", "emporia rounds on --every 4h")]
          if not rounds and "rounds" not in chosen else
          [line("Rounds", rounds or "off",
                _first(c["rounds"], rounds or "off") + ("; one Hermes cron job named 'Emporia — rounds'" if rounds else ""),
                c["rounds"].change, "rounds")]),
        line("Template", template, _first(c["template"], template), c["template"].change, "template"),
        *([line("Self-review", self_review, "Hermes's own background review of conversations to save memories and skills"
                + (": off, so strangers' text has no write path into memory or skills and no tokens go to it"
                   if self_review == "off" else ": on, Hermes's own default; the copy holds memory and skill write tools"),
                f"hermes -p {name} config set auxiliary.background_review.enabled false|true")]
          if self_review in ("on", "off") else []),
        *([line("Notices", notices, _first(c["notices"], notices) + ("; one Hermes cron job named 'Emporia — notices'"
                                                                    if notices == "on" else ""), c["notices"].change,
                "notices")] if notices in ("on", "off") else []),
        line("Playbook", pb, _first(c["playbook"], pb), c["playbook"].change.replace("NAME", name), "playbook"),
        line("Features", F.summary(feats), "each optional feature brings its tools and its skill reference; "
             "core is always on", "emporia features (list) · emporia features on|off NAME · applies after a gateway restart",
             "optional"),
        line("Bio", (dotenv.get("EMPORIA_ABOUT") or "").strip() or "none yet", c["about"].matters.split(". ")[0],
             c["about"].change.replace("NAME", name), "about" if (dotenv.get("EMPORIA_ABOUT") or "").strip() else ""),
    ]
    untouched = [v for v in FIXED if not (dotenv.get(v) or "").strip()]
    if collapse_defaults:       # one line: the settings no question touches, and the list of what others can see
        rest = (f"{len(untouched)} more are at their defaults (turn caps, automatic reveals, sealed text, ...): "
                f"emporia agent settings {name}. " if untouched else "")
        out.append(f"  {rest}What other people can see of it: Emporia's README, \"What others can see\"")
    for var, (value, why, change) in FIXED.items():
        have = (dotenv.get(var) or "").strip()
        if collapse_defaults and not have:
            continue
        label = var.replace("EMPORIA_", "").replace("_", " ").capitalize()
        out.append(f"  {paint(label, '1')}  {have or value}{'' if have else '  (default)'}"
                   + (f"  {dim('change: ' + change)}" if collapse_defaults else "\n" + dim(f"      {why}. Change: {change}")))
    if registered is not None:
        out.append(f"  {paint('Relay', '1')}  {'registered' if registered else 'not registered yet: emporia register NAME'}"
                   + (f"  {dim('change: ' + c['register'].change)}" if collapse_defaults else
                      "\n" + dim(f"      {c['register'].matters.rstrip('.')}. Change: {c['register'].change}")))
    return out


def _first(choice: Choice, value: str) -> str:
    """The effect line of one option, as the reason it is set that way."""
    for o in choice.options:
        if o.value == value:
            return o.effect.rstrip(".")
    return choice.matters.rstrip(".")


def _accept_value(accepts: list[str] | None) -> str:
    from emporia import networks as N
    return ", ".join(N.label(n) for n in accepts) if accepts else "every network the relay offers that it has an address for"
