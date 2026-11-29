import json
from pathlib import Path
from typing import Any

import psycopg

TOKEN = "test-token-0123456789abcdef0123456789abcdef"
EXAMPLES = Path(__file__).resolve().parent.parent / "contract" / "examples"


def example(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def first_value(row: tuple[Any, ...] | None) -> Any:
    """First column of a fetchone() row; fails the test if the query returned no row."""
    assert row is not None, "the query returned no row"
    return row[0]


def connect_to(db_url: str, schema: str) -> psycopg.Connection:
    """A connection whose unqualified table names resolve in `schema`."""
    return psycopg.connect(db_url, options=f"-c search_path={schema},public")
