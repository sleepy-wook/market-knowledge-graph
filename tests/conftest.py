"""공통 준비물: 녹화해 둔 SEC 응답(fake_fetch), 가짜 AI(make_llm), 시험용 DB(db)."""

import json
import os
from pathlib import Path

import pytest

FX = Path(__file__).parent / "fixtures"
URLS = json.loads((FX / "urls.json").read_text(encoding="utf-8"))
TENK_URL = "https://www.sec.gov/Archives/edgar/data/319201/000031920126000027/klac-20260630.htm"


class FakeFetch:
    """녹화 파일에 있는 주소만 돌려준다. 없는 주소를 부르면 실패 → 필요 없는 요청을 잡는다."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in URLS:
            raise AssertionError(f"녹화에 없는 주소를 요청함: {url}")
        return (FX / URLS[url]).read_bytes()


@pytest.fixture
def fake_fetch():
    return FakeFetch()


def make_llm(name: str):
    """정해 둔 JSON을 돌려주는 가짜 AI. 받은 프롬프트는 .prompts에 남는다."""
    answer = (FX / "llm" / f"{name}.json").read_text(encoding="utf-8")

    def llm(prompt: str) -> str:
        llm.prompts.append(prompt)
        return answer

    llm.prompts = []
    return llm


@pytest.fixture
def db():
    """ONTO_TEST_DSN의 DB를 비우고 schema.sql을 새로 적용한다. 이름이 _test로 끝나는 DB만 쓴다."""
    from onto.cli import load_env
    from onto.db import apply_schema, connect

    load_env(Path(__file__).parents[1] / ".env")
    dsn = os.environ.get("ONTO_TEST_DSN")
    if not dsn:
        pytest.fail("ONTO_TEST_DSN이 없다(.env.example 참고)")
    if not dsn.split("?")[0].rstrip("/").rsplit("/", 1)[-1].endswith("_test"):
        pytest.fail("ONTO_TEST_DSN의 DB 이름은 _test로 끝나야 한다(테스트가 매번 비운다)")
    with connect(dsn) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        apply_schema(conn)
        yield conn
