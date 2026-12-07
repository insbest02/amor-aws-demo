"""
부적합 보고서(불량발생 및 원인 보고서) 자동 생성 모듈
- app/templates/defect_report_template.xlsx 양식을 그대로 사용한다.
- 대화 내용에서 추출한 항목들을 정해진 셀에 채워 넣는다.
- 원본 양식은 항목별로 여러 줄(행)이 각각 따로 병합되어 있는데(손글씨 작성용),
  긴 텍스트를 자연스럽게 표시하려면 해당 구간을 하나의 셀로 다시 병합해서 채운다.
"""
import os
from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils.cell import range_boundaries

TEMPLATE_PATH = os.path.join(os.path.dirname(__file__), "templates", "defect_report_template.xlsx")
REPORTS_DIR = os.getenv("REPORTS_DIR", "/app/data/reports")

# 양식에서 값을 채워야 하는 위치 (셀 좌표는 실제 업로드된 템플릿 구조 기준)
FIELD_CELLS = {
    "receive_date": "B5",   # 접수 일자
    "product_name": "F5",   # 제 품 명
    "title": "B6",          # 제 목
}

SECTION_RANGES = {
    "defect_content": ("B8", "H11"),          # 불량
    "cause_investigation": ("B12", "H24"),    # 원인 조사
    "occurrence_cause": ("B25", "H27"),       # 발생원인
    "future_plan": ("B28", "H30"),            # 향후계획
}


def _fill_section(ws, top_left: str, bottom_right: str, text: str):
    """지정된 구간의 개별 행 병합을 해제하고 하나의 셀로 합쳐서 긴 텍스트를 채운다."""
    min_col, min_row, max_col, max_row = range_boundaries(f"{top_left}:{bottom_right}")

    merges_to_remove = [
        mr for mr in list(ws.merged_cells.ranges)
        if mr.min_row >= min_row and mr.max_row <= max_row
        and mr.min_col >= min_col and mr.max_col <= max_col
    ]
    for mr in merges_to_remove:
        ws.unmerge_cells(str(mr))

    ws.merge_cells(start_row=min_row, start_column=min_col, end_row=max_row, end_column=max_col)
    cell = ws.cell(row=min_row, column=min_col)
    cell.value = text or "특이사항 없음"
    cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")


def generate_defect_report(fields: dict) -> tuple[str, str]:
    """
    fields 예시:
    {
        "title": "OO부품 치수 불량",
        "product_name": "OO 브라켓",
        "receive_date": "2026-07-31",   # 생략 시 오늘 날짜
        "defect_content": "...",
        "cause_investigation": "...",
        "occurrence_cause": "...",
        "future_plan": "...",
    }
    반환값: (파일 전체 경로, 파일명)
    """
    os.makedirs(REPORTS_DIR, exist_ok=True)

    wb = openpyxl.load_workbook(TEMPLATE_PATH)
    ws = wb.active

    ws[FIELD_CELLS["receive_date"]] = fields.get("receive_date") or datetime.now().strftime("%Y-%m-%d")
    ws[FIELD_CELLS["product_name"]] = fields.get("product_name", "")
    ws[FIELD_CELLS["title"]] = fields.get("title", "")

    for key, (top_left, bottom_right) in SECTION_RANGES.items():
        _fill_section(ws, top_left, bottom_right, fields.get(key, ""))

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = "".join(c for c in fields.get("title", "보고서") if c.isalnum() or c in " _-")[:20].strip()
    filename = f"부적합보고서_{safe_title or '무제'}_{timestamp}.xlsx"
    output_path = os.path.join(REPORTS_DIR, filename)
    wb.save(output_path)

    return output_path, filename
