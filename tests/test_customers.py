import pytest

from shop.customers import normalise_email


def test_trims_and_lowercases_the_domain() -> None:
    assert normalise_email("  Reader.One@Example.TEST ") == "Reader.One@example.test"


def test_keeps_the_last_at_sign_as_separator() -> None:
    assert normalise_email('"a@b"@Example.test') == '"a@b"@example.test'


@pytest.mark.parametrize("raw", ["", "no-at-sign", "@example.test", "reader@", "two words@x.test"])
def test_rejects_non_addresses(raw: str) -> None:
    with pytest.raises(ValueError, match="not an email address"):
        normalise_email(raw)
