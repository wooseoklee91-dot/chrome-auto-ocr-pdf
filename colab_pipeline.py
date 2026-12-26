"""
Auto Capture -> Split -> Marker GPU OCR -> Structured PDF (with Bookmarks) + EPUB3
Hosted on GitHub and auto-pulled by colab_ocr_pdf.ipynb in Google Colab.
"""

import io
import os
import re
import gc
import json
import time
import glob
import html
import ctypes
from typing import Any, List, Tuple, Dict, Optional

import numpy as np
from PIL import Image
import fitz  # PyMuPDF
from tqdm.auto import tqdm


def _get_rss_gb() -> float:
    """Return current process RSS memory in GB (Linux /proc/self/statm)."""
    try:
        with open("/proc/self/statm", "r", encoding="utf-8") as f:
            rss_pages = int(f.read().split()[1])
        return (rss_pages * os.sysconf("SC_PAGE_SIZE")) / (1024 ** 3)
    except Exception:
        return 0.0


def _release_system_ram() -> None:
    """Aggressively return freed PyMuPDF, Python, and glibc malloc arena memory to the OS."""
    try:
        fitz.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def find_korean_font() -> Optional[str]:
    candidates = [
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    found = glob.glob("/usr/share/fonts/**/Nanum*.ttf", recursive=True)
    return found[0] if found else None


def _find_gutter_x(gray: np.ndarray, min_ratio: float = 0.44, max_ratio: float = 0.56) -> int:
    """Find the vertical split x-coordinate near the center with the lowest ink/edge activity."""
    h, w = gray.shape
    x_start = int(w * min_ratio)
    x_end = int(w * max_ratio)
    band = gray[:, x_start:x_end].astype(np.float32)

    # Background tone estimate from the median of the center band
    bg = float(np.median(band))
    # Distance from background + vertical gradient (text/lines create high scores)
    ink_score = np.abs(band - bg).mean(axis=0)
    grad_score = np.abs(np.diff(band, axis=0)).mean(axis=0)
    # Slight preference for being close to exact center when scores tie
    center_offset = np.abs(np.arange(x_start, x_end) - (w / 2.0)) / max(1.0, w)
    total_score = ink_score + grad_score * 0.8 + center_offset * 4.0

    best_rel = int(np.argmin(total_score))
    return x_start + best_rel


def _is_blank_page(gray: np.ndarray, ink_delta: float = 18.0, min_ink_ratio: float = 0.006) -> bool:
    """
    Return True if the page content area is almost entirely uniform background.
    Crops outer viewer chrome margins (top 8%, bottom 11%, left 4%, right 4%) so e-book
    viewer progress footers (e.g. 'i 7% / 3 ...') or isolated page numbers don't fool blank detection.
    """
    h, w = gray.shape
    y0, y1 = int(h * 0.08), max(int(h * 0.08) + 1, int(h * 0.89))
    x0, x1 = int(w * 0.04), max(int(w * 0.04) + 1, int(w * 0.96))
    inner = gray[y0:y1, x0:x1]
    bg = float(np.median(inner))
    ink_ratio = float((np.abs(inner.astype(np.float32) - bg) > ink_delta).mean())
    return ink_ratio < min_ink_ratio


def split_spread_pdf(
    input_pdf_path: str,
    output_pdf_path: str,
    split_mode: str = "auto",   # "auto" | "always" | "never"
    aspect_threshold: float = 1.22,
    skip_blank: bool = True,
    render_dpi: int = 150,
    jpeg_quality: int = 88,
) -> Tuple[str, int]:
    """
    Split 2-page horizontal spreads (left/right) into clean single pages with low RAM usage.
    Uses a tiny low-res pass (40 DPI) to locate the gutter, drops blank/transition white pages
    instead of keeping landscape blank spreads, saves cropped halves as compact JPEG,
    and periodically shrinks PyMuPDF's internal pixmap store to prevent Colab 12GB OOM crashes.
    Returns (output_pdf_path, total_single_pages).
    """
    src = fitz.open(input_pdf_path)
    out = fitz.open()
    zoom = render_dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    gutter_mat = fitz.Matrix(40.0 / 72.0, 40.0 / 72.0)
    dropped_blanks = 0

    for idx in tqdm(range(len(src)), desc="1/4 양면 → 단면 분할 중"):
        page = src[idx]
        pw, ph = page.rect.width, page.rect.height
        aspect = pw / max(1.0, ph)

        should_split = (
            split_mode == "always"
            or (split_mode == "auto" and aspect >= aspect_threshold)
        )

        if not should_split:
            if skip_blank:
                g_pix = page.get_pixmap(matrix=gutter_mat, colorspace=fitz.csGRAY, alpha=False)
                g_arr = np.frombuffer(g_pix.samples, dtype=np.uint8).reshape(g_pix.height, g_pix.width)
                is_blank = _is_blank_page(g_arr)
                del g_pix, g_arr
                if is_blank:
                    dropped_blanks += 1
                    continue
            out.insert_pdf(src, from_page=idx, to_page=idx)
            continue

        # Fast, ultra-low-RAM gutter & blank detection at 40 DPI
        g_pix = page.get_pixmap(matrix=gutter_mat, colorspace=fitz.csGRAY, alpha=False)
        g_arr = np.frombuffer(g_pix.samples, dtype=np.uint8).reshape(g_pix.height, g_pix.width)
        gutter_x_small = _find_gutter_x(g_arr)
        gutter_ratio = gutter_x_small / max(1.0, float(g_pix.width))
        left_blank = skip_blank and _is_blank_page(g_arr[:, :gutter_x_small])
        right_blank = skip_blank and _is_blank_page(g_arr[:, gutter_x_small:])
        del g_pix, g_arr

        if left_blank and right_blank:
            # Drop completely blank/transition spread instead of inserting a landscape white page
            dropped_blanks += 2
            continue
        if left_blank:
            dropped_blanks += 1
        if right_blank:
            dropped_blanks += 1

        # Render full spread once at target DPI and encode kept halves as compact JPEG
        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        full_w, full_h = pix.width, pix.height
        del pix

        gutter_x = int(round(full_w * gutter_ratio))
        candidates = []
        if not left_blank:
            candidates.append((0, gutter_x))
        if not right_blank:
            candidates.append((gutter_x, full_w))

        for x0, x1 in candidates:
            half_img = img.crop((x0, 0, x1, full_h))
            buf = io.BytesIO()
            half_img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
            jpg_bytes = buf.getvalue()
            w_pt = half_img.width * 72.0 / render_dpi
            h_pt = half_img.height * 72.0 / render_dpi
            new_page = out.new_page(width=w_pt, height=h_pt)
            new_page.insert_image(fitz.Rect(0, 0, w_pt, h_pt), stream=jpg_bytes)
            del half_img, buf, jpg_bytes

        del img

        # Periodically release PyMuPDF's internal image cache, Python garbage & glibc arenas
        if (idx + 1) % 20 == 0:
            _release_system_ram()

    out.save(output_pdf_path, garbage=3, deflate=True)
    total_pages = len(out)
    out.close()
    src.close()
    _release_system_ram()
    print(f"✅ 단면 분할 완료: {total_pages}페이지 (빈 페이지 {dropped_blanks}장 제거, {output_pdf_path})")
    return output_pdf_path, total_pages


def _parse_marker_pages(full_md: str, expected_pages: int) -> List[str]:
    """
    Parse Marker's paginated output into an exact-length list of per-page markdown strings.
    Marker's paginate_output inserts markers like: \n\n{0}------------------------------------------------\n\n
    """
    page_marker_re = re.compile(r"\n*\{(\d+)\}-{10,}\n*")
    matches = list(page_marker_re.finditer(full_md))

    per_page_md: List[str] = []
    if matches:
        for i, m in enumerate(matches):
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(full_md)
            per_page_md.append(full_md[start:end].strip())
    else:
        per_page_md = [full_md.strip()]

    if expected_pages > 0:
        if len(per_page_md) < expected_pages:
            per_page_md.extend([""] * (expected_pages - len(per_page_md)))
        elif len(per_page_md) > expected_pages:
            tail = "\n\n".join(p for p in per_page_md[expected_pages - 1:] if p)
            per_page_md = per_page_md[: expected_pages - 1] + [tail]

    return per_page_md


def _configure_t4_gpu_env(turbo_gpu: bool = True) -> bool:
    """
    Tune environment variables & PyTorch flags BEFORE importing Marker/Surya so T4 GPU
    uses FP16 Tensor Cores and large VRAM-filling batches instead of tiny defaults.
    Returns True if CUDA is available.
    """
    import torch

    if not torch.cuda.is_available():
        print("⚠️ CUDA GPU 미감지 — CPU로 실행됩니다.")
        return False

    torch.backends.cudnn.benchmark = True
    os.environ["TORCH_DEVICE"] = "cuda"

    major, _ = torch.cuda.get_device_capability(0)
    # T4 (sm_75) excels at FP16 Tensor Cores; Ampere+ (sm_80+) supports native BF16
    os.environ["TORCH_DTYPE"] = "bfloat16" if major >= 8 else "float16"

    if turbo_gpu:
        # Balanced T4 FP16 + Colab 12.7 GB System RAM sweet-spot batch sizes
        os.environ.setdefault("RECOGNITION_BATCH_SIZE", "96")
        os.environ.setdefault("DETECTOR_BATCH_SIZE", "12")
        os.environ.setdefault("LAYOUT_BATCH_SIZE", "12")
        os.environ.setdefault("TABLE_REC_BATCH_SIZE", "16")
        os.environ.setdefault("OCR_ERROR_BATCH_SIZE", "16")
    else:
        os.environ.setdefault("RECOGNITION_BATCH_SIZE", "48")
        os.environ.setdefault("DETECTOR_BATCH_SIZE", "6")
        os.environ.setdefault("LAYOUT_BATCH_SIZE", "6")
        os.environ.setdefault("TABLE_REC_BATCH_SIZE", "12")
        os.environ.setdefault("OCR_ERROR_BATCH_SIZE", "12")

    return True


def _map_lang_to_easyocr(languages: str) -> List[str]:
    mapping = {
        "korean": "ko",
        "ko": "ko",
        "kor": "ko",
        "english": "en",
        "en": "en",
        "eng": "en",
        "japanese": "ja",
        "ja": "ja",
        "jpn": "ja",
        "chinese": "ch_sim",
        "ch_sim": "ch_sim",
        "chi_sim": "ch_sim",
    }
    langs: List[str] = []
    for raw in re.split(r"[,+\s]+", languages or "Korean,English"):
        code = mapping.get(raw.strip().lower())
        if code and code not in langs:
            langs.append(code)
    return langs or ["ko", "en"]


def _easyocr_results_to_markdown(
    results: list,
    page_height: int,
    return_meta: bool = False,
):
    """
    Convert EasyOCR bounding boxes on a single page into structured Markdown:
    - Filters out top/bottom 6% running headers / isolated page numbers
    - Groups boxes into horizontal lines sorted top-to-bottom, left-to-right
    - Promotes headings by median text height ratio (# >= 1.42x, ## >= 1.20x)
    - Merges consecutive body lines into natural paragraphs
    """
    if not results:
        return ("", []) if return_meta else ""

    items = []
    for bbox, text, conf in results:
        txt = (text or "").strip()
        if not txt or conf < 0.15:
            continue
        ys = [pt[1] for pt in bbox]
        xs = [pt[0] for pt in bbox]
        y0, y1 = min(ys), max(ys)
        x0, x1 = min(xs), max(xs)
        h = max(1.0, y1 - y0)
        yc = (y0 + y1) * 0.5

        # Drop isolated page numbers / running headers in top/bottom 6% margin
        is_margin = (yc < page_height * 0.06) or (yc > page_height * 0.94)
        if is_margin and (re.fullmatch(r"[\d\-\s/·|]+", txt) or len(txt) <= 18):
            continue

        items.append({"x0": x0, "x1": x1, "y0": y0, "y1": y1, "yc": yc, "h": h, "text": txt})

    if not items:
        return ("", []) if return_meta else ""

    # Sort top-to-bottom, then cluster into horizontal lines
    items.sort(key=lambda it: (it["yc"], it["x0"]))
    lines: List[Dict[str, Any]] = []
    for it in items:
        placed = False
        for line in reversed(lines[-4:]):
            tol = max(it["h"], line["h"]) * 0.55
            if abs(it["yc"] - line["yc"]) <= tol:
                line["items"].append(it)
                line["y0"] = min(line["y0"], it["y0"])
                line["y1"] = max(line["y1"], it["y1"])
                line["yc"] = (line["y0"] + line["y1"]) * 0.5
                line["h"] = max(line["h"], it["h"])
                placed = True
                break
        if not placed:
            lines.append({
                "items": [it],
                "y0": it["y0"],
                "y1": it["y1"],
                "yc": it["yc"],
                "h": it["h"],
            })

    line_rows = []
    for line in lines:
        line["items"].sort(key=lambda it: it["x0"])
        joined = " ".join(it["text"] for it in line["items"]).strip()
        if joined:
            line_rows.append({
                "text": joined,
                "y0": line["y0"],
                "y1": line["y1"],
                "h": float(np.median([it["h"] for it in line["items"]])),
            })

    if not line_rows:
        return ("", []) if return_meta else ""

    median_h = float(np.median([r["h"] for r in line_rows]))
    blocks: List[str] = []
    headings_meta: List[Dict[str, Any]] = []
    cur_para: List[str] = []
    prev_y1 = None
    safe_page_h = max(1.0, float(page_height))

    def flush_para():
        if cur_para:
            blocks.append(" ".join(cur_para).strip())
            cur_para.clear()

    for row in line_rows:
        ratio = row["h"] / max(1.0, median_h)
        gap = (row["y0"] - prev_y1) if prev_y1 is not None else 0.0
        txt = row["text"]

        if ratio >= 1.42 and len(txt) <= 80:
            flush_para()
            blocks.append(f"# {txt}")
            headings_meta.append({
                "title": txt,
                "line_h_ratio": round(row["h"] / safe_page_h, 5),
                "y_ratio": round(row["y0"] / safe_page_h, 4),
            })
        elif ratio >= 1.20 and len(txt) <= 90:
            flush_para()
            blocks.append(f"## {txt}")
            headings_meta.append({
                "title": txt,
                "line_h_ratio": round(row["h"] / safe_page_h, 5),
                "y_ratio": round(row["y0"] / safe_page_h, 4),
            })
        else:
            if prev_y1 is not None and gap > median_h * 1.45:
                flush_para()
            cur_para.append(txt)

        prev_y1 = row["y1"]

    flush_para()
    md_text = "\n\n".join(blocks).strip()
    return (md_text, headings_meta) if return_meta else md_text


def _extract_marker_heading_meta(document) -> List[Dict[str, Any]]:
    """
    Extract visual layout metadata (title, normalized single-line height, y_ratio)
    from Marker SectionHeader blocks before Markdown flattens font-size info.
    """
    meta: List[Dict[str, Any]] = []
    try:
        from marker.schema import BlockTypes
        header_type = BlockTypes.SectionHeader
    except Exception:
        header_type = None

    pages = getattr(document, "pages", None) or []
    for page_offset, page in enumerate(pages):
        page_poly = getattr(page, "polygon", None)
        page_h = float(getattr(page_poly, "height", 0.0) or 0.0)
        if page_h <= 0:
            page_bbox = getattr(page_poly, "bbox", None) or getattr(page, "bbox", None)
            if page_bbox and len(page_bbox) >= 4:
                page_h = float(page_bbox[3] - page_bbox[1])
        if page_h <= 0:
            page_h = 1000.0

        try:
            blocks = (
                page.contained_blocks(document, (header_type,))
                if header_type is not None and hasattr(page, "contained_blocks")
                else (getattr(page, "children", None) or [])
            )
        except Exception:
            blocks = getattr(page, "children", None) or []

        for block in blocks:
            btype = getattr(block, "block_type", None)
            if header_type is not None:
                is_header = btype == header_type or str(btype).lower().endswith("sectionheader")
            else:
                is_header = "sectionheader" in str(btype).lower().replace("-", "").replace("_", "")
            if not is_header:
                continue

            raw_title = ""
            try:
                if hasattr(block, "raw_text"):
                    raw_title = block.raw_text(document) or ""
            except Exception:
                pass
            if not raw_title:
                raw_title = str(getattr(block, "text", "") or "")
            raw_title = raw_title.strip()
            if not raw_title:
                continue

            line_count = max(1, len([ln for ln in raw_title.splitlines() if ln.strip()]))
            clean_title = re.sub(r"\s+", " ", raw_title).strip()
            clean_title = re.sub(r"[*_`#]+", "", clean_title).strip()
            if len(clean_title) < 2:
                continue

            poly = getattr(block, "polygon", None)
            bbox = getattr(poly, "bbox", None) if poly is not None else getattr(block, "bbox", None)
            if bbox and len(bbox) >= 4:
                y0, y1 = float(bbox[1]), float(bbox[3])
                bbox_h = max(1.0, y1 - y0)
                line_h_ratio = (bbox_h / line_count) / page_h
                y_ratio = max(0.0, min(1.0, y0 / page_h))
            else:
                line_h_ratio = 0.0
                y_ratio = 0.5

            meta.append({
                "page_offset": page_offset,
                "title": clean_title,
                "line_h_ratio": round(line_h_ratio, 5),
                "y_ratio": round(y_ratio, 4),
            })

    return meta


def run_fast_gpu_chunked(
    split_pdf_path: str,
    work_dir: str,
    chunk_pages: int = 30,
    languages: str = "Korean,English",
    render_dpi: int = 160,
    batch_size: int = 32,
) -> Tuple[str, Dict[str, str], List[str], List[Dict[str, Any]]]:
    """
    Ultra-fast CTC-based GPU OCR engine (EasyOCR on PyTorch CUDA).
    Runs ~5-10x faster than Marker on T4 GPU while inferring H1/H2 headings and paragraphs.
    Uses the exact same checkpoint format (`chunks/chunk_XXXX.json`) for seamless Drive resume.
    """
    import torch
    import easyocr

    chunk_pages = max(1, int(chunk_pages))
    chunks_dir = os.path.join(work_dir, "chunks")
    os.makedirs(chunks_dir, exist_ok=True)

    src_doc = fitz.open(split_pdf_path)
    total_pages = len(src_doc)
    src_doc.close()

    ranges: List[Tuple[int, int]] = [
        (start, min(start + chunk_pages, total_pages))
        for start in range(0, total_pages, chunk_pages)
    ]
    num_chunks = len(ranges)

    def chunk_path(idx: int) -> str:
        return os.path.join(chunks_dir, f"chunk_{idx:04d}.json")

    missing = [
        (idx, start_p, end_p)
        for idx, (start_p, end_p) in enumerate(ranges)
        if not os.path.exists(chunk_path(idx))
    ]

    if not missing:
        print(f"⏭️ 모든 청크({num_chunks}개, 총 {total_pages}페이지) 체크포인트 완료됨 → GPU 모델 로딩 생략!")
    else:
        use_gpu = torch.cuda.is_available()
        if use_gpu:
            torch.backends.cudnn.benchmark = True
        easy_langs = _map_lang_to_easyocr(languages)
        print(
            f"2/4 초고속 GPU OCR (EasyOCR) 시작: 전체 {num_chunks}개 청크 중 "
            f"{num_chunks - len(missing)}개 완료, {len(missing)}개 남음 "
            f"(언어={easy_langs}, batch_size={batch_size}, GPU={use_gpu})"
        )
        reader = easyocr.Reader(easy_langs, gpu=use_gpu)
        if use_gpu:
            alloc_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
            resv_gb = torch.cuda.memory_reserved(0) / (1024 ** 3)
            print(f"✅ GPU VRAM 할당 확인: alloc {alloc_gb:.2f} GB / reserved {resv_gb:.2f} GB ({torch.cuda.get_device_name(0)})")

        zoom = render_dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        full_doc = fitz.open(split_pdf_path)

        try:
            for chunk_idx, start_p, end_p in tqdm(missing, desc="2/4 초고속 GPU OCR 청크"):
                t0 = time.time()
                per_page_md: List[str] = []
                headings_meta: List[Dict[str, Any]] = []

                for local_idx, p_idx in enumerate(range(start_p, end_p)):
                    pix = full_doc[p_idx].get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
                    h_px = pix.height
                    del pix

                    results = reader.readtext(
                        arr,
                        detail=1,
                        paragraph=False,
                        batch_size=batch_size,
                        workers=2,
                    )
                    del arr
                    page_md, page_h_meta = _easyocr_results_to_markdown(results, h_px, return_meta=True)
                    per_page_md.append(page_md)
                    for hm in page_h_meta:
                        hm["page_offset"] = local_idx
                        headings_meta.append(hm)

                elapsed = time.time() - t0
                count = max(1, end_p - start_p)
                payload = {
                    "start_page": start_p,
                    "end_page": end_p,
                    "per_page_md": per_page_md,
                    "image_files": {},
                    "headings_meta": headings_meta,
                }
                final_cp = chunk_path(chunk_idx)
                tmp_cp = f"{final_cp}.tmp"
                with open(tmp_cp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp_cp, final_cp)

                if use_gpu:
                    alloc_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
                    resv_gb = torch.cuda.memory_reserved(0) / (1024 ** 3)
                    vram_str = f", VRAM {alloc_gb:.2f}/{resv_gb:.2f} GB"
                else:
                    vram_str = ""

                print(
                    f"⚡ 체크포인트 저장 완료: 청크 {chunk_idx + 1}/{num_chunks} "
                    f"(p.{start_p + 1}~{end_p}, {elapsed / count:.2f}초/페이지{vram_str})"
                )

                del per_page_md, payload
                _release_system_ram()
                if use_gpu:
                    torch.cuda.empty_cache()
        finally:
            full_doc.close()
            del reader
            _release_system_ram()
            if use_gpu:
                torch.cuda.empty_cache()

    all_per_page_md: List[str] = []
    all_headings_meta: List[Dict[str, Any]] = []
    for idx in range(num_chunks):
        with open(chunk_path(idx), "r", encoding="utf-8") as f:
            data = json.load(f)
        start_p = int(data.get("start_page", 0))
        all_per_page_md.extend(data.get("per_page_md", []))
        for hm in (data.get("headings_meta") or []):
            entry = dict(hm)
            entry["page_num"] = start_p + int(entry.get("page_offset", 0)) + 1
            all_headings_meta.append(entry)

    clean_md = "\n\n".join(p for p in all_per_page_md if p)
    print(f"✅ 초고속 GPU OCR 병합 완료: 총 {len(all_per_page_md)}페이지")
    return clean_md, {}, all_per_page_md, all_headings_meta


def run_marker_chunked(
    split_pdf_path: str,
    work_dir: str,
    chunk_pages: int = 20,
    languages: str = "Korean,English",
    force_ocr: bool = True,
    turbo_gpu: bool = True,
    skip_math_ocr: bool = True,
) -> Tuple[str, Dict[str, str], List[str], List[Dict[str, Any]]]:
    """
    Run Marker in page chunks with FP16 T4 GPU balanced batching, glibc malloc_trim cleanup,
    and atomic JSON checkpoints saved to `work_dir/chunks/`.
    If interrupted, re-running skips completed chunks and resumes from the exact interrupted chunk.
    Only loads Marker GPU models if at least one chunk still needs processing.
    Returns (clean_md, image_paths_dict, all_per_page_md) to keep System RAM minimal.
    """
    chunk_pages = max(1, int(chunk_pages))
    chunks_dir = os.path.join(work_dir, "chunks")
    img_dir = os.path.join(chunks_dir, "images")
    os.makedirs(img_dir, exist_ok=True)

    src_doc = fitz.open(split_pdf_path)
    total_pages = len(src_doc)
    src_doc.close()

    ranges: List[Tuple[int, int]] = [
        (start, min(start + chunk_pages, total_pages))
        for start in range(0, total_pages, chunk_pages)
    ]
    num_chunks = len(ranges)

    def chunk_path(idx: int) -> str:
        return os.path.join(chunks_dir, f"chunk_{idx:04d}.json")

    missing = [
        (idx, start_p, end_p)
        for idx, (start_p, end_p) in enumerate(ranges)
        if not os.path.exists(chunk_path(idx))
    ]

    if not missing:
        print(f"⏭️ 모든 청크({num_chunks}개, 총 {total_pages}페이지) 체크포인트 완료됨 → GPU 모델 로딩 생략!")
    else:
        done_count = num_chunks - len(missing)
        print(
            f"2/4 Marker GPU 처리 시작: 전체 {num_chunks}개 청크 중 "
            f"{done_count}개 완료(건너뜀), {len(missing)}개 남음 "
            f"(청크당 {chunk_pages}페이지, turbo_gpu={turbo_gpu}, skip_math_ocr={skip_math_ocr})"
        )

        import torch
        cuda_ok = _configure_t4_gpu_env(turbo_gpu=turbo_gpu)

        from marker.converters.pdf import PdfConverter
        from marker.models import create_model_dict
        from marker.config.parser import ConfigParser
        from marker.output import text_from_rendered

        print(
            f"Marker (Surya 레이아웃 + OCR) 모델 로딩 중... "
            f"(dtype={os.environ.get('TORCH_DTYPE', 'auto')}, "
            f"rec_bs={os.environ.get('RECOGNITION_BATCH_SIZE', 'default')}, "
            f"det_bs={os.environ.get('DETECTOR_BATCH_SIZE', 'default')}, "
            f"layout_bs={os.environ.get('LAYOUT_BATCH_SIZE', 'default')})"
        )
        config_dict = {
            "output_format": "markdown",
            "paginate_output": True,
            "force_ocr": force_ocr,
            "languages": languages,
            "disable_ocr_math": skip_math_ocr,
        }
        config_parser = ConfigParser(config_dict)
        model_dict = create_model_dict()
        if cuda_ok:
            alloc_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
            resv_gb = torch.cuda.memory_reserved(0) / (1024 ** 3)
            total_vram = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            print(
                f"✅ GPU VRAM 할당 확인: alloc {alloc_gb:.2f} GB / reserved {resv_gb:.2f} GB "
                f"/ total {total_vram:.1f} GB ({torch.cuda.get_device_name(0)})"
            )
        converter = PdfConverter(
            config=config_parser.generate_config_dict(),
            artifact_dict=model_dict,
            processor_list=config_parser.get_processors(),
            renderer=config_parser.get_renderer(),
        )

        def build_sub_pdf(start_p: int, end_p: int, out_path: str) -> str:
            with fitz.open(split_pdf_path) as full_doc:
                sub_doc = fitz.open()
                sub_doc.insert_pdf(full_doc, from_page=start_p, to_page=end_p - 1)
                sub_doc.save(out_path)
                sub_doc.close()
            fitz.TOOLS.store_shrink(100)
            return out_path

        cur_pdf = os.path.join(chunks_dir, "_tmp_chunk.pdf")

        try:
            for chunk_idx, start_p, end_p in tqdm(missing, desc="2/4 청크별 Marker GPU OCR"):
                build_sub_pdf(start_p, end_p, cur_pdf)
                expected = end_p - start_p
                t0 = time.time()

                def _run_marker_once(pdf_path: str):
                    try:
                        doc_obj = converter.build_document(pdf_path)
                        h_meta = _extract_marker_heading_meta(doc_obj)
                        rend = converter.renderer(doc_obj)
                        del doc_obj
                        return rend, h_meta
                    except AttributeError:
                        return converter(pdf_path), []

                try:
                    rendered, headings_meta = _run_marker_once(cur_pdf)
                except torch.cuda.OutOfMemoryError:
                    print("⚠️ GPU VRAM 부족(OOM) 감지 → 캐시 정리 및 배치 크기 절반 축소 후 재시도...")
                    torch.cuda.empty_cache()
                    _release_system_ram()
                    for env_key in (
                        "RECOGNITION_BATCH_SIZE",
                        "DETECTOR_BATCH_SIZE",
                        "LAYOUT_BATCH_SIZE",
                        "TABLE_REC_BATCH_SIZE",
                        "OCR_ERROR_BATCH_SIZE",
                    ):
                        cur_val = int(os.environ.get(env_key, "32"))
                        os.environ[env_key] = str(max(4, cur_val // 2))
                    rendered, headings_meta = _run_marker_once(cur_pdf)

                raw_md, _, images = text_from_rendered(rendered)
                elapsed = time.time() - t0
                per_page_sec = elapsed / max(1, expected)

                per_page_md = _parse_marker_pages(raw_md, expected)

                # Save extracted images with unique chunk-prefixed keys so chunks never collide
                image_files: Dict[str, str] = {}
                for k, (orig_name, pil_img) in enumerate((images or {}).items()):
                    try:
                        unique_key = f"c{chunk_idx:04d}_{orig_name}"
                        filename = f"c{chunk_idx:04d}_fig_{k + 1}.png"
                        save_path = os.path.join(img_dir, filename)
                        pil_img.save(save_path, format="PNG")
                        image_files[unique_key] = filename
                        per_page_md = [
                            p.replace(f"({orig_name})", f"({unique_key})")
                            for p in per_page_md
                        ]
                    except Exception:
                        pass

                payload = {
                    "start_page": start_p,
                    "end_page": end_p,
                    "per_page_md": per_page_md,
                    "image_files": image_files,
                    "headings_meta": headings_meta,
                }
                final_cp = chunk_path(chunk_idx)
                tmp_cp = f"{final_cp}.tmp"
                with open(tmp_cp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp_cp, final_cp)

                if os.path.exists(cur_pdf):
                    try:
                        os.remove(cur_pdf)
                    except OSError:
                        pass

                # Release chunk RAM & VRAM (including glibc malloc arenas) immediately
                del rendered, raw_md, images, per_page_md, payload
                _release_system_ram()
                if cuda_ok:
                    torch.cuda.empty_cache()

                rss_gb = _get_rss_gb()
                ram_str = f", RAM {rss_gb:.1f} GB" if rss_gb > 0 else ""
                if cuda_ok:
                    alloc_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
                    resv_gb = torch.cuda.memory_reserved(0) / (1024 ** 3)
                    vram_str = f", VRAM {alloc_gb:.2f}/{resv_gb:.2f} GB"
                else:
                    vram_str = ""

                print(
                    f"⚡ 체크포인트 저장 완료: 청크 {chunk_idx + 1}/{num_chunks} "
                    f"(p.{start_p + 1}~{end_p}, {per_page_sec:.2f}초/페이지, "
                    f"이미지 {len(image_files)}개{ram_str}{vram_str})"
                )
        finally:
            if os.path.exists(cur_pdf):
                try:
                    os.remove(cur_pdf)
                except OSError:
                    pass
            # Free GPU/CPU Marker models before Stage 3 & 4
            del converter, model_dict
            _release_system_ram()
            if cuda_ok:
                torch.cuda.empty_cache()

    # Merge all chunk checkpoints in order (keep image paths on disk instead of loading all into RAM)
    all_per_page_md: List[str] = []
    all_headings_meta: List[Dict[str, Any]] = []
    image_paths: Dict[str, str] = {}

    for idx in range(num_chunks):
        with open(chunk_path(idx), "r", encoding="utf-8") as f:
            data = json.load(f)
        start_p = int(data.get("start_page", 0))
        all_per_page_md.extend(data.get("per_page_md", []))
        for hm in (data.get("headings_meta") or []):
            entry = dict(hm)
            entry["page_num"] = start_p + int(entry.get("page_offset", 0)) + 1
            all_headings_meta.append(entry)
        for unique_key, filename in (data.get("image_files") or {}).items():
            full_img_path = os.path.join(img_dir, filename)
            if os.path.exists(full_img_path):
                image_paths[unique_key] = full_img_path

    clean_md = "\n\n".join(p for p in all_per_page_md if p)
    print(f"✅ 전체 청크 병합 완료: 총 {len(all_per_page_md)}페이지, 이미지 {len(image_paths)}개")
    return clean_md, image_paths, all_per_page_md, all_headings_meta


def run_marker_gpu(
    split_pdf_path: str,
    languages: str = "Korean,English",
    force_ocr: bool = True,
) -> Tuple[str, Dict[str, Image.Image], List[str]]:
    """
    Run Marker (Surya layout + reading order + OCR) on GPU in a single pass.
    Returns (full_markdown, extracted_images_dict, per_page_markdown_list).
    """
    import torch
    if torch.cuda.is_available():
        os.environ["TORCH_DEVICE"] = "cuda"

    from marker.converters.pdf import PdfConverter
    from marker.models import create_model_dict
    from marker.config.parser import ConfigParser
    from marker.output import text_from_rendered

    print("2/4 Marker (Surya 레이아웃 + OCR) 모델 로딩 중... (첫 실행 시 모델 다운로드 1~2분 소요)")
    config_dict = {
        "output_format": "markdown",
        "paginate_output": True,
        "force_ocr": force_ocr,
        "languages": languages,
    }
    config_parser = ConfigParser(config_dict)

    model_dict = create_model_dict()
    if torch.cuda.is_available():
        vram_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
        print(f"✅ GPU VRAM 할당 확인: {vram_gb:.2f} GB ({torch.cuda.get_device_name(0)})")
    else:
        print("⚠️ CUDA GPU 미감지 — CPU로 실행됩니다.")
    converter = PdfConverter(
        config=config_parser.generate_config_dict(),
        artifact_dict=model_dict,
        processor_list=config_parser.get_processors(),
        renderer=config_parser.get_renderer(),
    )

    t0 = time.time()
    rendered = converter(split_pdf_path)
    full_md, _, images = text_from_rendered(rendered)
    elapsed = time.time() - t0
    print(f"✅ Marker 분석 완료 ({elapsed:.1f}초, 추출 이미지 {len(images or {})}개)")

    doc = fitz.open(split_pdf_path)
    expected_pages = len(doc)
    doc.close()

    per_page_md = _parse_marker_pages(full_md, expected_pages)
    clean_md = "\n\n".join([p for p in per_page_md if p])
    return clean_md, (images or {}), per_page_md


_PART_LEVEL_RE = re.compile(
    r"^(?:제\s*\d+\s*[부편권](?:[\s.\-:]|$)|Part\s+[IVX\d]+(?:[\s.\-:]|$)|(?:I{1,3}|IV|VI{0,3}|IX|X)[A-Z](?=[\s.\-:]|$)|(?:I{1,3}|IV|V|VI{0,3}|IX|X)\.\s+)",
    re.IGNORECASE,
)
_ROMAN_SHORT_EXCLUDE_RE = re.compile(r"^(?:IN|IS|IF|IT|IP|IO|IX|VS|VI)\b")
_FRONT_BACK_MATTER_RE = re.compile(
    r"^(?:서문|서론|머리말|들어가는\s*말|추천사|프롤로그|결론|맺는말|에필로그|부록|참고문헌|감사의\s*글|주석|찾아보기|목차)(?:[\s.\-:]|$)"
)
_CHAPTER_LEVEL_RE = re.compile(
    r"^(?:제\s*\d+\s*장|Chapter\s+\d+|\d+\s*장)(?:[\s.\-:]|$)",
    re.IGNORECASE,
)
_DECIMAL_3_RE = re.compile(r"^\d+\.\d+\.\d+(?:[\s.\-:]|$)")
_DECIMAL_2_RE = re.compile(r"^\d+\.\d+(?:[\s.\-:]|$)")
_SUBITEM_3_RE = re.compile(r"^(?:\(\d+\)|[①-⑳]|[a-z]\)|[ㄱ-ㅎ]\.)\s*")
_NUMBERED_SUB_RE = re.compile(r"^(?:\d+[\.\)]|[A-Z]\.|[가-하]\.|제\s*\d+\s*절)\s+")


def _is_part_heading(title: str) -> bool:
    t = title.strip()
    if _ROMAN_SHORT_EXCLUDE_RE.match(t) and not re.match(r"^(?:VI)\.\s+", t):
        return False
    # For single-Roman + letter like IA, IB, IIA, IIB, IIC, IID require uppercase code
    if re.match(r"^(?:I{1,3}|IV|VI{0,3}|IX|X)[A-Z](?:[\s.\-:]|$)", t):
        return True
    return bool(_PART_LEVEL_RE.match(t))


def _infer_heading_level(title: str, md_level: int, has_part_level: bool) -> int:
    """
    Infer true book outline hierarchy (Level 1 / 2 / 3) from numbering patterns,
    overriding flat Marker/OCR heading depths (e.g. 'IIB ...' -> 1, '1. ...' -> 2, '(1) ...' -> 3).
    """
    t = title.strip()
    if _is_part_heading(t) or _FRONT_BACK_MATTER_RE.match(t):
        return 1
    if _CHAPTER_LEVEL_RE.match(t):
        return 2 if has_part_level else 1
    if _DECIMAL_3_RE.match(t) or _SUBITEM_3_RE.match(t):
        return 3
    if _DECIMAL_2_RE.match(t):
        return 3 if has_part_level else 2
    if _NUMBERED_SUB_RE.match(t):
        return 2
    if has_part_level:
        return 2
    return 1 if md_level <= 1 else 2


def _normalize_heading_levels(raw_titles_and_md_levels: List[Tuple[str, int]]) -> List[int]:
    """
    Compute valid tree-nested heading levels (starts at 1, never jumps > +1) across a whole book.
    """
    has_part_level = any(_is_part_heading(title) for title, _ in raw_titles_and_md_levels)
    levels: List[int] = []
    prev_level = 0

    for title, md_level in raw_titles_and_md_levels:
        lvl = _infer_heading_level(title, md_level, has_part_level)
        if not levels:
            lvl = 1
        elif lvl > prev_level + 1:
            lvl = prev_level + 1
        lvl = max(1, min(3, lvl))
        levels.append(lvl)
        prev_level = lvl

    return levels


def _enforce_toc_tree(levels: List[int]) -> List[int]:
    """Ensure heading levels start at 1, stay within 1..3, and never jump > +1."""
    out: List[int] = []
    prev_level = 0
    for raw_lvl in levels:
        lvl = max(1, min(3, int(raw_lvl)))
        if not out:
            lvl = 1
        elif lvl > prev_level + 1:
            lvl = prev_level + 1
        out.append(lvl)
        prev_level = lvl
    return out


def _norm_title_key(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def _collect_heading_entries(
    per_page_md: List[str],
    headings_meta: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Collect all candidate headings from per-page Markdown and attach visual bbox metadata
    (single-line height ratio & vertical page position) whenever available.
    """
    heading_re = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
    meta_by_page: Dict[int, List[Dict[str, Any]]] = {}
    for hm in (headings_meta or []):
        pnum = int(hm.get("page_num", 0))
        if pnum > 0:
            meta_by_page.setdefault(pnum, []).append(hm)

    entries: List[Dict[str, Any]] = []
    for page_idx, page_text in enumerate(per_page_md):
        page_num = page_idx + 1
        candidates = meta_by_page.get(page_num, [])
        used_idx = set()

        for line in page_text.splitlines():
            m = heading_re.match(line.strip())
            if not m:
                continue
            md_level = len(m.group(1))
            title = re.sub(r"[*_`]+", "", m.group(2)).strip()
            if not title or len(title) < 2:
                continue

            tkey = _norm_title_key(title)
            matched = None
            for ci, cand in enumerate(candidates):
                if ci in used_idx:
                    continue
                ckey = _norm_title_key(cand.get("title", ""))
                if ckey and (ckey == tkey or ckey in tkey or tkey in ckey):
                    matched = cand
                    used_idx.add(ci)
                    break

            entries.append({
                "id": len(entries),
                "title": title,
                "md_level": md_level,
                "page_num": page_num,
                "line_h_ratio": float(matched.get("line_h_ratio", 0.0)) if matched else 0.0,
                "y_ratio": float(matched.get("y_ratio", 0.5)) if matched else 0.5,
            })

    return entries


def _assign_visual_heading_levels(entries: List[Dict[str, Any]]) -> List[int]:
    """
    Stage 1 heading hierarchy: combine actual visual font-height clustering (bbox)
    with numbering pattern rules so unnumbered chapter titles (e.g. '프랜시스 쉐퍼')
    naturally sit above smaller subheadings (e.g. '밀려서 선 무대').
    """
    if not entries:
        return []

    has_part_level = any(_is_part_heading(e["title"]) for e in entries)
    valid_heights = sorted(e["line_h_ratio"] for e in entries if e.get("line_h_ratio", 0.0) > 0.0)
    use_visual = len(valid_heights) >= 3

    l1_thresh = None
    l2_thresh = None
    med_h = None
    if use_visual:
        med_h = valid_heights[len(valid_heights) // 2]
        # Only cluster into tiers when there is meaningful font-size spread (>= 18%)
        spread = (valid_heights[-1] - valid_heights[0]) / max(1e-5, valid_heights[0])
        if spread >= 0.18:
            # Top tier threshold: largest gap among upper half, or 1.22x median height
            q70 = valid_heights[int(len(valid_heights) * 0.70)]
            q30 = valid_heights[int(len(valid_heights) * 0.30)]
            l1_thresh = max(q70, med_h * 1.18)
            l2_thresh = min(q30, med_h * 0.90) if len(valid_heights) >= 8 else 0.0
        else:
            use_visual = False

    raw_levels: List[int] = []
    for e in entries:
        t = e["title"].strip()
        md_lvl = int(e.get("md_level", 2))
        lh = float(e.get("line_h_ratio", 0.0))
        yr = float(e.get("y_ratio", 0.5))

        # Strong explicit numbering rules always take priority
        if _is_part_heading(t) or _FRONT_BACK_MATTER_RE.match(t):
            lvl = 1
        elif _CHAPTER_LEVEL_RE.match(t):
            lvl = 2 if has_part_level else 1
        elif _DECIMAL_3_RE.match(t) or _SUBITEM_3_RE.match(t):
            lvl = 3
        elif _DECIMAL_2_RE.match(t):
            lvl = 3 if has_part_level else 2
        elif _NUMBERED_SUB_RE.match(t):
            lvl = 2
        elif use_visual and lh > 0.0:
            # Unnumbered heading -> decide by actual printed font height + page position
            if l1_thresh is not None and lh >= l1_thresh:
                lvl = 1
            elif med_h is not None and yr < 0.22 and lh >= med_h * 1.05 and len(t) <= 32:
                lvl = 1
            elif l2_thresh and lh < l2_thresh:
                lvl = 3
            else:
                lvl = 2
        else:
            lvl = 2 if has_part_level else (1 if md_lvl <= 1 else 2)

        raw_levels.append(lvl)

    return _enforce_toc_tree(raw_levels)


def _extract_json_array(text: str) -> Optional[list]:
    """Safely extract the first JSON array from LLM output."""
    if not text:
        return None
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, list) else None
    except Exception:
        return None


def _build_toc_review_prompt(chunk_entries: List[Dict[str, Any]], chunk_levels: List[int]) -> str:
    lines = []
    for e, lvl in zip(chunk_entries, chunk_levels):
        lh = float(e.get("line_h_ratio", 0.0))
        h_str = f"h={lh * 100:.1f}%" if lh > 0 else "h=?"
        pos_str = "top" if float(e.get("y_ratio", 0.5)) < 0.25 else "mid"
        lines.append(f'{e["id"]} | p.{e["page_num"]} | {h_str} | {pos_str} | L{lvl} | {e["title"]}')

    listing = "\n".join(lines)
    return (
        "당신은 한국어 도서 편집자입니다. 아래는 책에서 추출한 전체 제목 목록과 1차 계층(L1/L2/L3)입니다.\n"
        "각 줄 형식: ID | 페이지 | 글자높이비율 | 페이지위치 | 1차수준 | 제목\n\n"
        "작업:\n"
        "1. 번호가 없더라도 책의 상식·문맥·글자높이비율·페이지위치를 종합해 상위 챕터(1) / 소제목(2) / 세부항목(3)을 판단하세요.\n"
        "2. 예: '프랜시스 쉐퍼'(인물/대주제, 큰 글씨, 페이지 상단) -> level 1, 그 아래 이어지는 '밀려서 선 무대'(일화/소주제) -> level 2.\n"
        "3. 첫 번째 항목은 level 1이어야 하며, 하위 수준은 직전보다 1단계 이상 건너뛰지 마세요(1->3 금지).\n"
        "4. 반드시 아래 JSON 배열 형식만 출력하고 다른 설명은 쓰지 마세요:\n"
        '[{"id": 0, "level": 1}, {"id": 1, "level": 2}]\n\n'
        "제목 목록:\n"
        f"{listing}"
    )


def review_toc_with_llm(
    entries: List[Dict[str, Any]],
    stage1_levels: List[int],
    mode: str = "colab_gpu",
    gemini_api_key: str = "",
) -> List[int]:
    """
    Stage 2 heading hierarchy review: send only the compact heading list (not book images)
    to an LLM once to fix common-sense nesting (e.g. '프랜시스 쉐퍼' -> '밀려서 선 무대').
    Modes:
      - "gemini"    : Single REST call to gemini-2.5-flash (requires GEMINI_API_KEY)
      - "colab_gpu" : Local Qwen2.5-3B-Instruct on the freed T4 GPU (no API key, 100% free)
      - "off"       : Keep Stage 1 visual+rule levels as-is
    Always falls back cleanly to `stage1_levels` on any error.
    """
    if not entries or len(entries) <= 1:
        return stage1_levels

    eff_mode = (mode or "off").strip().lower()
    if eff_mode == "off":
        return stage1_levels

    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if eff_mode == "gemini" and not api_key:
        print("ℹ️ GEMINI_API_KEY가 비어 있어 1차 시각적+규칙 계층 결과를 그대로 사용합니다.")
        return stage1_levels

    # Process in chunks of 160 headings so even huge books stay well within context limits
    batch_size = 160
    updated_levels = list(stage1_levels)

    if eff_mode == "gemini" or (eff_mode == "auto" and api_key):
        import urllib.request
        print(f"🧠 2차 목차 검토 중 (Gemini API, 제목 {len(entries)}개)...")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={api_key}"
        )
        try:
            for start in range(0, len(entries), batch_size):
                c_entries = entries[start : start + batch_size]
                c_levels = updated_levels[start : start + batch_size]
                prompt = _build_toc_review_prompt(c_entries, c_levels)
                body = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.1,
                        "responseMimeType": "application/json",
                    },
                }).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                out_text = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                parsed = _extract_json_array(out_text)
                if parsed:
                    valid_ids = {e["id"] for e in c_entries}
                    for item in parsed:
                        if isinstance(item, dict) and item.get("id") in valid_ids:
                            try:
                                lv = int(item.get("level", updated_levels[item["id"]]))
                                updated_levels[item["id"]] = max(1, min(3, lv))
                            except Exception:
                                pass
            result = _enforce_toc_tree(updated_levels)
            changed = sum(1 for a, b in zip(stage1_levels, result) if a != b)
            print(f"✅ 2차 목차 검토 완료 (Gemini): {changed}개 제목 수준 조정됨")
            return result
        except Exception as exc:
            print(f"⚠️ Gemini 목차 검토 실패 → 1차 결과 유지: {exc}")
            return stage1_levels

    if eff_mode == "colab_gpu":
        print(f"🧠 2차 목차 검토 중 (Colab GPU · Qwen2.5-3B-Instruct, 제목 {len(entries)}개)...")
        model = None
        tokenizer = None
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer

            model_id = "Qwen/Qwen2.5-3B-Instruct"
            tokenizer = AutoTokenizer.from_pretrained(model_id)
            use_cuda = torch.cuda.is_available()
            model = AutoModelForCausalLM.from_pretrained(
                model_id,
                torch_dtype=torch.float16 if use_cuda else torch.float32,
                device_map="auto" if use_cuda else None,
            )

            for start in range(0, len(entries), batch_size):
                c_entries = entries[start : start + batch_size]
                c_levels = updated_levels[start : start + batch_size]
                prompt = _build_toc_review_prompt(c_entries, c_levels)
                messages = [{"role": "user", "content": prompt}]
                text_in = tokenizer.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
                inputs = tokenizer([text_in], return_tensors="pt")
                if use_cuda:
                    inputs = {k: v.to(model.device) for k, v in inputs.items()}

                with torch.no_grad():
                    gen_ids = model.generate(
                        **inputs,
                        max_new_tokens=2048,
                        do_sample=False,
                    )
                in_len = inputs["input_ids"].shape[1]
                out_text = tokenizer.decode(gen_ids[0][in_len:], skip_special_tokens=True)
                parsed = _extract_json_array(out_text)
                if parsed:
                    valid_ids = {e["id"] for e in c_entries}
                    for item in parsed:
                        if isinstance(item, dict) and item.get("id") in valid_ids:
                            try:
                                lv = int(item.get("level", updated_levels[item["id"]]))
                                updated_levels[item["id"]] = max(1, min(3, lv))
                            except Exception:
                                pass

            result = _enforce_toc_tree(updated_levels)
            changed = sum(1 for a, b in zip(stage1_levels, result) if a != b)
            print(f"✅ 2차 목차 검토 완료 (Qwen2.5-3B): {changed}개 제목 수준 조정됨")
            return result
        except Exception as exc:
            print(f"⚠️ 로컬 LLM 목차 검토 실패 → 1차 결과 유지: {exc}")
            return stage1_levels
        finally:
            if model is not None:
                del model
            if tokenizer is not None:
                del tokenizer
            _release_system_ram()
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

    return stage1_levels


def extract_toc_from_pages(
    per_page_md: List[str],
    headings_meta: Optional[List[Dict[str, Any]]] = None,
) -> List[List]:
    """
    Extract hierarchically nested PDF bookmarks [level, title, page_1based] from per-page markdown headings.
    """
    entries = _collect_heading_entries(per_page_md, headings_meta)
    if not entries:
        return []
    levels = _assign_visual_heading_levels(entries)
    return [[lvl, e["title"][:120], e["page_num"]] for e, lvl in zip(entries, levels)]


def _strip_markdown_for_search(md_text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", md_text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_`~>|]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_KO_PARTICLE_START_RE = re.compile(
    r"^(고|며|면|서|지만|는데|은데|는데도|니다|습니다|ㅂ니다|신다|한다|된다|이다|었다|았다|였다|은|는|이|가|을|를|의|에|에서|에게|로|으로|와|과|도|만|까지|부터|처럼|보다|라고|다고|다고도|이며|이고)"
)
_VIEWER_FOOTER_RE = re.compile(r"^\s*[ⓘiI1l]?\s*\d{1,3}\s*%\s*/.*$")
_STANDALONE_PAGENUM_RE = re.compile(r"^\s*[-·|/\[\]()\d\s]{1,10}\s*$")
_SENTENCE_END_RE = re.compile(r'[.?!…"\'”’)\]:;]\s*$')
_HANGUL_END_RE = re.compile(r"[가-힣]$")
_HANGUL_START_RE = re.compile(r"^[가-힣]")


def _join_korean_seam(prev_text: str, next_text: str, kiwi=None) -> str:
    """
    Join two wrapped lines naturally:
    - Fixes English hyphenation ('word-' + 'next' -> 'wordnext')
    - Uses kiwipiepy morphological spacing at the Korean seam so split words rejoin
      ('사랑한다' + '고' -> '사랑한다고') while distinct words stay spaced
      ('하나님을' + '사랑한다' -> '하나님을 사랑한다').
    """
    prev_text = prev_text.rstrip()
    next_text = next_text.lstrip()
    if not prev_text:
        return next_text
    if not next_text:
        return prev_text

    # English hyphenation across line break
    if prev_text.endswith("-") and len(prev_text) >= 2 and prev_text[-2].isalpha() and next_text[0].isalpha():
        return prev_text[:-1] + next_text

    # Both sides are Hangul -> inspect the boundary tokens carefully
    if _HANGUL_END_RE.search(prev_text) and _HANGUL_START_RE.search(next_text):
        prev_parts = prev_text.rsplit(None, 1)
        next_parts = next_text.split(None, 1)
        last_tok = prev_parts[-1]
        first_tok = next_parts[0]
        prev_head = prev_parts[0] + " " if len(prev_parts) > 1 else ""
        next_tail = " " + next_parts[1] if len(next_parts) > 1 else ""

        if kiwi is not None:
            try:
                fixed_seam = kiwi.space(last_tok + first_tok, reset_whitespace=True)
                return f"{prev_head}{fixed_seam}{next_tail}"
            except Exception:
                pass

        if _KO_PARTICLE_START_RE.match(first_tok):
            return f"{prev_text}{next_text}"
        return f"{prev_text} {next_text}"

    return f"{prev_text} {next_text}"


def _is_structural_md_line(line: str) -> bool:
    s = line.lstrip()
    return bool(
        re.match(r"^(#{1,6}\s|>\s?|[-*+]\s|\d+[.)]\s|\||!\[|```|~~~)", s)
    )


def clean_korean_markdown(
    per_page_md: List[str],
    use_kiwi: bool = True,
    precomputed_heading_levels: Optional[List[int]] = None,
) -> str:
    """
    Clean OCR Markdown across all pages for high-readability .md and .epub output:
    - Removes e-book viewer progress/footer lines (e.g. 'i 7% / 3 ...') and standalone page numbers
    - Preserves headings, blockquotes, lists, tables, code blocks, and images untouched
    - Unwraps single line breaks inside body paragraphs using morphological Korean seam repair
    - Joins sentences split across page boundaries seamlessly
    - Optionally runs kiwi.space(reset_whitespace=False) to separate accidentally glued tokens
    """
    kiwi = None
    if use_kiwi:
        try:
            from kiwipiepy import Kiwi
            kiwi = Kiwi()
            print("✨ kiwipiepy 한국어 형태소 띄어쓰기/줄바꿈 보정 활성화")
        except Exception as exc:
            print(f"ℹ️ kiwipiepy 미사용 (규칙 기반 보정으로 진행): {exc}")

    # Collect ordered blocks: list of (kind, text) where kind in {"struct", "para"}
    blocks: List[Tuple[str, str]] = []

    for page_md in per_page_md:
        if not page_md:
            continue
        lines = page_md.splitlines()
        in_code = False
        cur_para_lines: List[str] = []

        def flush_para():
            if not cur_para_lines:
                return
            merged = cur_para_lines[0].strip()
            for nxt in cur_para_lines[1:]:
                merged = _join_korean_seam(merged, nxt.strip(), kiwi=kiwi)
            if merged:
                blocks.append(("para", merged))
            cur_para_lines.clear()

        for raw_line in lines:
            stripped = raw_line.strip()

            if stripped.startswith(("```", "~~~")):
                flush_para()
                in_code = not in_code
                blocks.append(("struct", raw_line))
                continue

            if in_code:
                blocks.append(("struct", raw_line))
                continue

            if not stripped:
                flush_para()
                continue

            # Filter viewer footer/progress bars & isolated page numbers
            if _VIEWER_FOOTER_RE.match(stripped):
                continue
            if _STANDALONE_PAGENUM_RE.match(stripped) and not re.match(r"^\d+[.)]\s", stripped):
                continue

            if _is_structural_md_line(raw_line):
                flush_para()
                blocks.append(("struct", stripped))
            else:
                cur_para_lines.append(stripped)

        flush_para()

    # Merge paragraphs split mid-sentence across page boundaries
    merged_blocks: List[Tuple[str, str]] = []
    for kind, text in blocks:
        if (
            kind == "para"
            and merged_blocks
            and merged_blocks[-1][0] == "para"
            and not _SENTENCE_END_RE.search(merged_blocks[-1][1])
        ):
            prev_text = merged_blocks[-1][1]
            merged_blocks[-1] = ("para", _join_korean_seam(prev_text, text, kiwi=kiwi))
        else:
            merged_blocks.append((kind, text))

    # Normalize Markdown heading hierarchy (# / ## / ###) so .md and .epub match PDF bookmarks
    heading_line_re = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
    heading_indices: List[int] = []
    heading_pairs: List[Tuple[str, int]] = []
    for idx_b, (kind, text) in enumerate(merged_blocks):
        if kind != "struct":
            continue
        mh = heading_line_re.match(text.strip())
        if mh:
            clean_title = re.sub(r"[*_`]+", "", mh.group(2)).strip()
            if clean_title and len(clean_title) >= 2:
                heading_indices.append(idx_b)
                heading_pairs.append((clean_title, len(mh.group(1))))

    if heading_pairs:
        if precomputed_heading_levels and len(precomputed_heading_levels) == len(heading_pairs):
            norm_levels = _enforce_toc_tree(precomputed_heading_levels)
        else:
            norm_levels = _normalize_heading_levels(heading_pairs)
        for idx_b, lvl, (clean_title, _) in zip(heading_indices, norm_levels, heading_pairs):
            merged_blocks[idx_b] = ("struct", f"{'#' * lvl} {clean_title}")

    # Light spacing polish on body paragraphs (split glued OCR tokens without wrecking valid spaces)
    final_parts: List[str] = []
    for kind, text in merged_blocks:
        if kind == "para" and kiwi is not None:
            try:
                text = kiwi.space(text, reset_whitespace=False)
            except Exception:
                pass
        final_parts.append(text)

    if kiwi is not None:
        del kiwi
        _release_system_ram()

    return "\n\n".join(p for p in final_parts if p.strip()).strip()


def build_structured_pdf(
    split_pdf_path: str,
    per_page_md: List[str],
    output_pdf_path: str,
    book_title: str = "Structured Book",
    embed_search_text: bool = False,
    precomputed_toc: Optional[List[List]] = None,
) -> Tuple[str, int]:
    """
    Build a clean single-page PDF with Table of Contents (bookmarks) from Marker/OCR headings.
    By default (`embed_search_text=False`), NO misaligned invisible text layer is embedded so
    Google Drive, Samsung Notes, GoodNotes, Preview, etc. run their own exact-coordinate OCR
    automatically while keeping our generated PDF bookmarks intact!
    """
    print("3/4 구조화 PDF (단면 정리 + 좌측 목차/북마크) 생성 중...")
    doc = fitz.open(split_pdf_path)
    toc = precomputed_toc if precomputed_toc is not None else extract_toc_from_pages(per_page_md)

    if embed_search_text:
        font_path = find_korean_font()
        font_name = "nanum" if font_path else "helv"
        for idx in range(len(doc)):
            page = doc[idx]
            if idx >= len(per_page_md):
                continue
            plain = _strip_markdown_for_search(per_page_md[idx])
            if not plain:
                continue
            if font_path:
                page.insert_font(fontname=font_name, fontfile=font_path)
            margin = 18
            rect = fitz.Rect(
                margin,
                margin,
                max(margin + 20, page.rect.width - margin),
                max(margin + 20, page.rect.height - margin),
            )
            try:
                page.insert_textbox(
                    rect,
                    plain,
                    fontname=font_name,
                    fontsize=9,
                    render_mode=3,  # invisible, searchable & selectable
                )
            except Exception:
                pass

    doc.set_metadata({"title": book_title, "creator": "Auto Capture -> Colab Marker Pipeline"})
    if toc:
        doc.set_toc(toc)

    doc.save(output_pdf_path, garbage=4, deflate=True)
    doc.close()
    _release_system_ram()
    mode_label = "북마크 + 검색 텍스트 레이어" if embed_search_text else "북마크 전용 (Drive/삼성노트 자동 OCR 호환)"
    print(f"✅ 구조화 PDF 완료: {output_pdf_path} ({mode_label}, 북마크 {len(toc)}개)")
    return output_pdf_path, len(toc)


def _optimize_epub_image(
    pil_img: Image.Image,
    max_width: int = 1200,
    max_height: Optional[int] = None,
    quality: int = 85,
) -> Tuple[bytes, int, int]:
    """
    Downscale oversized images and encode as optimized JPEG for fast rendering on E-ink, phone, tablet, and laptop.
    Returns (jpeg_bytes, width, height).
    """
    img = pil_img.copy()
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        alpha = img.split()[-1] if img.mode in ("RGBA", "LA") else None
        bg.paste(img, mask=alpha)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    scale = 1.0
    if max_width and w > max_width:
        scale = min(scale, max_width / float(w))
    if max_height and h > max_height:
        scale = min(scale, max_height / float(h))

    if scale < 1.0:
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        img = img.resize(new_size, Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.width, img.height


def build_epub_from_markdown(
    clean_md: str,
    images: Dict[str, Any],
    split_pdf_path: str,
    output_epub_path: str,
    book_title: str = "Converted Book",
    author: str = "Unknown",
    lang: str = "ko",
) -> str:
    """
    Build a clean EPUB3 ebook optimized for laptops, tablets, phones, and E-ink readers:
    - Theme-safe CSS (works in Light, Dark, Sepia, and E-ink modes)
    - Relative typography respecting user reader font/size preferences
    - Aspect-ratio-safe SVG cover page
    - Downscaled optimized JPEG figures with safe viewport sizing
    - Responsive tables for narrow mobile screens
    """
    import markdown as md_lib
    from ebooklib import epub

    print("4/4 EPUB 전자책 생성 중...")
    book = epub.EpubBook()
    book.set_identifier(f"auto-ocr-{int(time.time())}")
    book.set_title(book_title)
    book.set_language(lang)
    book.add_author(author)

    # Use page 1 of split PDF as an aspect-ratio-safe SVG cover page
    cover_page = None
    try:
        pdf_doc = fitz.open(split_pdf_path)
        if len(pdf_doc) > 0:
            pix = pdf_doc[0].get_pixmap(dpi=150, colorspace=fitz.csRGB, alpha=False)
            cover_pil = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            cover_bytes, cw, ch = _optimize_epub_image(
                cover_pil, max_width=1200, max_height=1600, quality=85
            )
            try:
                book.set_cover("cover.jpg", cover_bytes, create_page=False)
                cover_page = epub.EpubHtml(title="표지", file_name="cover.xhtml", lang=lang)
                cover_page.content = (
                    f'<?xml version="1.0" encoding="utf-8"?>'
                    f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                    f'<head><title>Cover</title>'
                    f'<style type="text/css">html,body{{margin:0;padding:0;height:100%;width:100%;text-align:center;}}'
                    f'div{{margin:0;padding:0;height:100vh;width:100%;display:flex;align-items:center;justify-content:center;}}'
                    f'svg{{max-width:100%;max-height:100%;width:100%;height:100%;}}</style>'
                    f'</head><body><div>'
                    f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                    f'viewBox="0 0 {cw} {ch}" preserveAspectRatio="xMidYMid meet" width="100%" height="100%">'
                    f'<image width="{cw}" height="{ch}" xlink:href="cover.jpg"/>'
                    f'</svg></div></body></html>'
                )
                book.add_item(cover_page)
            except TypeError:
                book.set_cover("cover.jpg", cover_bytes)
        pdf_doc.close()
    except Exception:
        cover_page = None

    # Add extracted images into EPUB lazily from disk (optimized JPEG for fast E-ink page turns)
    img_name_map: Dict[str, str] = {}
    for idx, (orig_name, img_src) in enumerate(images.items()):
        try:
            safe_name = f"images/fig_{idx + 1}.jpg"
            if isinstance(img_src, str):
                with Image.open(img_src) as im:
                    jpeg_bytes, _, _ = _optimize_epub_image(im, max_width=1200, quality=85)
            else:
                jpeg_bytes, _, _ = _optimize_epub_image(img_src, max_width=1200, quality=85)
            img_item = epub.EpubItem(
                uid=f"img_{idx + 1}",
                file_name=safe_name,
                media_type="image/jpeg",
                content=jpeg_bytes,
            )
            book.add_item(img_item)
            img_name_map[orig_name] = safe_name
            del jpeg_bytes
        except Exception:
            pass

    # Rewrite image references in markdown to match EPUB internal paths
    md_fixed = clean_md
    for orig_name, safe_name in img_name_map.items():
        md_fixed = md_fixed.replace(f"({orig_name})", f"({safe_name})")

    # Responsive, theme-safe Korean book stylesheet (Dark/Sepia/E-ink compatible)
    css_text = """
    body {
      color: inherit;
      background: transparent;
      line-height: 1.75;
      word-break: keep-all;
      overflow-wrap: break-word;
      margin: 0.8em 5%;
    }
    h1, h2, h3 {
      line-height: 1.35;
      break-after: avoid;
      page-break-after: avoid;
    }
    h1 {
      font-size: 1.5em;
      margin: 1.2em 0 0.7em;
      border-bottom: 1px solid rgba(128, 128, 128, 0.45);
      padding-bottom: 0.3em;
    }
    h2 {
      font-size: 1.25em;
      margin: 1.1em 0 0.5em;
    }
    h3 {
      font-size: 1.08em;
      margin: 0.9em 0 0.4em;
    }
    p {
      margin: 0.65em 0;
      text-indent: 0;
    }
    blockquote {
      border-left: 3px solid rgba(128, 128, 128, 0.45);
      padding-left: 0.9em;
      margin: 0.8em 0;
      opacity: 0.9;
    }
    table {
      border-collapse: collapse;
      width: 100%;
      margin: 0.9em 0;
      font-size: 0.88em;
      overflow-wrap: anywhere;
      word-break: break-word;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    th, td {
      border: 1px solid rgba(128, 128, 128, 0.35);
      padding: 0.4em 0.5em;
      text-align: left;
      vertical-align: top;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    img {
      max-width: 100%;
      max-height: 85vh;
      width: auto;
      height: auto;
      object-fit: contain;
      display: block;
      margin: 0.9em auto;
      page-break-inside: avoid;
      break-inside: avoid;
    }
    pre, code {
      overflow-wrap: break-word;
      white-space: pre-wrap;
    }
    """
    style_item = epub.EpubItem(
        uid="style_book",
        file_name="style/book.css",
        media_type="text/css",
        content=css_text.encode("utf-8"),
    )
    book.add_item(style_item)

    # Split markdown into chapters by H1 (or H2 if no H1 exists)
    has_h1 = bool(re.search(r"^#\s+", md_fixed, flags=re.MULTILINE))
    split_pattern = r"(?=^#\s+)" if has_h1 else r"(?=^##\s+)"
    raw_sections = [s.strip() for s in re.split(split_pattern, md_fixed, flags=re.MULTILINE) if s.strip()]
    if not raw_sections:
        raw_sections = [md_fixed or "(텍스트 없음)"]

    chapters = []
    toc_entries = []

    for i, sec in enumerate(raw_sections):
        lines = sec.splitlines()
        first_line = lines[0].strip() if lines else ""
        m_title = re.match(r"^#{1,3}\s+(.+)$", first_line)
        chap_title = re.sub(r"[*_`]+", "", m_title.group(1)).strip() if m_title else (
            "서문 / 앞부분" if i == 0 else f"섹션 {i + 1}"
        )

        body_html = md_lib.markdown(sec, extensions=["tables", "fenced_code"])
        chap_file = f"chap_{i + 1:03d}.xhtml"

        # Assign anchor IDs to H2/H3 subheadings and build nested EPUB TOC entries
        sub_links = []
        sub_counter = 0

        def _inject_sub_id(match):
            nonlocal sub_counter
            tag = match.group(1)
            attrs = match.group(2) or ""
            inner_html = match.group(3)
            sub_counter += 1
            anchor_id = f"sub_{sub_counter}"
            plain_sub = html.unescape(re.sub(r"<[^>]+>", "", inner_html)).strip()
            if plain_sub:
                sub_links.append(
                    epub.Link(f"{chap_file}#{anchor_id}", plain_sub[:120], f"chap_{i + 1}_{anchor_id}")
                )
            return f'<{tag} id="{anchor_id}"{attrs}>{inner_html}</{tag}>'

        body_html = re.sub(
            r"<(h[23])([^>]*)>(.*?)</\1>",
            _inject_sub_id,
            body_html,
            flags=re.IGNORECASE | re.DOTALL,
        )

        chap = epub.EpubHtml(title=chap_title, file_name=chap_file, lang=lang)
        chap.content = (
            f"<html><head><title>{html.escape(chap_title)}</title></head>"
            f"<body>{body_html}</body></html>"
        )
        chap.add_item(style_item)
        book.add_item(chap)
        chapters.append(chap)

        chap_link = epub.Link(chap_file, chap_title, f"chap_{i + 1}")
        if sub_links:
            toc_entries.append((chap_link, sub_links))
        else:
            toc_entries.append(chap_link)

    book.toc = tuple(toc_entries)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ([cover_page, "nav"] + chapters) if cover_page is not None else (["nav"] + chapters)

    epub.write_epub(output_epub_path, book, {})
    print(f"✅ EPUB 생성 완료: {output_epub_path} (챕터 {len(chapters)}개)")
    return output_epub_path


def process_book(
    input_pdf_path: str,
    output_dir: str = "output",
    split_mode: str = "auto",
    languages: str = "Korean,English",
    skip_blank: bool = True,
    make_pdf: bool = True,
    make_epub: bool = True,
    make_md: bool = True,
    chunk_pages: int = 20,
    resume: bool = True,
    book_name: Optional[str] = None,
    engine: str = "marker_gpu",
    turbo_gpu: bool = True,
    skip_math_ocr: bool = True,
    toc_llm_review: str = "colab_gpu",
    gemini_api_key: str = "",
) -> Dict[str, str]:
    """
    End-to-end resumable GPU pipeline for one captured PDF:
    1. Split 2-page spreads into single pages (reuses existing split PDF on resume)
    2. Run GPU OCR engine in page chunks with disk checkpoints:
       - "marker_gpu": Marker (Surya layout/tables/headings) with FP16 turbo batching & async prefetch
       - "fast_gpu":   EasyOCR (CTC PyTorch CUDA, ~5-10x faster on T4) with heading/paragraph heuristics
    3. Build structured PDF (with bookmarks + invisible search layer)
    4. Build EPUB3 ebook (with SVG cover + chapters + TOC + multi-device CSS)
    """
    if book_name:
        base = book_name.strip()
    else:
        base = os.path.splitext(os.path.basename(input_pdf_path))[0]
        for suffix in ("_image", "_split"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        if base == "input":
            base = os.path.basename(os.path.dirname(os.path.abspath(input_pdf_path))) or "book"

    book_dir = os.path.join(output_dir, base)
    os.makedirs(book_dir, exist_ok=True)

    split_pdf = os.path.join(book_dir, f"{base}_split.pdf")
    if resume and os.path.exists(split_pdf) and os.path.getsize(split_pdf) > 0:
        print(f"⏭️ 기존 분할 PDF 재사용: {split_pdf}")
    elif os.path.abspath(input_pdf_path) == os.path.abspath(split_pdf):
        print(f"⏭️ 분할 PDF 직접 사용: {split_pdf}")
    else:
        split_spread_pdf(
            input_pdf_path,
            split_pdf,
            split_mode=split_mode,
            skip_blank=skip_blank,
        )

    if engine == "fast_gpu":
        clean_md, images, per_page_md, headings_meta = run_fast_gpu_chunked(
            split_pdf,
            work_dir=book_dir,
            chunk_pages=chunk_pages,
            languages=languages,
        )
    else:
        clean_md, images, per_page_md, headings_meta = run_marker_chunked(
            split_pdf,
            work_dir=book_dir,
            chunk_pages=chunk_pages,
            languages=languages,
            force_ocr=True,
            turbo_gpu=turbo_gpu,
            skip_math_ocr=skip_math_ocr,
        )

    # 2-stage heading hierarchy: Stage 1 (visual bbox height + rules) -> Stage 2 (LLM common-sense review)
    heading_entries = _collect_heading_entries(per_page_md, headings_meta)
    stage1_levels = _assign_visual_heading_levels(heading_entries)
    final_levels = review_toc_with_llm(
        heading_entries,
        stage1_levels,
        mode=toc_llm_review,
        gemini_api_key=gemini_api_key,
    )
    final_toc = [
        [lvl, e["title"][:120], e["page_num"]]
        for e, lvl in zip(heading_entries, final_levels)
    ]

    if make_md or make_epub:
        clean_md = clean_korean_markdown(
            per_page_md,
            use_kiwi=True,
            precomputed_heading_levels=final_levels,
        )

    outputs: Dict[str, str] = {}

    if make_md:
        md_path = os.path.join(book_dir, f"{base}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(clean_md)
        outputs["md"] = md_path

    if make_pdf:
        pdf_path = os.path.join(book_dir, f"{base}_structured.pdf")
        build_structured_pdf(
            split_pdf,
            per_page_md,
            pdf_path,
            book_title=base,
            embed_search_text=False,
            precomputed_toc=final_toc,
        )
        outputs["pdf"] = pdf_path

    if make_epub:
        epub_path = os.path.join(book_dir, f"{base}.epub")
        build_epub_from_markdown(clean_md, images, split_pdf, epub_path, book_title=base)
        outputs["epub"] = epub_path

    return outputs
