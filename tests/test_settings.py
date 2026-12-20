import pytest

from jobscout.settings import load_companies


def write(tmp_path, body):
    p = tmp_path / "companies.yaml"
    p.write_text(body)
    return p


def test_same_name_on_two_boards_rejected(tmp_path):
    """Jobs are closed per (ats, company name): two boards sharing a name close each other's jobs."""
    p = write(tmp_path, "companies:\n"
                        "  - {name: Stripe, ats: greenhouse, slug: stripe}\n"
                        "  - {name: stripe, ats: greenhouse, slug: stripe-intl}\n")
    with pytest.raises(ValueError, match="distinct name"):
        load_companies(p)


def test_same_name_on_different_ats_and_exact_duplicates_allowed(tmp_path):
    p = write(tmp_path, "companies:\n"
                        "  - {name: Stripe, ats: greenhouse, slug: stripe}\n"
                        "  - {name: Stripe, ats: greenhouse, slug: stripe}\n"
                        "  - {name: Stripe, ats: lever, slug: stripe}\n")
    assert [(c.ats.value, c.slug) for c in load_companies(p)] == [("greenhouse", "stripe"), ("lever", "stripe")]
