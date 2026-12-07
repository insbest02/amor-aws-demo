"""
공지사항 관리 모듈
- 관리자가 등록하는 공지사항(중요 이슈·일정 공유)을 관리한다.
- users.py와 같은 방식으로 JSON 파일에 저장하는 단순한 구조다.
  (이력관리대장처럼 엑셀로 누적 집계할 데이터가 아니라, 짧은 게시글이라 별도 모듈로 분리했다.)
"""
import os
import json
import uuid
from datetime import datetime

NOTICES_PATH = os.getenv("NOTICES_PATH", "/app/data/notices.json")
IMPORTANCE_LEVELS = ("긴급", "중요", "일반")


def _load() -> list[dict]:
    if not os.path.exists(NOTICES_PATH):
        return []
    try:
        with open(NOTICES_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save(notices: list[dict]):
    os.makedirs(os.path.dirname(NOTICES_PATH), exist_ok=True)
    with open(NOTICES_PATH, "w", encoding="utf-8") as f:
        json.dump(notices, f, ensure_ascii=False, indent=2)


def list_notices(include_expired: bool = False, include_deleted: bool = False) -> list[dict]:
    """공지 목록을 반환한다. 기본적으로 일정(event_date)이 이미 지난 공지와,
    삭제(deleted_at 있음)된 공지는 제외한다.
    정렬 순서: 고정(pinned) 공지 먼저 → 중요도(긴급>중요>일반) → 최신 등록순."""
    notices = _load()
    if not include_deleted:
        notices = [n for n in notices if not n.get("deleted_at")]
    today = datetime.now().strftime("%Y-%m-%d")
    if not include_expired:
        notices = [n for n in notices if not n.get("event_date") or n["event_date"] >= today]

    importance_rank = {"긴급": 0, "중요": 1, "일반": 2}
    # 1단계: 최신 등록순으로 먼저 정렬해두고 (안정정렬이라 순서가 유지됨)
    notices.sort(key=lambda n: n.get("created_at", ""), reverse=True)
    # 2단계: 고정 여부 → 중요도 순으로 재그룹핑 (같은 그룹 안에서는 1단계의 '최신순'이 그대로 유지됨)
    notices.sort(key=lambda n: (
        0 if n.get("pinned") else 1,
        importance_rank.get(n.get("importance", "일반"), 2),
    ))
    return notices


def create_notice(title: str, content: str, author: str, importance: str = "일반",
                   event_date: str = "", pinned: bool = False) -> str:
    title = title.strip()
    if not title:
        raise ValueError("제목을 입력해주세요.")
    if importance not in IMPORTANCE_LEVELS:
        importance = "일반"

    notices = _load()
    notice_id = uuid.uuid4().hex[:10]
    notices.append({
        "id": notice_id,
        "title": title,
        "content": content.strip(),
        "author": author,
        "importance": importance,
        "event_date": event_date.strip(),
        "pinned": bool(pinned),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    })
    # 최신순으로 볼 때 순서가 자연스럽도록, 등록순(오래된 것 먼저) 그대로 저장하고 list_notices에서 정렬 처리
    _save(notices)
    return notice_id


def delete_notice(notice_id: str, deleted_by: str = ""):
    """공지를 완전히 지우지 않고, '삭제됨' 표시만 남긴다 (소프트 삭제).
    화면에는 더 이상 보이지 않지만, AI나 관리자가 나중에 이력을 조회할 수 있도록 데이터는 남아있다."""
    notices = _load()
    target = next((n for n in notices if n["id"] == notice_id), None)
    if target is None:
        raise ValueError("존재하지 않는 공지입니다.")
    target["deleted_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    target["deleted_by"] = deleted_by
    _save(notices)


def format_notices_context(limit: int = 15) -> str:
    """AI가 채팅에서 공지사항 관련 질문에 답할 수 있도록, 현재 유효한 공지 목록을 정리한다."""
    items = list_notices()[:limit]
    if not items:
        return "[공지사항] 현재 등록된 공지사항이 없습니다."
    lines = [f"[공지사항] 현재 유효한 공지 {len(items)}건 (일정이 지난 공지는 자동으로 제외됨)."]
    for n in items:
        parts = [f"제목: {n['title']}", f"중요도: {n.get('importance','일반')}"]
        if n.get("content"):
            parts.append(f"내용: {n['content']}")
        if n.get("event_date"):
            parts.append(f"관련 일정: {n['event_date']}")
        parts.append(f"작성자: {n.get('author','')} / 등록일시: {n.get('created_at','')}")
        lines.append(" / ".join(parts))
    return "\n".join(lines)


NOTICE_KEYWORDS = ["공지", "공지사항", "알림사항", "전달사항", "일정 공유", "회사 일정", "중요 이슈"]


def notices_relevant_for_query(query: str) -> bool:
    """질문이 공지사항을 찾는 내용으로 보이는지 판단한다."""
    return any(kw in query for kw in NOTICE_KEYWORDS)
