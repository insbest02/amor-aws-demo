"""
지원요청 리마인더
- '지원요청' 상태로 등록된 지 일정 시간이 지나도록 해결되지 않은 업무를 찾아,
  슬랙으로 다시 한번 알려준다.
- 이 스크립트 자체는 FastAPI 서버와 별도로, cron으로 주기적(예: 2시간마다)으로 실행한다.
  → cron 실행 주기 자체가 "얼마나 자주 재알림할지"를 결정하므로, 별도의 중복 방지 로직이 필요 없다.
"""
import os
import json

from app import ledgers
from app import notifications

# main.py와 동일한 방식으로: .env 기본값 → 관리자 설정(settings.json)이 있으면 그걸로 덮어쓴다.
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
SETTINGS_PATH = os.getenv("SETTINGS_PATH", "/app/data/settings.json")
if os.path.exists(SETTINGS_PATH):
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            saved = json.load(f)
        SLACK_WEBHOOK_URL = saved.get("slack_webhook_url", SLACK_WEBHOOK_URL)
    except Exception:
        pass

# 등록된 지 이 시간(분) 이상 지난 '지원요청'만 리마인더 대상으로 삼는다. 기본 2시간.
REMINDER_MIN_MINUTES = int(os.getenv("REMINDER_MIN_MINUTES", "120"))


def main():
    if not SLACK_WEBHOOK_URL:
        print("[reminder] SLACK_WEBHOOK_URL이 설정되어 있지 않아 리마인더를 건너뜁니다.")
        return

    stale_items = ledgers.work_progress_stale_support_requests(min_minutes=REMINDER_MIN_MINUTES)
    if not stale_items:
        print("[reminder] 방치된 지원요청 없음.")
        return

    for item in stale_items:
        hours = item["age_minutes"] // 60
        minutes = item["age_minutes"] % 60
        elapsed_text = f"{hours}시간 {minutes}분" if hours else f"{minutes}분"
        sent = notifications.send_slack_message(
            SLACK_WEBHOOK_URL,
            f"⏰ *지원요청 미해결 알림* (등록 후 {elapsed_text} 경과)\n"
            f"부서: {item.get('department','미지정')} / 요청자: {item.get('author','')}\n"
            f"업무: {item.get('task_title','')}\n"
            "아직 도움이 필요하신가요? 대시보드에서 상태를 확인해주세요.",
        )
        print(f"[reminder] {'전송됨' if sent else '전송 실패'}: {item.get('task_title')} ({elapsed_text} 경과)")


if __name__ == "__main__":
    main()
