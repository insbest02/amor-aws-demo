"""
Claude API 모델별 가격표 (백만 토큰당 USD, 2026-07-31 기준 확인된 공식 가격)
- 출처: https://platform.claude.com/docs/en/about-claude/pricing
- Sonnet 5는 2026-08-31까지 프로모션가($2/$10), 이후 정가($3/$15)로 자동 전환됨.
- 가격은 주기적으로 바뀔 수 있으니, 실제 청구 금액과 차이가 크면 위 공식 문서에서 최신 값을 확인할 것.
"""
from datetime import date

SONNET5_PROMO_END = date(2026, 8, 31)

# (입력 $/1M tokens, 출력 $/1M tokens)
PRICING_TABLE = {
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-mythos-5": (10.00, 50.00),
}

DEFAULT_PRICING = (3.00, 15.00)  # 알 수 없는 모델명일 경우 Sonnet 계열 가격으로 추정


def _sonnet5_pricing() -> tuple[float, float]:
    return (2.00, 10.00) if date.today() <= SONNET5_PROMO_END else (3.00, 15.00)


def get_pricing(model: str) -> tuple[float, float]:
    if model.startswith("claude-sonnet-5"):
        return _sonnet5_pricing()
    return PRICING_TABLE.get(model, DEFAULT_PRICING)


def calculate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = get_pricing(model)
    return (input_tokens / 1_000_000) * input_price + (output_tokens / 1_000_000) * output_price
