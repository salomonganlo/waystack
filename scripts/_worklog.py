"""How the worklog's decision headings are read, shared by the hook scripts.

A heading names one decision ("### D4. Title") or several merged ones
("### D10 + D12. Title"): one entry that carries them all.
"""

from __future__ import annotations

import re

HEADING_ID = r"D\d+(?:\s*\+\s*D\d+)*"
HEADING = re.compile(rf"(?m)^###\s+({HEADING_ID})\.")


def heading_ids(heading: str) -> list[int]:
    """The decision numbers a heading's ID part names: "D10 + D12" -> [10, 12]."""
    return [int(n) for n in re.findall(r"\d+", heading)]
