"""녹화 파일이 제자리에 있고 읽히는지. 다른 시험이 모두 이것에 기대므로 늘 돈다."""

import json

from conftest import FX, TENK_URL, URLS


def test_recorded_files_exist():
    for url, f in URLS.items():
        assert (FX / f).is_file(), url
    assert TENK_URL in URLS


def test_submissions_is_klac():
    s = json.loads((FX / "sec/submissions_CIK0000319201.json").read_text(encoding="utf-8"))
    assert s["cik"] == "0000319201" and s["tickers"] == ["KLAC"]
