"""
사용자 계정 관리 모듈
- 여러 사용자가 각자 아이디/비밀번호로 로그인할 수 있도록 지원한다.
- 비밀번호는 원문 그대로 저장하지 않고, 솔트(salt) + PBKDF2 해시로 저장한다.
"""
import os
import json
import hashlib
import hmac
from datetime import datetime

USERS_PATH = os.getenv("USERS_PATH", "/app/data/users.json")
PBKDF2_ITERATIONS = 100_000


def _hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return salt.hex() + ":" + dk.hex()


def _verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, hash_hex = stored.split(":")
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def _load() -> list[dict]:
    if not os.path.exists(USERS_PATH):
        return []
    try:
        with open(USERS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save(users: list[dict]):
    os.makedirs(os.path.dirname(USERS_PATH), exist_ok=True)
    with open(USERS_PATH, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)


def ensure_default_admin(username: str, password: str):
    """users.json이 아직 없으면(최초 실행), 기존 로그인 정보를 그대로 첫 관리자 계정으로 만든다."""
    if _load():
        return
    _save([{
        "username": username,
        "password_hash": _hash_password(password),
        "role": "admin",
        "created_at": datetime.utcnow().isoformat(),
    }])


def verify_user(username: str, password: str) -> str | None:
    """로그인 성공 시 역할("admin"/"user")을 반환, 실패하면 None."""
    for u in _load():
        if u["username"] == username:
            return u["role"] if _verify_password(password, u["password_hash"]) else None
    return None


def get_role(username: str) -> str | None:
    for u in _load():
        if u["username"] == username:
            return u["role"]
    return None


def password_fingerprint(username: str) -> str:
    """세션 토큰에 넣는 짧은 지문. 비밀번호가 바뀌면 값이 달라져 기존 세션이 자동 무효화된다."""
    for u in _load():
        if u["username"] == username:
            return hashlib.sha256(u["password_hash"].encode()).hexdigest()[:16]
    return ""


def list_users() -> list[dict]:
    return [
        {"username": u["username"], "role": u["role"], "department": u.get("department", ""),
         "created_at": u.get("created_at", "")}
        for u in _load()
    ]


def create_user(username: str, password: str, role: str = "user", department: str = ""):
    username = username.strip()
    if not username or not password:
        raise ValueError("아이디와 비밀번호를 모두 입력해주세요.")
    if role not in ("admin", "user"):
        role = "user"
    users = _load()
    if any(u["username"] == username for u in users):
        raise ValueError("이미 존재하는 아이디입니다.")
    users.append({
        "username": username,
        "password_hash": _hash_password(password),
        "role": role,
        "department": department.strip(),
        "created_at": datetime.utcnow().isoformat(),
    })
    _save(users)


def get_department(username: str) -> str:
    """계정에 등록된 소속 부서를 반환한다. 없으면 빈 문자열."""
    for u in _load():
        if u["username"] == username:
            return u.get("department", "")
    return ""


def set_department(username: str, department: str):
    users = _load()
    found = False
    for u in users:
        if u["username"] == username:
            u["department"] = department.strip()
            found = True
    if not found:
        raise ValueError("존재하지 않는 사용자입니다.")
    _save(users)


def delete_user(username: str):
    users = _load()
    remaining = [u for u in users if u["username"] != username]
    if len(remaining) == len(users):
        raise ValueError("존재하지 않는 사용자입니다.")
    if not any(u["role"] == "admin" for u in remaining):
        raise ValueError("최소 1명의 관리자 계정은 남아있어야 합니다.")
    _save(remaining)


def change_password(username: str, new_password: str):
    if not new_password:
        raise ValueError("새 비밀번호를 입력해주세요.")
    users = _load()
    found = False
    for u in users:
        if u["username"] == username:
            u["password_hash"] = _hash_password(new_password)
            found = True
    if not found:
        raise ValueError("존재하지 않는 사용자입니다.")
    _save(users)
