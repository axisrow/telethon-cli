class CLIError(Exception):
    """Raised for recoverable CLI errors."""


class UncertainOutcomeError(CLIError):
    """A write was sent but Telegram did not confirm it; retrying may duplicate it."""
