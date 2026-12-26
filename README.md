# Book OCR Studio — 자동 캡처 (Chrome 확장 v3.0.0)

크롬에서 **전체화면(F11) 자동 캡처 → 오른쪽 화살표(→) 입력 → 렌더링 완료 대기 → 재캡처**를 반복한 뒤, 내 PC의 **[Book OCR Studio](https://github.com/wooseoklee91-dot/book-ocr-studio)**(로컬 병렬 OpenVINO OCR)로 **원클릭 전송**해 **북마크 PDF · 반응형 EPUB3 · Markdown**을 한 번에 생성하는 초경량 MV3 확장 프로그램입니다.

> Google Colab 의존성은 v3.0.0에서 완전히 제거되었습니다. GPU 한도 걱정 없이 내 PC 멀티코어와 Intel OpenVINO로 빠르게 처리합니다.

## 전체 파이프라인

```text
[크롬 확장: Book OCR Studio — 자동 캡처]
  전체화면(F11) 자동 캡처 → 다중 책 세션 분리 → 중복 제거
        ↓ (원클릭 전송 / bookocr:// 자동 기동)
[로컬 웹앱: Book OCR Studio (127.0.0.1:8765)]
  1) 양면(좌/우) 펼침면 → 단면 자동 분할 + 빈 페이지 제거
  2) PP-OCRv5 Korean 병렬 OCR (OpenVINO)
  3) 목차 계층 스트럭처링 + kiwipiepy 띄어쓰기 보정 + 무료 Gemini JSON 검토
  4) 출력 3종 생성:
     - *_structured.pdf  (단면 정리 + 중첩 북마크, Drive/삼성노트 자동 OCR 호환)
     - *.epub            (표지 + 중첩 목차 + 다크/세피아/E-ink 반응형)
     - *.md              (AI · Notion · Obsidian용 본문)
```

## 설치 및 업데이트

1. Chrome 주소창에 `chrome://extensions/` 이동
2. 우측 상단 **개발자 모드** 켜기
3. 신규 설치: **압축해제된 확장 프로그램을 로드합니다** → 이 폴더(`chrome-auto-ocr-pdf`) 선택  
   업데이트: 확장 카드의 **새로고침(↻)** 버튼 클릭

## 사용 방법

1. 전자책 뷰어, 슬라이드, PDF/이미지 뷰어 등 오른쪽 화살표(`→`)로 넘어가는 웹페이지를 엽니다.
2. 확장 아이콘 클릭 또는 **`Alt+Shift+S`** 로 자동 캡처를 시작합니다.
   - 시작 시 자동으로 전체화면(`F11`)으로 전환되고, 종료 시 원래 창 크기로 복원됩니다.
   - **`새 책 캡처 시작 (기존 유지)`** 로 여러 권을 독립된 세션에 저장할 수 있습니다.
   - 중단 시 **`이어서 캡처 (→)`** / **`현재화면부터`** 로 중복 없이 재개할 수 있습니다.
3. 캡처가 끝나면 **캡처 보관함**이 열립니다.
4. **`⚡ Book OCR Studio로 바로 변환`** 버튼을 누르면:
   - 로컬 서버가 켜져 있으면 즉시 전송되어 변환 화면이 열립니다.
   - 서버가 꺼져 있으면 `bookocr://silent` 프로토콜로 자동 기동 후 전송을 시도하며, 응답이 없으면 `*_image.pdf` 파일로 안전하게 저장됩니다.

## 주요 파일

- `manifest.json`, `background.js`, `db.js`, `popup.*`, `studio.*` — 초경량 MV3 Chrome 확장 프로그램 (`pdf-lib`만 내장)
- `icons/icon16.png`, `icon48.png`, `icon128.png` — Book OCR Studio 브랜드 아이콘
