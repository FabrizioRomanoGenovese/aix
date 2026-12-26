"""Captured terminal screens, with the account email swapped in at load time.

The fixtures hold `{{ACCOUNT_EMAIL}}` where the CLI printed the signed-in account, so no real
address lives in the repo.
"""

from pathlib import Path

FIX = Path(__file__).parent / "fixtures"
ACCOUNT_EMAIL = "user@example.com"


def screen(name: str) -> str:
    return (FIX / "screens" / name).read_text().replace("{{ACCOUNT_EMAIL}}", ACCOUNT_EMAIL)
