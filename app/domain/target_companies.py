"""Target companies: up to five companies a developer would like to work for, named on a
roadmap (#111). Their current posts are searched on their own hiring pages and shown apart
from the market's posts; they never set the order. Pure: no I/O.
"""

MAX_TARGET_COMPANIES = 5
MAX_COMPANY_NAME = 60  # characters
TOO_MANY_COMPANIES = f"Up to {MAX_TARGET_COMPANIES} target companies per roadmap."
COMPANY_NAME_ERROR = f"Enter a company name of 1 to {MAX_COMPANY_NAME} characters."


def company_key(name: str) -> str:
    """The key two spellings of one company share, and the one an ATS URL gives: letters
    and digits only, case ignored ("CareLink", "care-link" and "carelink" are one)."""
    return "".join(char for char in name.casefold() if char.isalnum())


def checked_company_name(raw: str) -> str:
    """The name as stored: whitespace collapsed. One that is blank, too long, or has no
    letter or digit raises `ValueError`."""
    name = " ".join(raw.split())
    if not company_key(name) or len(name) > MAX_COMPANY_NAME:
        raise ValueError(COMPANY_NAME_ERROR)
    return name
