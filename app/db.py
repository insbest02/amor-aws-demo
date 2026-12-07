"""
대화 기록 저장 모듈 (SQLite)
- 세션(대화방) 단위로 질문/답변을 저장한다.
- 별도 DB 서버 없이 파일 하나로 동작 - 이 규모의 사내 도구에는 충분하다.
- ISO/품질 시스템 관점에서 "누가 언제 무엇을 물었고 AI가 어떤 문서를
  근거로 답했는지"가 남는 건 추적성(traceability) 요구사항과도 맞닿아 있다.
"""
import sqlite3
import os
import uuid
import json
from datetime import datetime
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "/app/data/chat.db")


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sources TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id)
            )
        """)
        # 기존에 이미 만들어진 DB에도 안전하게 컬럼을 추가 (이미 있으면 에러 무시)
        try:
            conn.execute("ALTER TABLE messages ADD COLUMN image_path TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE sessions ADD COLUMN username TEXT")
        except sqlite3.OperationalError:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                model TEXT NOT NULL,
                input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        # 대시보드 "완료된 업무" 숨김 처리 (엑셀 이력은 그대로 두고, 화면 현황판에서만 감춘다)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_dismissed_work_progress (
                department TEXT NOT NULL,
                author TEXT NOT NULL,
                task_title TEXT NOT NULL,
                row_number INTEGER NOT NULL,
                entry_date TEXT,
                dismissed_by TEXT,
                dismissed_at TEXT NOT NULL,
                PRIMARY KEY (department, author, task_title)
            )
        """)
        # 기존에 만들어진 테이블에는 entry_date 컬럼이 없을 수 있으므로 없으면 추가한다.
        # (row_number만으로 판별하면, 대장에서 행이 삭제/재번호매김될 때 엉뚱한 항목이
        #  같은 번호를 갖게 되어 새로 등록한 항목이 잘못 숨겨지는 문제가 있었음)
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(dashboard_dismissed_work_progress)")}
        if "entry_date" not in existing_cols:
            conn.execute("ALTER TABLE dashboard_dismissed_work_progress ADD COLUMN entry_date TEXT")
        conn.commit()


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def create_session(username: str, first_message: str) -> str:
    """새 대화 세션을 만들고 세션 ID를 반환한다. 제목은 첫 메시지 일부로 자동 생성."""
    session_id = str(uuid.uuid4())
    title = first_message.strip().replace("\n", " ")[:40]
    if len(first_message.strip()) > 40:
        title += "..."
    with _connect() as conn:
        conn.execute(
            "INSERT INTO sessions (id, title, created_at, username) VALUES (?, ?, ?, ?)",
            (session_id, title, datetime.utcnow().isoformat(), username),
        )
        conn.commit()
    return session_id


def save_message(session_id: str, role: str, content: str, sources: list | None = None, image_path: str | None = None):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, sources, image_path, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, role, content, json.dumps(sources) if sources else None, image_path, datetime.utcnow().isoformat()),
        )
        conn.commit()


def session_exists(session_id: str) -> bool:
    with _connect() as conn:
        row = conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row is not None


def get_session_owner(session_id: str) -> str | None:
    """세션을 만든 사용자명을 반환한다. 계정 도입 이전에 만들어진 세션은 None(주인 없음)."""
    with _connect() as conn:
        row = conn.execute("SELECT username FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row["username"] if row else None


def list_sessions(username: str, limit: int = 100) -> list[dict]:
    """본인이 만든 대화 + (계정 도입 이전) 주인이 없는 대화를 함께 보여준다."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, title, created_at FROM sessions "
            "WHERE username = ? OR username IS NULL "
            "ORDER BY created_at DESC LIMIT ?",
            (username, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_messages(session_id: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT role, content, sources, image_path, created_at FROM messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        result = []
        for r in rows:
            item = dict(r)
            item["sources"] = json.loads(item["sources"]) if item["sources"] else []
            result.append(item)
        return result


def delete_session(session_id: str):
    with _connect() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.commit()


def search_sessions(username: str, query: str, limit: int = 50) -> list[dict]:
    """대화 제목 또는 메시지 내용에 검색어가 포함된, 본인(또는 주인 없는) 대화 목록을 반환한다.
    각 결과에는 검색어 주변 미리보기(snippet)를 함께 담는다."""
    like_query = f"%{query}%"
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.title, s.created_at,
                   (SELECT m.content FROM messages m
                    WHERE m.session_id = s.id AND m.content LIKE ?
                    ORDER BY m.id ASC LIMIT 1) AS matched_content
            FROM sessions s
            WHERE (s.username = ? OR s.username IS NULL)
              AND (s.title LIKE ?
                   OR EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id AND m.content LIKE ?))
            ORDER BY s.created_at DESC
            LIMIT ?
            """,
            (like_query, username, like_query, like_query, limit),
        ).fetchall()

        results = []
        query_lower = query.lower()
        for r in rows:
            item = dict(r)
            content = item.pop("matched_content")
            if content:
                idx = content.lower().find(query_lower)
                if idx == -1:
                    idx = 0
                start = max(0, idx - 25)
                end = min(len(content), idx + len(query) + 55)
                snippet = content[start:end].strip()
                item["snippet"] = ("…" if start > 0 else "") + snippet + ("…" if end < len(content) else "")
            else:
                item["snippet"] = ""
            results.append(item)
        return results


def log_usage(session_id: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO usage_log (session_id, model, input_tokens, output_tokens, cost_usd, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, model, input_tokens, output_tokens, cost_usd, datetime.utcnow().isoformat()),
        )
        conn.commit()


def get_usage_summary() -> dict:
    """전체 누적 사용량, 이번 달 사용량, 최근 30일 일별 사용량을 반환한다."""
    this_month = datetime.utcnow().strftime("%Y-%m")
    with _connect() as conn:
        total = conn.execute(
            "SELECT COALESCE(SUM(cost_usd),0) AS cost, COALESCE(SUM(input_tokens),0) AS in_tok, "
            "COALESCE(SUM(output_tokens),0) AS out_tok, COUNT(*) AS calls FROM usage_log"
        ).fetchone()

        month = conn.execute(
            "SELECT COALESCE(SUM(cost_usd),0) AS cost, COALESCE(SUM(input_tokens),0) AS in_tok, "
            "COALESCE(SUM(output_tokens),0) AS out_tok, COUNT(*) AS calls FROM usage_log "
            "WHERE substr(created_at,1,7) = ?",
            (this_month,),
        ).fetchone()

        daily_rows = conn.execute(
            "SELECT substr(created_at,1,10) AS day, SUM(cost_usd) AS cost, "
            "SUM(input_tokens) AS in_tok, SUM(output_tokens) AS out_tok, COUNT(*) AS calls "
            "FROM usage_log GROUP BY day ORDER BY day DESC LIMIT 30"
        ).fetchall()

        return {
            "total": dict(total),
            "this_month": dict(month),
            "daily": [dict(r) for r in daily_rows],
        }


def dismiss_work_progress_item(department: str, author: str, task_title: str, row_number: int, dismissed_by: str):
    """업무진행현황 대시보드에서 특정 업무(부서+작성자+업무명)를 화면에서만 숨긴다.
    엑셀 이력에는 아무 영향을 주지 않는다. row_number로 판별하는 이유는 항상 값이 있기 때문이다
    (날짜 필드는 예전에 수기로 가져온 데이터 등에서 비어있는 경우가 있어 식별자로 쓰기엔 불안정했다).
    row_number는 같은 대장에서 다른 행이 삭제되면 전체가 재번호매김되어 바뀔 수 있는데,
    그런 경우는 delete_row/delete_all_rows 쪽에서 숨김 기록 전체를 초기화해 안전하게 처리한다."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO dashboard_dismissed_work_progress "
            "(department, author, task_title, row_number, dismissed_by, dismissed_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(department, author, task_title) DO UPDATE SET "
            "row_number = excluded.row_number, dismissed_by = excluded.dismissed_by, dismissed_at = excluded.dismissed_at",
            (department, author, task_title, row_number, dismissed_by, datetime.utcnow().isoformat()),
        )
        conn.commit()


def undismiss_work_progress_item(department: str, author: str, task_title: str):
    """숨긴 업무를 다시 대시보드에 보이게 되돌린다 (실행취소용)."""
    with _connect() as conn:
        conn.execute(
            "DELETE FROM dashboard_dismissed_work_progress WHERE department = ? AND author = ? AND task_title = ?",
            (department, author, task_title),
        )
        conn.commit()


def get_dismissed_work_progress_map() -> dict:
    """{(department, author, task_title): row_number} 형태로 현재 숨겨진 업무 목록을 반환한다."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT department, author, task_title, row_number FROM dashboard_dismissed_work_progress"
        ).fetchall()
        return {(r["department"], r["author"], r["task_title"]): r["row_number"] for r in rows}


def clear_dismissed_work_progress():
    """숨김 처리 기록을 전부 초기화한다. 이력관리대장을 전체삭제했을 때,
    더 이상 의미 없는 숨김 기록이 남아 다음 등록 항목에 잘못 영향을 주지 않도록 호출한다."""
    with _connect() as conn:
        conn.execute("DELETE FROM dashboard_dismissed_work_progress")
        conn.commit()
