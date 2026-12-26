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
from typing import Any, List, Tuple, Dict, Optional

import numpy as np
from PIL import Image
import fitz  # PyMuPDF
from tqdm.auto import tqdm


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


def _is_blank_page(gray: np.ndarray, ink_delta: float = 18.0, min_ink_ratio: float = 0.004) -> bool:
    """Return True if the page is almost entirely uniform background (e.g. empty half of a cover spread)."""
    bg = float(np.median(gray))
    ink_ratio = float((np.abs(gray.astype(np.float32) - bg) > ink_delta).mean())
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
    Uses a tiny low-res pass (40 DPI) to locate the gutter, saves cropped halves as compact JPEG,
    and periodically shrinks PyMuPDF's internal pixmap store to prevent Colab 12GB OOM crashes.
    Returns (output_pdf_path, total_single_pages).
    """
    src = fitz.open(input_pdf_path)
    out = fitz.open()
    zoom = render_dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    gutter_mat = fitz.Matrix(40.0 / 72.0, 40.0 / 72.0)

    for idx in tqdm(range(len(src)), desc="1/4 양면 → 단면 분할 중"):
        page = src[idx]
        pw, ph = page.rect.width, page.rect.height
        aspect = pw / max(1.0, ph)

        should_split = (
            split_mode == "always"
            or (split_mode == "auto" and aspect >= aspect_threshold)
        )

        if not should_split:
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
            out.insert_pdf(src, from_page=idx, to_page=idx)
            continue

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

        # Periodically release PyMuPDF's internal image cache & Python garbage
        if (idx + 1) % 10 == 0:
            fitz.TOOLS.store_shrink(100)
        if (idx + 1) % 25 == 0:
            gc.collect()

    out.save(output_pdf_path, garbage=3, deflate=True)
    total_pages = len(out)
    out.close()
    src.close()
    fitz.TOOLS.store_shrink(100)
    gc.collect()
    print(f"✅ 단면 분할 완료: {total_pages}페이지 ({output_pdf_path})")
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


def run_marker_chunked(
    split_pdf_path: str,
    work_dir: str,
    chunk_pages: int = 15,
    languages: str = "Korean,English",
    force_ocr: bool = True,
) -> Tuple[str, Dict[str, str], List[str]]:
    """
    Run Marker in page chunks with atomic JSON checkpoints saved to `work_dir/chunks/`.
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
            f"{done_count}개 완료(건너뜀), {len(missing)}개 남음 (청크당 {chunk_pages}페이지)"
        )

        import torch
        if torch.cuda.is_available():
            os.environ["TORCH_DEVICE"] = "cuda"

        from marker.converters.pdf import PdfConverter
        from marker.models import create_model_dict
        from marker.config.parser import ConfigParser
        from marker.output import text_from_rendered

        print("Marker (Surya 레이아웃 + OCR) 모델 로딩 중... (첫 실행 시 모델 다운로드 1~2분 소요)")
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

        tmp_pdf = os.path.join(chunks_dir, "_tmp_chunk.pdf")
        full_doc = fitz.open(split_pdf_path)

        try:
            for chunk_idx, start_p, end_p in tqdm(missing, desc="2/4 청크별 Marker OCR"):
                expected = end_p - start_p
                sub_doc = fitz.open()
                sub_doc.insert_pdf(full_doc, from_page=start_p, to_page=end_p - 1)
                sub_doc.save(tmp_pdf)
                sub_doc.close()

                t0 = time.time()
                rendered = converter(tmp_pdf)
                raw_md, _, images = text_from_rendered(rendered)
                elapsed = time.time() - t0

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
                }
                final_cp = chunk_path(chunk_idx)
                tmp_cp = f"{final_cp}.tmp"
                with open(tmp_cp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp_cp, final_cp)

                if os.path.exists(tmp_pdf):
                    try:
                        os.remove(tmp_pdf)
                    except OSError:
                        pass

                print(
                    f"💾 체크포인트 저장 완료: 청크 {chunk_idx + 1}/{num_chunks} "
                    f"(p.{start_p + 1}~{end_p}, {elapsed:.1f}초, 이미지 {len(image_files)}개)"
                )

                # Release chunk RAM & VRAM immediately
                del rendered, raw_md, images, per_page_md, payload
                gc.collect()
                try:
                    import torch
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass
        finally:
            full_doc.close()
            fitz.TOOLS.store_shrink(100)
            if os.path.exists(tmp_pdf):
                try:
                    os.remove(tmp_pdf)
                except OSError:
                    pass
            # Free GPU/CPU Marker models before Stage 3 & 4
            del converter, model_dict
            gc.collect()
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

    # Merge all chunk checkpoints in order (keep image paths on disk instead of loading all into RAM)
    all_per_page_md: List[str] = []
    image_paths: Dict[str, str] = {}

    for idx in range(num_chunks):
        with open(chunk_path(idx), "r", encoding="utf-8") as f:
            data = json.load(f)
        all_per_page_md.extend(data.get("per_page_md", []))
        for unique_key, filename in (data.get("image_files") or {}).items():
            full_img_path = os.path.join(img_dir, filename)
            if os.path.exists(full_img_path):
                image_paths[unique_key] = full_img_path

    clean_md = "\n\n".join(p for p in all_per_page_md if p)
    print(f"✅ 전체 청크 병합 완료: 총 {len(all_per_page_md)}페이지, 이미지 {len(image_paths)}개")
    return clean_md, image_paths, all_per_page_md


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


def extract_toc_from_pages(per_page_md: List[str]) -> List[List]:
    """
    Extract PDF bookmarks [level, title, page_1based] from per-page markdown headings.
    """
    toc: List[List] = []
    heading_re = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
    prev_level = 0

    for page_idx, page_text in enumerate(per_page_md):
        page_num = page_idx + 1
        for line in page_text.splitlines():
            m = heading_re.match(line.strip())
            if not m:
                continue
            level = len(m.group(1))
            title = re.sub(r"[*_`]+", "", m.group(2)).strip()
            if not title or len(title) < 2:
                continue
            # PyMuPDF requires TOC level to start at 1 and never jump by more than +1
            if not toc:
                level = 1
            elif level > prev_level + 1:
                level = prev_level + 1
            toc.append([level, title[:120], page_num])
            prev_level = level

    return toc


def _strip_markdown_for_search(md_text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", md_text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_`~>|]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def build_structured_pdf(
    split_pdf_path: str,
    per_page_md: List[str],
    output_pdf_path: str,
    book_title: str = "Structured Book",
) -> Tuple[str, int]:
    """
    Add PDF Table of Contents (bookmarks) + invisible searchable Korean text layer to the split PDF.
    """
    print("3/4 구조화 PDF (목차/북마크 + 검색 텍스트 레이어) 생성 중...")
    doc = fitz.open(split_pdf_path)
    font_path = find_korean_font()
    font_name = "nanum" if font_path else "helv"

    toc = extract_toc_from_pages(per_page_md)

    for idx in range(len(doc)):
        page = doc[idx]
        if idx >= len(per_page_md):
            continue
        plain = _strip_markdown_for_search(per_page_md[idx])
        if not plain:
            continue

        if font_path:
            page.insert_font(fontname=font_name, fontfile=font_path)

        # Insert invisible searchable text cleanly inside the page bounds
        margin = 18
        rect = fitz.Rect(margin, margin, max(margin + 20, page.rect.width - margin), max(margin + 20, page.rect.height - margin))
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
    fitz.TOOLS.store_shrink(100)
    gc.collect()
    print(f"✅ 구조화 PDF 완료: {output_pdf_path} (북마크 {len(toc)}개)")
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

        body_html = md_lib.markdown(sec, extensions=["tables", "fenced_code", "nl2br"])
        chap_file = f"chap_{i + 1:03d}.xhtml"
        chap = epub.EpubHtml(title=chap_title, file_name=chap_file, lang=lang)
        chap.content = (
            f"<html><head><title>{html.escape(chap_title)}</title></head>"
            f"<body>{body_html}</body></html>"
        )
        chap.add_item(style_item)
        book.add_item(chap)
        chapters.append(chap)
        toc_entries.append(epub.Link(chap_file, chap_title, f"chap_{i + 1}"))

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
    chunk_pages: int = 15,
    resume: bool = True,
    book_name: Optional[str] = None,
) -> Dict[str, str]:
    """
    End-to-end resumable pipeline for one captured PDF:
    1. Split 2-page spreads into single pages (reuses existing split PDF on resume)
    2. Run Marker GPU layout + OCR in page chunks with disk checkpoints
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

    clean_md, images, per_page_md = run_marker_chunked(
        split_pdf,
        work_dir=book_dir,
        chunk_pages=chunk_pages,
        languages=languages,
        force_ocr=True,
    )

    outputs: Dict[str, str] = {}

    if make_md:
        md_path = os.path.join(book_dir, f"{base}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(clean_md)
        outputs["md"] = md_path

    if make_pdf:
        pdf_path = os.path.join(book_dir, f"{base}_structured.pdf")
        build_structured_pdf(split_pdf, per_page_md, pdf_path, book_title=base)
        outputs["pdf"] = pdf_path

    if make_epub:
        epub_path = os.path.join(book_dir, f"{base}.epub")
        build_epub_from_markdown(clean_md, images, split_pdf, epub_path, book_title=base)
        outputs["epub"] = epub_path

    return outputs
