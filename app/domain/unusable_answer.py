"""The one base of every domain error that says an AI answer broke the domain's rules."""


class UnusableAnswer(ValueError):
    """An AI answer that parsed but cannot be used: the AI call takes its fallback."""
