"""The built-in spending limits, in cents: one place that setup, the wallet, doctor and the signer views read.

An agent with no limit in its settings gets these; setup writes them into a new agent's settings. The per-payment cap
and the approval threshold are defined and parsed only here: the wallet (`agent_wallet`), doctor, `emporia wallet`,
access and the signer views all read the settings through these functions. An unreadable value raises ValueError
(the wallet refuses on it; a view that must go on catches it)."""

DEFAULT_MAX_PAYMENT_CENTS = 1_000        # $10 for one payment
DEFAULT_MAX_DAILY_CENTS = 2_500          # $25 in any 24 hours
SUGGESTED_APPROVAL_CENTS = 500           # what setup picks for "ask me above" and what doctor and the menus suggest

MAX_PAYMENT_SETTING = "EMPORIA_X402_MAX_PAYMENT_CENTS"
MAX_DAILY_SETTING = "EMPORIA_X402_MAX_DAILY_CENTS"
APPROVAL_SETTING = "EMPORIA_PAYMENT_APPROVAL_CENTS"


def cents(raw: object) -> int | None:
    """A setting's whole cents; None when it is unset or empty. ValueError when it is not a whole number."""
    text = str(raw or "").strip()
    return int(text) if text else None


def max_payment(env) -> int:
    """The per-payment cap: `env` is anything with `.get(name)` (a .env dict, os.environ)."""
    value = cents(env.get(MAX_PAYMENT_SETTING))
    return DEFAULT_MAX_PAYMENT_CENTS if value is None else value


def max_daily(env) -> int:
    """The daily cap."""
    value = cents(env.get(MAX_DAILY_SETTING))
    return DEFAULT_MAX_DAILY_CENTS if value is None else value


def approval_threshold(env) -> int | None:
    """The approval threshold: None = the person set none; 0 = every payment asks."""
    return cents(env.get(APPROVAL_SETTING))


def readable(env) -> bool:
    """Whether every limit in `env` is a whole number (a view says "unreadable" when not, and goes on)."""
    try:
        max_payment(env), max_daily(env), approval_threshold(env)
    except ValueError:
        return False
    return True


def approval_or_suggested(env) -> int:
    """What a prompt offers for "ask me above": the person's threshold, else the one setup suggests."""
    value = approval_threshold(env)
    return SUGGESTED_APPROVAL_CENTS if value is None else value
