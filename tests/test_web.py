"""공개 화면 세 장: 화면만 켰을 때 도구 길이 없고, 허브에 끼울 때는 화면 길이 없다. Postgres(ONTO_TEST_DSN)가 필요하다.
/api/plans에 수량이 안 나가는 것은 test_plans(P5), /api/flow의 내용은 test_flow가 본다."""

import os

from starlette.testclient import TestClient

from onto.mcp_server import build_server, web_app


def test_three_pages_and_no_tool_endpoint(db):
    web = TestClient(web_app(os.environ["ONTO_TEST_DSN"]))
    for path in ("/", "/plans", "/market"):
        r = web.get(path)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"] and 'href="/site.css"' in r.text
        assert '<a class="brand" href="/">Market Knowledge Graph</a>' in r.text and [
            r.text.count(f">{m}</a>") for m in ("지도", "매매 기록", "시장")
        ] == [1, 1, 1]
    assert "text/css" in web.get("/site.css").headers["content-type"]
    assert (
        web.post("/mcp").status_code == 404 and web.post("/api/graph").status_code == 405
    )  # 화면만: 도구 길 없음, 읽기만
    assert web.get("/api/plans").json()["plans"] == [] and web.get("/api/flow").status_code == 404
    full = TestClient(build_server(os.environ["ONTO_TEST_DSN"]).http_app())  # 혼자 켤 때는 도구와 화면이 함께
    assert full.get("/api/graph").status_code == 200
    tools_only = TestClient(
        build_server(os.environ["ONTO_TEST_DSN"], web=False).http_app()
    )  # 허브에 끼울 때는 화면 길이 없다
    assert tools_only.get("/api/flow").status_code == 404 and tools_only.get("/").status_code == 404
