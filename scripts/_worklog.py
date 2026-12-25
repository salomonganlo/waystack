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


# The compact entry layout (#130, #133): after the heading, one bullet per group,
# its fields in this order on that one line. Entries up to D44 end with a Commits line.
LAYOUT = (
    ("When", "Area", "Looking back", "Context", "Options considered"),
    ("Choice", "Why"),
    ("Agent's role",),
)
FIELDS = tuple(field for line in LAYOUT for field in line)


def is_compact(body: str) -> bool:
    """Whether an entry's body (the lines under its heading) follows LAYOUT."""
    body = re.split(r"(?m)^##\s", body, maxsplit=1)[0]
    lines = [line for line in body.splitlines() if line.strip()]
    if lines and lines[-1].startswith("- **Commits:**"):
        lines.pop()
    return len(lines) == len(LAYOUT) and all(
        line.startswith("- ") and _in_order(line, fields) for line, fields in zip(lines, LAYOUT)
    )


def _in_order(line: str, fields: tuple[str, ...]) -> bool:
    marks = [line.find(f"**{field}:**") for field in fields]
    return marks[0] == 2 and -1 not in marks and marks == sorted(marks)
