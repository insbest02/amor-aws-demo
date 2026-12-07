"""
이력관리대장 모듈
- 자재수입검사, 고객반송품, 공정불량 세 가지 대장을 관리한다.
- 부적합 보고서(report_generator.py)와 다르게, 매번 새 파일을 만드는 게 아니라
  하나의 누적 엑셀 파일에 행(row)을 계속 추가하는 방식이다.
"""
import os
import re
from datetime import datetime

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

LEDGERS_DIR = os.getenv("LEDGERS_DIR", "/app/data/ledgers")

# 각 대장의 정의: 내부 키 -> (표시명, 파일명, 컬럼 목록[(필드키, 헤더명, 너비)])
LEDGER_DEFINITIONS = {
    "incoming": {
        "label": "자재수입검사 이력관리대장",
        "filename": "자재수입검사_이력관리대장.xlsx",
        "columns": [
            ("date", "검사일자", 12),
            ("material", "자재명", 20),
            ("spec", "규격", 16),
            ("supplier", "공급업체", 16),
            ("received_qty", "입고수량", 10),
            ("inspected_qty", "검사수량", 10),
            ("result", "판정", 8),
            ("defect_detail", "불량내용", 30),
            ("action", "조치사항", 26),
            ("inspector", "검사자", 10),
            ("remarks", "비고", 16),
        ],
    },
    "customer_return": {
        "label": "고객반송품 이력관리대장",
        "filename": "고객반송품_이력관리대장.xlsx",
        "columns": [
            ("date", "접수일자", 12),
            ("customer", "고객사명", 18),
            ("product", "제품명", 20),
            ("return_qty", "반송수량", 10),
            ("reason", "반송사유", 24),
            ("defect_detail", "불량내용", 26),
            ("cause", "원인분석", 24),
            ("action", "조치결과", 24),
            ("handler", "처리담당자", 10),
            ("remarks", "비고", 16),
        ],
    },
    "process_defect": {
        "label": "공정불량 이력관리대장",
        "filename": "공정불량_이력관리대장.xlsx",
        "columns": [
            ("date", "발생일자", 12),
            ("process", "공정명", 16),
            ("product", "제품명", 20),
            ("defect_qty", "불량수량", 10),
            ("defect_type", "불량유형", 18),
            ("cause", "발생원인", 24),
            ("action", "조치사항", 26),
            ("handler", "담당자", 10),
            ("remarks", "비고", 16),
        ],
    },
    "4m_change": {
        "label": "4M변경사항 이력관리대장",
        "filename": "4M변경사항_이력관리대장.xlsx",
        "columns": [
            ("date", "변경기록일자", 12),
            ("item", "품명", 18),
            ("spec", "규격", 14),
            ("department", "발생부서", 12),
            ("manager", "담당자", 10),
            ("complete_date", "변경완료일", 12),
            ("before_state", "변경전상태", 20),
            ("after_state", "변경후상태", 20),
            ("reason", "변경사유", 22),
            ("management", "관리", 14),
        ],
    },
    "work_progress": {
        "label": "업무진행현황 대장",
        "filename": "업무진행현황_대장.xlsx",
        "columns": [
            ("date", "기록일자", 12),
            ("department", "부서", 12),
            ("author", "작성자", 10),
            ("task_title", "업무명", 24),
            ("task_detail", "진행내용", 30),
            ("status", "진행상태", 10),
            ("remarks", "비고", 16),
        ],
    },
}

HEADER_FILL = PatternFill(start_color="1C2A54", end_color="1C2A54", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)
CELL_ALIGN = Alignment(vertical="center", wrap_text=True)


def _ledger_path(key: str) -> str:
    definition = LEDGER_DEFINITIONS[key]
    os.makedirs(LEDGERS_DIR, exist_ok=True)
    return os.path.join(LEDGERS_DIR, definition["filename"])


def ensure_ledger_exists(key: str):
    """대장 파일이 없으면 헤더 행이 있는 새 파일을 만든다."""
    path = _ledger_path(key)
    if os.path.exists(path):
        return path

    definition = LEDGER_DEFINITIONS[key]
    columns = definition["columns"]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "이력"

    # 번호 컬럼 + 정의된 컬럼들
    headers = ["번호"] + [header for _, header, _ in columns]
    ws.append(headers)
    for col_idx, _ in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER

    ws.column_dimensions[get_column_letter(1)].width = 6
    for i, (_, _, width) in enumerate(columns, start=2):
        ws.column_dimensions[get_column_letter(i)].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"

    wb.save(path)
    return path


def append_row(key: str, fields: dict) -> int:
    """대장에 새 행을 추가하고, 추가 후 전체 행 개수(헤더 제외)를 반환한다."""
    path = ensure_ledger_exists(key)
    definition = LEDGER_DEFINITIONS[key]
    columns = definition["columns"]

    wb = openpyxl.load_workbook(path)
    ws = wb.active

    new_row_num = ws.max_row + 1
    row_index = new_row_num - 1  # 헤더 제외 순번

    row_values = [row_index]
    for field_key, header, _ in columns:
        value = fields.get(field_key, "")
        if field_key == "date" and not value:
            if key == "work_progress":
                # 업무진행현황은 "지원요청 후 몇 시간 지났는지" 리마인더 계산에 시각까지 필요해서
                # 다른 대장(날짜만)과 다르게 시:분까지 함께 기록한다.
                value = datetime.now().strftime("%Y-%m-%d %H:%M")
            else:
                value = datetime.now().strftime("%Y-%m-%d")
        row_values.append(value)

    ws.append(row_values)
    for col_idx in range(1, len(row_values) + 1):
        cell = ws.cell(row=new_row_num, column=col_idx)
        cell.border = THIN_BORDER
        cell.alignment = CELL_ALIGN

    ws.auto_filter.ref = f"A1:{get_column_letter(len(row_values))}{new_row_num}"
    wb.save(path)
    return row_index


def get_row_count(key: str) -> int:
    path = _ledger_path(key)
    if not os.path.exists(path):
        return 0
    wb = openpyxl.load_workbook(path, read_only=True)
    ws = wb.active
    count = max(0, ws.max_row - 1)
    wb.close()
    return count


def read_rows(key: str) -> list[dict]:
    """대장의 모든 행을 읽어온다 (헤더 제외). 삭제 UI 등에 사용."""
    path = _ledger_path(key)
    if not os.path.exists(path):
        return []
    columns = LEDGER_DEFINITIONS[key]["columns"]

    wb = openpyxl.load_workbook(path, read_only=True)
    ws = wb.active
    rows = []
    for excel_row in ws.iter_rows(min_row=2, values_only=True):
        if excel_row[0] is None:
            continue
        item = {"row_number": excel_row[0]}
        for idx, (field_key, _, _) in enumerate(columns, start=1):
            value = excel_row[idx] if idx < len(excel_row) else None
            item[field_key] = value if value is not None else ""
        rows.append(item)
    wb.close()
    return rows


def delete_row(key: str, row_number: int) -> int:
    """지정한 번호의 행을 삭제하고, 남은 행들의 번호를 1부터 다시 매긴다."""
    path = ensure_ledger_exists(key)
    wb = openpyxl.load_workbook(path)
    ws = wb.active

    target_physical_row = None
    for physical_row in range(2, ws.max_row + 1):
        if ws.cell(row=physical_row, column=1).value == row_number:
            target_physical_row = physical_row
            break

    if target_physical_row is None:
        raise ValueError("존재하지 않는 번호입니다.")

    ws.delete_rows(target_physical_row, 1)

    # 남은 행들의 번호를 순서대로 다시 매긴다 (빈 번호가 생기지 않도록)
    for i, physical_row in enumerate(range(2, ws.max_row + 1), start=1):
        ws.cell(row=physical_row, column=1).value = i

    ncols = len(LEDGER_DEFINITIONS[key]["columns"]) + 1
    ws.auto_filter.ref = f"A1:{get_column_letter(ncols)}{ws.max_row}"

    wb.save(path)
    return get_row_count(key)


def delete_all_rows(key: str) -> int:
    """대장의 모든 기록을 지우고 헤더만 남은 빈 대장으로 되돌린다. 되돌릴 수 없다."""
    path = _ledger_path(key)
    if os.path.exists(path):
        os.remove(path)
    ensure_ledger_exists(key)
    return get_row_count(key)


def import_rows_from_file(key: str, upload_path: str) -> tuple[int, list[str]]:
    """기존에 갖고 있던 엑셀 파일을 열어, 헤더 이름이 일치하는 열만 매칭해서
    대장에 일괄 추가한다.
    반환값: (성공적으로 추가된 행 수, 매칭되지 않아 무시된 열 헤더 목록)"""
    columns = LEDGER_DEFINITIONS[key]["columns"]
    header_to_key = {header: field_key for field_key, header, _ in columns}

    src_wb = openpyxl.load_workbook(upload_path, read_only=True)
    src_ws = src_wb.active

    header_row = next(src_ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    col_mapping = {}  # 원본 파일의 열 인덱스 -> 우리 대장의 필드키
    unmatched = []
    for idx, header_value in enumerate(header_row):
        if not header_value:
            continue
        header_str = str(header_value).strip()
        if header_str in header_to_key:
            col_mapping[idx] = header_to_key[header_str]
        elif header_str not in ("번호", "No", "No.", "no", "NO"):
            unmatched.append(header_str)

    imported = 0
    for row in src_ws.iter_rows(min_row=2, values_only=True):
        if all(v is None for v in row):
            continue
        fields = {}
        for idx, field_key in col_mapping.items():
            if idx < len(row) and row[idx] is not None:
                value = row[idx]
                if hasattr(value, "strftime"):  # 날짜형 셀은 문자열로 변환
                    value = value.strftime("%Y-%m-%d")
                fields[field_key] = value
        if fields:
            append_row(key, fields)
            imported += 1

    src_wb.close()
    return imported, unmatched


# --- 채팅 답변에서 이력대장 내용을 참고할 수 있도록 하는 검색/요약 -----------

# 질문에 이 키워드가 있으면 해당 대장을 관련있다고 판단한다.
LEDGER_KEYWORDS = {
    "incoming": ["입고", "수입검사", "자재검사", "자재 이력", "입고검사", "자재수입"],
    "customer_return": ["반송", "반품", "고객 클레임", "고객반송", "고객 반품"],
    "process_defect": ["공정불량", "생산 불량", "라인 불량", "공정 이력", "공정 불량"],
    "4m_change": ["4M", "4m", "변경사항", "변경관리", "변경 이력", "설비 변경", "작업방법 변경", "자재 변경"],
    "work_progress": ["업무 진행", "업무진행", "진행상황", "진행 상황", "업무 현황", "작업 현황", "업무 진척"],
}
# 특정 대장을 못 짚었지만 "실제 기록/데이터를 찾는 질문"으로 명확히 보이는 키워드만 포함한다.
# "이력", "관리대장"처럼 너무 흔한 단어는 넣지 않는다 - 사용법을 물어보는 질문에도 걸려서
# 전체 대장 데이터를 통째로 끌어오는 문제(비용 급증)가 생기기 때문.
GENERIC_LEDGER_KEYWORDS = ["불량 사례", "불량사례", "기록 찾아", "이력 조회", "기록 조회", "전체 이력"]
# 아래 단어가 포함되면 "사용법/팁을 물어보는 질문"으로 보고, 실제 데이터 조회 요청이 아니므로
# 대장 데이터를 아예 끌어오지 않는다 (불필요한 비용 방지).
META_QUESTION_KEYWORDS = ["팁", "사용법", "활용 방법", "활용법", "어떻게 써", "어떻게 사용", "가이드", "설명해줘"]


def relevant_ledgers_for_query(query: str) -> list[str]:
    """질문 텍스트를 보고 관련 있어 보이는 대장 키 목록을 반환한다."""
    if any(kw in query for kw in META_QUESTION_KEYWORDS):
        return []  # 사용법을 물어보는 질문에는 대장 데이터를 끌어오지 않는다

    matched = [key for key, keywords in LEDGER_KEYWORDS.items() if any(kw in query for kw in keywords)]
    if not matched and any(kw in query for kw in GENERIC_LEDGER_KEYWORDS):
        matched = list(LEDGER_DEFINITIONS.keys())  # 어느 대장인지 특정 못하면 전부 살짝 보여줌
    return matched


IDENTIFY_FIELDS = {
    "incoming": ["material", "supplier"],
    "customer_return": ["customer", "product"],
    "process_defect": ["process", "product"],
    "4m_change": ["item", "department"],
    "work_progress": ["task_title", "author"],
}
DEFECT_FOCUS_KEYWORDS = ["불량", "불합격", "부적합", "크랙", "찍힘", "결함", "하자", "스크래치"]


def recent_rows(key: str, limit: int = 8) -> list[dict]:
    """가장 최근에 추가된 행부터 limit개를 반환한다 (대시보드 미니 리스트용)."""
    rows = read_rows(key)
    return list(reversed(rows[-limit:]))


WP_STATUS_PRIORITY = {"지원요청": 0, "진행중": 1, "보류": 2, "완료": 3}


def work_progress_current_status(limit: int = 50) -> list[dict]:
    """(부서, 작성자, 업무명)이 같은 기록 중 가장 최근 것만 남겨서,
    지금 각 부서가 어떤 업무를 진행/완료했는지 현황판을 만든다.
    '지원요청' 상태는 가장 눈에 띄어야 하므로 최우선으로, 그다음은 최신순으로 정렬한다."""
    rows = read_rows("work_progress")
    latest = {}
    for r in rows:
        key = (r.get("department", ""), r.get("author", ""), r.get("task_title", ""))
        latest[key] = r  # 파일에 기록된 순서(오름차순)로 순회하므로, 나중 값이 최신 상태로 덮어써진다
    result = list(latest.values())
    result.sort(key=lambda r: (
        WP_STATUS_PRIORITY.get(str(r.get("status") or "").strip(), 1),
        -r.get("row_number", 0),
    ))
    return result[:limit]


def _parse_wp_date(value: str) -> datetime | None:
    """work_progress의 date 필드를 파싱한다. '%Y-%m-%d %H:%M'(신규) 또는
    '%Y-%m-%d'(과거 기록, 시각 없음 - 자정으로 간주) 둘 다 지원한다."""
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def work_progress_stale_support_requests(min_minutes: int = 30) -> list[dict]:
    """아직 해결되지 않은 '지원요청' 중, 등록된 지 min_minutes분이 지난 것만 반환한다.
    (리마인더 스크립트가 너무 자주 실행돼도, 막 등록된 건은 다시 알리지 않도록 하는 최소 기준)"""
    now = datetime.now()
    result = []
    for item in work_progress_open_items(limit=200):
        if item.get("status") != "지원요청":
            continue
        created = _parse_wp_date(item.get("date", ""))
        if created is None:
            continue
        age_minutes = (now - created).total_seconds() / 60
        if age_minutes >= min_minutes:
            item = dict(item)
            item["age_minutes"] = int(age_minutes)
            result.append(item)
    return result


def work_progress_open_items(author: str | None = None, limit: int = 20) -> list[dict]:
    """아직 '완료'로 끝나지 않은 업무 목록만 반환한다 (지원요청/진행중/보류).
    author를 주면 그 사람이 작성한 것만 좁혀서 반환한다.
    - AI가 '지원요청 해제', '그 업무 끝났어요' 같은 후속 메시지를 받았을 때,
      새 업무명으로 잘못 새로 만들지 않고 기존 업무명을 그대로 재사용해서
      상태만 갱신하도록 돕는 참고 목록으로 쓰인다."""
    items = [r for r in work_progress_current_status(limit=200) if str(r.get("status") or "").strip() != "완료"]
    if author:
        items = [r for r in items if r.get("author") == author]
    return items[:limit]


def work_progress_history(department: str, author: str, task_title: str) -> list[dict]:
    """특정 업무(부서+작성자+업무명)의 전체 상태 변경 이력을 시간순(오래된 것부터)으로 반환한다.
    대시보드에서 업무를 클릭했을 때 '지원요청 → 진행중 → 완료' 같은 타임라인을 보여주는 데 쓰인다."""
    rows = read_rows("work_progress")
    matched = [
        r for r in rows
        if r.get("department", "") == department
        and r.get("author", "") == author
        and r.get("task_title", "") == task_title
    ]
    matched.sort(key=lambda r: r.get("row_number", 0))
    return matched


# --- 업무진행현황 대장 전용: 부서별/상태별 통계 (대시보드용) -----------------

def work_progress_stats() -> dict:
    """업무진행현황 대장을 부서별·상태별로 집계한다.
    같은 업무(부서+작성자+업무명)가 여러 번 기록되어도 '현재 상태' 하나만 세도록,
    원본 로그(read_rows)가 아니라 중복 제거된 현황판(work_progress_current_status)을 기준으로 집계한다.
    (예: '지원요청' 후 '완료'로 해제되면, 이제는 '완료' 1건으로만 잡히고 '지원요청'에는 더 이상 잡히지 않는다.)"""
    items = work_progress_current_status(limit=100000)
    by_status = {"지원요청": 0, "진행중": 0, "완료": 0, "보류": 0}
    by_department = {}

    for r in items:
        status = str(r.get("status") or "").strip() or "진행중"
        by_status[status] = by_status.get(status, 0) + 1

        dept = str(r.get("department") or "").strip() or "미지정"
        if dept not in by_department:
            by_department[dept] = {"지원요청": 0, "진행중": 0, "완료": 0, "보류": 0}
        by_department[dept][status] = by_department[dept].get(status, 0) + 1

    return {
        "total": len(items),
        "by_status": by_status,
        "by_department": by_department,
    }


def format_ledger_context(key: str, query: str = "", limit: int = 50) -> str:
    """AI가 답변할 때 참고할 수 있도록 대장 내용을 정리한다. 질문 내용에 따라 다르게 골라 보여준다:

    1. 질문에 "#123"처럼 특정 번호가 있으면 → 그 번호(들)를 정확히 찾아서 보여준다.
    2. 질문에 업체명/자재명/고객사명 등 이름(일부만 언급해도 됨)이 들어있으면 → 매칭되는 행만 찾아서 보여준다.
    3. 질문에 "2026년"처럼 특정 연도가 있으면 → 그 연도로 좁힌다 (위 1·2와 함께 적용 가능).
    4. 질문에 "불량", "불합격" 등 불량 관련 단어가 있으면 → 판정 항목이 있는 대장(수입검사)은 불합격 건만 추려서 보여준다.
    5. 그 외 일반적인 "최근 내역" 같은 질문이면 → 합격/불합격 구분 없이 최근 기록을 그대로 보여준다.

    기본적으로 조건 없는 일반 조회는 최근 50건, 연도로 좁히면 최대 200건,
    이름으로 좁히면 최대 150건까지 보여준다 (비용 절감을 위해 무조건 전체를 넘기지 않는다).
    """
    rows = read_rows(key)
    label = LEDGER_DEFINITIONS[key]["label"]
    total_all = len(rows)
    if total_all == 0:
        return f"[{label}] 현재 기록된 내용이 없습니다."

    columns = LEDGER_DEFINITIONS[key]["columns"]
    notes = []

    # 1. 특정 번호 직접 조회 ("#619", "#619, #620" 등)
    requested_numbers = {int(n) for n in re.findall(r"#(\d+)", query)}
    if requested_numbers:
        by_number = {r["row_number"]: r for r in rows}
        found = [by_number[n] for n in sorted(requested_numbers) if n in by_number]
        missing = sorted(requested_numbers - set(by_number.keys()))
        if missing:
            notes.append(f"요청하신 번호 중 {', '.join('#' + str(m) for m in missing)}는 존재하지 않습니다.")
        if found:
            lines = [f"[{label}] 번호로 직접 조회한 결과 {len(found)}건." + (" " + " ".join(notes) if notes else "")]
            for r in found:
                parts = [f"{header}: {r[field_key]}" for field_key, header, _ in columns if r.get(field_key)]
                lines.append(f"#{r['row_number']} " + " / ".join(parts))
            return "\n".join(lines)
        else:
            return f"[{label}] " + " ".join(notes)

    # 2. 연도 필터
    period_note = ""
    year_match = re.search(r"(20\d{2})\s*년", query)
    if year_match:
        year = year_match.group(1)
        rows = [r for r in rows if str(r.get("date", "")).startswith(year)]
        period_note = f" [{year}년만 필터링: 전체 {total_all}건 중 {len(rows)}건]"
        limit = max(limit, 200)  # 연도로 좁혔으면 어느 정도 넉넉하게, 다만 무한정은 아니게
        if not rows:
            return f"[{label}] {year}년에 해당하는 기록이 없습니다. (전체 {total_all}건 중 0건)"

    # 3. 업체명/자재명/고객사명 등으로 검색 (전체 이름이 아니라 "스프링"처럼 일부 단어만 언급해도 찾도록,
    #    양방향으로 부분 일치를 검사한다)
    id_fields = IDENTIFY_FIELDS.get(key, [])
    query_tokens = [t for t in re.split(r"\s+", query) if len(t) >= 2]
    name_matched = []
    for r in rows:
        for field_key in id_fields:
            value = str(r.get(field_key, "")).strip()
            if not value:
                continue
            if value in query or any(token in value for token in query_tokens):
                name_matched.append(r)
                break

    if name_matched:
        limit = max(limit, 150)  # 특정 이름으로 좁힌 검색 결과는 조금 더 넉넉하게 보여줌
        stats_line = f"질문에 언급된 이름으로 검색한 결과 {len(name_matched)}건.{period_note}"
        display_rows = name_matched
    else:
        total = len(rows)
        has_result_field = any(field_key == "result" for field_key, _, _ in columns)
        if has_result_field and any(kw in query for kw in DEFECT_FOCUS_KEYWORDS):
            defect_rows = [r for r in rows if str(r.get("result", "")).strip() in ("불합격", "불량", "부적합")]
            stats_line = f"해당 범위 {total}건 중 불합격 {len(defect_rows)}건, 합격 {total - len(defect_rows)}건.{period_note}"
            display_rows = defect_rows
        else:
            # 불량 여부와 상관없이 일반적인 "최근 내역" 조회 - 조건 없이 광범위하게 물어본 경우이므로
            # 비용 절감을 위해 기본 limit(50건 수준)을 그대로 적용한다.
            stats_line = f"해당 범위 {total}건 (합격/불합격 전체).{period_note}"
            display_rows = rows

    truncated_note = ""
    if len(display_rows) > limit:
        truncated_note = f" ※ 아래는 그 중 최신 {limit}건만 표시되었고, 나머지는 생략되었습니다."
        display_rows = display_rows[-limit:]

    lines = [f"[{label}] {stats_line}{truncated_note}"]
    for r in display_rows:
        parts = [f"{header}: {r[field_key]}" for field_key, header, _ in columns if r.get(field_key)]
        lines.append(f"#{r['row_number']} " + " / ".join(parts))
    return "\n".join(lines)
