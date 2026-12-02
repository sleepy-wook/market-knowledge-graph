"""명령줄: onto add KLAC [--since 2026-09-01]. (뼈대: Claude)"""

import argparse
import os
from datetime import date, timedelta
from pathlib import Path

LLM_MODEL = "claude-haiku-5-5"


def load_env(path: Path = Path(".env")) -> None:
    """KEY=VALUE 줄을 환경변수로(이미 있으면 그대로). 값은 출력하지 않는다."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def claude_llm(model: str = LLM_MODEL):
    import anthropic

    client = anthropic.Anthropic()

    def llm(prompt: str) -> str:
        m = client.messages.create(model=model, max_tokens=4000, messages=[{"role": "user", "content": prompt}])
        return next(b.text for b in m.content if b.type == "text")

    llm.model = model  # relation.extracted_by에 남는다
    return llm


def main(argv: list[str] | None = None) -> None:
    from onto.db import apply_schema, connect
    from onto.ingest import add_company
    from onto.sec import SecClient

    ap = argparse.ArgumentParser(prog="onto")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="회사 하나를 넣는다")
    a.add_argument("ticker")
    a.add_argument("--since", type=date.fromisoformat, default=date.today() - timedelta(days=90))
    args = ap.parse_args(argv)

    load_env()
    for k in ("SEC_USER_AGENT", "ANTHROPIC_API_KEY", "ONTO_DSN"):
        if not os.environ.get(k):
            raise SystemExit(f"{k}가 없다(.env). 값은 출력하지 않는다")
    with connect(os.environ["ONTO_DSN"]) as conn:
        apply_schema(conn)
        stats = add_company(
            conn, args.ticker.upper(), SecClient(os.environ["SEC_USER_AGENT"]), claude_llm(), args.since
        )
    print(stats)


if __name__ == "__main__":
    main()
