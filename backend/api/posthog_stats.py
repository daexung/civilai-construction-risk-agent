"""운영자 대시보드 방문 통계: PostHog에 HogQL로 묻는다(서버 전용 Personal API key).

- 키: POSTHOG_PERSONAL_API_KEY (Secret Manager → Cloud Run). 없으면 'unconfigured'.
- 프로젝트: POSTHOG_PROJECT_ID (없으면 키 사용자의 현재 프로젝트 '@current').
- 호스트: POSTHOG_API_HOST (기본 https://us.posthog.com).
- 같은 기간은 5분 동안 다시 묻지 않는다. 실패해도 대시보드의 다른 숫자에는 영향이 없다.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import httpx

CACHE_SECONDS = 300
_cache: dict[tuple, tuple[float, dict]] = {}
_EVENTS = "('$pageview', 'question_submitted', 'estimate_downloaded')"


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _query(sql: str) -> list:
    key = os.getenv("POSTHOG_PERSONAL_API_KEY", "").strip()
    host = (os.getenv("POSTHOG_API_HOST", "").strip() or "https://us.posthog.com").rstrip("/")
    project = os.getenv("POSTHOG_PROJECT_ID", "").strip() or "@current"
    response = httpx.post(f"{host}/api/projects/{project}/query/",
                          headers={"Authorization": f"Bearer {key}"},
                          json={"query": {"kind": "HogQLQuery", "query": sql}}, timeout=8)
    response.raise_for_status()
    return response.json().get("results") or []


def visits(start: datetime, end: datetime) -> dict:
    """기간 방문자·페이지뷰·질문 전송·다운로드, 날짜별 방문, 많이 본 페이지."""
    if not os.getenv("POSTHOG_PERSONAL_API_KEY", "").strip():
        return {"status": "unconfigured", "message": "PostHog 조회 키(POSTHOG_PERSONAL_API_KEY)가 서버에 없습니다."}
    # 5분 단위로 끝 시각을 묶어 같은 기간의 반복 조회를 캐시한다.
    cache_key = (_utc(start), int(end.timestamp()) // CACHE_SECONDS)
    cached = _cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    where = (f"timestamp >= toDateTime('{_utc(start)}', 'UTC') AND timestamp < toDateTime('{_utc(end)}', 'UTC') "
             f"AND event IN {_EVENTS} AND coalesce(properties.environment, '') != 'installation_test'")
    try:
        totals = _query(
            "SELECT uniqIf(distinct_id, event = '$pageview'), countIf(event = '$pageview'), "
            "countIf(event = 'question_submitted'), countIf(event = 'estimate_downloaded') "
            f"FROM events WHERE {where}")
        daily = _query(
            "SELECT toString(toDate(toTimeZone(timestamp, 'Asia/Seoul'))) AS day, "
            "uniqIf(distinct_id, event = '$pageview') AS visitors, countIf(event = '$pageview') AS pageviews "
            f"FROM events WHERE {where} GROUP BY day ORDER BY day")
        pages = _query(
            "SELECT properties.$pathname AS page, count() AS views "
            f"FROM events WHERE {where} AND event = '$pageview' GROUP BY page ORDER BY views DESC LIMIT 5")
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        hint = ("키 권한 또는 프로젝트 번호를 확인해 주세요." if code in (401, 403, 404)
                else "PostHog 응답 오류입니다.")
        return {"status": "error", "message": f"PostHog 조회 실패({code}). {hint}"}
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return {"status": "error", "message": "PostHog에 연결하지 못했습니다."}
    row = totals[0] if totals else [0, 0, 0, 0]
    result = {"status": "ok", "visitors": int(row[0] or 0), "pageviews": int(row[1] or 0),
              "questions": int(row[2] or 0), "downloads": int(row[3] or 0),
              "daily": [{"day": day, "visitors": int(v or 0), "pageviews": int(p or 0)} for day, v, p in daily],
              "top_pages": [{"page": page or "(알 수 없음)", "views": int(views or 0)} for page, views in pages]}
    _cache[cache_key] = (time.monotonic(), result)
    return result
