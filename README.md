# Auto Capture → Colab GPU (Marker) 구조화 PDF & EPUB

크롬에서 **전체화면(F11) 자동 캡처 → 오른쪽 화살표(→) 입력 → 렌더링 완료 대기 → 재캡처**를 반복해 빠르게 `*_image.pdf`로 묶고, **GitHub와 자동 동기화되는 Google Colab (T4 GPU · Marker)** 으로 넘겨 **목차(북마크) 포함 구조화 PDF + EPUB3 + Markdown**을 한 번에 생성하는 프로젝트입니다.

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb)

## 전체 파이프라인

```text
[크롬 확장] 전체화면(F11) 자동 캡처 → 중복 제거 → *_image.pdf 다운로드
      ↓
[Google Colab GPU · GitHub 자동 업데이트]
  1) 양면(좌/우) 펼침면 → 단면 2장 자동 분할 (가운데 여백 탐색 + 빈 반쪽 제거)
  2) Marker (Surya 레이아웃 + 읽기 순서 + OCR)로 챕터/소제목/문단/표 구조 추출
  3) 출력 3종 동시 생성 & 자동 다운로드:
     - *_structured.pdf  (단면 정리 + 좌측 목차/북마크 + 한글 검색 텍스트 레이어)
     - *.epub            (표지 + 챕터 분할 + 클릭 가능한 목차 + 한글 CSS)
     - *.md              (Notion / Obsidian / NotebookLM 활용용)
```

## 1. Chrome 확장 프로그램 설치

1. Chrome 주소창에 `chrome://extensions/` 이동
2. 우측 상단 **개발자 모드** 켜기
3. **압축해제된 확장 프로그램을 로드합니다** 클릭 → 이 폴더(`chrome-auto-ocr-pdf`) 선택

## 2. 사용 방법

1. 전자책 뷰어, 슬라이드, PDF/이미지 뷰어 등 오른쪽 화살표로 넘어가는 웹페이지를 엽니다.
2. 확장 아이콘 클릭 또는 **`Alt+Shift+S`** 로 자동 캡처를 시작합니다.
   - 시작 시 자동으로 전체화면(`F11`)으로 전환되고, 종료 시 원래 창 크기로 복원됩니다.
   - 여러 권을 캡처할 때 **`새 책 캡처 시작 (기존 유지)`** 를 누르면 이전 책 데이터를 건드리지 않고 새 세션으로 분리됩니다.
   - 중간에 끊겨도 **`이어서 캡처 (→)`** / **`현재화면부터`** 로 중복 없이 재개할 수 있습니다.
3. 캡처가 끝나면 **PDF 스튜디오**가 열립니다.
4. **`PDF 생성 & Colab으로 넘기기`** 버튼 클릭:
   - `파일명_image.pdf` 가 1~2초 만에 다운로드됩니다.
   - GitHub에 연결된 최신 [colab_ocr_pdf.ipynb](https://colab.research.google.com/github/wooseoklee91-dot/chrome-auto-ocr-pdf/blob/main/colab_ocr_pdf.ipynb)가 Colab에서 자동으로 열립니다.
5. Colab에서 **런타임 → 런타임 유형 변경 → `T4 GPU`** 확인 후 순서대로 실행(`Ctrl+F9`)하고 `파일명_image.pdf`를 업로드합니다.
   - 실행 시 셀 1이 `git pull`로 GitHub의 최신 `colab_pipeline.py`를 자동으로 반영합니다.

## 주요 파일

- `manifest.json`, `background.js`, `db.js`, `popup.*`, `studio.*` — 초경량 MV3 Chrome 확장 프로그램 (`pdf-lib`만 내장)
- `colab_pipeline.py` — 양면→단면 분할, Marker GPU OCR, 북마크 PDF 생성, EPUB3 생성 파이프라인
- `colab_ocr_pdf.ipynb` — GitHub 최신 `colab_pipeline.py`를 자동 동기화해 실행하는 Colab 노트북
