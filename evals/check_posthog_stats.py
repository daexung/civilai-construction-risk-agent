"""운영자 대시보드 방문 통계(PostHog 서버 조회)를 실제 호출 없이 검사한다.

- 키가 없으면 'unconfigured', 호출하지 않음
- 정상 응답 → 방문자·페이지뷰·질문·다운로드·날짜별·많이 본 페이지
- 요청에 키는 Authorization 헤더로만, 기간은 UTC로, 설치 확인 이벤트 제외
- 401/403 → 키·프로젝트 확인 안내, 네트워크 오류 → 연결 실패 (키 값이 메시지에 없음)
- 5분 캐시
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.api import posthog_stats  # noqa: E402

KST = timezone(timedelta(hours=9))
SECRET = "phx_test_secret_value"


class Reply:
    def __init__(self, results, status=200):
        self.results, self.status_code = results, status

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://us.posthog.com")
            raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(self.status_code, request=request))

    def json(self):
        return {"results": self.results}


def main() -> int:
    checks = []
    start = datetime(2026, 12, 1, 0, 0, tzinfo=KST)
    end = datetime(2026, 12, 8, 10, 0, tzinfo=KST)

    with patch.dict(os.environ, {"POSTHOG_PERSONAL_API_KEY": ""}), patch.object(httpx, "post") as post:
        result = posthog_stats.visits(start, end)
        checks.append(("P1 키 없으면 unconfigured, 호출 안 함", result["status"] == "unconfigured" and not post.called))

    calls = []

    def fake_post(url, headers, json, timeout):
        calls.append((url, headers, json["query"]["query"]))
        sql = json["query"]["query"]
        if "uniqIf(distinct_id, event = '$pageview'), countIf" in sql:
            return Reply([[12, 40, 7, 2]])
        if "GROUP BY day" in sql:
            return Reply([["2026-12-07", 5, 15], ["2026-12-08", 9, 25]])
        return Reply([["/", 30], ["/chat", 10]])

    env = {"POSTHOG_PERSONAL_API_KEY": SECRET, "POSTHOG_PROJECT_ID": "12345", "POSTHOG_API_HOST": ""}
    posthog_stats._cache.clear()
    with patch.dict(os.environ, env), patch.object(httpx, "post", side_effect=fake_post):
        result = posthog_stats.visits(start, end)
        again = posthog_stats.visits(start, end)
    checks.append(("P2 정상 응답 숫자", result == {
        "status": "ok", "visitors": 12, "pageviews": 40, "questions": 7, "downloads": 2,
        "daily": [{"day": "2026-12-07", "visitors": 5, "pageviews": 15},
                  {"day": "2026-12-08", "visitors": 9, "pageviews": 25}],
        "top_pages": [{"page": "/", "views": 30}, {"page": "/chat", "views": 10}]}))
    checks.append(("P3 주소·키 헤더", len(calls) == 3
                   and calls[0][0] == "https://us.posthog.com/api/projects/12345/query/"
                   and calls[0][1] == {"Authorization": f"Bearer {SECRET}"}))
    checks.append(("P4 기간 UTC 변환·설치 확인 제외",
                   "toDateTime('2026-11-30 15:00:00', 'UTC')" in calls[0][2]
                   and "toDateTime('2026-12-08 01:00:00', 'UTC')" in calls[0][2]
                   and "installation_test" in calls[0][2]
                   and "toTimeZone(timestamp, 'Asia/Seoul')" in calls[1][2]))
    checks.append(("P5 같은 기간은 캐시", again == result and len(calls) == 3))

    posthog_stats._cache.clear()
    with patch.dict(os.environ, {"POSTHOG_PERSONAL_API_KEY": SECRET, "POSTHOG_PROJECT_ID": ""}), \
            patch.object(httpx, "post", return_value=Reply([], status=403)) as post:
        result = posthog_stats.visits(start, end)
        url = post.call_args.args[0]
    checks.append(("P6 권한 오류 안내, 프로젝트 기본 @current",
                   result["status"] == "error" and "403" in result["message"] and "권한" in result["message"]
                   and SECRET not in result["message"] and url.endswith("/api/projects/@current/query/")))

    posthog_stats._cache.clear()
    with patch.dict(os.environ, {"POSTHOG_PERSONAL_API_KEY": SECRET}), \
            patch.object(httpx, "post", side_effect=httpx.ConnectError("down")):
        result = posthog_stats.visits(start, end)
    checks.append(("P7 연결 실패", result == {"status": "error", "message": "PostHog에 연결하지 못했습니다."}))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
    print(f"{len(checks) - len(failed)}/{len(checks)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
