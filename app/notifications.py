"""
슬랙(Slack) 알림 모듈
- Incoming Webhook 방식으로 슬랙 채널에 메시지를 보낸다.
- 실패해도(웹훅 미설정, 네트워크 오류 등) 메인 기능(채팅/보고서/이력기록)이 절대 멈추지 않도록
  항상 예외를 삼키고 조용히 실패한다 (best-effort).
"""
import json
import urllib.request
import urllib.error

TIMEOUT_SECONDS = 5


def send_slack_message(webhook_url: str | None, text: str) -> bool:
    """설정된 웹훅으로 슬랙 메시지를 보낸다. 성공 여부를 반환하되, 실패해도 예외를 던지지 않는다."""
    if not webhook_url:
        return False
    try:
        payload = json.dumps({"text": text}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status == 200
    except Exception:
        return False
