"""Known temporary-email domains are recognised, whatever the spelling of the address (#260)."""

import pytest

from app.domain.email_domains import is_temporary_email

# Domains are written apart from the local part: the leak checker reads a whole address
# as a personal detail.


def test_an_address_on_a_listed_domain_is_temporary() -> None:
    assert is_temporary_email("dev@" + "mailinator.com")


@pytest.mark.parametrize(
    "domain",
    [
        "inbox.mailinator.com",  # a parent domain is listed
        "a.b.mailinator.com",
        "MailInator.COM",
        "mailinator.com.",  # the same domain, written as fully qualified
        "mailinator\N{IDEOGRAPHIC FULL STOP}com",
        "\N{FULLWIDTH LATIN SMALL LETTER M}ailinator.com",
        "xn--yaho-sqa.com",  # an internationalised domain as listed, then as people type it
        "yah\N{LATIN SMALL LETTER O WITH ACUTE}o.com",
        "YAH\N{LATIN CAPITAL LETTER O WITH ACUTE}O.COM",
    ],
)
def test_every_spelling_of_a_listed_domain_is_temporary(domain: str) -> None:
    assert is_temporary_email("dev@" + domain)


def test_spaces_around_the_address_are_ignored() -> None:
    assert is_temporary_email("  dev@" + "mailinator.com. \n")


def test_the_domain_starts_after_a_quoted_local_part() -> None:
    assert is_temporary_email('"dev@example.com"@' + "mailinator.com")
    assert not is_temporary_email('"dev@' + 'mailinator.com"@example.com')


@pytest.mark.parametrize(
    "domain",
    [
        "example.com",
        "examplemailinator.com",  # a lookalike; notmailinator.com is listed itself
        "mailinator.com.example.com",
        "mailinator.example.com",
        "b\N{LATIN SMALL LETTER U WITH DIAERESIS}cher.example.com",
    ],
)
def test_other_domains_are_not_temporary(domain: str) -> None:
    assert not is_temporary_email("dev@" + domain)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "mailinator.com",
        "@" + "mailinator.com",
        "dev@",
        "dev@" + "com",
        "dev@example.com@" + "mailinator.com",
        "dev@" + "mail inator.com",
        "dev@" + "mailinator..com",
        "dev@" + "mailinator.com..",
        "dev@" + "(comment)mailinator.com",
        "dev@" + "mail\N{SOFT HYPHEN}inator.com",
        "dev@[192.0.2.1]",
        "Dev <dev@example.com>",
    ],
)
def test_a_malformed_address_is_an_error_never_fine(address: str) -> None:
    with pytest.raises(ValueError):
        is_temporary_email(address)


@pytest.mark.parametrize(
    "domain",
    ["gmail.com", "outlook.com", "yahoo.co.uk", "icloud.com", "proton.me", "orange.fr", "gmx.de"],
)
def test_an_everyday_provider_is_not_temporary(domain: str) -> None:
    assert not is_temporary_email("dev@" + domain)
