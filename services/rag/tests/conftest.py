import os
import uuid
from collections.abc import Iterator

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from pgvector.psycopg import register_vector

from app import nvidia_api
from app.config import Settings
from app.main import create_app

from .helpers import TOKEN, connect_to


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip tests that need services a plain `uv run pytest` does not have.

    - `db`: needs RAG_DATABASE_URL (pgvector on port 5433).
    - `nvidia`: needs RAG_RUN_NVIDIA_TESTS=1 and NVIDIA_API_KEY, because it calls NVIDIA's real API.

    Read from the environment only, not services/rag/.env, like the fixtures below.
    """
    skips = {}
    if not os.environ.get("RAG_DATABASE_URL", "").strip():
        skips["db"] = pytest.mark.skip(reason="RAG_DATABASE_URL is not set (pgvector on port 5433)")
    if os.environ.get("RAG_RUN_NVIDIA_TESTS", "").strip() != "1" or not os.environ.get("NVIDIA_API_KEY", "").strip():
        skips["nvidia"] = pytest.mark.skip(reason="set RAG_RUN_NVIDIA_TESTS=1 and NVIDIA_API_KEY to call the real API")
    for item in items:
        for marker, skip in skips.items():
            if item.get_closest_marker(marker) is not None:
                item.add_marker(skip)


@pytest.fixture(autouse=True)
def no_real_model_api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside tests marked `nvidia`, the model HTTP client refuses every request.

    A test that reaches Resources.embedder() or reranker() would otherwise call NVIDIA's real API
    whenever NVIDIA_API_KEY happens to be set (and send fixture text to it). Tests use fakes or an
    httpx.MockTransport instead. Headers are still built as in production, so tests can check them.
    """
    if request.node.get_closest_marker("nvidia") is not None:
        return

    def refuse(_: httpx.Request) -> httpx.Response:
        raise AssertionError("a test tried to call the real NVIDIA API; use a fake or mark it `nvidia`")

    def offline_client(api_key: str | None, timeout_seconds: float) -> httpx.Client:
        headers = {"Accept": "application/json"} | ({"Authorization": f"Bearer {api_key}"} if api_key else {})
        return httpx.Client(headers=headers, timeout=timeout_seconds, transport=httpx.MockTransport(refuse))

    monkeypatch.setattr(nvidia_api, "make_client", offline_client)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(_env_file=None, rag_service_token=TOKEN)))


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


# --- Database fixtures (only used by tests marked `db`) ---------------------


@pytest.fixture
def db_url() -> str:
    return os.environ["RAG_DATABASE_URL"]


@pytest.fixture
def db_schema(db_url: str) -> Iterator[str]:
    """A fresh, empty Postgres schema per test, dropped afterwards.

    Tests never touch the real `public.chunks` table, and each test starts clean.
    """
    name = f"test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(db_url, autocommit=True) as admin:
        # The `vector` type lives in `public`; the test schema only holds tables.
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        admin.execute(f"CREATE SCHEMA {name}")
    yield name
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA {name} CASCADE")


@pytest.fixture
def conn(db_url: str, db_schema: str) -> Iterator[psycopg.Connection]:
    with connect_to(db_url, db_schema) as c:
        # Lets psycopg send and receive numpy arrays for `vector` columns,
        # like the pool in app/resources.py does.
        register_vector(c)
        yield c
