"""The workflow chooses the question type independently of its wording."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Prompt:
    kind: str
    text: str
    eligible: list[str] | None = None
