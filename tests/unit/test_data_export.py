"""The download holds everything of the developer (#262): a table or a text that nobody thought
of fails here. That it holds nothing of anyone else is in tests/acceptance/test_isolation.py."""

from sqlmodel import SQLModel

EXPORTED = {
    "developer",
    "account",
    "web_session",  # when, never the hash
    "custom_skills",
    "profileskill",
    "domain_experience",
    "roadmap",
    "roadmaptarget",
    "roadmap_follow_up",
    "gapadjustment",
    "product_needs",
    "target_company",
    "market_snapshot",
    "path_version",
    "step",
    "path_change",
    "evidence_submission",
    "paid_call",
}
LEFT_OUT = {
    "running_check": "says for minutes which request is at work; its question is only a digest",
    "account_deletion": "only of people who are deleted: nobody who can download has one",
}


def test_every_table_is_exported_or_left_out_for_a_reason() -> None:
    assert SQLModel.metadata.tables.keys() == EXPORTED | LEFT_OUT.keys()
    assert not EXPORTED & LEFT_OUT.keys()
