from __future__ import annotations

from pathlib import Path
from typing import Any

from happy_figure_edit._vendor.svg_pptx_converter.svg_to_pptx.pptx_builder import (
    create_pptx_with_native_svg,
)


def convert_svg_to_editable_pptx(
    svg_path: Path,
    pptx_path: Path,
    *,
    trace_path: Path | None,
    title: str,
    subject: str,
) -> bool:
    return bool(
        create_pptx_with_native_svg(
            [svg_path],
            pptx_path,
            canvas_format=None,
            verbose=False,
            transition=None,
            use_native_shapes=True,
            enable_notes=False,
            animation=None,
            merge_paragraphs=True,
            conversion_trace_path=trace_path,
            doc_metadata={
                "title": title,
                "subject": subject,
            },
        )
    )
