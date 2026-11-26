"""The built-in spending limits, in cents: one place that setup, the wallet, doctor and the signer views read.

An agent with no limit in its settings gets these; setup writes them into a new agent's settings."""

DEFAULT_MAX_PAYMENT_CENTS = 1_000        # $10 for one payment
DEFAULT_MAX_DAILY_CENTS = 2_500          # $25 in any 24 hours
