"""PaddleOCR + PyMuPDF PDF-to-Markdown parser."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF

from papers_studio.config.schema import ParserConfig


@dataclass(slots=True)
class ParsedPaperResult:
    """Paths and metadata produced by parsing a paper PDF."""

    markdown_path: Path
    ir_path: Path
    assets_dir: Path
    page_count: int
    engine_used: str
    markdown_text: str
    figure_paths: list[Path]
    table_paths: list[Path]


def _clean_text(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class PaddlePDFParser:
    """Convert PDFs to structured Markdown + JSON IR using PaddleOCR & PyMuPDF."""

    def __init__(self, parser_config: ParserConfig) -> None:
        self.config = parser_config

    def parse(self, pdf_path: Path, output_dir: Path) -> ParsedPaperResult:
        pdf_path = Path(pdf_path)
        output_dir = Path(output_dir)
        pages_dir = output_dir / "pages"
        figures_dir = output_dir / "assets" / "figures"
        tables_dir = output_dir / "assets" / "tables"
        for d in (output_dir, pages_dir, figures_dir, tables_dir):
            d.mkdir(parents=True, exist_ok=True)

        md_path = output_dir / f"{pdf_path.stem}.md"
        ir_path = output_dir / "document.json"

        doc = fitz.open(pdf_path)
        page_count = len(doc)
        scale = self.config.dpi / 72.0

        layout_engine = self._init_layout_detector() if self.config.engine == "paddle" else None
        ocr_engine = None
        tried_ocr = False
        warnings = []
        if self.config.engine == "paddle" and layout_engine is None:
            warnings.append("Paddle layout unavailable. Using native PDF extraction.")

        pages_ir: list[dict[str, Any]] = []
        md_sections: list[str] = [f"# {pdf_path.stem}", ""]
        all_figures: list[Path] = []
        all_tables: list[Path] = []

        for page_idx in range(page_count):
            page = doc[page_idx]
            page_num = page_idx + 1
            page_png = pages_dir / f"page_{page_num:03d}.png"
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            pix.save(str(page_png))

            native_text = self._extract_native_text(page)
            layout_items: list[dict[str, Any]] = []
            page_figures: list[Path] = []
            page_tables: list[Path] = []
            ocr_text = ""

            if layout_engine is not None:
                layout_items, page_figures, page_tables = self._run_layout(
                    layout_engine, page_png, page_num, figures_dir, tables_dir
                )

            if not page_figures:
                page_figures = self._extract_native_images(doc, page, page_num, figures_dir)

            if layout_items:
                native_text = self._layout_text(page, layout_items, scale)
            elif layout_engine is not None:
                warnings.append(f"Page {page_num}: no Paddle layout detected.")
            rows = []
            try:
                detected = page.find_tables().tables
                for idx, table in enumerate(detected):
                    rows.append({"rows": table.extract(), "row_count": table.row_count,
                                 "column_count": table.col_count, "bbox": list(table.bbox)})
                    if not any(item["label"].lower() == "table" for item in layout_items):
                        dest = tables_dir / f"p{page_num:03d}_native_{idx}.png"
                        page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=table.bbox).save(dest)
                        page_tables.append(dest)
            except Exception:
                warnings.append(f"Page {page_num}: native table extraction failed.")
            all_figures.extend(page_figures)
            all_tables.extend(page_tables)

            need_ocr = (
                self.config.enable_ocr == "true"
                or (self.config.enable_ocr == "auto" and len(native_text.strip()) < 80)
            )
            if need_ocr and self.config.engine == "paddle":
                if not tried_ocr:
                    tried_ocr = True
                    ocr_engine = self._init_ocr_engine()
                if ocr_engine is not None:
                    ocr_text = self._run_ocr(ocr_engine, page_png)
                if not ocr_text:
                    warnings.append(f"Page {page_num}: Paddle OCR returned no text.")

            chosen_text = native_text if len(native_text.strip()) >= len(ocr_text.strip()) else ocr_text
            rel_figures = [str(p.relative_to(output_dir)) for p in page_figures]
            rel_tables = [str(p.relative_to(output_dir)) for p in page_tables]
            pages_ir.append(
                {
                    "page": page_num,
                    "width": page.rect.width,
                    "height": page.rect.height,
                    "text": chosen_text,
                    "ocr_used": bool(ocr_text and chosen_text == ocr_text),
                    "page_image": str(page_png.relative_to(output_dir)),
                    "table_data": rows,
                    "layout_items": layout_items,
                    "figures": rel_figures,
                    "tables": rel_tables,
                }
            )
            section_parts = [f"## Page {page_num}", "", chosen_text]
            for rel in rel_figures:
                section_parts.append(f"![Figure]({rel})")
            for rel in rel_tables:
                section_parts.append(f"![Table]({rel})")
            md_sections.append("\n".join(section_parts) + "\n")

        doc.close()
        engine_used = "paddle+pymupdf" if any(p["layout_items"] or p["ocr_used"] for p in pages_ir) else "pymupdf"
        markdown_text = "\n".join(md_sections).strip() + "\n"
        md_path.write_text(markdown_text, encoding="utf-8")
        ir_path.write_text(
            json.dumps({"source": str(pdf_path), "engine": engine_used, "warnings": warnings, "pages": pages_ir}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return ParsedPaperResult(
            markdown_path=md_path,
            ir_path=ir_path,
            assets_dir=output_dir / "assets",
            page_count=page_count,
            engine_used=engine_used,
            markdown_text=markdown_text,
            figure_paths=all_figures,
            table_paths=all_tables,
        )

    @staticmethod
    def _extract_native_text(page: fitz.Page) -> str:
        blocks = page.get_text("blocks", sort=True)
        texts = [str(b[4]).strip() for b in blocks if len(b) >= 5 and str(b[4]).strip()]
        return _clean_text("\n\n".join(texts))

    @staticmethod
    def _layout_text(page, items, scale):
        # Group lines by the smallest enclosing layout region. Keep unmatched lines.
        regions = [(fitz.Rect(item["coordinate"]), item) for item in items if len(item["coordinate"]) == 4]
        groups = {}
        for block in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]:
            for line in block.get("lines", []):
                rect = fitz.Rect(line["bbox"]) * page.rotation_matrix * scale
                center = (rect.tl + rect.br) / 2
                index = min((i for i, (box, _) in enumerate(regions) if center in box),
                            key=lambda i: regions[i][0].get_area(), default=None)
                if index is None:
                    index = len(regions)
                    regions.append((rect, {}))
                groups.setdefault(index, []).append("".join(span["text"] for span in line["spans"]))
        mid = page.rect.width * scale / 2
        barriers = sorted(box.y0 for i, (box, _) in enumerate(regions)
                          if i in groups and box.x0 < mid * .8 and box.x1 > mid * 1.2)

        def order(i):
            box = regions[i][0]
            wide = box.x0 < mid * .8 and box.x1 > mid * 1.2
            return (sum(y < box.y0 for y in barriers), 2 if wide else int(box.x0 >= mid * .96), box.y0, box.x0)

        parts = []
        for i in sorted(groups, key=order):
            body = "\n".join(groups[i])
            regions[i][1]["text"] = body
            parts.append(body)
        return _clean_text("\n\n".join(parts))

    def _init_layout_detector(self) -> Any:
        try:
            from paddleocr import LayoutDetection  # type: ignore

            kwargs: dict[str, Any] = {"model_name": self.config.layout_model_name}
            if self.config.layout_model_dir:
                kwargs["model_dir"] = self.config.layout_model_dir
            return LayoutDetection(**kwargs)
        except Exception:
            return None

    def _init_ocr_engine(self) -> Any:
        if self.config.enable_ocr == "false":
            return None
        try:
            from paddleocr import PaddleOCR  # type: ignore

            kwargs: dict[str, Any] = {"use_textline_orientation": True}
            if self.config.ocr_det_model_name:
                kwargs["text_detection_model_name"] = self.config.ocr_det_model_name
            if self.config.ocr_rec_model_name:
                kwargs["text_recognition_model_name"] = self.config.ocr_rec_model_name
            if self.config.ocr_det_model_dir:
                kwargs["text_detection_model_dir"] = self.config.ocr_det_model_dir
            if self.config.ocr_rec_model_dir:
                kwargs["text_recognition_model_dir"] = self.config.ocr_rec_model_dir
            return PaddleOCR(**kwargs)
        except Exception:
            return None

    @staticmethod
    def _extract_native_images(
        doc: fitz.Document,
        page: fitz.Page,
        page_num: int,
        figures_dir: Path,
    ) -> list[Path]:
        saved: list[Path] = []
        for idx, info in enumerate(page.get_images(full=True)):
            xref = info[0]
            try:
                img_dict = doc.extract_image(xref)
                img_bytes = img_dict.get("image")
                ext = img_dict.get("ext", "png")
                if not img_bytes:
                    continue
                dest = figures_dir / f"p{page_num:03d}_img_{idx}.{ext}"
                dest.write_bytes(img_bytes)
                saved.append(dest)
            except Exception:
                continue
        return saved

    @staticmethod
    def _run_layout(
        layout_engine: Any,
        page_png: Path,
        page_num: int,
        figures_dir: Path,
        tables_dir: Path,
    ) -> tuple[list[dict[str, Any]], list[Path], list[Path]]:
        items: list[dict[str, Any]] = []
        figures: list[Path] = []
        tables: list[Path] = []
        try:
            from PIL import Image

            results = layout_engine.predict(str(page_png))
            img = Image.open(page_png)
            for idx, res in enumerate(results or []):
                boxes = res.get("boxes", []) if isinstance(res, dict) else getattr(res, "boxes", [])
                for b_idx, box in enumerate(boxes or []):
                    label = str(box.get("label", "")) if isinstance(box, dict) else str(getattr(box, "label", ""))
                    coord = box.get("coordinate", []) if isinstance(box, dict) else getattr(box, "coordinate", [])
                    coordinates = [float(value) for value in coord] if coord is not None else []
                    items.append({"label": label, "coordinate": coordinates})
                    if len(coordinates) == 4 and label.lower() in {"figure", "image", "chart", "table"}:
                        x1, y1, x2, y2 = [int(value) for value in coordinates]
                        crop = img.crop((max(0, x1), max(0, y1), min(img.width, x2), min(img.height, y2)))
                        is_table = label.lower() == "table"
                        target_dir = tables_dir if is_table else figures_dir
                        dest = target_dir / f"p{page_num:03d}_{idx}_{b_idx}.png"
                        crop.save(dest)
                        items[-1]["asset"] = str(dest.relative_to(page_png.parent.parent))
                        if is_table:
                            tables.append(dest)
                        else:
                            figures.append(dest)
        except Exception:
            return items, figures, tables
        return items, figures, tables

    @staticmethod
    def _run_ocr(ocr_engine: Any, page_png: Path) -> str:
        try:
            results = ocr_engine.predict(str(page_png))
            lines: list[str] = []
            for res in results or []:
                texts = res.get("rec_texts", []) if isinstance(res, dict) else getattr(res, "rec_texts", [])
                for t in texts or []:
                    if str(t).strip():
                        lines.append(str(t).strip())
            return _clean_text("\n".join(lines))
        except Exception:
            return ""
