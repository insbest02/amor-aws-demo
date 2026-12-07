"""
문서 검색(RAG) 모듈
- docs/ 폴더의 PDF, DOCX, TXT 파일을 읽어 문단 단위로 쪼갠 뒤
  TF-IDF로 인덱싱해서, 질문과 가장 관련 있는 문단을 찾아준다.
- 무거운 벡터DB 없이도 검사기준서/규격 문서처럼 전문용어가
  정확히 일치해야 하는 문서에는 TF-IDF가 충분히 효과적이다.
"""
import os
import glob
import re
from typing import List, Tuple

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

DOCS_DIR = os.getenv("DOCS_DIR", "/app/docs")
CHUNK_SIZE = 800       # 문단 최대 글자 수
CHUNK_OVERLAP = 100    # 문단 간 겹치는 글자 수 (문맥 끊김 방지)


def _read_txt(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def _read_pdf(path: str) -> str:
    from pypdf import PdfReader
    reader = PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _read_docx(path: str) -> str:
    import docx
    d = docx.Document(path)
    return "\n".join(p.text for p in d.paragraphs)


def _extract_text(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".txt" or ext == ".md":
        return _read_txt(path)
    elif ext == ".pdf":
        return _read_pdf(path)
    elif ext == ".docx":
        return _read_docx(path)
    return ""


def _chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    # 문단(빈 줄) 기준으로 우선 나누고, 너무 길면 다시 글자 수로 자름
    paragraphs = re.split(r"\n\s*\n", text)
    chunks = []
    buffer = ""
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if len(buffer) + len(para) < size:
            buffer += ("\n\n" if buffer else "") + para
        else:
            if buffer:
                chunks.append(buffer)
            if len(para) > size:
                # 긴 문단은 강제로 슬라이싱
                for i in range(0, len(para), size - overlap):
                    chunks.append(para[i:i + size])
                buffer = ""
            else:
                buffer = para
    if buffer:
        chunks.append(buffer)
    return chunks


class DocumentIndex:
    def __init__(self, docs_dir: str = DOCS_DIR):
        self.docs_dir = docs_dir
        self.chunks: List[str] = []
        self.sources: List[str] = []
        self.vectorizer = None
        self.matrix = None
        self.loaded_files: List[str] = []
        self.build()

    def build(self):
        self.chunks = []
        self.sources = []
        self.loaded_files = []

        os.makedirs(self.docs_dir, exist_ok=True)
        patterns = ["*.txt", "*.md", "*.pdf", "*.docx"]
        files = []
        for p in patterns:
            # recursive=True + "**" 로 하위 폴더까지 전부 스캔 (문서 정리용 폴더 구조 지원)
            files.extend(glob.glob(os.path.join(self.docs_dir, "**", p), recursive=True))

        for path in sorted(files):
            try:
                text = _extract_text(path)
            except Exception:
                continue
            if not text.strip():
                continue
            # 폴더 구조를 살려서 "폴더명/파일명" 형태로 출처를 표시한다.
            relative_path = os.path.relpath(path, self.docs_dir).replace(os.sep, "/")
            for chunk in _chunk_text(text):
                self.chunks.append(chunk)
                self.sources.append(relative_path)
            self.loaded_files.append(relative_path)

        if self.chunks:
            # 한국어는 조사(은/는/이/가 등)가 단어에 붙어서 단어 단위 TF-IDF로는
            # "검사기준은" vs "검사기준이"를 다른 단어로 취급해 놓치기 쉽다.
            # 문자 n-gram(음절 조각) 방식으로 바꾸면 조사가 달라도 부분 일치로 잘 찾는다.
            self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4))
            self.matrix = self.vectorizer.fit_transform(self.chunks)
        else:
            self.vectorizer = None
            self.matrix = None

    def search(self, query: str, top_k: int = 3, min_score: float = 0.05) -> List[Tuple[str, str, float]]:
        """질문과 관련 있는 상위 top_k개 문단을 (문단, 출처파일, 점수) 형태로 반환"""
        if not self.chunks or self.vectorizer is None:
            return []

        query_vec = self.vectorizer.transform([query])
        scores = cosine_similarity(query_vec, self.matrix).flatten()
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)

        results = []
        for i in ranked[:top_k]:
            if scores[i] < min_score:
                continue
            results.append((self.chunks[i], self.sources[i], float(scores[i])))
        return results
