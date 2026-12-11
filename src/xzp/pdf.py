"""PDF 渲染：固定 dpi 与页序，供视觉模型判分使用。"""

from __future__ import annotations

from pathlib import Path

import pymupdf

DEFAULT_DPI = 150


class PdfError(RuntimeError):
    """PDF 无法读取或页面为空。"""


def page_count(pdf_path: Path | str) -> int:
    with pymupdf.open(str(pdf_path)) as doc:
        return doc.page_count


def render_pages(pdf_path: Path | str, out_dir: Path | str,
                 dpi: int = DEFAULT_DPI) -> list[Path]:
    """逐页渲染成 PNG，返回按页序排列的路径。

    页序即 PDF 页序，不重排、不合并，保证判分时「第 N 页」的引用与人工核对一致。
    """
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with pymupdf.open(str(pdf_path)) as doc:
        if doc.page_count == 0:
            raise PdfError(f"{pdf_path} 没有页面")
        paths: list[Path] = []
        for i, page in enumerate(doc, 1):
            pix = page.get_pixmap(dpi=dpi)
            path = out_dir / f"p{i:02d}.png"
            pix.save(str(path))
            paths.append(path)
    return paths


def crop_top(path: Path | str, out_path: Path | str, keep_from_px: int) -> Path:
    """裁掉页面上部 ``keep_from_px`` 像素。

    仅用于教师侧材料（如答案幻灯片去掉页眉装饰）。**不要**用它来「去身份」学生
    作答：裁掉姓名学号不等于去身份，手写内容仍属敏感个人信息。
    """
    from PIL import Image

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(path) as img:
        w, h = img.size
        if keep_from_px >= h:
            raise PdfError(f"{path} 高度 {h} 不足以裁掉 {keep_from_px} 像素")
        img.crop((0, keep_from_px, w, h)).save(out_path)
    return out_path
