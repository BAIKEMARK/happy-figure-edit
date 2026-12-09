#!/usr/bin/env python3
"""
End-to-end smoke test on examples/docs2kg. Run from the repo root:

    uv run python tests/smoke_test.py

Needs `resvg` on PATH (qa-diff, 3D preview). Writes only to a temporary directory.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT / "scripts" / "lfs_cli.py")]
EX = ROOT / "examples" / "docs2kg"
LAYERS = [str(EX / "layers" / f"layer{i}.webp") for i in range(1, 6)]
ROLES = ["base", "icons", "graphs", "arrows", "text"]


def run(*args, ok=True):
    proc = subprocess.run(CLI + [str(a) for a in args], capture_output=True, text=True)
    if ok and proc.returncode != 0:
        sys.exit(f"FAILED: {' '.join(map(str, args[:1]))}\n{proc.stdout}\n{proc.stderr}")
    if not ok and proc.returncode == 0:
        sys.exit(f"Expected failure but succeeded: {' '.join(map(str, args))}")
    return proc


def check(cond, msg):
    if not cond:
        sys.exit(f"FAILED: {msg}")
    print(f"ok  {msg}")


def main():
    t = Path(tempfile.mkdtemp(prefix="lfs_smoke_"))

    run("inspect", "--original", EX / "original.jpg", "--layers", *LAYERS, "--output", t / "inspect")
    rep = json.loads((t / "inspect" / "inspect_report.json").read_text())
    check(rep["vs_original"]["mean_abs_diff"] < 10, "inspect: recomposite close to original")

    run("decouple", "--layers", *LAYERS, "--roles", *ROLES, "--output", t / "dec")
    man = json.loads((t / "dec" / "manifest.json").read_text())
    base = [c for c in man["components"] if c["layer_index"] == 1]
    by_id = {c["id"]: c for c in base}
    check(len(base) == 14, f"decouple: 14 base panels (got {len(base)})")
    check(sum(1 for c in base if c["parent"]) == 8, "decouple: 8 nested panels have a parent")
    check(all(c["sprite"] for c in base), "decouple: every base panel has a sprite")
    blue = next(c for c in base if c["hex"] == "#dbe9f9")
    check(by_id[blue["parent"]]["bbox"][0] < blue["bbox"][0], "decouple: blue panel's parent is its enclosing column")

    # Layer without alpha: white background must be keyed out, not become one canvas-sized component
    rgb = t / "layer2_rgb.png"
    src = Image.open(LAYERS[1]).convert("RGBA")
    flat = Image.new("RGB", src.size, (255, 255, 255))
    flat.paste(src, mask=src.split()[3])
    flat.save(rgb)
    run("decouple", "--layers", LAYERS[0], rgb, "--roles", "base", "icons", "--output", t / "dec_rgb")
    man_rgb = json.loads((t / "dec_rgb" / "manifest.json").read_text())
    check(man_rgb["layers"][1]["component_count"] > 5, "decouple: white-background RGB layer is keyed")

    svg = t / "figure_v1.svg"
    run("draft-svg", "--manifest", t / "dec" / "manifest.json", "--output", svg)
    run("qa-diff", "--original", EX / "original.jpg", "--svg", svg, "--manifest", t / "dec" / "manifest.json", "--output", t / "qa")
    qa = json.loads((t / "qa" / "quality_report.json").read_text())
    check(qa["global_mean_abs_diff"] < rep["vs_original"]["mean_abs_diff"] + 1.0, "draft-svg: Level-1 SVG matches the recomposite")
    w, h = man["canvas"]["width"], man["canvas"]["height"]
    biggest = max((r["bbox"][2] * r["bbox"][3] for r in qa["diff_regions"]), default=0)
    check(biggest < 0.1 * w * h, "qa-diff: no hotspot region swallows the canvas")
    run("qa-diff", "--original", EX / "original.jpg", "--svg", svg, "--manifest", t / "nope.json", "--output", t / "qa2", ok=False)
    print("ok  qa-diff: missing manifest is an error")

    out = run("export-pptx", "--svg", svg, "--output", t / "l1.pptx").stdout
    check(f"{len(man['components'])} pictures" in out, "export-pptx: one picture per component")

    fancy = t / "fancy.svg"
    fancy.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200" viewBox="0 0 400 200">'
        '<g fill="#ff0000" transform="translate(10,20)" font-size="20">'
        '<rect x="0" y="0" width="50" height="30"/>'
        '<ellipse cx="100" cy="20" rx="30" ry="10" style="fill:#00ff00"/>'
        '<polyline points="150,0 170,30 190,0" fill="none" stroke="#0000ff"/>'
        '<path d="M 200 0 L 240 0 Q 250 15 240 30 Z"/>'
        '<path d="M 250 0 A 10 10 0 0 1 270 0" stroke="#000"/>'
        '<text x="10" y="80">中文 ABC</text></g></svg>', encoding="utf-8")
    out = run("export-pptx", "--svg", fancy, "--output", t / "fancy.pptx").stdout
    from pptx import Presentation
    shapes = list(Presentation(str(t / "fancy.pptx")).slides[0].shapes)
    check(len(shapes) == 5, f"export-pptx: rect/ellipse/polyline/path/text converted (got {len(shapes)})")
    check(abs(shapes[0].left / (Presentation(str(t / "fancy.pptx")).slide_width / 400) - 10) < 0.01, "export-pptx: translate() applied")
    check("skipped 1 x <path> with arc" in out, "export-pptx: unsupported arc path reported")

    run("render-3d-video", "--mode", "components", "--svg", svg, "--preview-only", "--output", t / "prev.png")
    check(Image.open(t / "prev.png").size == (1920, 1080), "render-3d-video: components preview renders")
    run("render-3d-video", "--mode", "components", "--svg", t / "missing.svg", "--layers", LAYERS[0],
        "--preview-only", "--output", t / "x.png", ok=False)
    print("ok  render-3d-video: missing --svg is an error")

    run("render-3d-viewer", "--layers", *LAYERS[:2], "--labels", "a</script>b", "x", "--title", "<i>T</i>",
        "--output", t / "v.html")
    html = (t / "v.html").read_text()
    check(html.count("</script>") == 1 and "&lt;i&gt;" in html, "render-3d-viewer: title/labels escaped")

    edge_cases(t)
    print(f"\nAll smoke checks passed. Outputs in {t}")


def edge_cases(t: Path):
    from PIL import ImageDraw

    # qa-diff: a thin line that exists only in the SVG must still be flagged (symmetric tolerance)
    Image.new("RGB", (200, 100), "white").save(t / "white.png")
    for width in (1, 2):
        line_svg = t / f"line{width}.svg"
        line_svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100">'
            '<rect x="0" y="0" width="200" height="100" fill="#fff"/>'
            f'<rect x="20" y="50" width="160" height="{width}" fill="#000"/></svg>', encoding="utf-8")
        run("qa-diff", "--original", t / "white.png", "--svg", line_svg, "--output", t / f"qa_line{width}")
        regions = json.loads((t / f"qa_line{width}" / "quality_report.json").read_text())["diff_regions"]
        check(any(r["bbox"][2] >= 150 for r in regions), f"qa-diff: extra {width}px line in the SVG is detected")

    # White-background RGB layer: a white card must stay opaque, the hole of a ring must stay
    # transparent. Only decidable with --original.
    W, H = 300, 200
    base = Image.new("RGB", (W, H), "white")
    ImageDraw.Draw(base).rectangle([20, 20, 280, 180], fill=(200, 210, 230), outline=(90, 90, 90), width=3)
    base.save(t / "wb_base.png")

    def draw_fg(img):
        d = ImageDraw.Draw(img)
        d.rectangle([40, 50, 130, 140], fill="white", outline="black", width=3)
        d.ellipse([170, 60, 240, 130], outline="black", width=6)
        return img
    draw_fg(Image.new("RGB", (W, H), "white")).save(t / "wb_fg.png")
    draw_fg(base.copy()).save(t / "wb_orig.png")
    run("inspect", "--layers", t / "wb_base.png", t / "wb_fg.png", "--original", t / "wb_orig.png", "--output", t / "wb_ins")
    comp = np.array(Image.open(t / "wb_ins" / "recomposited.png"))
    check(comp[95, 85].tolist() == [255, 255, 255], "white keying: enclosed white card stays opaque with --original")
    check(comp[95, 205].tolist() == [200, 210, 230], "white keying: ring hole stays transparent with --original")

    # decouple: a sprite is cut by its own mask, not its bbox (dot inside an L-shape's bbox)
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rectangle([40, 40, 60, 160], fill=(255, 0, 0, 255))
    d.rectangle([40, 140, 200, 160], fill=(255, 0, 0, 255))
    d.ellipse([120, 60, 150, 90], fill=(0, 0, 255, 255))
    ov.save(t / "ov.png")
    run("decouple", "--layers", t / "wb_base.png", t / "ov.png", "--roles", "base", "icons", "--output", t / "dec_ov")
    man = json.loads((t / "dec_ov" / "manifest.json").read_text())
    l_shape = max((c for c in man["components"] if c["layer_index"] == 2), key=lambda c: c["bbox"][2] * c["bbox"][3])
    sp = np.array(Image.open(t / "dec_ov" / l_shape["sprite"]))
    check(int(((sp[:, :, 2] > 200) & (sp[:, :, 3] > 0)).sum()) == 0, "decouple: neighbour inside the bbox is not copied into a sprite")

    # export-pptx: malformed path data is skipped with a warning instead of crashing
    bad = t / "bad_path.svg"
    bad.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
                   '<path d="10 10 L 20 20" stroke="#000"/><path d="M 10 10 L 20" stroke="#000"/></svg>', encoding="utf-8")
    out = run("export-pptx", "--svg", bad, "--output", t / "bad_path.pptx").stdout
    check("skipped 2 x <path> with malformed path data" in out, "export-pptx: malformed paths are reported, not fatal")


if __name__ == "__main__":
    main()
