"""Which Supabase project an address names (app/supabase_project.py, TD-117)."""

from __future__ import annotations

import pytest

from app.supabase_project import ref_from_database_url, ref_from_supabase_url

REF = "abcdefghijklmnopqrst"


@pytest.mark.parametrize(
    "conninfo",
    [
        # Transaction pooler (6543) and session pooler (5432), URI form.
        f"postgresql://postgres.{REF}:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        f"postgresql://postgres.{REF}:pw@aws-1-us-east-1.pooler.supabase.com:5432/postgres",
        f"postgres://postgres.{REF}:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres"
        "?sslmode=require",
        # key=value form.
        f"host=aws-0-us-east-1.pooler.supabase.com port=6543 user=postgres.{REF} password=pw",
        # Direct address (any user).
        f"postgresql://postgres:pw@db.{REF}.supabase.co:5432/postgres",
        f"postgresql://someone:pw@DB.{REF.upper()}.SUPABASE.CO:5432/postgres",
    ],
)
def test_pooler_and_direct_addresses_name_their_project(conninfo: str) -> None:
    assert ref_from_database_url(conninfo) == REF


@pytest.mark.parametrize(
    "conninfo",
    [
        # A pooler-style user at a host that is not Supabase's pooler.
        f"postgresql://postgres.{REF}:pw@pooler.example.com:6543/postgres",
        f"postgresql://postgres.{REF}:pw@127.0.0.1:6543/postgres",
        # Local and other databases.
        "postgresql://postgres:pw@localhost:5432/postgres",
        "postgresql://test:test@127.0.0.1:1/test",
        "postgresql://u:p@db.example.com:5432/postgres",
        # Not one label.
        "postgresql://postgres:pw@db.a.b.supabase.co:5432/postgres",
        "postgresql://postgres.a.b:pw@aws-0-x.pooler.supabase.com:6543/postgres",
        "postgresql://postgres.:pw@aws-0-x.pooler.supabase.com:6543/postgres",
        "postgresql://postgres:pw@db..supabase.co:5432/postgres",
        # Unreadable or empty.
        "postgresql://[broken/secret",
        "host='unterminated",
        "",
    ],
)
def test_other_or_unreadable_database_addresses_name_no_project(conninfo: str) -> None:
    assert ref_from_database_url(conninfo) is None


def test_supabase_url_names_its_project() -> None:
    assert ref_from_supabase_url(f"https://{REF}.supabase.co") == REF
    assert ref_from_supabase_url(f"https://{REF}.supabase.co/") == REF


@pytest.mark.parametrize(
    "url",
    [
        f"http://{REF}.supabase.co",
        f"https://{REF}.example.com",
        "https://a.b.supabase.co",
        "https://supabase.co",
        "http://localhost:54321",
        "http://127.0.0.1:54321",
        "https://[broken",
        "",
    ],
)
def test_other_supabase_urls_name_no_project(url: str) -> None:
    assert ref_from_supabase_url(url) is None


def test_a_string_the_parser_cannot_encode_names_no_project() -> None:
    # conninfo_to_dict raises UnicodeEncodeError (a ValueError) for a lone surrogate.
    assert ref_from_database_url(f"postgresql://postgres.{REF}:pw@h/d\ud800") is None
