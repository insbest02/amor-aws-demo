"""
AX 챗봇 서버 - FastAPI + Anthropic Claude API
회사별로 config만 바꿔서 재배포 가능하도록 설계
"""
import os
import secrets
import json
import uuid
import base64
import hmac
import hashlib
import time
import re
from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse, RedirectResponse, JSONResponse
from pydantic import BaseModel
from anthropic import Anthropic

from app.rag import DocumentIndex
from app import db
from app import report_generator
from app import ledgers
from app import pricing
from app import users
from app import notifications
from app import notices

IMAGES_DIR = os.getenv("IMAGES_DIR", "/app/data/images")
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10MB

# --- 설정값 (회사별로 .env에서 바뀌는 부분) -------------------------
COMPANY_NAME = os.getenv("COMPANY_NAME", "MyCompany")
SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    f"당신은 {COMPANY_NAME}의 업무를 돕는 친절한 AI 어시스턴트입니다."
)
MODEL_NAME = os.getenv("MODEL_NAME", "claude-sonnet-4-6")
API_KEY = os.getenv("ANTHROPIC_API_KEY")
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1024"))
AUTH_USERNAME = os.getenv("AUTH_USERNAME", "admin")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD")
MONTHLY_BUDGET_USD = float(os.getenv("MONTHLY_BUDGET_USD", "0"))  # 0이면 한도 없음
# 한 대화가 길어져도 API에는 최근 N개 메시지(질문+답변 합쳐서)까지만 보낸다.
# 전체 대화는 DB에 그대로 저장/조회되며, 이 값은 "AI에게 보내는 맥락 범위"만 제한한다.
# 0이면 제한 없이 대화 전체를 매번 보낸다 (예전 방식, 비용이 계속 늘어날 수 있음).
MAX_HISTORY_MESSAGES = int(os.getenv("MAX_HISTORY_MESSAGES", "20"))
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")  # 비어있으면 슬랙 알림 비활성
# --------------------------------------------------------------

# 관리자 설정 화면에서 저장한 값이 있으면 .env 값 위에 덮어쓴다.
# 이렇게 하면 브라우저에서 바꾼 설정이 컨테이너 재시작/재빌드 후에도 유지된다.
SETTINGS_PATH = os.getenv("SETTINGS_PATH", "/app/data/settings.json")


def _load_settings_overrides():
    global COMPANY_NAME, SYSTEM_PROMPT, MODEL_NAME, MAX_TOKENS, AUTH_USERNAME, AUTH_PASSWORD, SESSION_SECRET, MONTHLY_BUDGET_USD, SLACK_WEBHOOK_URL
    if not os.path.exists(SETTINGS_PATH):
        return
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            saved = json.load(f)
    except Exception:
        return
    COMPANY_NAME = saved.get("company_name", COMPANY_NAME)
    SYSTEM_PROMPT = saved.get("system_prompt", SYSTEM_PROMPT)
    MODEL_NAME = saved.get("model_name", MODEL_NAME)
    MAX_TOKENS = saved.get("max_tokens", MAX_TOKENS)
    AUTH_USERNAME = saved.get("auth_username", AUTH_USERNAME)
    AUTH_PASSWORD = saved.get("auth_password", AUTH_PASSWORD)
    SESSION_SECRET = saved.get("session_secret", SESSION_SECRET)
    MONTHLY_BUDGET_USD = saved.get("monthly_budget_usd", MONTHLY_BUDGET_USD)
    SLACK_WEBHOOK_URL = saved.get("slack_webhook_url", SLACK_WEBHOOK_URL)


def _persist_settings():
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump({
            "company_name": COMPANY_NAME,
            "system_prompt": SYSTEM_PROMPT,
            "model_name": MODEL_NAME,
            "max_tokens": MAX_TOKENS,
            "auth_username": AUTH_USERNAME,
            "auth_password": AUTH_PASSWORD,
            "session_secret": SESSION_SECRET,
            "monthly_budget_usd": MONTHLY_BUDGET_USD,
            "slack_webhook_url": SLACK_WEBHOOK_URL,
        }, f, ensure_ascii=False, indent=2)


SESSION_SECRET = None
_load_settings_overrides()

if not API_KEY:
    raise RuntimeError("ANTHROPIC_API_KEY 환경변수가 설정되지 않았습니다.")

if not AUTH_PASSWORD:
    raise RuntimeError("AUTH_PASSWORD 환경변수가 설정되지 않았습니다. .env에 접속 비밀번호를 설정하세요.")

# 세션 쿠키 서명용 비밀키 - 최초 실행 시 한 번 생성해서 계속 재사용 (재시작해도 로그인 안 풀리도록)
if not SESSION_SECRET:
    SESSION_SECRET = secrets.token_hex(32)
    _persist_settings()

# 최초 실행 시(사용자 계정 파일이 아직 없을 때), 기존 로그인 정보를 그대로 첫 관리자 계정으로 만든다.
users.ensure_default_admin(AUTH_USERNAME, AUTH_PASSWORD)

SESSION_COOKIE_NAME = "amor_session"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 3600  # 7일


def _create_session_token(username: str, role: str) -> str:
    payload = json.dumps(
        {
            "u": username,
            "role": role,
            "exp": int(time.time()) + SESSION_MAX_AGE_SECONDS,
            "ph": users.password_fingerprint(username),
        },
        separators=(",", ":"),
    )
    payload_b64 = base64.urlsafe_b64encode(payload.encode()).decode()
    signature = hmac.new(SESSION_SECRET.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{signature}"


def _verify_session_token(token: str | None) -> dict | None:
    """유효하면 {"username":..., "role":...} 반환, 아니면 None."""
    if not token or "." not in token:
        return None
    payload_b64, _, signature = token.partition(".")
    expected_signature = hmac.new(SESSION_SECRET.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode()).decode())
    except Exception:
        return None
    if payload.get("exp", 0) < time.time():
        return None
    username = payload.get("u")
    current_role = users.get_role(username)
    if current_role is None:
        return None  # 계정이 삭제된 경우
    if payload.get("ph") != users.password_fingerprint(username):
        return None  # 비밀번호가 변경된 이후 발급된 옛날 세션 - 무효 처리
    return {"username": username, "role": current_role}


def verify_credentials(request: Request) -> str:
    """모든 보호된 API 요청에 대해 세션 쿠키를 검증하고, 사용자명을 반환한다."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    info = _verify_session_token(token)
    if not info:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return info["username"]


def verify_admin(request: Request) -> str:
    """관리자 전용 기능에 대한 검증. 일반 사용자는 403으로 거부한다."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    info = _verify_session_token(token)
    if not info:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    if info["role"] != "admin":
        raise HTTPException(status_code=403, detail="관리자만 사용할 수 있는 기능입니다.")
    return info["username"]


_budget_alert_sent_month = None  # 같은 달에 알림이 여러 번 안 가도록 기록


def _check_budget():
    """이번 달 사용 금액이 설정된 예산 한도를 넘었으면, API를 호출하기 전에 미리 막는다.
    한도가 0이면(기본값) 무제한으로 취급한다."""
    global _budget_alert_sent_month
    if not MONTHLY_BUDGET_USD or MONTHLY_BUDGET_USD <= 0:
        return
    spent = db.get_usage_summary()["this_month"]["cost"]
    if spent >= MONTHLY_BUDGET_USD:
        this_month = time.strftime("%Y-%m")
        if _budget_alert_sent_month != this_month:
            notifications.send_slack_message(
                SLACK_WEBHOOK_URL,
                f"🚨 *AMOR AI 예산 한도 도달*\n이번 달 사용액 ${spent:.2f} / 한도 ${MONTHLY_BUDGET_USD:.2f} "
                "- AI 응답이 자동으로 차단되었습니다.",
            )
            _budget_alert_sent_month = this_month
        raise HTTPException(
            status_code=429,
            detail=(
                f"이번 달 설정된 예산 한도(${MONTHLY_BUDGET_USD:.2f})에 도달하여 "
                f"AI 응답을 더 이상 처리할 수 없습니다. (현재 사용액: ${spent:.2f}) "
                "관리자 설정에서 한도를 조정하거나, 다음 달까지 기다려주세요."
            ),
        )


client = Anthropic(api_key=API_KEY)

# 사내 문서(docs/ 폴더) 인덱싱 - 서버 시작 시 1회 로드
doc_index = DocumentIndex()

app = FastAPI(title=f"{COMPANY_NAME} AX Chatbot Server")

# 대화 기록 저장용 SQLite 초기화 (테이블 없으면 생성)
db.init_db()

# 프론트엔드에서 호출할 수 있도록 CORS 허용 (운영 시에는 origin 제한 권장)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatMessage(BaseModel):
    role: str  # "user" or "assistant"
    content: str
    image_base64: str | None = None       # data: 접두사 없는 순수 base64 문자열
    image_media_type: str | None = None   # 예: image/jpeg


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    session_id: str | None = None  # 없으면 새 대화로 취급, 첫 응답 때 새 세션 생성


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    sources: list[str] = []


@app.get("/health")
def health_check():
    """서버 생존 확인용 - 로드밸런서/모니터링에서 사용"""
    return {"status": "ok", "company": COMPANY_NAME, "documents_loaded": len(doc_index.loaded_files)}


@app.get("/documents")
def list_documents(username: str = Depends(verify_credentials)):
    """현재 인덱싱된 사내 문서 목록 확인용"""
    return {"loaded_files": doc_index.loaded_files, "chunk_count": len(doc_index.chunks)}


@app.post("/documents/reload")
def reload_documents(username: str = Depends(verify_credentials)):
    """docs/ 폴더에 새 파일을 추가한 뒤, 컨테이너 재시작 없이 인덱스만 다시 빌드"""
    doc_index.build()
    return {"status": "reloaded", "loaded_files": doc_index.loaded_files, "chunk_count": len(doc_index.chunks)}


ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}


def _sanitize_folder(folder: str) -> str:
    """폴더 경로 문자열을 안전하게 정리한다 (경로 조작 방지, 위험 문자 제거)."""
    folder = (folder or "").strip().replace("\\", "/")
    parts = [p for p in folder.split("/") if p not in ("", ".", "..")]
    safe_parts = []
    for p in parts:
        cleaned = re.sub(r'[<>:"|?*]', "", p).strip()
        if cleaned:
            safe_parts.append(cleaned)
    return "/".join(safe_parts)


@app.post("/documents/upload")
async def upload_documents(
    files: list[UploadFile] = File(...),
    folder: str = Form(""),
    username: str = Depends(verify_credentials),
):
    """브라우저에서 문서를 한 번에 여러 개 업로드. folder를 지정하면 그 하위 폴더에 정리되어 저장된다."""
    safe_folder = _sanitize_folder(folder)
    target_dir = os.path.join(doc_index.docs_dir, safe_folder) if safe_folder else doc_index.docs_dir
    os.makedirs(target_dir, exist_ok=True)

    uploaded = []
    skipped = []
    for file in files:
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            skipped.append(file.filename)
            continue
        safe_filename = os.path.basename(file.filename)
        dest_path = os.path.join(target_dir, safe_filename)
        contents = await file.read()
        with open(dest_path, "wb") as f:
            f.write(contents)
        uploaded.append(f"{safe_folder}/{safe_filename}" if safe_folder else safe_filename)

    doc_index.build()
    return {
        "status": "uploaded",
        "uploaded": uploaded,
        "skipped": skipped,
        "loaded_files": doc_index.loaded_files,
        "chunk_count": len(doc_index.chunks),
    }


class FolderRenameRequest(BaseModel):
    old_folder: str
    new_folder: str


@app.post("/documents/rename-folder")
def rename_document_folder(payload: FolderRenameRequest, username: str = Depends(verify_credentials)):
    """문서 폴더 이름을 바꾼다. 폴더 안의 파일들은 그대로 유지된 채 폴더명만 바뀐다."""
    old_safe = _sanitize_folder(payload.old_folder)
    new_safe = _sanitize_folder(payload.new_folder)
    if not old_safe:
        raise HTTPException(status_code=400, detail="기본 위치 폴더는 이름을 바꿀 수 없습니다.")
    if not new_safe:
        raise HTTPException(status_code=400, detail="새 폴더명을 입력해주세요.")

    old_path = os.path.normpath(os.path.join(doc_index.docs_dir, old_safe))
    new_path = os.path.normpath(os.path.join(doc_index.docs_dir, new_safe))
    docs_dir_abs = os.path.abspath(doc_index.docs_dir)

    if not os.path.abspath(old_path).startswith(docs_dir_abs) or not os.path.abspath(new_path).startswith(docs_dir_abs):
        raise HTTPException(status_code=400, detail="잘못된 폴더 경로입니다.")
    if not os.path.isdir(old_path):
        raise HTTPException(status_code=404, detail="존재하지 않는 폴더입니다.")
    if os.path.exists(new_path):
        raise HTTPException(status_code=400, detail="이미 같은 이름의 폴더가 있습니다.")

    os.makedirs(os.path.dirname(new_path) or docs_dir_abs, exist_ok=True)
    os.rename(old_path, new_path)

    # 이름을 바꾼 폴더가 비운 상위 폴더가 있으면 정리 (docs_dir 자체는 남겨둠)
    parent = os.path.dirname(old_path)
    while os.path.abspath(parent) != docs_dir_abs and os.path.isdir(parent) and not os.listdir(parent):
        empty = parent
        parent = os.path.dirname(parent)
        os.rmdir(empty)

    doc_index.build()
    return {"status": "renamed", "loaded_files": doc_index.loaded_files, "chunk_count": len(doc_index.chunks)}


@app.delete("/documents/{filepath:path}")
def delete_document(filepath: str, username: str = Depends(verify_credentials)):
    """docs/ 폴더(하위 폴더 포함)에서 파일을 삭제하고 인덱스를 다시 빌드한다."""
    # 경로 조작 방지: 정리된 경로가 docs_dir 밖으로 벗어나지 않는지 확인
    safe_relative = _sanitize_folder(filepath)
    full_path = os.path.normpath(os.path.join(doc_index.docs_dir, safe_relative))
    docs_dir_abs = os.path.abspath(doc_index.docs_dir)
    if not os.path.abspath(full_path).startswith(docs_dir_abs):
        raise HTTPException(status_code=400, detail="잘못된 파일 경로입니다.")
    if not os.path.exists(full_path):
        raise HTTPException(status_code=404, detail="존재하지 않는 파일입니다.")

    os.remove(full_path)

    # 파일 삭제 후 비어버린 상위 폴더는 정리 (docs_dir 자체는 남겨둠)
    parent = os.path.dirname(full_path)
    while os.path.abspath(parent) != docs_dir_abs and not os.listdir(parent):
        os.rmdir(parent)
        parent = os.path.dirname(parent)

    doc_index.build()
    return {"status": "deleted", "loaded_files": doc_index.loaded_files, "chunk_count": len(doc_index.chunks)}


@app.get("/")
def serve_chat_ui(request: Request):
    """브라우저용 채팅 UI 페이지. 로그인 세션이 없으면 로그인 페이지로 이동시킨다."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not _verify_session_token(token):
        return RedirectResponse(url="/login")
    return FileResponse("app/static/index.html")


@app.get("/login")
def serve_login_page(request: Request):
    """로그인 페이지. 이미 로그인되어 있으면 채팅 화면으로 바로 보낸다."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if _verify_session_token(token):
        return RedirectResponse(url="/")
    return FileResponse("app/static/login.html")


class LoginRequest(BaseModel):
    username: str
    password: str


# --- 로그인 무차별 대입(brute-force) 방지 -----------------------------
LOGIN_ATTEMPTS: dict[str, dict] = {}  # ip -> {"count", "window_start", "locked_until"}
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 15 * 60    # 15분 안에 실패가 누적되면
LOGIN_LOCKOUT_SECONDS = 15 * 60   # 15분간 잠금


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_login_rate_limit(ip: str):
    entry = LOGIN_ATTEMPTS.get(ip)
    if not entry:
        return
    now = time.time()
    if entry["locked_until"] > now:
        remaining_min = int((entry["locked_until"] - now) // 60) + 1
        raise HTTPException(
            status_code=429,
            detail=f"로그인 시도가 너무 많습니다. {remaining_min}분 후 다시 시도해주세요.",
        )


def _record_login_failure(ip: str):
    now = time.time()
    entry = LOGIN_ATTEMPTS.get(ip)
    if not entry or now - entry["window_start"] > LOGIN_WINDOW_SECONDS:
        entry = {"count": 0, "window_start": now, "locked_until": 0}
    entry["count"] += 1
    if entry["count"] >= MAX_LOGIN_ATTEMPTS:
        entry["locked_until"] = now + LOGIN_LOCKOUT_SECONDS
    LOGIN_ATTEMPTS[ip] = entry


def _record_login_success(ip: str):
    LOGIN_ATTEMPTS.pop(ip, None)
# ------------------------------------------------------------------


@app.post("/login")
def login(payload: LoginRequest, request: Request):
    """아이디/비밀번호 확인 후 세션 쿠키 발급. 반복 실패 시 일정 시간 잠긴다."""
    client_ip = _get_client_ip(request)
    _check_login_rate_limit(client_ip)

    role = users.verify_user(payload.username, payload.password)
    if role is None:
        _record_login_failure(client_ip)
        raise HTTPException(status_code=401, detail="아이디 또는 비밀번호가 올바르지 않습니다.")

    _record_login_success(client_ip)
    token = _create_session_token(payload.username, role)
    response = JSONResponse({"status": "ok"})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=True,  # HTTPS(nginx) 적용 완료 - 암호화된 연결에서만 쿠키가 오가도록 강화
        path="/",
    )
    return response


@app.get("/logout")
def logout():
    """세션 쿠키를 지우고 로그인 페이지로 이동"""
    response = RedirectResponse(url="/login")
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response


@app.get("/manifest.json")
def pwa_manifest():
    """PWA 설치(홈 화면에 추가)용 매니페스트. 회사명이 바뀌면 자동 반영된다."""
    return {
        "name": f"{COMPANY_NAME} Chatbot",
        "short_name": COMPANY_NAME[:12],
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f7f8fa",
        "theme_color": "#f7f8fa",
        "orientation": "portrait",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }


@app.get("/sessions")
def get_sessions(username: str = Depends(verify_credentials)):
    """이전 대화 목록 (본인 것만, 사이드바용)"""
    return {"sessions": db.list_sessions(username)}


@app.get("/sessions/search")
def search_sessions_endpoint(q: str = "", username: str = Depends(verify_credentials)):
    """키워드로 본인 과거 대화(제목+내용) 검색"""
    q = q.strip()
    if not q:
        return {"sessions": []}
    return {"sessions": db.search_sessions(username, q)}


@app.get("/sessions/{session_id}/messages")
def get_session_messages(session_id: str, username: str = Depends(verify_credentials)):
    """특정 대화의 전체 메시지 불러오기 (본인 대화이거나 주인 없는 대화만 허용)"""
    if not db.session_exists(session_id):
        raise HTTPException(status_code=404, detail="존재하지 않는 대화입니다.")
    owner = db.get_session_owner(session_id)
    if owner is not None and owner != username:
        raise HTTPException(status_code=403, detail="다른 사용자의 대화입니다.")
    return {"messages": db.get_messages(session_id)}


@app.delete("/sessions/{session_id}")
def delete_session(session_id: str, username: str = Depends(verify_credentials)):
    """대화 삭제 (본인 대화이거나 주인 없는 대화만 허용)"""
    if not db.session_exists(session_id):
        raise HTTPException(status_code=404, detail="존재하지 않는 대화입니다.")
    owner = db.get_session_owner(session_id)
    if owner is not None and owner != username:
        raise HTTPException(status_code=403, detail="다른 사용자의 대화입니다.")
    db.delete_session(session_id)
    return {"status": "deleted"}


class ReportRequest(BaseModel):
    session_id: str


REPORT_EXTRACTION_PROMPT = """아래는 품질관리 담당자와 AI 어시스턴트 간의 대화 기록입니다.
이 대화 내용을 바탕으로 "불량발생 및 원인 보고서"에 들어갈 항목을 추출해주세요.

다음 JSON 형식으로만 답하세요. 다른 설명이나 코드블록 표시 없이 순수 JSON만 출력하세요:
{
  "title": "보고서 제목 (예: OO부품 치수 불량)",
  "product_name": "제품명 (대화에 없으면 빈 문자열)",
  "defect_content": "불량 내용 - 무엇이 어떻게 불량인지 구체적으로",
  "cause_investigation": "원인 조사 - 조사 과정과 확인된 사실",
  "occurrence_cause": "발생원인 - 근본 원인을 한 문장으로 요약",
  "future_plan": "향후계획 - 재발 방지 대책이나 조치 계획"
}

대화에서 언급되지 않은 항목은 빈 문자열("")로 남겨두세요. 내용을 추측해서 지어내지 마세요."""


@app.post("/reports/defect/generate")
def generate_defect_report(req: ReportRequest, username: str = Depends(verify_credentials)):
    """대화 내용을 분석해 부적합 보고서(xlsx)를 자동 생성한다."""
    _check_budget()
    if not db.session_exists(req.session_id):
        raise HTTPException(status_code=404, detail="존재하지 않는 대화입니다.")
    owner = db.get_session_owner(req.session_id)
    if owner is not None and owner != username:
        raise HTTPException(status_code=403, detail="다른 사용자의 대화입니다.")

    messages = db.get_messages(req.session_id)
    if not messages:
        raise HTTPException(status_code=400, detail="대화 내용이 비어있습니다.")

    conversation_text = "\n\n".join(
        f"[{'담당자' if m['role'] == 'user' else 'AI'}] {m['content']}" for m in messages
    )

    try:
        response = client.messages.create(
            model=MODEL_NAME,
            max_tokens=1500,
            system=REPORT_EXTRACTION_PROMPT,
            messages=[{"role": "user", "content": conversation_text}],
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # API 호출이 성공한 시점에 바로 사용량을 기록한다. (이후 응답 파싱이 실패해도
    # Anthropic 쪽에는 이미 과금이 발생했으므로, 우리 집계도 여기서 반드시 남겨야 한다.)
    cost_usd = pricing.calculate_cost(MODEL_NAME, response.usage.input_tokens, response.usage.output_tokens)
    db.log_usage(req.session_id, MODEL_NAME, response.usage.input_tokens, response.usage.output_tokens, cost_usd)

    try:
        raw_text = "".join(block.text for block in response.content if block.type == "text").strip()
        # 혹시 모델이 코드블록으로 감싸서 응답한 경우 제거
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            raw_text = raw_text.split("\n", 1)[1] if "\n" in raw_text else raw_text
        fields = json.loads(raw_text)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="대화 내용에서 보고서 항목을 추출하지 못했습니다.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    _, filename = report_generator.generate_defect_report(fields)

    title = fields.get("title", "제목 없음")
    notifications.send_slack_message(
        SLACK_WEBHOOK_URL,
        f"📄 *부적합 보고서 생성* ({username})\n{title}",
    )

    return {"status": "generated", "filename": filename, "fields": fields}


@app.get("/reports/download/{filename}")
def download_report(filename: str, username: str = Depends(verify_credentials)):
    """생성된 보고서 파일 다운로드"""
    safe_filename = os.path.basename(filename)
    path = os.path.join(report_generator.REPORTS_DIR, safe_filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="존재하지 않는 파일입니다.")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=safe_filename,
    )


LEDGER_CLASSIFY_PROMPT = """아래는 품질관리 담당자와 AI 어시스턴트 간의 최근 대화입니다.
이 대화가 다음 다섯 가지 이력관리대장 중 하나에 해당하는 실제 업무 기록인지 판단하세요.

- incoming: 자재/부품 입고 시 수입검사 결과 (예: 입고된 자재 검사해서 합격/불합격 판정)
- customer_return: 고객사로부터 제품이 반송/반품된 경우
- process_defect: 생산 공정 중에 불량이 발생한 경우
- 4m_change: 4M(Man·Machine·Material·Method) 변경사항 - 작업자, 설비, 자재, 작업방법 등이
  변경된 경우 (예: 조립 방식 변경, 설비 교체, 자재 규격 변경, 공정 방법 개선 등)
- work_progress: 담당자 자신이 맡은 업무의 진행 상황을 알리는 경우 (예: "OO업무 진행 중입니다",
  "OO업무 시작했습니다", "OO업무 완료했습니다", "OO건 처리 완료" 등). 불량/반송/변경 같은
  품질 사건이 아니라, 그냥 "내가 지금 하고 있는/끝낸 업무"를 알리는 일반적인 업무 보고에 해당한다.
  부서가 업무량이 많아 바쁘니 다른 사람의 지원(도움)이 필요하다고 알리는 경우도 여기 포함되며,
  이때는 status를 "지원요청"으로 표시한다 (예: "지금 너무 바빠서 도와줄 사람이 필요해요",
  "일손이 부족합니다", "지원 요청드립니다").

다섯 가지 중 어디에도 해당하지 않거나(예: 단순 질문, 잡담, 정보 조회), 실제 기록으로 남길 만한
구체적인 내용이 아니라면 ledger_type을 null로 답하세요.

다음 JSON 형식으로만 답하세요. 다른 설명 없이 순수 JSON만 출력하세요:
{
  "ledger_type": "incoming" 또는 "customer_return" 또는 "process_defect" 또는 "4m_change" 또는 "work_progress" 또는 null,
  "fields": {
    ...ledger_type에 맞는 항목들 (아래 참고, 대화에 없는 항목은 빈 문자열)
  }
}

incoming 항목: material(자재명), spec(규격), supplier(공급업체), received_qty(입고수량),
  inspected_qty(검사수량), result(판정: 합격/불합격), defect_detail(불량내용), action(조치사항), inspector(검사자)
customer_return 항목: customer(고객사명), product(제품명), return_qty(반송수량), reason(반송사유),
  defect_detail(불량내용), cause(원인분석), action(조치결과), handler(처리담당자)
process_defect 항목: process(공정명), product(제품명), defect_qty(불량수량), defect_type(불량유형),
  cause(발생원인), action(조치사항), handler(담당자)
4m_change 항목: item(품명), spec(규격), department(발생부서), manager(담당자),
  complete_date(변경완료일, YYYY-MM-DD), before_state(변경전상태), after_state(변경후상태),
  reason(변경사유), management(관리/비고)
work_progress 항목: department(부서, 대화에서 알 수 없으면 빈 문자열), author(작성자, 대화에서
  알 수 없으면 빈 문자열 - 시스템이 로그인 계정으로 자동 채움), task_title(업무명을 짧게 요약.
  단, 사용자 메시지 위쪽에 "이미 등록해둔 업무 목록"이 참고로 제공된 경우, 지금 대화가 그 목록 중
  하나의 상태 변경(완료/해제 등)에 해당한다면 새로 요약하지 말고 그 목록의 task_title 문자열을
  정확히 그대로 사용한다), task_detail(진행 내용 상세), status(진행상태: 이제 막 시작/진행 중이면
  "진행중", 끝났다고 하면 "완료", 잠시 멈췄다고 하면 "보류", 바빠서 다른 사람의 도움이 필요하다고
  하면 "지원요청" 중 하나), remarks(비고)

ledger_type이 null이면 fields는 빈 객체({})로 답하세요."""


class LedgerClassifyRequest(BaseModel):
    session_id: str


@app.post("/ledgers/classify")
def classify_ledger(req: LedgerClassifyRequest, username: str = Depends(verify_credentials)):
    """최근 대화가 이력관리대장에 기록할 만한 내용인지 AI가 판단해서 알려준다."""
    # 이 기능은 사용자가 직접 요청한 게 아니라 백그라운드에서 자동으로 도는 기능이므로,
    # 예산 초과 시 에러를 띄우지 않고 조용히 건너뛴다.
    if MONTHLY_BUDGET_USD and MONTHLY_BUDGET_USD > 0:
        if db.get_usage_summary()["this_month"]["cost"] >= MONTHLY_BUDGET_USD:
            return {"ledger_type": None, "fields": {}}

    if not db.session_exists(req.session_id):
        raise HTTPException(status_code=404, detail="존재하지 않는 대화입니다.")
    owner = db.get_session_owner(req.session_id)
    if owner is not None and owner != username:
        return {"ledger_type": None, "fields": {}}  # 남의 대화는 조용히 건너뜀

    messages = db.get_messages(req.session_id)
    if not messages:
        return {"ledger_type": None, "fields": {}}

    # 최근 대화 일부만 사용 (너무 긴 전체 히스토리를 매번 분석하면 비용이 커짐)
    recent = messages[-6:]
    conversation_text = "\n\n".join(
        f"[{'담당자' if m['role'] == 'user' else 'AI'}] {m['content']}" for m in recent
    )

    # 이 사람이 이미 등록해둔, 아직 '완료'되지 않은 업무 목록을 함께 보여준다.
    # → "지원요청 해제됐어요"처럼 표현이 달라도, AI가 새 업무를 만들지 않고
    #    기존 업무명을 그대로 재사용해서 상태만 갱신하도록 유도한다.
    open_items = ledgers.work_progress_open_items(author=username, limit=15)
    if open_items:
        open_list_text = "\n".join(
            f"- 업무명: \"{it['task_title']}\" (부서: {it.get('department','')}, 현재 상태: {it.get('status','')})"
            for it in open_items
        )
        conversation_text += (
            "\n\n[참고: 이 담당자가 이미 등록해둔, 아직 완료되지 않은 업무 목록입니다.\n"
            "만약 최근 대화가 이 중 하나를 완료했거나(지원요청 해제 포함) 상태가 바뀌었다는 내용이면,\n"
            "새 업무명을 짓지 말고 아래 목록의 task_title과 정확히 동일한 문자열을 그대로 사용하세요.]\n"
            + open_list_text
        )

    try:
        response = client.messages.create(
            model=MODEL_NAME,
            max_tokens=600,
            system=LEDGER_CLASSIFY_PROMPT,
            messages=[{"role": "user", "content": conversation_text}],
        )
    except Exception:
        return {"ledger_type": None, "fields": {}}  # API 호출 자체가 실패 - 과금 없음

    # API 호출이 성공한 시점에 바로 사용량을 기록한다. (이후 응답 파싱이 실패해도
    # Anthropic 쪽에는 이미 과금이 발생했으므로, 우리 집계도 여기서 반드시 남겨야 한다.)
    cost_usd = pricing.calculate_cost(MODEL_NAME, response.usage.input_tokens, response.usage.output_tokens)
    db.log_usage(req.session_id, MODEL_NAME, response.usage.input_tokens, response.usage.output_tokens, cost_usd)

    try:
        raw_text = "".join(block.text for block in response.content if block.type == "text").strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            raw_text = raw_text.split("\n", 1)[1] if "\n" in raw_text else raw_text
        result = json.loads(raw_text)
    except Exception:
        return {"ledger_type": None, "fields": {}}

    ledger_type = result.get("ledger_type")
    if ledger_type not in ledgers.LEDGER_DEFINITIONS:
        return {"ledger_type": None, "fields": {}}

    fields = result.get("fields", {})
    if ledger_type == "work_progress":
        # 작성자는 항상 로그인 계정으로 정확히 채운다 (AI 추측 아님)
        if not fields.get("author"):
            fields["author"] = username
        # 부서는 계정에 등록된 값이 있으면 그걸 우선 사용하고,
        # 등록된 부서가 없을 때만 AI가 대화에서 추측한 값을 그대로 둔다.
        account_department = users.get_department(username)
        if account_department:
            fields["department"] = account_department

    return {
        "ledger_type": ledger_type,
        "label": ledgers.LEDGER_DEFINITIONS[ledger_type]["label"],
        "fields": fields,
    }


class LedgerAppendRequest(BaseModel):
    fields: dict


@app.post("/ledgers/{ledger_key}/append")
def append_ledger_row(ledger_key: str, req: LedgerAppendRequest, username: str = Depends(verify_credentials)):
    """이력관리대장에 새 행을 추가한다."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    row_number = ledgers.append_row(ledger_key, req.fields)
    total_rows = ledgers.get_row_count(ledger_key)

    label = ledgers.LEDGER_DEFINITIONS[ledger_key]["label"]
    id_fields = ledgers.IDENTIFY_FIELDS.get(ledger_key, [])
    highlight = next((req.fields[f] for f in id_fields if req.fields.get(f)), "")
    notifications.send_slack_message(
        SLACK_WEBHOOK_URL,
        f"📋 *{label}* 새 기록 (#{row_number}, {username})" + (f"\n{highlight}" if highlight else ""),
    )

    return {"status": "appended", "row_number": row_number, "total_rows": total_rows}


class NoticeCreateRequest(BaseModel):
    title: str
    content: str = ""
    importance: str = "일반"
    event_date: str = ""
    pinned: bool = False


@app.get("/notices")
def get_notices(username: str = Depends(verify_credentials)):
    """공지사항 목록을 반환한다 (전체 사용자 조회 가능, 만료된 일정 공지는 자동 제외)."""
    return {"items": notices.list_notices()}


@app.post("/notices")
def post_notice(payload: NoticeCreateRequest, username: str = Depends(verify_credentials)):
    """공지사항을 새로 등록한다 (전체 사용자 작성 가능, 삭제는 관리자만 가능)."""
    try:
        notice_id = notices.create_notice(
            payload.title, payload.content, username,
            importance=payload.importance, event_date=payload.event_date, pinned=payload.pinned,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    notifications.send_slack_message(
        SLACK_WEBHOOK_URL,
        f"📢 *새 공지사항* [{payload.importance}] {payload.title} ({username})",
    )
    return {"status": "created", "id": notice_id, "items": notices.list_notices()}


@app.delete("/notices/{notice_id}")
def remove_notice(notice_id: str, username: str = Depends(verify_admin)):
    """공지사항을 삭제한다 (관리자 전용). 실제로는 완전히 지우지 않고 '삭제됨'으로 표시만 한다."""
    try:
        notices.delete_notice(notice_id, deleted_by=username)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"status": "deleted", "items": notices.list_notices()}


@app.get("/ledgers/work-progress/history")
def get_work_progress_history(department: str, author: str, task_title: str, username: str = Depends(verify_credentials)):
    """특정 업무의 전체 상태 변경 이력(타임라인)을 반환한다."""
    return {"items": ledgers.work_progress_history(department, author, task_title)}


@app.get("/ledgers/work-progress-current")
def get_work_progress_current(username: str = Depends(verify_credentials)):
    """부서별로 지금 진행/완료 상태인 업무 현황판을 반환한다.
    사용자가 대시보드에서 '지우기'한 항목은 (같은 업무가 다시 기록되지 않은 이상) 제외한다."""
    dismissed = db.get_dismissed_work_progress_map()
    items = ledgers.work_progress_current_status(limit=200)
    if dismissed:
        items = [
            r for r in items
            if dismissed.get((r.get("department", ""), r.get("author", ""), r.get("task_title", ""))) != r.get("row_number")
        ]
    return {"items": items[:60]}


class WorkProgressDismiss(BaseModel):
    department: str
    author: str
    task_title: str
    row_number: int


@app.post("/ledgers/work-progress/dismiss")
def dismiss_work_progress_item(payload: WorkProgressDismiss, username: str = Depends(verify_credentials)):
    """완료된 업무 항목을 대시보드 화면에서만 지운다 (엑셀 이력은 그대로 남음).
    같은 업무가 나중에 다시 기록되면(row_number가 바뀌면) 자동으로 다시 보이게 된다."""
    if not payload.task_title.strip():
        raise HTTPException(status_code=400, detail="업무명이 없습니다.")
    db.dismiss_work_progress_item(
        payload.department, payload.author, payload.task_title, payload.row_number, username,
    )
    return {"status": "dismissed"}


class WorkProgressUndismiss(BaseModel):
    department: str
    author: str
    task_title: str


@app.post("/ledgers/work-progress/undismiss")
def undismiss_work_progress_item(payload: WorkProgressUndismiss, username: str = Depends(verify_credentials)):
    """방금 지운 업무 항목을 다시 대시보드에 보이게 되돌린다 (실행취소용)."""
    db.undismiss_work_progress_item(payload.department, payload.author, payload.task_title)
    return {"status": "restored"}


@app.get("/ledgers/{ledger_key}/recent")
def get_ledger_recent(ledger_key: str, limit: int = 8, username: str = Depends(verify_credentials)):
    """대장의 최근 기록 몇 건만 간단히 반환한다 (대시보드 미니 리스트용)."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    return {"items": ledgers.recent_rows(ledger_key, min(max(limit, 1), 30))}


@app.get("/ledgers/{ledger_key}/stats")
def get_ledger_stats(ledger_key: str, username: str = Depends(verify_credentials)):
    """이력관리대장 통계를 반환한다 (현재는 업무진행현황 대장만 지원)."""
    if ledger_key != "work_progress":
        raise HTTPException(status_code=404, detail="통계를 지원하지 않는 대장입니다.")
    return ledgers.work_progress_stats()


class WorkProgressStatusUpdate(BaseModel):
    department: str
    author: str
    task_title: str
    status: str


@app.post("/ledgers/work-progress/set-status")
def set_work_progress_status(payload: WorkProgressStatusUpdate, username: str = Depends(verify_credentials)):
    """대시보드에서 버튼(드롭다운)으로 업무 상태를 직접 변경한다.
    채팅으로 기록할 때와 동일하게, 새 행을 추가하는 방식으로 처리한다 (기존 append-only 구조 재사용).
    같은 부서·작성자·업무명이면 현황판에서 자동으로 최신 상태 하나로 합쳐진다."""
    if payload.status not in ("지원요청", "진행중", "완료", "보류"):
        raise HTTPException(status_code=400, detail="올바르지 않은 상태값입니다.")
    if not payload.task_title.strip():
        raise HTTPException(status_code=400, detail="업무명이 없습니다.")

    row_number = ledgers.append_row("work_progress", {
        "department": payload.department,
        "author": payload.author,
        "task_title": payload.task_title,
        "task_detail": f"(대시보드에서 {username}님이 상태를 '{payload.status}'(으)로 변경)",
        "status": payload.status,
    })

    notifications.send_slack_message(
        SLACK_WEBHOOK_URL,
        f"📋 *업무진행현황 대장* 상태 변경 (#{row_number}, {username})\n"
        f"{payload.task_title} → {payload.status}",
    )

    return {"status": "updated", "row_number": row_number}


@app.get("/ledgers")
def list_ledgers(username: str = Depends(verify_credentials)):
    """세 가지 대장의 현재 기록 건수를 조회한다."""
    return {
        key: {"label": definition["label"], "row_count": ledgers.get_row_count(key)}
        for key, definition in ledgers.LEDGER_DEFINITIONS.items()
    }


@app.get("/ledgers/{ledger_key}/download")
def download_ledger(ledger_key: str, username: str = Depends(verify_credentials)):
    """누적된 이력관리대장 엑셀 파일을 다운로드한다."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    path = ledgers.ensure_ledger_exists(ledger_key)
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=ledgers.LEDGER_DEFINITIONS[ledger_key]["filename"],
    )


@app.get("/ledgers/{ledger_key}/rows")
def get_ledger_rows(ledger_key: str, username: str = Depends(verify_credentials)):
    """대장에 기록된 전체 행 목록을 조회한다 (삭제 UI 등에서 사용)."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    return {"rows": ledgers.read_rows(ledger_key)}


@app.delete("/ledgers/{ledger_key}/rows/{row_number}")
def delete_ledger_row(ledger_key: str, row_number: int, username: str = Depends(verify_credentials)):
    """특정 번호의 행을 삭제한다."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    try:
        total = ledgers.delete_row(ledger_key, row_number)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if ledger_key == "work_progress":
        # 행이 삭제되면 대장의 남은 행 번호가 전부 재번호매김된다. 예전 '대시보드 숨김' 기록이
        # 엉뚱한(재번호매김된) 행을 가리키게 되어 새로 등록한 다른 업무를 잘못 숨길 수 있으므로,
        # 안전하게 숨김 기록을 초기화한다 (숨겨뒀던 항목은 다시 보이게 되고, 필요하면 재지정 가능).
        db.clear_dismissed_work_progress()
    return {"status": "deleted", "total_rows": total}


@app.delete("/ledgers/{ledger_key}/rows")
def delete_all_ledger_rows(ledger_key: str, username: str = Depends(verify_admin)):
    """대장의 모든 기록을 한 번에 삭제하고 빈 대장(헤더만)으로 되돌린다.
    잘못 업로드된 대량의 데이터를 지우고 다시 가져올 때 쓰는 기능이라, 되돌릴 수 없고 관리자만 사용할 수 있다."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    before = ledgers.get_row_count(ledger_key)
    total = ledgers.delete_all_rows(ledger_key)
    if ledger_key == "work_progress":
        # 대장이 통째로 비워졌으니, 예전 항목에 대한 '대시보드 숨김' 기록도 의미가 없어져서 같이 정리한다.
        db.clear_dismissed_work_progress()

    notifications.send_slack_message(
        SLACK_WEBHOOK_URL,
        f"🗑️ *{ledgers.LEDGER_DEFINITIONS[ledger_key]['label']}* 전체 삭제됨 "
        f"({before}건 → 0건, {username}님이 실행)",
    )
    return {"status": "deleted_all", "deleted_count": before, "total_rows": total}


@app.post("/ledgers/{ledger_key}/import")
async def import_ledger_rows(ledger_key: str, file: UploadFile = File(...), username: str = Depends(verify_credentials)):
    """기존에 쓰던 엑셀 대장을 업로드하면, 헤더가 일치하는 열을 찾아 일괄로 가져온다."""
    if ledger_key not in ledgers.LEDGER_DEFINITIONS:
        raise HTTPException(status_code=404, detail="존재하지 않는 대장입니다.")
    if not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="xlsx 엑셀 파일만 가져올 수 있습니다.")

    os.makedirs(ledgers.LEDGERS_DIR, exist_ok=True)
    tmp_path = os.path.join(ledgers.LEDGERS_DIR, f"_import_{uuid.uuid4().hex}.xlsx")
    contents = await file.read()
    with open(tmp_path, "wb") as f:
        f.write(contents)

    try:
        imported, unmatched = ledgers.import_rows_from_file(ledger_key, tmp_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"파일을 읽지 못했습니다: {e}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    return {
        "status": "imported",
        "imported_count": imported,
        "unmatched_headers": unmatched,
        "total_rows": ledgers.get_row_count(ledger_key),
    }


@app.get("/usage/summary")
def usage_summary(username: str = Depends(verify_credentials)):
    """이번 달 누적 비용, 전체 누적 비용, 최근 30일 일별 사용량"""
    return db.get_usage_summary()


@app.get("/images/{filename}")
def get_image(filename: str, username: str = Depends(verify_credentials)):
    """대화에 첨부됐던 이미지를 다시 조회 (히스토리 표시용)"""
    safe_filename = os.path.basename(filename)
    path = os.path.join(IMAGES_DIR, safe_filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="존재하지 않는 이미지입니다.")
    return FileResponse(path)


class SettingsUpdate(BaseModel):
    company_name: str | None = None
    system_prompt: str | None = None
    model_name: str | None = None
    max_tokens: int | None = None
    monthly_budget_usd: float | None = None  # 0이면 한도 없음
    slack_webhook_url: str | None = None  # 빈 문자열이면 슬랙 알림 끄기


@app.get("/admin/settings")
def get_admin_settings(username: str = Depends(verify_admin)):
    """현재 설정값 조회 (관리자 전용)"""
    return {
        "company_name": COMPANY_NAME,
        "system_prompt": SYSTEM_PROMPT,
        "model_name": MODEL_NAME,
        "max_tokens": MAX_TOKENS,
        "monthly_budget_usd": MONTHLY_BUDGET_USD,
        "slack_webhook_url": SLACK_WEBHOOK_URL,
    }


@app.post("/admin/settings")
def update_admin_settings(payload: SettingsUpdate, username: str = Depends(verify_admin)):
    """브라우저에서 회사명/프롬프트/모델/예산 한도/슬랙 알림을 변경 (관리자 전용). data/settings.json에
    저장되어 컨테이너를 재시작/재빌드해도 유지된다."""
    global COMPANY_NAME, SYSTEM_PROMPT, MODEL_NAME, MAX_TOKENS, MONTHLY_BUDGET_USD, SLACK_WEBHOOK_URL

    if payload.company_name is not None and payload.company_name.strip():
        COMPANY_NAME = payload.company_name.strip()
    if payload.system_prompt is not None and payload.system_prompt.strip():
        SYSTEM_PROMPT = payload.system_prompt.strip()
    if payload.model_name is not None and payload.model_name.strip():
        MODEL_NAME = payload.model_name.strip()
    if payload.max_tokens is not None:
        if payload.max_tokens < 128 or payload.max_tokens > 8000:
            raise HTTPException(status_code=400, detail="최대 답변 길이는 128~8000 사이여야 합니다.")
        MAX_TOKENS = payload.max_tokens
    if payload.monthly_budget_usd is not None:
        if payload.monthly_budget_usd < 0:
            raise HTTPException(status_code=400, detail="예산 한도는 0 이상이어야 합니다.")
        MONTHLY_BUDGET_USD = payload.monthly_budget_usd
    if payload.slack_webhook_url is not None:
        SLACK_WEBHOOK_URL = payload.slack_webhook_url.strip()

    _persist_settings()
    return {
        "status": "updated",
        "company_name": COMPANY_NAME,
        "system_prompt": SYSTEM_PROMPT,
        "model_name": MODEL_NAME,
        "max_tokens": MAX_TOKENS,
        "monthly_budget_usd": MONTHLY_BUDGET_USD,
        "slack_webhook_url": SLACK_WEBHOOK_URL,
    }


@app.get("/me")
def get_me(username: str = Depends(verify_credentials)):
    """현재 로그인한 사용자 정보 (아이디, 역할)"""
    return {"username": username, "role": users.get_role(username)}


class PasswordChangeRequest(BaseModel):
    new_password: str


@app.post("/me/password")
def change_my_password(payload: PasswordChangeRequest, username: str = Depends(verify_credentials)):
    """본인 비밀번호 변경 (관리자/일반 사용자 모두 가능). 변경 즉시 기존 세션은 무효화된다."""
    if len(payload.new_password.strip()) < 4:
        raise HTTPException(status_code=400, detail="비밀번호는 4자 이상이어야 합니다.")
    try:
        users.change_password(username, payload.new_password.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "updated"}


class UserCreateRequest(BaseModel):
    username: str
    password: str
    role: str = "user"
    department: str = ""


@app.get("/admin/users")
def list_all_users(username: str = Depends(verify_admin)):
    """전체 사용자 목록 조회 (관리자 전용)"""
    return {"users": users.list_users()}


@app.post("/admin/users")
def create_new_user(payload: UserCreateRequest, username: str = Depends(verify_admin)):
    """새 사용자 계정 생성 (관리자 전용)"""
    try:
        users.create_user(payload.username.strip(), payload.password.strip(), payload.role, payload.department.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "created", "users": users.list_users()}


class UserDepartmentRequest(BaseModel):
    department: str


@app.post("/admin/users/{target_username}/department")
def update_user_department(target_username: str, payload: UserDepartmentRequest, username: str = Depends(verify_admin)):
    """기존 사용자의 소속 부서를 등록/수정한다 (관리자 전용).
    등록해두면, 업무진행현황 대장에 기록할 때 부서가 자동으로 채워진다."""
    try:
        users.set_department(target_username, payload.department)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "updated", "users": users.list_users()}


@app.delete("/admin/users/{target_username}")
def delete_existing_user(target_username: str, username: str = Depends(verify_admin)):
    """사용자 계정 삭제 (관리자 전용). 마지막 관리자 계정은 삭제할 수 없다."""
    if target_username == username:
        raise HTTPException(status_code=400, detail="본인 계정은 삭제할 수 없습니다.")
    try:
        users.delete_user(target_username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "deleted", "users": users.list_users()}


# /static/... 경로로 CSS/JS 등 정적 파일도 서빙 가능하도록 마운트
app.mount("/static", StaticFiles(directory="app/static"), name="static")


def _prepare_chat_request(req: ChatRequest, username: str):
    """/chat, /chat/stream이 공통으로 쓰는 준비 단계:
    RAG 검색 → 시스템 프롬프트 구성 → 이미지 저장 → 세션 생성/기록 → API 메시지 구성"""
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages가 비어있습니다.")

    last_message = req.messages[-1]
    last_user_message = last_message.content or "이 사진을 분석해서 불량 여부와 특이사항을 알려주세요."

    # 관련성 기준(min_score)을 기본값(0.05)보다 높여서, "그나마 제일 비슷한" 수준의
    # 약한 매칭까지 억지로 끌어오지 않도록 한다. 업무진행현황 등록처럼 문서 조회가
    # 필요 없는 메시지에서 엉뚱한 문서가 매번 딸려 들어가 입력 토큰이 커지는 걸 방지한다.
    results = doc_index.search(last_user_message, top_k=3, min_score=0.15)
    used_sources = sorted({source for _, source, _ in results})

    context_blocks = []
    if results:
        doc_context = "\n\n---\n\n".join(
            f"[출처: {source}]\n{chunk}" for chunk, source, score in results
        )
        context_blocks.append(
            "아래는 질문과 관련된 사내 문서 발췌입니다. 답변할 때 이 내용을 우선적으로 참고하세요.\n\n"
            f"{doc_context}"
        )

    # 질문이 이력관리대장(입고검사/고객반송/공정불량) 관련으로 보이면 최근 기록도 함께 참고시킨다.
    relevant_ledger_keys = ledgers.relevant_ledgers_for_query(last_user_message)
    if relevant_ledger_keys:
        ledger_context = "\n\n".join(
            ledgers.format_ledger_context(k, query=last_user_message) for k in relevant_ledger_keys
        )
        context_blocks.append(
            "아래는 사내 이력관리대장에 실제로 기록된 데이터입니다. 이력/과거 사례에 대한 질문이면 "
            "이 데이터를 근거로 답변하세요. 표시된 것보다 더 오래된 기록은 여기 포함되지 않았을 수 있다는 점을 "
            "필요시 언급하세요.\n\n"
            f"{ledger_context}"
        )
        used_sources = used_sources + [
            f"{ledgers.LEDGER_DEFINITIONS[k]['label']} (이력대장)" for k in relevant_ledger_keys
        ]

    # 질문이 공지사항을 찾는 내용으로 보이면, 현재 유효한 공지 목록도 함께 참고시킨다.
    if notices.notices_relevant_for_query(last_user_message):
        context_blocks.append(
            "아래는 사내에 현재 등록되어 있는 공지사항입니다. 공지/알림/일정 공유에 대한 질문이면 "
            "이 내용을 근거로 답변하세요.\n\n"
            f"{notices.format_notices_context()}"
        )
        used_sources = used_sources + ["공지사항"]

    if context_blocks:
        system_prompt = f"{SYSTEM_PROMPT}\n\n" + "\n\n===\n\n".join(context_blocks)
    else:
        system_prompt = SYSTEM_PROMPT

    image_path = None
    if last_message.image_base64:
        if last_message.image_media_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(status_code=400, detail="지원하지 않는 이미지 형식입니다.")
        try:
            image_bytes = base64.b64decode(last_message.image_base64)
        except Exception:
            raise HTTPException(status_code=400, detail="이미지 데이터를 읽을 수 없습니다.")
        if len(image_bytes) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=400, detail="이미지 용량이 너무 큽니다. (최대 10MB)")

        os.makedirs(IMAGES_DIR, exist_ok=True)
        ext = last_message.image_media_type.split("/")[-1]
        image_path = f"{uuid.uuid4().hex}.{ext}"
        with open(os.path.join(IMAGES_DIR, image_path), "wb") as f:
            f.write(image_bytes)

    session_id = req.session_id
    if not session_id or not db.session_exists(session_id):
        session_id = db.create_session(username, last_user_message)
    else:
        owner = db.get_session_owner(session_id)
        if owner is not None and owner != username:
            raise HTTPException(status_code=403, detail="다른 사용자의 대화입니다.")
    db.save_message(session_id, "user", last_user_message, image_path=image_path)

    api_messages = []
    messages_for_api = req.messages
    if MAX_HISTORY_MESSAGES > 0 and len(messages_for_api) > MAX_HISTORY_MESSAGES:
        # 오래된 대화는 API로 보내지 않고 최근 부분만 보낸다 (비용 절감 목적).
        # DB에는 이미 위에서 전체 대화가 저장되었으므로, 대화 기록 자체는 그대로 남는다.
        messages_for_api = messages_for_api[-MAX_HISTORY_MESSAGES:]
        # Claude API는 반드시 user 메시지로 시작해야 하므로, 자르고 난 뒤 맨 앞이
        # assistant면 하나 더 제거해서 user로 시작하도록 맞춘다.
        if messages_for_api and messages_for_api[0].role != "user":
            messages_for_api = messages_for_api[1:]
    for m in messages_for_api:
        if m.image_base64 and m.image_media_type:
            api_messages.append({
                "role": m.role,
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": m.image_media_type,
                            "data": m.image_base64,
                        },
                    },
                    {"type": "text", "text": m.content or "이 사진을 분석해서 불량 여부와 특이사항을 알려주세요."},
                ],
            })
        else:
            api_messages.append({"role": m.role, "content": m.content})

    return session_id, system_prompt, api_messages, used_sources


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest, username: str = Depends(verify_credentials)):
    _check_budget()
    session_id, system_prompt, api_messages, used_sources = _prepare_chat_request(req, username)

    try:
        response = client.messages.create(
            model=MODEL_NAME,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            messages=api_messages,
        )
        reply_text = "".join(
            block.text for block in response.content if block.type == "text"
        )
        db.save_message(session_id, "assistant", reply_text, sources=used_sources)

        input_tokens = response.usage.input_tokens
        output_tokens = response.usage.output_tokens
        cost_usd = pricing.calculate_cost(MODEL_NAME, input_tokens, output_tokens)
        db.log_usage(session_id, MODEL_NAME, input_tokens, output_tokens, cost_usd)

        return ChatResponse(reply=reply_text, session_id=session_id, sources=used_sources)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/chat/stream")
def chat_stream(req: ChatRequest, username: str = Depends(verify_credentials)):
    """실시간 스트리밍 답변. NDJSON(줄바꿈으로 구분된 JSON)으로 이벤트를 순서대로 내려보낸다:
    {"type":"meta", ...} → {"type":"delta","text":"..."} 여러 번 → {"type":"done"} (또는 "error")"""
    _check_budget()
    session_id, system_prompt, api_messages, used_sources = _prepare_chat_request(req, username)

    def event_generator():
        yield json.dumps({"type": "meta", "session_id": session_id, "sources": used_sources}, ensure_ascii=False) + "\n"

        full_text = ""
        try:
            with client.messages.stream(
                model=MODEL_NAME,
                max_tokens=MAX_TOKENS,
                system=system_prompt,
                messages=api_messages,
            ) as stream:
                for text_chunk in stream.text_stream:
                    full_text += text_chunk
                    yield json.dumps({"type": "delta", "text": text_chunk}, ensure_ascii=False) + "\n"
                final_message = stream.get_final_message()

            db.save_message(session_id, "assistant", full_text, sources=used_sources)

            input_tokens = final_message.usage.input_tokens
            output_tokens = final_message.usage.output_tokens
            cost_usd = pricing.calculate_cost(MODEL_NAME, input_tokens, output_tokens)
            db.log_usage(session_id, MODEL_NAME, input_tokens, output_tokens, cost_usd)

            yield json.dumps({"type": "done"}) + "\n"
        except Exception as e:
            yield json.dumps({"type": "error", "detail": str(e)}, ensure_ascii=False) + "\n"

    return StreamingResponse(event_generator(), media_type="application/x-ndjson")
