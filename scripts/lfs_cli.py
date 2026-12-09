#!/usr/bin/env python3
"""
layered-figure-studio CLI (lfs_cli.py)

Unified pipeline turning layered AI-generated diagrams into:
  1. Verified layer recomposites (`inspect`)
  2. Decoupled component manifests & sprites (`decouple`)
  3. resvg pixel-by-pixel QA heatmaps & defect tiles (`qa-diff`)
  4. 100% native editable PowerPoint decks compiled directly from patched SVG (`export-pptx`)
  5. Studio-grade 3D exploded videos — both Layer-Stack AND Component-Cascade ("构件串型") (`render-3d-video`)
  6. Self-contained interactive 3D HTML viewers (`render-3d-viewer`)
"""

import argparse
import base64
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


# ---------------------------------------------------------------------------
# Shared utilities
# ---------------------------------------------------------------------------

def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def find_component_boxes(mask: np.ndarray, dilate_px: int = 3, min_area: int = 40):
    """Find tight bounding boxes [x0, y0, x1, y1] of connected components on a boolean mask."""
    im = Image.fromarray((mask.astype(np.uint8) * 255))
    if dilate_px > 0:
        im = im.filter(ImageFilter.MaxFilter(dilate_px * 2 + 1))
    m = np.array(im) > 127
    h, w = m.shape
    vis = np.zeros_like(m, dtype=bool)
    boxes = []
    for y in range(h):
        xs = np.where(m[y] & ~vis[y])[0]
        for x in xs:
            if vis[y, x]:
                continue
            stack = [(int(y), int(x))]
            vis[y, x] = True
            y0 = y1 = int(y)
            x0 = x1 = int(x)
            cnt = 0
            while stack:
                cy, cx = stack.pop()
                cnt += 1
                if cy < y0: y0 = cy
                if cy > y1: y1 = cy
                if cx < x0: x0 = cx
                if cx > x1: x1 = cx
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and m[ny, nx] and not vis[ny, nx]:
                        vis[ny, nx] = True
                        stack.append((ny, nx))
            if cnt >= min_area:
                sub = mask[y0:y1 + 1, x0:x1 + 1]
                sy, sx = np.where(sub)
                if len(sy) > 0:
                    boxes.append((
                        int(x0 + sx.min()),
                        int(y0 + sy.min()),
                        int(x0 + sx.max() + 1),
                        int(y0 + sy.max() + 1),
                    ))
    boxes.sort(key=lambda b: (b[0] // 140, b[1]))
    return boxes


def label_mask(mask: np.ndarray):
    """4-connected component labeling of a boolean mask. Returns (labels int32 array, count); 0 = unlabeled."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    n = 0
    for y in range(h):
        for x in np.where(mask[y] & (labels[y] == 0))[0]:
            if labels[y, x]:
                continue
            n += 1
            labels[y, x] = n
            stack = [(y, int(x))]
            while stack:
                cy, cx = stack.pop()
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not labels[ny, nx]:
                        labels[ny, nx] = n
                        stack.append((ny, nx))
    return labels, n


def white_to_alpha(rgb: np.ndarray) -> np.ndarray:
    """Convert a white-background RGB layer to RGBA ("color to alpha" against pure white)."""
    c = rgb.astype(np.float32)
    a = ((255.0 - c).max(axis=2) / 255.0)
    a[a < 8 / 255.0] = 0.0
    safe = np.maximum(a, 1e-6)[:, :, None]
    col = np.clip(255.0 - (255.0 - c) / safe, 0, 255)
    return np.dstack([col, a * 255.0]).astype(np.uint8)


def restore_enclosed_white(rgba: np.ndarray, rgb: np.ndarray, original: np.ndarray) -> int:
    """
    A white-background RGB layer cannot tell "white object fill" (a white card, a white atom) from
    "background showing through" (the counter of an 'o', the inside of a ring icon): both are
    enclosed pure white. Decide per enclosed white region with the original composite: if the
    original is also white there, it is an object fill and is made opaque again; otherwise it stays
    transparent. White connected to the image border is always background. Edits `rgba` in place
    and returns the number of regions restored.
    """
    labels, n = label_mask(rgb.min(axis=2) >= 248)
    if n == 0:
        return 0
    border = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    orig_white = original.min(axis=2) >= 235
    total = np.bincount(labels.ravel(), minlength=n + 1)
    white_hits = np.bincount(labels.ravel(), weights=orig_white.ravel(), minlength=n + 1)
    keep = np.zeros(n + 1, dtype=bool)
    keep[1:] = white_hits[1:] > 0.5 * total[1:]
    keep[border] = False
    mask = keep[labels]
    rgba[mask] = (255, 255, 255, 255)
    return int(keep.sum())


def layer_to_rgba(im: Image.Image, original: np.ndarray | None = None) -> tuple[Image.Image, bool]:
    """Return (RGBA image, keyed). Layers without an alpha channel get white keyed out; with
    `original` (same size, RGB array) enclosed white object fills are kept opaque."""
    if "A" in im.mode or (im.mode == "P" and "transparency" in im.info):
        return im.convert("RGBA"), False
    rgb = np.array(im.convert("RGB"))
    rgba = white_to_alpha(rgb)
    if original is not None:
        restore_enclosed_white(rgba, rgb, original)
    return Image.fromarray(rgba), True


def load_original_for(path: str | None, size) -> np.ndarray | None:
    """Load the original composite as an RGB array matching `size` (warns if it had to be resized)."""
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        die(f"Original image not found: {p}")
    orig = Image.open(p).convert("RGB")
    if orig.size != tuple(size):
        print(f"Warning: original is {orig.size} but layers are {tuple(size)}; resizing original for comparison.")
        orig = orig.resize(tuple(size), Image.Resampling.LANCZOS)
    return np.array(orig)


def split_base_containers(arr: np.ndarray, min_area: int, tol: int = 6, stroke_px: int = 3):
    """
    Split an opaque base layer into nested container panels.
    Flat fill regions are separated wherever neighbouring pixels jump by more than `tol`
    (strokes, anti-aliasing, or a fill/background colour step), so panels nested inside
    other panels come out as separate containers.
    Returns (containers, background_rgb). Each container: bbox, fill/stroke colour,
    `alpha` mask (fill + holes + stroke ring) and `child_paint` mask (where children sit).
    """
    a = arr.astype(np.int16)
    h, w = a.shape[:2]
    edge = np.zeros((h, w), dtype=bool)
    dx = np.abs(a[:, 1:] - a[:, :-1]).max(axis=2) > tol
    dy = np.abs(a[1:] - a[:-1]).max(axis=2) > tol
    edge[:, 1:] |= dx
    edge[:, :-1] |= dx
    edge[1:] |= dy
    edge[:-1] |= dy

    labels, n = label_mask(~edge)
    border = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    border = border[border > 0]
    bg_label = int(np.bincount(border).argmax()) if border.size else 0
    bg_mask = labels == bg_label if bg_label else np.zeros((h, w), dtype=bool)
    bg_rgb = np.median(arr[bg_mask], axis=0).astype(int).tolist() if bg_mask.any() else [255, 255, 255]

    areas = np.bincount(labels.ravel(), minlength=n + 1)
    grow = 2 * stroke_px + 1
    containers = []
    for lab in range(1, n + 1):
        if lab == bg_label or areas[lab] < min_area:
            continue
        ys, xs = np.where(labels == lab)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        # Skip thin slivers (e.g. the gap between two strokes)
        if min(y1 - y0, x1 - x0) < 2 * grow:
            continue
        # Footprint: flood "outside" from a box drawn just beyond this panel's stroke, through flat
        # (non-edge) pixels of other regions only. Strokes block the flood, so the stroke itself,
        # fill fragments inside it and nested panels all end up inside the footprint.
        m = stroke_px + 3
        ey0, ey1, ex0, ex1 = max(0, y0 - m), min(h, y1 + m), max(0, x0 - m), min(w, x1 + m)
        region = labels[ey0:ey1, ex0:ex1] == lab
        flat_other = ~edge[ey0:ey1, ex0:ex1] & ~region
        olab, _ = label_mask(flat_other)
        bl = np.unique(np.concatenate([olab[0], olab[-1], olab[:, 0], olab[:, -1]]))
        bl = bl[bl > 0]
        filled = np.zeros((h, w), dtype=bool)
        filled[ey0:ey1, ex0:ex1] = ~np.isin(olab, bl) | region
        alpha = filled & ~bg_mask
        ys2, xs2 = np.where(alpha)
        bx0, by0, bx1, by1 = int(xs2.min()), int(ys2.min()), int(xs2.max() + 1), int(ys2.max() + 1)

        fill_px = arr[ey0:ey1, ex0:ex1][region]
        fill = np.median(fill_px, axis=0).astype(int)
        inner = np.array(Image.fromarray(alpha.astype(np.uint8) * 255).filter(ImageFilter.MinFilter(grow))) > 127
        ring = arr[alpha & ~inner]
        stroke = None
        if len(ring):
            dist = np.abs(ring.astype(int) - fill).max(axis=1)
            far = ring[dist >= np.percentile(dist, 70)]
            stroke = np.median(far, axis=0).astype(int).tolist()
        containers.append({
            "bbox": [bx0, by0, bx1 - bx0, by1 - by0],
            "area": int(alpha.sum()),
            "fill": fill.tolist(),
            "stroke": stroke,
            "alpha": alpha,
            "filled": filled,
        })

    # Parent = smallest other container whose filled area covers this one's centre
    containers.sort(key=lambda c: c["area"], reverse=True)
    for i, c in enumerate(containers):
        x, y, cw, ch = c["bbox"]
        cy, cx = y + ch // 2, x + cw // 2
        c["parent"] = None
        for j in range(i - 1, -1, -1):
            if containers[j]["filled"][cy, cx]:
                c["parent"] = j
                break
    return containers, bg_rgb


def component_masks(mask: np.ndarray, dilate_px: int = 3, min_area: int = 40):
    """Like find_component_boxes, but also returns the dilated label map so callers can cut each
    component out by its own mask instead of its bbox. Returns (labels, [(label, (x0, y0, x1, y1))])."""
    im = Image.fromarray(mask.astype(np.uint8) * 255)
    if dilate_px > 0:
        im = im.filter(ImageFilter.MaxFilter(dilate_px * 2 + 1))
    labels, n = label_mask(np.array(im) > 127)
    counts = np.bincount(labels.ravel(), minlength=n + 1)
    comps = []
    for lab in range(1, n + 1):
        if counts[lab] < min_area:
            continue
        ys, xs = np.where(mask & (labels == lab))
        if len(ys):
            comps.append((lab, (int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1))))
    comps.sort(key=lambda c: (c[1][0] // 140, c[1][1]))
    return labels, comps


def parse_hex_color(s: str | None):
    if not s or s.strip().lower() in ("none", "transparent"):
        return None
    s = s.strip()
    if s.startswith("#"):
        s = s[1:]
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        if len(s) == 6:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", s)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def load_system_font(size: int):
    candidates = [
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Avenir Next.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


# ---------------------------------------------------------------------------
# Subcommand 1: inspect
# ---------------------------------------------------------------------------

def cmd_inspect(args):
    out_dir = ensure_dir(args.output)
    layer_paths = [Path(p) for p in args.layers]
    if len(layer_paths) < 2:
        die("Please pass at least 2 layers to --layers (base layer first).")

    layers_info = []
    base_size = None
    comp = None

    for idx, lp in enumerate(layer_paths):
        if not lp.exists():
            die(f"Layer file not found: {lp}")
        im = Image.open(lp)
        if base_size is None:
            base_size = im.size
            orig_arr = load_original_for(args.original, base_size)
        elif im.size != base_size:
            die(f"Layer size mismatch: {lp.name} is {im.size}, expected {base_size}")

        if idx == 0:
            rgba, keyed = im.convert("RGBA"), False
        else:
            rgba, keyed = layer_to_rgba(im, orig_arr)
            if keyed:
                how = "enclosed white kept where the original is white" if orig_arr is not None else "pass --original to keep white object fills opaque"
                print(f"Note: {lp.name} has no alpha channel; keyed out its white background ({how}).")
        arr = np.array(rgba)
        alpha = arr[:, :, 3]
        opaque_pct = float((alpha > 20).mean() * 100.0)
        has_real_alpha = (not keyed) and ("A" in im.mode or im.mode == "P") and (int(alpha.min()) < 250)

        layers_info.append({
            "index": idx + 1,
            "path": str(lp.resolve()),
            "format": im.format,
            "size": list(im.size),
            "mode": im.mode,
            "has_real_alpha": has_real_alpha,
            "white_keyed": keyed,
            "opaque_percent": round(opaque_pct, 2),
        })
        comp = rgba if comp is None else Image.alpha_composite(comp, rgba)

    recomp_path = out_dir / "recomposited.png"
    comp_rgb = comp.convert("RGB")
    comp_rgb.save(recomp_path)

    mae = rms = None
    if orig_arr is not None:
        diff = np.abs(np.array(comp_rgb, dtype=np.float32) - orig_arr.astype(np.float32))
        mae = round(float(diff.mean()), 3)
        rms = round(float(np.sqrt(np.mean(diff ** 2))), 3)

    report = {
        "schema": "layered-figure-studio.inspect.v1",
        "canvas": {"width": base_size[0], "height": base_size[1]},
        "layer_count": len(layers_info),
        "layers": layers_info,
        "recomposited_png": str(recomp_path),
        "vs_original": {"mean_abs_diff": mae, "rms_diff": rms} if mae is not None else None,
    }
    rep_path = out_dir / "inspect_report.json"
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Success! Inspect report written to: {rep_path}")
    print(f"Recomposited image written to: {recomp_path}" + (f" (MAE vs original = {mae}/255)" if mae is not None else ""))


# ---------------------------------------------------------------------------
# Subcommand 2: decouple
# ---------------------------------------------------------------------------

def cmd_decouple(args):
    out_dir = ensure_dir(args.output)
    sprites_dir = ensure_dir(out_dir / "sprites")
    layer_paths = [Path(p) for p in args.layers]
    roles = args.roles if args.roles else [f"layer{i+1}" for i in range(len(layer_paths))]
    if len(roles) != len(layer_paths):
        die("--roles count must match --layers count.")

    base_im = Image.open(layer_paths[0]).convert("RGB")
    w, h = base_im.size
    orig_arr = load_original_for(args.original, (w, h))
    manifest = {
        "schema": "layered-figure-studio.manifest.v1",
        "canvas": {"width": w, "height": h},
        "layers": [],
        "components": [],
    }

    dilate_map = {"base": 0, "domains": 4, "icons": 3, "graphs": 6, "molecules": 8, "arrows": 3, "ions": 2, "text": 5}
    min_area_map = {"base": 800, "domains": 200, "icons": 60, "graphs": 100, "molecules": 80, "arrows": 40, "ions": 30, "text": 35}

    comp_counter = 0
    for idx, (lp, role) in enumerate(zip(layer_paths, roles)):
        im = Image.open(lp)
        role_key = role.lower()
        dil = dilate_map.get(role_key, 3)
        min_a = min_area_map.get(role_key, 50)

        if im.size != (w, h):
            die(f"Layer size mismatch: {lp.name} is {im.size}, expected {(w, h)} (same as layer 1).")
        layer_extra = {}
        if idx == 0 or role_key == "base":
            arr = np.array(im.convert("RGB"))
            containers, bg_rgb = split_base_containers(arr, min_area=min_a)
            layer_extra["background_rgb"] = bg_rgb
            layer_extra["background_hex"] = "#%02x%02x%02x" % tuple(bg_rgb)
            pfx = f"L{idx+1}_{role.upper()}"
            ids = [f"{pfx}_{bi+1:03d}" for bi in range(len(containers))]
            layer_comps = []
            for bi, c in enumerate(containers):
                comp_counter += 1
                cid = ids[bi]
                x, y, cw, ch = c["bbox"]
                # Sprite = this panel only: children are painted over with this panel's fill,
                # so every nested panel can be moved independently.
                px = arr.copy()
                for child in containers:
                    if child.get("parent") == bi:
                        px[child["alpha"]] = c["fill"]
                sp = np.dstack([px, c["alpha"].astype(np.uint8) * 255])[y:y + ch, x:x + cw]
                sp_name = f"{cid}.png"
                Image.fromarray(sp, "RGBA").save(sprites_dir / sp_name)
                med = c["fill"]
                entry = {
                    "id": cid,
                    "layer_index": idx + 1,
                    "role": role,
                    "bbox": c["bbox"],
                    "median_rgb": med,
                    "hex": f"#{med[0]:02x}{med[1]:02x}{med[2]:02x}",
                    "stroke_hex": ("#%02x%02x%02x" % tuple(c["stroke"])) if c["stroke"] else None,
                    "parent": ids[c["parent"]] if c["parent"] is not None else None,
                    "sprite": f"sprites/{sp_name}",
                }
                manifest["components"].append(entry)
                layer_comps.append(cid)
        else:
            rgba, keyed = layer_to_rgba(im, orig_arr)
            if keyed:
                layer_extra["white_keyed"] = True
                how = "enclosed white kept where the original is white" if orig_arr is not None else "pass --original to keep white object fills opaque"
                print(f"Note: {lp.name} has no alpha channel; keyed out its white background ({how}).")
            arr = np.array(rgba)
            mask = arr[:, :, 3] > 20
            labels, comps = component_masks(mask, dilate_px=dil, min_area=min_a)
            layer_comps = []
            for bi, (lab, (x0, y0, x1, y1)) in enumerate(comps):
                comp_counter += 1
                cid = f"L{idx+1}_{role.upper()}_{bi+1:03d}"
                pad = 1
                px0, py0 = max(0, x0 - pad), max(0, y0 - pad)
                px1, py1 = min(w, x1 + pad), min(h, y1 + pad)
                sp_name = f"{cid}.png"
                # Cut by this component's own (dilated) mask, so neighbours whose bboxes overlap
                # this one are not copied into the sprite.
                sp = arr[py0:py1, px0:px1].copy()
                sp[labels[py0:py1, px0:px1] != lab, 3] = 0
                Image.fromarray(sp, "RGBA").save(sprites_dir / sp_name)
                entry = {
                    "id": cid,
                    "layer_index": idx + 1,
                    "role": role,
                    "bbox": [px0, py0, px1 - px0, py1 - py0],
                    "sprite": f"sprites/{sp_name}",
                }
                manifest["components"].append(entry)
                layer_comps.append(cid)

        manifest["layers"].append({
            "index": idx + 1,
            "role": role,
            "path": str(lp.resolve()),
            "component_count": len(layer_comps),
            **layer_extra,
        })

    man_path = out_dir / "manifest.json"
    man_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Success! Decoupled {comp_counter} components across {len(layer_paths)} layers -> {man_path}")


# ---------------------------------------------------------------------------
# Subcommand 2b: draft-svg (Level-1 auto assembly: every component a movable <image>)
# ---------------------------------------------------------------------------

def png_data_uri(path: Path) -> str:
    buf = io.BytesIO()
    Image.open(path).convert("RGBA").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def cmd_draft_svg(args):
    man_p = Path(args.manifest)
    if not man_p.exists():
        die(f"Manifest not found: {man_p}")
    man = json.loads(man_p.read_text(encoding="utf-8"))
    w, h = man["canvas"]["width"], man["canvas"]["height"]

    root = ET.Element("svg", {
        "xmlns": "http://www.w3.org/2000/svg",
        "width": str(w), "height": str(h), "viewBox": f"0 0 {w} {h}",
    })
    n_images = 0
    for layer in sorted(man["layers"], key=lambda l: l["index"]):
        idx = layer["index"]
        g = ET.SubElement(root, "g", {"id": f"LAYER{idx}", "data-layer": str(idx), "data-label": layer["role"]})
        if "background_hex" in layer:
            # Base layer: canvas colour first, then every container panel (parents before children).
            g.set("data-cascade", "plane")
            ET.SubElement(g, "rect", {
                "id": f"L{idx}_CANVAS", "x": "0", "y": "0", "width": str(w), "height": str(h),
                "fill": layer["background_hex"],
            })
        for c in man["components"]:
            if c["layer_index"] != idx or not c.get("sprite"):
                continue
            x, y, cw, ch = c["bbox"]
            ET.SubElement(g, "image", {
                "id": c["id"], "x": str(x), "y": str(y), "width": str(cw), "height": str(ch),
                "href": png_data_uri(man_p.parent / c["sprite"]),
            })
            n_images += 1

    out_p = Path(args.output)
    ensure_dir(out_p.parent)
    ET.indent(root)
    ET.ElementTree(root).write(out_p, encoding="utf-8", xml_declaration=False)
    print(f"Success! Assembled {n_images} movable <image> components into Level-1 SVG -> {out_p}")


# ---------------------------------------------------------------------------
# Subcommand 3: qa-diff
# ---------------------------------------------------------------------------

def cmd_qa_diff(args):
    resvg_bin = shutil.which("resvg")
    if not resvg_bin:
        die("`resvg` executable not found on PATH. Install it first: `brew install resvg` (macOS) or `cargo install resvg`.")

    out_dir = ensure_dir(args.output)
    orig_p = Path(args.original)
    svg_p = Path(args.svg)
    if not orig_p.exists(): die(f"Original image not found: {orig_p}")
    if not svg_p.exists(): die(f"SVG file not found: {svg_p}")

    if args.manifest and not Path(args.manifest).exists():
        die(f"Manifest not found: {args.manifest}")

    rendered_p = out_dir / "rendered.png"
    proc = subprocess.run([resvg_bin, str(svg_p), str(rendered_p)], capture_output=True, text=True)
    if proc.returncode != 0:
        die(f"resvg failed to render {svg_p}:\n{proc.stderr.strip()}")

    rend = Image.open(rendered_p).convert("RGB")
    w, h = rend.size
    orig = Image.open(orig_p).convert("RGB")
    if orig.size != (w, h):
        print(f"Warning: original is {orig.size} but SVG renders at {(w, h)}; resizing original for comparison.")
        orig = orig.resize((w, h), Image.Resampling.LANCZOS)

    orig_arr = np.array(orig, dtype=np.float32)
    rend_arr = np.array(rend, dtype=np.float32)
    abs_diff = np.abs(orig_arr - rend_arr)

    mean_abs_diff = float(abs_diff.mean())
    rms_diff = float(np.sqrt(np.mean(abs_diff ** 2)))

    # Hotspots use a symmetric 1px shift-tolerant diff, so anti-aliasing / sub-pixel font drift does
    # not light up every text line and merge into one canvas-sized region. Each direction matches a
    # pixel against the best of the other image's 3x3 neighbourhood; taking the max of both directions
    # keeps thin strokes that exist in only one image (an extra 1-2px line drawn in the SVG would
    # vanish in a one-way orig->rend match). Global MAE/RMS above stay raw.
    def tolerant(a, b):
        bp = np.pad(b, ((1, 1), (1, 1), (0, 0)), mode="edge")
        best = np.full((h, w), np.inf, dtype=np.float32)
        for oy in range(3):
            for ox in range(3):
                best = np.minimum(best, np.abs(a - bp[oy:oy + h, ox:ox + w]).mean(axis=2))
        return best
    gray_diff = np.maximum(tolerant(orig_arr, rend_arr), tolerant(rend_arr, orig_arr))

    # Optional per-component MAE from manifest.json
    comp_diffs = []
    if args.manifest:
        man = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        for c in man.get("components", []):
            x, y, cw, ch = c["bbox"]
            x0, y0 = max(0, int(x)), max(0, int(y))
            x1, y1 = min(w, int(x + cw)), min(h, int(y + ch))
            if x1 > x0 and y1 > y0:
                comp_diffs.append({
                    "id": c["id"],
                    "role": c.get("role", ""),
                    "bbox": c["bbox"],
                    "mean_abs_diff": round(float(abs_diff[y0:y1, x0:x1].mean()), 2),
                })
        comp_diffs.sort(key=lambda d: d["mean_abs_diff"], reverse=True)

    # Cluster high-diff hotspots
    hot = gray_diff > float(args.threshold)
    hot_boxes = find_component_boxes(hot, dilate_px=3, min_area=40)
    diff_regions = []
    for x0, y0, x1, y1 in hot_boxes:
        diff_regions.append({
            "bbox": [x0, y0, x1 - x0, y1 - y0],
            "hot_pixels": int(hot[y0:y1, x0:x1].sum()),
            "mean_abs_diff": round(float(abs_diff[y0:y1, x0:x1].mean()), 2),
        })
    diff_regions.sort(key=lambda r: r["hot_pixels"], reverse=True)

    # Visual heatmap
    heat_rgb = orig_arr * 0.35 + 255.0 * 0.65
    amp = np.clip(gray_diff * 3.2, 0, 255) / 255.0
    heat_rgb[:, :, 0] = heat_rgb[:, :, 0] * (1 - amp) + 235 * amp
    heat_rgb[:, :, 1] = heat_rgb[:, :, 1] * (1 - amp) + 25 * amp
    heat_rgb[:, :, 2] = heat_rgb[:, :, 2] * (1 - amp) + 60 * amp
    diff_img = Image.fromarray(np.clip(heat_rgb, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(diff_img)
    for idx, reg in enumerate(diff_regions[:12]):
        x, y, rw, rh = reg["bbox"]
        d.rectangle([x - 2, y - 2, x + rw + 2, y + rh + 2], outline=(220, 20, 60), width=2)
        d.rectangle([x - 2, max(0, y - 16), x + 28, y], fill=(220, 20, 60))
        d.text((x + 2, max(0, y - 15)), f"D{idx+1}", fill=(255, 255, 255))

    diff_path = out_dir / "diff_heatmap.png"
    diff_img.save(diff_path)

    # Zoomed 3-column defect inspection tiles (Original | Rendered | Diff)
    top_k = diff_regions[:8]
    if top_k:
        tw, th = 260, 150
        sheet = Image.new("RGB", (tw * 3 + 40, th * len(top_k) + 38), (24, 27, 34))
        sd = ImageDraw.Draw(sheet)
        sd.text((14, 10), f"TOP {len(top_k)} DEFECT REGIONS | Global MAE={mean_abs_diff:.2f}, RMS={rms_diff:.2f}", fill=(255, 255, 255))
        for i, reg in enumerate(top_k):
            x, y, rw, rh = reg["bbox"]
            pad = 14
            cx0, cy0 = max(0, x - pad), max(0, y - pad)
            cx1, cy1 = min(w, x + rw + pad), min(h, y + rh + pad)
            ry = 36 + i * th
            for ci, src in enumerate([orig, rend, diff_img]):
                crop = src.crop((cx0, cy0, cx1, cy1))
                crop.thumbnail((tw - 8, th - 24), Image.Resampling.LANCZOS)
                sheet.paste(crop, (12 + ci * (tw + 8), ry + 18))
            sd.text((14, ry + 2), f"D{i+1} bbox={reg['bbox']} hot={reg['hot_pixels']}px MAE={reg['mean_abs_diff']}", fill=(250, 204, 21))
        tiles_path = out_dir / "defect_tiles.png"
        sheet.save(tiles_path)
    else:
        tiles_path = None

    report = {
        "schema": "layered-figure-studio.qa_diff.v1",
        "svg": str(svg_p.resolve()),
        "rendered_png": str(rendered_p),
        "diff_heatmap_png": str(diff_path),
        "defect_tiles_png": str(tiles_path) if tiles_path else None,
        "global_mean_abs_diff": round(mean_abs_diff, 3),
        "global_rms_diff": round(rms_diff, 3),
        "top_component_diffs": comp_diffs[:15],
        "diff_regions": diff_regions[:12],
    }
    rep_path = out_dir / "quality_report.json"
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Success! QA Diff complete: Global MAE={mean_abs_diff:.3f}, RMS={rms_diff:.3f}")
    print(f"Report: {rep_path} | Heatmap: {diff_path}")


# ---------------------------------------------------------------------------
# Subcommand 4: export-pptx (True SVG -> Native Editable PowerPoint compiler)
# ---------------------------------------------------------------------------

def cmd_export_pptx(args):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_LINE_DASH_STYLE
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    svg_p = Path(args.svg)
    if not svg_p.exists():
        die(f"SVG file not found: {svg_p}")

    tree = ET.parse(svg_p)
    root = tree.getroot()

    # Determine SVG coordinate space
    vb = root.attrib.get("viewBox")
    if vb:
        parts = [float(v) for v in re.split(r"[\s,]+", vb.strip())]
        svg_w, svg_h = parts[2], parts[3]
    else:
        svg_w = float(re.sub(r"[^0-9.]", "", root.attrib.get("width", "1024")))
        svg_h = float(re.sub(r"[^0-9.]", "", root.attrib.get("height", "576")))

    slide_w_in = 13.333333
    slide_h_in = slide_w_in * (svg_h / svg_w)
    px_to_pt = (slide_w_in * 72.0) / svg_w

    def sx(x): return Inches((float(x) / svg_w) * slide_w_in)
    def sy(y): return Inches((float(y) / svg_h) * slide_h_in)

    prs = Presentation()
    prs.slide_width = Inches(slide_w_in)
    prs.slide_height = Inches(slide_h_in)
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)

    stats = {"rect": 0, "circle": 0, "ellipse": 0, "line": 0, "polygon": 0, "polyline": 0, "path": 0, "text": 0, "image": 0}
    skipped = {}

    def note_skip(what):
        skipped[what] = skipped.get(what, 0) + 1

    def strip_ns(tag):
        return tag.split("}")[-1] if "}" in tag else tag

    INHERITED = ("fill", "stroke", "stroke-width", "stroke-dasharray", "font-size", "font-weight", "font-family", "text-anchor")

    def effective_attrs(node, inherited):
        """Inherited presentation attributes < element attributes < style="" declarations."""
        a = {k: v for k, v in inherited.items()}
        a.update(node.attrib)
        for decl in node.attrib.get("style", "").split(";"):
            if ":" in decl:
                k, v = decl.split(":", 1)
                a[k.strip()] = v.strip()
        return a

    def parse_translate(tr):
        """Return (dx, dy) for translate(); None if the transform has anything else."""
        if not tr:
            return 0.0, 0.0
        m = re.fullmatch(r"\s*translate\(\s*([-+\d.eE]+)(?:[\s,]+([-+\d.eE]+))?\s*\)\s*", tr)
        if not m:
            return None
        return float(m.group(1)), float(m.group(2) or 0.0)

    def num(v, default=0.0):
        try:
            return float(re.sub(r"[^0-9.eE+-]", "", str(v)))
        except ValueError:
            return default

    def apply_fill_stroke(sh, attr):
        fill_rgb = parse_hex_color(attr.get("fill"))
        if fill_rgb:
            sh.fill.solid()
            sh.fill.fore_color.rgb = RGBColor(*fill_rgb)
        else:
            sh.fill.background()
        stroke_rgb = parse_hex_color(attr.get("stroke"))
        if stroke_rgb:
            sh.line.color.rgb = RGBColor(*stroke_rgb)
            sh.line.width = Pt(num(attr.get("stroke-width", 1.0), 1.0) * px_to_pt)
            if attr.get("stroke-dasharray") and attr.get("stroke-dasharray") != "none":
                sh.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        else:
            sh.line.fill.background()

    def add_freeform(subpaths, attr, ox, oy):
        """subpaths: list of (points, closed). One freeform shape per subpath."""
        n = 0
        for pts, closed in subpaths:
            if len(pts) < 2:
                continue
            fb = slide.shapes.build_freeform(sx(pts[0][0] + ox), sy(pts[0][1] + oy))
            fb.add_line_segments([(sx(px + ox), sy(py + oy)) for px, py in pts[1:]], close=closed)
            sh = fb.convert_to_shape()
            apply_fill_stroke(sh, attr)
            n += 1
        return n

    def path_to_subpaths(d):
        """Flatten an SVG path (M/L/H/V/C/Q/Z, absolute and relative) into polylines.
        Returns None if it uses arcs or smooth-curve shorthands (A/S/T)."""
        toks = re.findall(r"[MmLlHhVvCcQqZzAaSsTt]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", d)
        if any(t in "AaSsTt" for t in toks if t.isalpha()):
            return None
        subpaths, pts = [], []
        cx = cy = sx0 = sy0 = 0.0
        i, cmd = 0, None
        def take(k):
            nonlocal i
            vals = [float(v) for v in toks[i:i + k]]  # ValueError if a command letter shows up early
            if len(vals) < k:
                raise ValueError("path ends in the middle of a command")
            i += k
            return vals
        while i < len(toks):
            if toks[i].isalpha():
                cmd = toks[i]
                i += 1
                if cmd in "Zz":
                    if pts:
                        subpaths.append((pts, True))
                    pts = []
                    cx, cy = sx0, sy0
                    continue
            if cmd is None:
                raise ValueError("path data does not start with a command")
            rel = cmd.islower()
            c = cmd.upper()
            if c == "M":
                x, y = take(2)
                if rel: x, y = cx + x, cy + y
                if pts:
                    subpaths.append((pts, False))
                pts = [(x, y)]
                cx, cy, sx0, sy0 = x, y, x, y
                cmd = "l" if rel else "L"
            elif c == "L":
                x, y = take(2)
                if rel: x, y = cx + x, cy + y
                pts.append((x, y)); cx, cy = x, y
            elif c == "H":
                (x,) = take(1)
                cx = cx + x if rel else x
                pts.append((cx, cy))
            elif c == "V":
                (y,) = take(1)
                cy = cy + y if rel else y
                pts.append((cx, cy))
            elif c in "CQ":
                k = 6 if c == "C" else 4
                v = take(k)
                if rel:
                    v = [v[j] + (cx if j % 2 == 0 else cy) for j in range(k)]
                ctrl = [(cx, cy)] + [(v[j], v[j + 1]) for j in range(0, k, 2)]
                for s in range(1, 13):
                    t = s / 12.0
                    if c == "C":
                        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = ctrl
                        mt = 1 - t
                        px = mt**3 * x0 + 3 * mt * mt * t * x1 + 3 * mt * t * t * x2 + t**3 * x3
                        py = mt**3 * y0 + 3 * mt * mt * t * y1 + 3 * mt * t * t * y2 + t**3 * y3
                    else:
                        (x0, y0), (x1, y1), (x2, y2) = ctrl
                        mt = 1 - t
                        px = mt * mt * x0 + 2 * mt * t * x1 + t * t * x2
                        py = mt * mt * y0 + 2 * mt * t * y1 + t * t * y2
                    pts.append((px, py))
                cx, cy = ctrl[-1]
            else:
                return None
        if pts:
            subpaths.append((pts, False))
        return subpaths

    def walk(node, inherited, ox, oy):
        tag = strip_ns(node.tag)
        attr = effective_attrs(node, inherited)
        tr = parse_translate(node.attrib.get("transform"))
        if tr is None:
            note_skip(f"<{tag}> with non-translate transform")
            return
        ox, oy = ox + tr[0], oy + tr[1]

        if tag in ("svg", "g"):
            child_inh = {k: attr[k] for k in INHERITED if k in attr}
            for child in node:
                walk(child, child_inh, ox, oy)
            return

        if tag == "rect":
            x = num(attr.get("x", 0)) + ox
            y = num(attr.get("y", 0)) + oy
            w = num(attr.get("width", 0))
            h = num(attr.get("height", 0))
            if w <= 0 or h <= 0:
                return
            # Full-canvas background rect becomes the slide background instead of a shape
            if attr.get("id") == "BG001" or (x == 0 and y == 0 and abs(w - svg_w) < 2 and abs(h - svg_h) < 2):
                bg = parse_hex_color(attr.get("fill"))
                if bg:
                    slide.background.fill.fore_color.rgb = RGBColor(*bg)
                return
            rx = num(attr.get("rx", attr.get("ry", 0)))
            shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rx > 0.5 else MSO_SHAPE.RECTANGLE
            sh = slide.shapes.add_shape(shape_type, sx(x), sy(y), sx(w), sy(h))
            if shape_type == MSO_SHAPE.ROUNDED_RECTANGLE:
                min_dim = max(1.0, min(w, h))
                sh.adjustments[0] = min(0.5, rx / min_dim)
            apply_fill_stroke(sh, attr)
            stats["rect"] += 1

        elif tag in ("circle", "ellipse"):
            cx = num(attr.get("cx", 0)) + ox
            cy = num(attr.get("cy", 0)) + oy
            if tag == "circle":
                rx = ry = num(attr.get("r", 0))
            else:
                rx, ry = num(attr.get("rx", 0)), num(attr.get("ry", 0))
            if rx <= 0 or ry <= 0:
                return
            sh = slide.shapes.add_shape(MSO_SHAPE.OVAL, sx(cx - rx), sy(cy - ry), sx(2 * rx), sy(2 * ry))
            apply_fill_stroke(sh, attr)
            stats[tag] += 1

        elif tag == "line":
            x1, y1 = num(attr.get("x1", 0)) + ox, num(attr.get("y1", 0)) + oy
            x2, y2 = num(attr.get("x2", 0)) + ox, num(attr.get("y2", 0)) + oy
            conn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, sx(x1), sy(y1), sx(x2), sy(y2))
            stroke_rgb = parse_hex_color(attr.get("stroke")) or (60, 65, 72)
            conn.line.color.rgb = RGBColor(*stroke_rgb)
            conn.line.width = Pt(num(attr.get("stroke-width", 1.0), 1.0) * px_to_pt)
            if attr.get("stroke-dasharray") and attr.get("stroke-dasharray") != "none":
                conn.line.dash_style = MSO_LINE_DASH_STYLE.DASH
            stats["line"] += 1

        elif tag in ("polygon", "polyline"):
            raw_pts = re.findall(r"[-+]?\d*\.?\d+", attr.get("points", ""))
            pts = [(float(raw_pts[i]), float(raw_pts[i + 1])) for i in range(0, len(raw_pts) - 1, 2)]
            closed = tag == "polygon"
            if len(pts) < (3 if closed else 2):
                return
            stats[tag] += add_freeform([(pts, closed)], attr, ox, oy)

        elif tag == "path":
            try:
                subpaths = path_to_subpaths(attr.get("d", ""))
            except ValueError:
                note_skip("<path> with malformed path data")
                return
            if subpaths is None:
                note_skip("<path> with arc/smooth-curve commands (A/S/T)")
                return
            stats["path"] += add_freeform(subpaths, attr, ox, oy)

        elif tag == "image":
            x = num(attr.get("x", 0)) + ox
            y = num(attr.get("y", 0)) + oy
            w = num(attr.get("width", 0))
            h = num(attr.get("height", 0))
            href = attr.get("href") or attr.get("{http://www.w3.org/1999/xlink}href", "")
            if not href or w <= 0 or h <= 0:
                return
            if href.startswith("data:image"):
                b64 = href.split(",", 1)[1]
                buf = io.BytesIO(base64.b64decode(b64))
                slide.shapes.add_picture(buf, sx(x), sy(y), sx(w), sy(h))
            else:
                img_path = (svg_p.parent / href).resolve()
                if not img_path.exists():
                    note_skip(f"<image> with missing file ({href})")
                    return
                slide.shapes.add_picture(str(img_path), sx(x), sy(y), sx(w), sy(h))
            stats["image"] += 1

        elif tag == "text":
            x = num(attr.get("x", 0)) + ox
            y = num(attr.get("y", 0)) + oy
            fpx = num(attr.get("font-size", "11"), 11.0)
            fw = str(attr.get("font-weight", "400")).lower()
            bold = fw in ("bold", "600", "700", "800")
            anchor = attr.get("text-anchor", "start")
            fill_rgb = parse_hex_color(attr.get("fill")) or (20, 24, 30)
            family = attr.get("font-family", "").split(",")[0].strip().strip("'\"") or "Helvetica Neue"

            tspans = [c for c in node if strip_ns(c.tag) == "tspan"]
            if tspans:
                lines = ["".join(ts.itertext()) for ts in tspans]
                dys = [num(ts.attrib.get("dy", 0)) for ts in tspans[1:]]
                lh = dys[0] if dys and dys[0] > 0 else fpx * 1.22
            else:
                lines = ["".join(node.itertext()).strip()]
                lh = fpx * 1.22
            if not any(ln.strip() for ln in lines):
                return

            def line_em(ln):
                # CJK / full-width glyphs are ~1em wide; Latin averages ~0.58em (0.64em bold)
                return sum(1.0 if ord(ch) >= 0x2E80 else (0.64 if bold else 0.58) for ch in ln)

            est_w = max(24.0, max(line_em(ln) for ln in lines) * fpx + 12.0)
            est_h = fpx * 1.25 + (len(lines) - 1) * lh + 4.0
            top_y = y - fpx * 0.92
            if anchor == "middle":
                left_x = x - est_w / 2.0
                align = PP_ALIGN.CENTER
            elif anchor == "end":
                left_x = x - est_w
                align = PP_ALIGN.RIGHT
            else:
                left_x = x - 2.0
                align = PP_ALIGN.LEFT

            tb = slide.shapes.add_textbox(sx(left_x), sy(top_y), sx(est_w), sy(est_h))
            tf = tb.text_frame
            tf.word_wrap = False
            tf.margin_left = Inches(0.01)
            tf.margin_right = Inches(0.01)
            tf.margin_top = Inches(0.0)
            tf.margin_bottom = Inches(0.0)
            tf.vertical_anchor = MSO_ANCHOR.TOP

            for li, ln in enumerate(lines):
                p = tf.paragraphs[0] if li == 0 else tf.add_paragraph()
                p.alignment = align
                run = p.add_run()
                run.text = ln
                run.font.name = family
                run.font.size = Pt(round(fpx * px_to_pt, 1))
                run.font.bold = bold
                run.font.color.rgb = RGBColor(*fill_rgb)
            stats["text"] += 1

        elif tag not in ("defs", "title", "desc", "metadata", "style"):
            note_skip(f"<{tag}>")

    walk(root, {}, 0.0, 0.0)

    # Optional Slide 2: QA Before/After comparison image
    if args.qa_image and Path(args.qa_image).exists():
        s2 = prs.slides.add_slide(blank)
        s2.background.fill.solid()
        s2.background.fill.fore_color.rgb = RGBColor(244, 247, 251)
        tb = s2.shapes.add_textbox(Inches(0.5), Inches(0.25), Inches(12.3), Inches(0.5))
        p = tb.text_frame.paragraphs[0]
        r = p.add_run()
        r.text = "Pixel-Diff Visual QA & Surgical SVG Repair Verification"
        r.font.name = "Helvetica Neue"
        r.font.size = Pt(18)
        r.font.bold = True
        r.font.color.rgb = RGBColor(15, 23, 42)
        s2.shapes.add_picture(str(args.qa_image), Inches(0.5), Inches(0.85), width=Inches(12.33))

    out_p = Path(args.output)
    ensure_dir(out_p.parent)
    prs.save(str(out_p))
    total = sum(stats.values())
    n_img = stats["image"]
    print(f"Success! Exported {total} PPTX objects ({total - n_img} native shapes/text, {n_img} pictures) {stats} -> {out_p}")
    for what, cnt in sorted(skipped.items()):
        print(f"Warning: skipped {cnt} x {what} (not converted to PPTX)")


# ---------------------------------------------------------------------------
# 3D Perspective Projection Helpers (for render-3d-video)
# ---------------------------------------------------------------------------

def ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - pow(-2 * t + 2, 3) / 2


def smoothstep(e0: float, e1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3.0 - 2.0 * t)


def draw_rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    return mask


def draw_dashed_rounded_rect(draw, bbox, radius, color, width=4, dash_len=20, gap_len=13):
    x0, y0, x1, y1 = bbox
    r = min(radius, (x1 - x0) / 2.2, (y1 - y0) / 2.2)
    pts = []
    pts.extend([(x, y0) for x in np.linspace(x0 + r, x1 - r, 40)])
    for a in np.linspace(-math.pi / 2, 0, 10)[1:]:
        pts.append((x1 - r + r * math.cos(a), y0 + r + r * math.sin(a)))
    pts.extend([(x1, y) for y in np.linspace(y0 + r, y1 - r, 30)[1:]])
    for a in np.linspace(0, math.pi / 2, 10)[1:]:
        pts.append((x1 - r + r * math.cos(a), y1 - r + r * math.sin(a)))
    pts.extend([(x, y1) for x in np.linspace(x1 - r, x0 + r, 40)[1:]])
    for a in np.linspace(math.pi / 2, math.pi, 10)[1:]:
        pts.append((x0 + r + r * math.cos(a), y1 - r + r * math.sin(a)))
    pts.extend([(x0, y) for y in np.linspace(y1 - r, y0 + r, 30)[1:]])
    for a in np.linspace(math.pi, 1.5 * math.pi, 10)[1:]:
        pts.append((x0 + r + r * math.cos(a), y0 + r + r * math.sin(a)))
    period = dash_len + gap_len
    dist = 0.0
    for i in range(len(pts) - 1):
        p1, p2 = pts[i], pts[i + 1]
        seg = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg > 1e-6 and (dist % period) < dash_len:
            draw.line([p1, p2], fill=color, width=width)
        dist += seg


def find_perspective_coeffs(src_pts, dst_pts):
    matrix = []
    for p1, p2 in zip(dst_pts, src_pts):
        matrix.append([p1[0], p1[1], 1, 0, 0, 0, -p2[0] * p1[0], -p2[0] * p1[1]])
        matrix.append([0, 0, 0, p1[0], p1[1], 1, -p2[1] * p1[0], -p2[1] * p1[1]])
    A = np.array(matrix, dtype=np.float64)
    B = np.array(src_pts, dtype=np.float64).reshape(8)
    return tuple(np.linalg.solve(A, B).tolist())


def project_rect_3d(x0, y0, x1, y1, canvas_w, canvas_h, z_offset, rot_x_deg, rot_y_deg, scale, cx, cy, focal=2400.0):
    """Project any sub-rectangle [x0,y0,x1,y1] in canvas coordinates at depth z_offset into screen 2D."""
    rx, ry = math.radians(rot_x_deg), math.radians(rot_y_deg)
    cos_x, sin_x = math.cos(rx), math.sin(rx)
    cos_y, sin_y = math.cos(ry), math.sin(ry)
    corners = [
        ((x0 - canvas_w * 0.5) * scale, (y0 - canvas_h * 0.5) * scale, z_offset),
        ((x1 - canvas_w * 0.5) * scale, (y0 - canvas_h * 0.5) * scale, z_offset),
        ((x1 - canvas_w * 0.5) * scale, (y1 - canvas_h * 0.5) * scale, z_offset),
        ((x0 - canvas_w * 0.5) * scale, (y1 - canvas_h * 0.5) * scale, z_offset),
    ]
    out = []
    for x, y, z in corners:
        x1p = x * cos_y + z * sin_y
        z1p = -x * sin_y + z * cos_y
        y2p = y * cos_x - z1p * sin_x
        z2p = y * sin_x + z1p * cos_x
        persp = focal / max(100.0, focal - z2p)
        out.append((cx + x1p * persp, cy + y2p * persp))
    return out


def make_studio_bg(w: int, h: int, theme: str = "light") -> Image.Image:
    if theme == "dark":
        top = np.array([25, 29, 36], dtype=np.float32)
        bot = np.array([17, 20, 26], dtype=np.float32)
    else:
        top = np.array([247, 250, 253], dtype=np.float32)
        bot = np.array([229, 236, 245], dtype=np.float32)
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    arr = top * (1.0 - y) + bot * y
    xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    yy = np.linspace(-0.7, 1.3, h, dtype=np.float32)[:, None]
    glow = np.clip(1.0 - (xx * xx * 0.65 + yy * yy * 0.85) * 0.6, 0.0, 1.0)[:, :, None]
    arr = np.clip(arr + glow * (9.0 if theme == "light" else 11.0), 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def draw_bottom_pill(frame_rgba, label_text, accent_rgb, alpha_factor, font, theme="light"):
    if alpha_factor <= 0.01 or not label_text:
        return frame_rgba
    pill_layer = Image.new("RGBA", frame_rgba.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(pill_layer)
    bbox = d.textbbox((0, 0), label_text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_l, dot_d, dot_gap, pad_r = 22, 10, 12, 24
    pw = pad_l + dot_d + dot_gap + tw + pad_r
    ph = 48
    cx, cy = frame_rgba.width // 2, frame_rgba.height - 60
    x0, y0, x1, y1 = cx - pw // 2, cy - ph // 2, cx + pw // 2, cy + ph // 2

    sh = Image.new("RGBA", frame_rgba.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([x0, y0 + 7, x1, y1 + 7], radius=ph // 2, fill=(15, 23, 42, int(45 * alpha_factor)))
    frame_rgba = Image.alpha_composite(frame_rgba, sh.filter(ImageFilter.GaussianBlur(12)))

    fill = (255, 255, 255, int(248 * alpha_factor))
    outline = (203, 213, 225, int(230 * alpha_factor))
    d.rounded_rectangle([x0, y0, x1, y1], radius=ph // 2, fill=fill, outline=outline, width=1)
    ar, ag, ab = accent_rgb
    d.ellipse([x0 + pad_l, cy - dot_d // 2, x0 + pad_l + dot_d, cy + dot_d // 2], fill=(ar, ag, ab, int(255 * alpha_factor)))
    d.text((x0 + pad_l + dot_d + dot_gap, cy - th // 2 - bbox[1] - 1), label_text, font=font, fill=(15, 23, 42, int(255 * alpha_factor)))
    return Image.alpha_composite(frame_rgba, pill_layer)


def build_tight_component_card(crop_rgba: Image.Image, accent_rgb, theme="light", radius=14):
    """Wrap an individual decoupled component sprite in a sleek rounded glass bounding card."""
    w, h = crop_rgba.size
    pad = 8
    cw, ch = w + pad * 2, h + pad * 2
    r = min(radius, cw // 4, ch // 4)
    mask = draw_rounded_mask(cw, ch, r)

    # Normal card (crystal glass fill + crisp border)
    exp = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    glass_col = (255, 255, 255, 115) if theme == "light" else (255, 255, 255, 22)
    exp.paste(Image.new("RGBA", (cw, ch), glass_col), (0, 0), mask)
    exp.alpha_composite(crop_rgba, (pad, pad))
    border_col = (148, 163, 184, 195) if theme == "light" else (255, 255, 255, 200)
    ov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(ov).rounded_rectangle([1, 1, cw - 2, ch - 2], radius=r, outline=border_col, width=2)
    exp = Image.alpha_composite(exp, ov)

    # Highlighted card (dashed colored border + brighter glass)
    hl = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    hl_glass = (255, 255, 255, 190) if theme == "light" else (255, 255, 255, 65)
    hl.paste(Image.new("RGBA", (cw, ch), hl_glass), (0, 0), mask)
    hl.alpha_composite(crop_rgba, (pad, pad))
    dov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ar, ag, ab = accent_rgb
    dcol = (ar, ag, ab, 245) if theme == "light" else (255, 255, 255, 250)
    draw_dashed_rounded_rect(ImageDraw.Draw(dov), (2, 2, cw - 3, ch - 3), r, dcol, width=3, dash_len=14, gap_len=9)
    hl = Image.alpha_composite(hl, dov)

    # Flat unframed version (for seamless 2D assembled start/end)
    flat = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    flat.alpha_composite(crop_rgba, (pad, pad))

    return flat, exp, hl, pad


def decompose_svg_into_cascade_items(svg_path: Path, resvg_bin: str, custom_labels=None):
    """
    Domain-agnostic decomposition of ANY patched SVG into 3D Component-Cascade items.

    Supports two ways to define layers:
      1. Explicit SVG metadata: top-level <g data-layer="1" data-label="..." data-cascade="plane|cards">
      2. Automatic universal visual-grammar fallback (works on any diagram type):
         - Containers / Backdrop (<rect>) -> back plane
         - Visual Objects & Components (I* / non-connector <image> or <g>) -> floating component cards
         - Complex Sub-Graphics / Networks (G* / M*) -> floating component cards
         - Flows & Connectors (A* / <line> / <polygon>) -> connector plane
         - Annotations & Typography (<text>) -> front plane
    """
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vb = root.attrib.get("viewBox")
    if vb:
        parts = [float(v) for v in re.split(r"[\s,]+", vb.strip())]
        sw, sh = int(parts[2]), int(parts[3])
    else:
        sw = int(float(re.sub(r"[^0-9.]", "", root.attrib.get("width", "1024"))))
        sh = int(float(re.sub(r"[^0-9.]", "", root.attrib.get("height", "570"))))

    def strip_ns(tag): return tag.split("}")[-1] if "}" in tag else tag
    defs_nodes = [c for c in list(root) if strip_ns(c.tag) == "defs"]

    def render_elements_rgba(elements, opaque_white_bg=False) -> Image.Image:
        sub_root = ET.Element("svg", {
            "xmlns": "http://www.w3.org/2000/svg",
            "width": str(sw),
            "height": str(sh),
            "viewBox": f"0 0 {sw} {sh}",
        })
        for dn in defs_nodes:
            sub_root.append(dn)
        if opaque_white_bg:
            ET.SubElement(sub_root, "rect", {"x": "0", "y": "0", "width": str(sw), "height": str(sh), "fill": "#ffffff"})
        for el in elements:
            sub_root.append(el)
        xml_bytes = ET.tostring(sub_root, encoding="utf-8")
        proc = subprocess.run([resvg_bin, "-", "-c"], input=xml_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        return Image.open(io.BytesIO(proc.stdout)).convert("RGBA")

    accents_list = [(71, 85, 105), (99, 102, 241), (14, 165, 233), (239, 68, 68), (16, 185, 129), (245, 158, 11)]

    # Check if SVG uses explicit <g data-layer="..."> groups (universal custom schema)
    explicit_groups = [c for c in list(root) if strip_ns(c.tag) == "g" and "data-layer" in c.attrib]
    if explicit_groups:
        explicit_groups.sort(key=lambda g: int(g.attrib["data-layer"]))
        items = []
        for gi, g in enumerate(explicit_groups):
            lbl = (custom_labels[gi] if custom_labels and gi < len(custom_labels) else g.attrib.get("data-label", f"Layer {gi + 1}"))
            acc = accents_list[gi % len(accents_list)]
            cascade_mode = g.attrib.get("data-cascade", "plane" if gi in (0, len(explicit_groups) - 1) else "cards")
            children = list(g)
            if cascade_mode == "cards" and len(children) > 0:
                for idx, el in enumerate(children):
                    im = render_elements_rgba([el], opaque_white_bg=False)
                    bb = im.getbbox()
                    if not bb:
                        continue
                    cx_norm = ((bb[0] + bb[2]) * 0.5) / sw
                    z_lvl = gi + (1.0 - cx_norm) * 0.55 + (idx % 3) * 0.07
                    items.append({
                        "group": gi, "group_label": lbl, "accent": acc,
                        "bbox": bb, "rgba": im.crop(bb), "z_level": z_lvl, "is_full_plane": False,
                    })
            else:
                im = render_elements_rgba(children, opaque_white_bg=(gi == 0))
                items.append({
                    "group": gi, "group_label": lbl, "accent": acc,
                    "bbox": (0, 0, sw, sh), "rgba": im, "z_level": float(gi), "is_full_plane": True,
                })
        items.sort(key=lambda it: it["z_level"])
        return items, sw, sh

    # Universal automatic visual-grammar bucketing (zero domain assumptions)
    buckets = {"base": [], "objects": [], "graphics": [], "flows": [], "text": []}
    for child in list(root):
        tag = strip_ns(child.tag)
        cid = child.attrib.get("id", "")
        if cid == "BG001":
            continue
        if tag == "rect":
            buckets["base"].append(child)
        elif tag == "text":
            buckets["text"].append(child)
        elif cid.startswith(("A", "F", "CONN")) or tag in ("line", "polygon"):
            buckets["flows"].append(child)
        elif cid.startswith(("G", "M", "NET")):
            buckets["graphics"].append(child)
        else:
            buckets["objects"].append(child)

    default_labels = [
        "Layer 1 · Containers & Backdrop",
        "Layer 2 · Visual Objects & Icons",
        "Layer 3 · Core Graphics & Networks",
        "Layer 4 · Flows & Connectors",
        "Layer 5 · Annotations & Typography",
    ]
    def lbl_for(idx):
        if custom_labels and idx < len(custom_labels):
            return custom_labels[idx]
        return default_labels[idx]

    items = []
    group_cursor = 0
    z_cursor = 0.0

    if buckets["base"]:
        base_rgba = render_elements_rgba(buckets["base"], opaque_white_bg=True)
        items.append({
            "group": group_cursor, "group_label": lbl_for(0), "accent": accents_list[0],
            "bbox": (0, 0, sw, sh), "rgba": base_rgba, "z_level": z_cursor, "is_full_plane": True,
        })
        group_cursor += 1
        z_cursor += 0.95

    if buckets["objects"]:
        for idx, el in enumerate(buckets["objects"]):
            im = render_elements_rgba([el], opaque_white_bg=False)
            bb = im.getbbox()
            if not bb:
                continue
            cx_norm = ((bb[0] + bb[2]) * 0.5) / sw
            z_lvl = z_cursor + (1.0 - cx_norm) * 0.65 + (idx % 3) * 0.08
            items.append({
                "group": group_cursor, "group_label": lbl_for(1), "accent": accents_list[1],
                "bbox": bb, "rgba": im.crop(bb), "z_level": z_lvl, "is_full_plane": False,
            })
        group_cursor += 1
        z_cursor += 0.95

    if buckets["graphics"]:
        for idx, el in enumerate(buckets["graphics"]):
            im = render_elements_rgba([el], opaque_white_bg=False)
            bb = im.getbbox()
            if not bb:
                continue
            z_lvl = z_cursor + idx * 0.18
            items.append({
                "group": group_cursor, "group_label": lbl_for(2), "accent": accents_list[2],
                "bbox": bb, "rgba": im.crop(bb), "z_level": z_lvl, "is_full_plane": False,
            })
        group_cursor += 1
        z_cursor += 0.95

    if buckets["flows"]:
        arr_rgba = render_elements_rgba(buckets["flows"], opaque_white_bg=False)
        items.append({
            "group": group_cursor, "group_label": lbl_for(3), "accent": accents_list[3],
            "bbox": (0, 0, sw, sh), "rgba": arr_rgba, "z_level": z_cursor, "is_full_plane": True,
        })
        group_cursor += 1
        z_cursor += 0.85

    if buckets["text"]:
        txt_rgba = render_elements_rgba(buckets["text"], opaque_white_bg=False)
        items.append({
            "group": group_cursor, "group_label": lbl_for(4), "accent": accents_list[4],
            "bbox": (0, 0, sw, sh), "rgba": txt_rgba, "z_level": z_cursor, "is_full_plane": True,
        })

    items.sort(key=lambda it: it["z_level"])
    return items, sw, sh


def decompose_layers_into_cascade_items(layer_paths, custom_labels=None):
    """
    Domain-agnostic Component-Cascade directly from ANY set of transparent layer images (no SVG required!).
    Layer 1 stays as the opaque base plane; intermediate layers are auto-split by connected components into
    tight floating 3D component cards; the top text/annotation layer stays as a crisp front plane.
    """
    accents_list = [(71, 85, 105), (99, 102, 241), (14, 165, 233), (239, 68, 68), (16, 185, 129), (245, 158, 11)]
    first = Image.open(layer_paths[0]).convert("RGBA")
    sw, sh = first.size
    items = []
    n = len(layer_paths)

    for i, lp in enumerate(layer_paths):
        im = Image.open(lp).convert("RGBA")
        if im.size != (sw, sh):
            im = im.resize((sw, sh), Image.Resampling.LANCZOS)
        lbl = custom_labels[i] if custom_labels and i < len(custom_labels) else f"Layer {i + 1}"
        acc = accents_list[i % len(accents_list)]

        if i == 0 or i == n - 1:
            items.append({
                "group": i, "group_label": lbl, "accent": acc,
                "bbox": (0, 0, sw, sh), "rgba": im, "z_level": float(i), "is_full_plane": True,
            })
        else:
            arr = np.array(im)
            boxes = find_component_boxes(arr[:, :, 3] > 20, dilate_px=4, min_area=80)
            if not boxes or len(boxes) > 35:
                # Too dense/fragmented -> keep as clean full plane
                items.append({
                    "group": i, "group_label": lbl, "accent": acc,
                    "bbox": (0, 0, sw, sh), "rgba": im, "z_level": float(i), "is_full_plane": True,
                })
            else:
                for bi, bb in enumerate(boxes):
                    cx_norm = ((bb[0] + bb[2]) * 0.5) / sw
                    z_lvl = float(i) + (1.0 - cx_norm) * 0.45 + (bi % 3) * 0.06
                    items.append({
                        "group": i, "group_label": lbl, "accent": acc,
                        "bbox": bb, "rgba": im.crop(bb), "z_level": z_lvl, "is_full_plane": False,
                    })
    items.sort(key=lambda it: it["z_level"])
    return items, sw, sh


def warp_patch_onto_frame(frame_rgba: Image.Image, patch_rgba: Image.Image, dst_pts, vid_w: int, vid_h: int):
    """
    Fast exact perspective warp: only transforms the tight screen bounding box of `dst_pts`
    instead of the entire 1920x1080 frame (~40x faster for 100+ independent floating components!).
    """
    xs = [p[0] for p in dst_pts]
    ys = [p[1] for p in dst_pts]
    bx0 = max(0, int(math.floor(min(xs))) - 1)
    by0 = max(0, int(math.floor(min(ys))) - 1)
    bx1 = min(vid_w, int(math.ceil(max(xs))) + 1)
    by1 = min(vid_h, int(math.ceil(max(ys))) + 1)
    bw, bh = bx1 - bx0, by1 - by0
    if bw <= 1 or bh <= 1:
        return
    cw, ch = patch_rgba.size
    src_pts = [(0, 0), (cw, 0), (cw, ch), (0, ch)]
    local_dst = [(p[0] - bx0, p[1] - by0) for p in dst_pts]
    coeffs = find_perspective_coeffs(src_pts, local_dst)
    warped = patch_rgba.transform((bw, bh), Image.Transform.PERSPECTIVE, coeffs, resample=Image.Resampling.BICUBIC)
    frame_rgba.alpha_composite(warped, (bx0, by0))


def project_falling_piece_3d(
    x0, y0, x1, y1, canvas_w, canvas_h,
    dx_local, dy_local, dz_height,
    local_rx_deg, local_ry_deg, local_rz_deg,
    cam_rx_deg, cam_ry_deg, scale, cx, cy, focal=2400.0
):
    """
    Project a single independent floating component with its OWN local 3D tumble (snowfall tilt/spin)
    and height `dz_height` above its target landing position on the canvas, viewed through camera `(cam_rx, cam_ry)`.
    """
    # Component center in canvas coordinates
    mx = (x0 + x1) * 0.5
    my = (y0 + y1) * 0.5
    hw = (x1 - x0) * 0.5 * scale
    hh = (y1 - y0) * 0.5 * scale

    # Local tumble rotation (Rz -> Ry -> Rx)
    lrx, lry, lrz = math.radians(local_rx_deg), math.radians(local_ry_deg), math.radians(local_rz_deg)
    clx, slx = math.cos(lrx), math.sin(lrx)
    cly, sly = math.cos(lry), math.sin(lry)
    clz, slz = math.cos(lrz), math.sin(lrz)

    # Camera rotation (Ry -> Rx)
    crx, cry = math.radians(cam_rx_deg), math.radians(cam_ry_deg)
    ccx, scx = math.cos(crx), math.sin(crx)
    ccy, scy = math.cos(cry), math.sin(cry)

    base_cx = (mx - canvas_w * 0.5 + dx_local) * scale
    base_cy = (my - canvas_h * 0.5 + dy_local) * scale

    local_corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    out = []
    for lx, ly in local_corners:
        # Local Z rotation
        x1l = lx * clz - ly * slz
        y1l = lx * slz + ly * clz
        z1l = 0.0
        # Local Y rotation
        x2l = x1l * cly + z1l * sly
        z2l = -x1l * sly + z1l * cly
        y2l = y1l
        # Local X rotation
        y3l = y2l * clx - z2l * slx
        z3l = y2l * slx + z2l * clx
        x3l = x2l

        # Translate to world position above canvas
        wx = base_cx + x3l
        wy = base_cy + y3l
        wz = dz_height + z3l

        # Camera transform
        xc1 = wx * ccy + wz * scy
        zc1 = -wx * scy + wz * ccy
        yc2 = wy * ccx - zc1 * scx
        zc2 = wy * scx + zc1 * ccx

        persp = focal / max(150.0, focal - zc2)
        out.append((cx + xc1 * persp, cy + yc2 * persp))
    return out


def decompose_svg_into_snowfall_pieces(svg_path: Path, resvg_bin: str):
    """
    Decompose EVERY SINGLE individual element in a patched SVG (every panel, every icon,
    every graph, every arrow, every text label!) into its own independent falling piece
    with deterministic organic snowfall physics parameters.
    """
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vb = root.attrib.get("viewBox")
    if vb:
        parts = [float(v) for v in re.split(r"[\s,]+", vb.strip())]
        sw, sh = int(parts[2]), int(parts[3])
    else:
        sw = int(float(re.sub(r"[^0-9.]", "", root.attrib.get("width", "1024"))))
        sh = int(float(re.sub(r"[^0-9.]", "", root.attrib.get("height", "570"))))

    def strip_ns(tag): return tag.split("}")[-1] if "}" in tag else tag

    def render_one_rgba(el) -> Image.Image:
        sub_root = ET.Element("svg", {
            "xmlns": "http://www.w3.org/2000/svg",
            "width": str(sw),
            "height": str(sh),
            "viewBox": f"0 0 {sw} {sh}",
        })
        sub_root.append(el)
        xml_bytes = ET.tostring(sub_root, encoding="utf-8")
        proc = subprocess.run([resvg_bin, "-", "-c"], input=xml_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        return Image.open(io.BytesIO(proc.stdout)).convert("RGBA")

    # Classify every top-level element into wave 0..4 (preserving exact painter's draw order!)
    # Wave 0: Panels/containers; Wave 1: Icons/UI; Wave 2: Graphs; Wave 3: Arrows/Flows; Wave 4: Text
    pieces = []
    draw_idx = 0
    for child in list(root):
        tag = strip_ns(child.tag)
        cid = child.attrib.get("id", f"EL_{draw_idx:03d}")
        if cid == "BG001":
            continue
        im = render_one_rgba(child)
        bb = im.getbbox()
        if not bb:
            continue
        crop = im.crop(bb)
        x0, y0, x1, y1 = bb

        if tag == "rect":
            wave = 0
        elif tag == "text":
            wave = 4
        elif cid.startswith(("A", "F", "CONN")) or tag in ("line", "polygon"):
            wave = 3
        elif cid.startswith(("G", "M", "NET")):
            wave = 2
        else:
            wave = 1

        # Build airborne subtle crystal-tinted card variant + crisp unframed landed variant
        cw, ch = crop.size
        pad = 4
        aw, ah = cw + pad * 2, ch + pad * 2
        landed = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
        landed.alpha_composite(crop, (pad, pad))

        # Airborne version: delicate white glass halo & thin silver rim so every tiny piece shines in mid-air
        airborne = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
        r_rad = min(8, aw // 4, ah // 4)
        mask = draw_rounded_mask(aw, ah, r_rad)
        air_bg = (255, 255, 255, 95) if wave > 0 else (255, 255, 255, 25)
        airborne.paste(Image.new("RGBA", (aw, ah), air_bg), (0, 0), mask)
        airborne.alpha_composite(crop, (pad, pad))
        rim = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle([1, 1, aw - 2, ah - 2], radius=r_rad, outline=(148, 163, 184, 155), width=1)
        airborne = Image.alpha_composite(airborne, rim)

        # Soft ground shadow sprite (subtle elliptical/rounded dark tint)
        sh_im = Image.new("RGBA", (aw, ah), (0, 0, 0, 0))
        ImageDraw.Draw(sh_im).rounded_rectangle([2, 2, aw - 3, ah - 3], radius=r_rad, fill=(15, 23, 42, 42))
        sh_im = sh_im.filter(ImageFilter.GaussianBlur(4))

        # Deterministic organic snowflake parameters seeded by index & spatial coordinates
        seed_val = (draw_idx * 2654435761) & 0xFFFFFFFF
        u1 = ((seed_val >> 0) & 255) / 255.0 - 0.5   # [-0.5, 0.5]
        u2 = ((seed_val >> 8) & 255) / 255.0 - 0.5
        u3 = ((seed_val >> 16) & 255) / 255.0 - 0.5
        cx_norm = ((x0 + x1) * 0.5) / sw
        cy_norm = ((y0 + y1) * 0.5) / sh

        # Staggered wave start times (gentle cascading snowfall from left/top to right/bottom)
        wave_windows = [
            (0.25, 1.85),  # Wave 0: Containers & panels fall first
            (1.35, 3.15),  # Wave 1: Icons & UI windows flutter down
            (2.45, 3.95),  # Wave 2: Knowledge graphs & sub-diagrams descend
            (3.20, 4.65),  # Wave 3: Arrows & connectors lock in
            (3.95, 5.75),  # Wave 4: All text labels snow down to complete the figure
        ]
        ws, we = wave_windows[wave]
        # Slight left-to-right + top-to-bottom progression + organic jitter
        spatial_order = 0.65 * cx_norm + 0.35 * cy_norm
        t_start = ws + (we - ws) * (0.75 * spatial_order + 0.25 * (u1 + 0.5))
        fall_dur = 1.25 + 0.35 * (u2 + 0.5)

        pieces.append({
            "id": cid,
            "wave": wave,
            "draw_order": draw_idx,
            "rect": (x0 - pad, y0 - pad, x1 + pad, y1 + pad),
            "landed": landed,
            "airborne": airborne,
            "shadow": sh_im,
            "t_start": t_start,
            "fall_dur": fall_dur,
            # Organic 3D snowfall trajectory offsets
            "z_start": 480.0 + 240.0 * (u3 + 0.5),
            "dx_drift": u1 * 150.0,
            "dy_drift": -110.0 - 95.0 * (u2 + 0.5),  # Drift down from upper air like snowflakes!
            "sway_amp": 26.0 + 24.0 * abs(u1),
            "sway_phase": u3 * math.pi * 2.0,
            "rx_start": u2 * 52.0,
            "ry_start": u1 * 58.0,
            "rz_start": u3 * 36.0,
        })
        draw_idx += 1

    return pieces, sw, sh


def ease_out_quart(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - pow(1.0 - t, 4)


def encode_mp4(cmd, render_frame, total_frames, fps, tag=""):
    """Pipe rendered frames into ffmpeg; die with ffmpeg's own error output if it fails."""
    import tempfile
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err)
        try:
            for fi in range(total_frames):
                proc.stdin.write(render_frame(fi / fps).tobytes())
                if fi % max(1, fps) == 0:
                    print(f"{tag}Rendering frame {fi}/{total_frames}...", flush=True)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        if proc.wait() != 0:
            err.seek(0)
            tail = err.read().decode("utf-8", "replace").strip().splitlines()[-15:]
            die("ffmpeg failed while encoding the video:\n" + "\n".join(tail))


def make_gif(ffmpeg_bin, out_p: Path, gif_p: Path):
    pal_p = out_p.with_suffix(".palette.png")
    steps = [
        [ffmpeg_bin, "-y", "-i", str(out_p), "-vf", "fps=18,scale=960:-1:flags=lanczos,palettegen=stats_mode=diff", str(pal_p)],
        [ffmpeg_bin, "-y", "-i", str(out_p), "-i", str(pal_p), "-lavfi", "fps=18,scale=960:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3", str(gif_p)],
    ]
    try:
        for cmd in steps:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                die("ffmpeg failed while making the GIF:\n" + "\n".join(proc.stderr.strip().splitlines()[-15:]))
    finally:
        if pal_p.exists():
            pal_p.unlink()
    print(f"Success! Rendered GIF -> {gif_p}")


def render_snowfall_video(args, bg_rgb, font, vid_w, vid_h, out_p):
    """Render 100+ individual decoupled elements snowing down in 3D space and converging cleanly into the diagram."""
    if not args.svg or not Path(args.svg).exists():
        die("--mode snowfall requires --svg pointing to your patched SVG file.")
    resvg_bin = shutil.which("resvg")
    if not resvg_bin:
        die("--mode snowfall requires `resvg` on PATH (`brew install resvg`).")

    pieces, canvas_w, canvas_h = decompose_svg_into_snowfall_pieces(Path(args.svg), resvg_bin)
    total_count = len(pieces)
    print(f"Prepared {total_count} independent falling SVG elements for snowfall assembly...", flush=True)

    # Pure white rounded base canvas plate sitting at z = 0
    board_mask = draw_rounded_mask(canvas_w, canvas_h, 22)
    board_card = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    board_card.paste(Image.new("RGBA", (canvas_w, canvas_h), (255, 255, 255, 252)), (0, 0), board_mask)
    ov = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    ImageDraw.Draw(ov).rounded_rectangle([1, 1, canvas_w - 2, canvas_h - 2], radius=22, outline=(203, 213, 225, 210), width=2)
    board_card = Image.alpha_composite(board_card, ov)

    board_shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    ImageDraw.Draw(board_shadow).rounded_rectangle([8, 8, canvas_w - 9, canvas_h - 9], radius=22, fill=(15, 23, 42, 34))
    board_shadow = board_shadow.filter(ImageFilter.GaussianBlur(16))

    fit_scale = min((vid_w * 0.85) / canvas_w, (vid_h * 0.80) / canvas_h)
    dur = float(args.duration)  # Default ~9.0s

    pill_text = (args.labels[0] if args.labels else f"{total_count} Independent Editable Elements · SVG & PPTX")

    def render_snow_t(t: float) -> Image.Image:
        # Cinematic camera glide: starts in dramatic 3D perspective while snowflakes fall,
        # then smoothly flattens into crisp 2D showcase right as the last text labels settle!
        cam_flatten = ease_in_out_cubic((t - 5.4) / 2.2)
        cam_rx = -24.0 * (1.0 - cam_flatten) + math.sin(t * 0.6) * 1.5 * (1.0 - cam_flatten)
        cam_ry = -22.0 * (1.0 - cam_flatten) + math.cos(t * 0.5) * 3.5 * (1.0 - cam_flatten)
        scale = fit_scale * (0.78 + 0.22 * cam_flatten)
        cx = vid_w * 0.5
        cy = vid_h * 0.5 + 8.0 * (1.0 - cam_flatten) - 26.0 * cam_flatten

        frame = bg_rgb.convert("RGBA")

        # 1. Ground canvas board + soft elevation shadow
        sh_pts = project_rect_3d(0, 0, canvas_w, canvas_h, canvas_w, canvas_h, -18.0, cam_rx, cam_ry, scale, cx + 6, cy + 20)
        warp_patch_onto_frame(frame, board_shadow, sh_pts, vid_w, vid_h)
        bd_pts = project_rect_3d(0, 0, canvas_w, canvas_h, canvas_w, canvas_h, -2.0, cam_rx, cam_ry, scale, cx, cy)
        warp_patch_onto_frame(frame, board_card, bd_pts, vid_w, vid_h)

        # 2. Compute live state of every piece; draw landed pieces in strict draw_order,
        #    and airborne pieces sorted by height (lowest to highest z) so closer falling flakes overlap properly!
        landed_list = []
        airborne_list = []
        for p in pieces:
            if t < p["t_start"]:
                continue
            raw_u = (t - p["t_start"]) / p["fall_dur"]
            if raw_u >= 1.0:
                landed_list.append(p)
            else:
                e = ease_out_quart(raw_u)
                rem = 1.0 - e
                # Gentle sinusoidal flutter like a falling snowflake!
                flutter = math.sin(raw_u * math.pi * 2.2 + p["sway_phase"]) * p["sway_amp"] * (rem ** 1.2)
                dz = p["z_start"] * (rem ** 1.35)
                dx = p["dx_drift"] * rem + flutter
                dy = p["dy_drift"] * (rem ** 1.15)
                lrx = p["rx_start"] * rem
                lry = p["ry_start"] * rem + math.cos(raw_u * math.pi * 2.2 + p["sway_phase"]) * 12.0 * rem
                lrz = p["rz_start"] * rem
                alpha_in = smoothstep(0.0, 0.16, raw_u)
                airborne_list.append((dz, raw_u, rem, dx, dy, lrx, lry, lrz, alpha_in, p))

        # Draw all landed pieces cleanly in exact original z-order
        for p in landed_list:
            x0, y0, x1, y1 = p["rect"]
            dst = project_rect_3d(x0, y0, x1, y1, canvas_w, canvas_h, 0.0, cam_rx, cam_ry, scale, cx, cy)
            warp_patch_onto_frame(frame, p["landed"], dst, vid_w, vid_h)

        # Draw airborne falling pieces back-to-front by height (dz ascending)
        airborne_list.sort(key=lambda item: item[0])
        for dz, raw_u, rem, dx, dy, lrx, lry, lrz, alpha_in, p in airborne_list:
            x0, y0, x1, y1 = p["rect"]
            # Ground shadow tightening as piece approaches z=0
            sh_alpha = alpha_in * (0.15 + 0.55 * (1.0 - rem)) * (1.0 - smoothstep(0.85, 1.0, raw_u))
            if sh_alpha > 0.04:
                sh_im = p["shadow"]
                r, g, b, a = sh_im.split()
                a = a.point(lambda v: int(v * sh_alpha))
                sh_dst = project_rect_3d(x0 + dx * 0.25, y0 + dy * 0.15 + 6, x1 + dx * 0.25, y1 + dy * 0.15 + 6, canvas_w, canvas_h, 0.0, cam_rx, cam_ry, scale, cx, cy)
                warp_patch_onto_frame(frame, Image.merge("RGBA", (r, g, b, a)), sh_dst, vid_w, vid_h)

            # Blend airborne crystal-rimmed tile -> seamless landed piece right before touchdown
            rim_blend = 1.0 - smoothstep(0.68, 1.0, raw_u)
            sprite = Image.blend(p["landed"], p["airborne"], rim_blend)
            if alpha_in < 0.99:
                r, g, b, a = sprite.split()
                a = a.point(lambda v: int(v * alpha_in))
                sprite = Image.merge("RGBA", (r, g, b, a))

            dst = project_falling_piece_3d(
                x0, y0, x1, y1, canvas_w, canvas_h,
                dx, dy, dz, lrx, lry, lrz,
                cam_rx, cam_ry, scale, cx, cy
            )
            warp_patch_onto_frame(frame, sprite, dst, vid_w, vid_h)

        # Subtle floating progress / finale pill
        if t < 6.8:
            # Show dynamic live landed counter during snowfall
            landed_cnt = len(landed_list)
            live_lbl = f"Assembling Independent Components · {landed_cnt} / {total_count}"
            pill_a = smoothstep(0.3, 0.8, t) * (1.0 - smoothstep(6.2, 6.8, t))
            frame = draw_bottom_pill(frame, live_lbl, (99, 102, 241), pill_a, font, theme=args.theme)
        else:
            pill_a = smoothstep(6.8, 7.4, t)
            frame = draw_bottom_pill(frame, pill_text, (16, 185, 129), pill_a, font, theme=args.theme)

        return frame.convert("RGB")

    if args.preview_only:
        # Save a 2x2 storyboard preview grid (t=1.6s, 3.2s, 4.9s, 7.8s)
        times = [1.6, 3.2, 4.9, 7.8]
        sheet = Image.new("RGB", (vid_w, vid_h), (24, 27, 34))
        for idx, tt in enumerate(times):
            im = render_snow_t(tt).resize((vid_w // 2, vid_h // 2), Image.Resampling.LANCZOS)
            r, c = divmod(idx, 2)
            sheet.paste(im, (c * (vid_w // 2), r * (vid_h // 2)))
        sheet.save(out_p)
        print(f"Success! Saved 2x2 snowfall storyboard preview -> {out_p}")
        return

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        die("`ffmpeg` not found on PATH. Install it (`brew install ffmpeg`).")

    fps = int(args.fps)
    total_frames = int(fps * dur)
    cmd = [
        ffmpeg_bin, "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{vid_w}x{vid_h}", "-pix_fmt", "rgb24",
        "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "slow", "-crf", "16",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_p),
    ]
    encode_mp4(cmd, render_snow_t, total_frames, fps, tag="[Snowfall] ")
    print(f"Success! Rendered 3D snowfall assembly video -> {out_p}")

    if args.gif:
        make_gif(ffmpeg_bin, out_p, Path(args.gif))


# ---------------------------------------------------------------------------
# Subcommand 5: render-3d-video
# ---------------------------------------------------------------------------

def cmd_render_3d_video(args):
    vid_w, vid_h = 1920, 1080
    theme = args.theme
    mode = args.mode
    out_p = Path(args.output)
    ensure_dir(out_p.parent)

    bg_rgb = make_studio_bg(vid_w, vid_h, theme=theme)
    font = load_system_font(24)

    if mode == "snowfall":
        render_snowfall_video(args, bg_rgb, font, vid_w, vid_h, out_p)
        return

    # Prepare render items
    if mode == "components":
        if args.svg and not Path(args.svg).exists():
            die(f"SVG file not found: {args.svg}")
        if args.svg:
            resvg_bin = shutil.which("resvg")
            if not resvg_bin:
                die("--mode components with --svg requires `resvg` on PATH (`brew install resvg`).")
            raw_items, canvas_w, canvas_h = decompose_svg_into_cascade_items(Path(args.svg), resvg_bin, custom_labels=args.labels)
        elif args.layers:
            raw_items, canvas_w, canvas_h = decompose_layers_into_cascade_items([Path(p) for p in args.layers], custom_labels=args.labels)
        else:
            die("--mode components requires either --svg or --layers.")
        group_labels = {}
        group_accents = {}
        cards = []
        for it in raw_items:
            group_labels[it["group"]] = it["group_label"]
            group_accents[it["group"]] = it["accent"]
            if it["is_full_plane"]:
                cw, ch = canvas_w, canvas_h
                mask = draw_rounded_mask(cw, ch, 20)
                flat = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                if it["group"] == 0:
                    flat.paste(it["rgba"], (0, 0), mask)
                else:
                    flat = it["rgba"].copy()
                exp = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                if it["group"] == 0:
                    exp.paste(it["rgba"], (0, 0), mask)
                else:
                    gcol = (255, 255, 255, 36) if theme == "light" else (255, 255, 255, 16)
                    exp.paste(Image.new("RGBA", (cw, ch), gcol), (0, 0), mask)
                    exp = Image.alpha_composite(exp, it["rgba"])
                ov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                bcol = (148, 163, 184, 165) if theme == "light" else (255, 255, 255, 195)
                ImageDraw.Draw(ov).rounded_rectangle([2, 2, cw - 3, ch - 3], radius=20, outline=bcol, width=2)
                exp = Image.alpha_composite(exp, ov)

                hl = exp.copy()
                dov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                ar, ag, ab = it["accent"]
                draw_dashed_rounded_rect(ImageDraw.Draw(dov), (3, 3, cw - 4, ch - 4), 20, (ar, ag, ab, 240), width=4)
                hl = Image.alpha_composite(hl, dov)

                cards.append({
                    **it,
                    "rect": (0, 0, cw, ch),
                    "flat": flat,
                    "exp": exp,
                    "hl": hl,
                })
            else:
                flat, exp, hl, pad = build_tight_component_card(it["rgba"], it["accent"], theme=theme, radius=12)
                x0, y0, x1, y1 = it["bbox"]
                cards.append({
                    **it,
                    "rect": (x0 - pad, y0 - pad, x1 + pad, y1 + pad),
                    "flat": flat,
                    "exp": exp,
                    "hl": hl,
                })
        n_groups = len(group_labels)
    else:
        # Layer-stack mode
        if not args.layers:
            die("--mode layers requires --layers.")
        layer_paths = [Path(p) for p in args.layers]
        labels = args.labels if args.labels else [f"Layer {i+1}" for i in range(len(layer_paths))]
        accents = [(71, 85, 105), (99, 102, 241), (14, 165, 233), (239, 68, 68), (16, 185, 129), (245, 158, 11)]
        first = Image.open(layer_paths[0]).convert("RGBA")
        canvas_w, canvas_h = first.size
        mask = draw_rounded_mask(canvas_w, canvas_h, 20)
        cards = []
        group_labels = {}
        group_accents = {}
        for i, lp in enumerate(layer_paths):
            im = Image.open(lp).convert("RGBA")
            if im.size != (canvas_w, canvas_h):
                im = im.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
            acc = accents[i % len(accents)]
            group_labels[i] = labels[i] if i < len(labels) else f"Layer {i+1}"
            group_accents[i] = acc
            flat = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            if i == 0:
                flat.paste(im, (0, 0), mask)
            else:
                flat = im.copy()
            exp = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            if i == 0:
                exp.paste(im, (0, 0), mask)
            else:
                gcol = (255, 255, 255, 48) if theme == "light" else (255, 255, 255, 18)
                exp.paste(Image.new("RGBA", (canvas_w, canvas_h), gcol), (0, 0), mask)
                exp = Image.alpha_composite(exp, im)
            ov = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            bcol = (148, 163, 184, 175) if theme == "light" else (255, 255, 255, 200)
            ImageDraw.Draw(ov).rounded_rectangle([2, 2, canvas_w - 3, canvas_h - 3], radius=20, outline=bcol, width=2)
            exp = Image.alpha_composite(exp, ov)
            hl = exp.copy()
            dov = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
            draw_dashed_rounded_rect(ImageDraw.Draw(dov), (3, 3, canvas_w - 4, canvas_h - 4), 20, (*acc, 240), width=4)
            hl = Image.alpha_composite(hl, dov)
            cards.append({
                "group": i,
                "rect": (0, 0, canvas_w, canvas_h),
                "z_level": float(i),
                "flat": flat,
                "exp": exp,
                "hl": hl,
            })
        n_groups = len(cards)

    # Pre-scale base scale so canvas fits 1920x1080 comfortably
    fit_scale = min((vid_w * 0.84) / canvas_w, (vid_h * 0.82) / canvas_h)
    z_max = max(c["z_level"] for c in cards)
    z_mid = z_max * 0.5

    def render_t(t: float, total_dur: float) -> Image.Image:
        tour_start = 1.9
        tour_end = total_dur - 1.9
        if t < 0.8:
            explode = 0.0
        elif t < tour_start:
            explode = ease_in_out_cubic((t - 0.8) / (tour_start - 0.8))
        elif t < tour_end:
            explode = 1.0
        elif t < total_dur - 0.7:
            explode = 1.0 - ease_in_out_cubic((t - tour_end) / (total_dur - 0.7 - tour_end))
        else:
            explode = 0.0

        drift = max(0.0, min(1.0, (t - tour_start) / max(0.1, tour_end - tour_start)))
        env = math.sin(drift * math.pi)
        sway_y = math.sin(drift * math.pi * 2.0) * 5.0 * env
        sway_x = math.cos(drift * math.pi * 1.5) * 2.0 * env

        rot_y = (-35.0 + sway_y) * explode
        rot_x = (-10.5 + sway_x) * explode
        scale = fit_scale * (1.0 - 0.34 * explode)
        z_unit = (165.0 if mode == "components" else 155.0) * explode
        cx = vid_w * 0.5 + 10.0 * explode
        cy = vid_h * 0.5 - 28.0 * explode

        active_g = None
        hl_alpha = 0.0
        if tour_start <= t < tour_end and n_groups > 0:
            slot = (tour_end - tour_start) / n_groups
            local = t - tour_start
            g_idx = min(n_groups - 1, max(0, int(local // slot)))
            st = (local - g_idx * slot) / slot
            hl_alpha = smoothstep(0.0, 0.18, st) * (1.0 - smoothstep(0.84, 1.0, st))
            active_g = g_idx

        frame = bg_rgb.convert("RGBA")
        for c in cards:
            x0, y0, x1, y1 = c["rect"]
            z = (c["z_level"] - z_mid) * z_unit
            is_hl = (active_g == c["group"] and hl_alpha > 0.01)
            pop_z = 22.0 * hl_alpha if is_hl else 0.0

            dst_pts = project_rect_3d(x0, y0, x1, y1, canvas_w, canvas_h, z + pop_z, rot_x, rot_y, scale, cx, cy)

            if explode <= 0.01:
                img = c["flat"]
            elif explode >= 0.99:
                img = c["exp"]
            else:
                img = Image.blend(c["flat"], c["exp"], explode)

            if is_hl:
                img = Image.blend(img, c["hl"], hl_alpha)
            elif active_g is not None and hl_alpha > 0.01:
                dim = 1.0 - 0.38 * hl_alpha
                r, g, b, a = img.split()
                a = a.point(lambda p: int(p * dim))
                img = Image.merge("RGBA", (r, g, b, a))

            warp_patch_onto_frame(frame, img, dst_pts, vid_w, vid_h)

        if active_g is not None and hl_alpha > 0.01:
            frame = draw_bottom_pill(frame, group_labels[active_g], group_accents[active_g], hl_alpha, font, theme=theme)
        return frame.convert("RGB")

    dur = float(args.duration)
    if args.preview_only:
        preview_img = render_t(dur * 0.42, dur)
        preview_img.save(out_p)
        print(f"Success! Saved 3D hero preview still -> {out_p}")
        return

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        die("`ffmpeg` not found on PATH. Install it (`brew install ffmpeg`) or use `render-3d-viewer` for zero-dependency HTML output.")

    fps = int(args.fps)
    total_frames = int(fps * dur)
    cmd = [
        ffmpeg_bin, "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{vid_w}x{vid_h}", "-pix_fmt", "rgb24",
        "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-preset", "slow", "-crf", "16",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_p),
    ]
    encode_mp4(cmd, lambda t: render_t(t, dur), total_frames, fps, tag="")
    print(f"Success! Rendered 3D video -> {out_p}")

    if args.gif:
        make_gif(ffmpeg_bin, out_p, Path(args.gif))


# ---------------------------------------------------------------------------
# Subcommand 6: render-3d-viewer (Self-contained interactive HTML)
# ---------------------------------------------------------------------------

def cmd_render_3d_viewer(args):
    layer_paths = [Path(p) for p in args.layers]
    labels = args.labels if args.labels else [f"Layer {i+1}" for i in range(len(layer_paths))]
    accents = ["#64748b", "#6366f1", "#0ea5e9", "#ef4444", "#10b981", "#f59e0b"]

    js_layers = []
    for i, lp in enumerate(layer_paths):
        if not lp.exists():
            die(f"Layer not found: {lp}")
        ext = lp.suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
        b64 = base64.b64encode(lp.read_bytes()).decode("ascii")
        js_layers.append({
            "id": i + 1,
            "name": labels[i] if i < len(labels) else f"Layer {i+1}",
            "accent": accents[i % len(accents)],
            "src": f"data:{mime};base64,{b64}",
        })

    import html as html_lib
    title = html_lib.escape(args.title)
    # Labels go into a <script> block: stop a "</script>" inside a label from closing it
    layers_json = json.dumps(js_layers).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>{title}</title>
<style>
  * {{ box-sizing: border-box; user-select: none; }}
  body {{ margin:0; height:100vh; display:flex; flex-direction:column; font-family:-apple-system,BlinkMacSystemFont,'Helvetica Neue',sans-serif; background:linear-gradient(180deg,#f7fafd,#e5ecf5); color:#0f172a; overflow:hidden; }}
  header {{ height:52px; padding:0 18px; display:flex; align-items:center; justify-content:space-between; background:rgba(255,255,255,.85); backdrop-filter:blur(10px); border-bottom:1px solid #dbe3ee; z-index:10; }}
  .controls {{ display:flex; gap:10px; align-items:center; font-size:13px; }}
  button {{ padding:6px 12px; border-radius:8px; border:1px solid #cbd5e1; background:#fff; cursor:pointer; font-size:12px; font-weight:600; color:#0f172a; }}
  button.primary {{ background:#0f172a; color:#fff; border-color:#0f172a; }}
  main {{ flex:1; perspective:1800px; display:flex; align-items:center; justify-content:center; cursor:grab; overflow:hidden; position:relative; }}
  main:active {{ cursor:grabbing; }}
  #pivot {{ position:relative; width:720px; height:405px; transform-style:preserve-3d; transition:transform .08s linear; }}
  .plane {{ position:absolute; inset:0; border-radius:14px; overflow:hidden; transition:transform .45s cubic-bezier(.22,1,.36,1), opacity .3s ease; border:1.5px solid rgba(148,163,184,.55); background:rgba(255,255,255,.26); box-shadow:0 18px 40px -14px rgba(15,23,42,.16); }}
  .plane[data-i="1"] {{ background:#fff; }}
  .plane img {{ width:100%; height:100%; object-fit:contain; display:block; pointer-events:none; }}
  .pill {{ position:absolute; bottom:18px; left:50%; transform:translateX(-50%); background:#fff; border:1px solid #cbd5e1; border-radius:999px; padding:7px 16px; font-size:12px; font-weight:600; box-shadow:0 8px 24px rgba(15,23,42,.1); display:flex; gap:10px; align-items:center; }}
</style>
</head>
<body>
<header>
  <strong>{title}</strong>
  <div class="controls">
    <label>Spacing <input id="gap" type="range" min="0" max="150" value="72"/></label>
    <button id="toggle" class="primary">Collapse 2D</button>
    <button id="tour">Auto Tour</button>
  </div>
</header>
<main id="stage"><div id="pivot"></div><div class="pill">Drag to orbit · Scroll to zoom · Click any layer to highlight</div></main>
<script>
const LAYERS = {layers_json};
let rotX = -12, rotY = -34, zoom = 0.9, gap = 72, focused = null, tour = null;
const pivot = document.getElementById('pivot');
const stage = document.getElementById('stage');
const gapInput = document.getElementById('gap');
const els = LAYERS.map((l, i) => {{
  const d = document.createElement('div');
  d.className = 'plane'; d.dataset.i = l.id;
  const img = document.createElement('img'); img.src = l.src; img.alt = l.name; d.appendChild(img);
  d.onclick = (e) => {{ e.stopPropagation(); focused = (focused === l.id ? null : l.id); render(); }};
  pivot.appendChild(d); return d;
}});
function render() {{
  pivot.style.transform = `scale(${{zoom}}) rotateX(${{rotX}}deg) rotateY(${{rotY}}deg)`;
  const mid = (LAYERS.length - 1) / 2;
  els.forEach((el, i) => {{
    const z = (i - mid) * gap + (focused === LAYERS[i].id ? 14 : 0);
    el.style.transform = `translateZ(${{z}}px)`;
    el.style.opacity = (focused && focused !== LAYERS[i].id) ? 0.25 : 1;
    el.style.borderColor = (focused === LAYERS[i].id) ? LAYERS[i].accent : 'rgba(148,163,184,.55)';
  }});
  document.getElementById('toggle').textContent = gap > 10 ? 'Collapse 2D' : 'Explode 3D';
}}
gapInput.oninput = (e) => {{ gap = +e.target.value; render(); }};
document.getElementById('toggle').onclick = () => {{ gap = gap > 10 ? 0 : 72; rotX = gap ? -12 : 0; rotY = gap ? -34 : 0; gapInput.value = gap; render(); }};
document.getElementById('tour').onclick = () => {{
  if (tour) {{ cancelAnimationFrame(tour); tour = null; return; }}
  const t0 = performance.now();
  (function tick(now) {{
    const s = (now - t0) / 1000;
    rotY = -30 + Math.sin(s * 0.7) * 24; rotX = -10 + Math.cos(s * 0.5) * 8; gap = 64 + Math.sin(s * 0.6) * 28;
    gapInput.value = Math.round(gap); render(); tour = requestAnimationFrame(tick);
  }})(t0);
}};
let drag = false, sx = 0, sy = 0, ix = 0, iy = 0;
stage.onpointerdown = (e) => {{ drag = true; sx = e.clientX; sy = e.clientY; ix = rotX; iy = rotY; }};
window.onpointermove = (e) => {{ if (!drag) return; rotY = Math.max(-80, Math.min(80, iy + (e.clientX - sx) * 0.35)); rotX = Math.max(-70, Math.min(70, ix - (e.clientY - sy) * 0.35)); render(); }};
window.onpointerup = () => {{ drag = false; }};
stage.onwheel = (e) => {{ e.preventDefault(); zoom = Math.max(0.45, Math.min(1.5, zoom + (e.deltaY > 0 ? -0.05 : 0.05))); render(); }};
render();
</script>
</body>
</html>"""
    out_p = Path(args.output)
    ensure_dir(out_p.parent)
    out_p.write_text(html, encoding="utf-8")
    print(f"Success! Interactive 3D HTML viewer written to: {out_p}")


# ---------------------------------------------------------------------------
# CLI Argument Parser
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(prog="lfs_cli.py", description="Layered Figure Studio CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Verify layer dimensions/alpha and composite vs original")
    p_ins.add_argument("--layers", nargs="+", required=True, help="Ordered layer image paths (base first)")
    p_ins.add_argument("--original", help="Original composite image path for MAE comparison")
    p_ins.add_argument("--output", required=True, help="Output directory")
    p_ins.set_defaults(func=cmd_inspect)

    p_dec = sub.add_parser("decouple", help="Decouple each layer into individual sprites & manifest.json")
    p_dec.add_argument("--layers", nargs="+", required=True, help="Ordered layer image paths")
    p_dec.add_argument("--roles", nargs="+", help="Semantic role per layer (base, icons, graphs, arrows, text)")
    p_dec.add_argument("--original", help="Optional original composite; lets white-background RGB layers keep white object fills opaque")
    p_dec.add_argument("--output", required=True, help="Output directory")
    p_dec.set_defaults(func=cmd_decouple)

    p_draft = sub.add_parser("draft-svg", help="Auto-assemble manifest sprites into a Level-1 SVG (every component a movable <image>)")
    p_draft.add_argument("--manifest", required=True, help="manifest.json produced by decouple")
    p_draft.add_argument("--output", required=True, help="Output .svg path")
    p_draft.set_defaults(func=cmd_draft_svg)

    p_qa = sub.add_parser("qa-diff", help="Render SVG via resvg and compute pixel-by-pixel QA heatmap")
    p_qa.add_argument("--original", required=True, help="Original image path")
    p_qa.add_argument("--svg", required=True, help="Reconstructed or patched SVG path")
    p_qa.add_argument("--manifest", help="Optional manifest.json for per-component MAE ranking")
    p_qa.add_argument("--threshold", type=float, default=32.0, help="Hotspot pixel diff threshold (0-255)")
    p_qa.add_argument("--output", required=True, help="Output directory")
    p_qa.set_defaults(func=cmd_qa_diff)

    p_ppt = sub.add_parser("export-pptx", help="Compile patched SVG into 100% native editable PowerPoint (.pptx)")
    p_ppt.add_argument("--svg", required=True, help="Patched canonical SVG path")
    p_ppt.add_argument("--qa-image", help="Optional Before/After QA image to embed on Slide 2")
    p_ppt.add_argument("--output", required=True, help="Output .pptx file path")
    p_ppt.set_defaults(func=cmd_export_pptx)

    p_vid = sub.add_parser("render-3d-video", help="Render 16:9 3D video (layers | components | snowfall)")
    p_vid.add_argument("--mode", choices=["layers", "components", "snowfall"], default="snowfall", help="3D animation mode: snowfall (every element flutters down & assembles), components (3D cascade), or layers (stack)")
    p_vid.add_argument("--svg", help="Patched SVG file (required for --mode components)")
    p_vid.add_argument("--layers", nargs="+", help="Ordered layer images (required for --mode layers)")
    p_vid.add_argument("--labels", nargs="+", help="Layer labels for bottom pill (used in --mode layers)")
    p_vid.add_argument("--theme", choices=["light", "dark"], default="light", help="Studio theme (default: light)")
    p_vid.add_argument("--fps", type=int, default=60, help="Frames per second")
    p_vid.add_argument("--duration", type=float, default=10.0, help="Duration in seconds")
    p_vid.add_argument("--preview-only", action="store_true", help="Render a single 3D hero PNG instead of full MP4")
    p_vid.add_argument("--gif", help="Optional output .gif path")
    p_vid.add_argument("--output", required=True, help="Output .mp4 (or .png with --preview-only)")
    p_vid.set_defaults(func=cmd_render_3d_video)

    p_html = sub.add_parser("render-3d-viewer", help="Render standalone interactive 3D HTML viewer")
    p_html.add_argument("--layers", nargs="+", required=True, help="Ordered layer image paths")
    p_html.add_argument("--labels", nargs="+", help="Labels for each layer")
    p_html.add_argument("--title", default="3D Layered Figure Viewer", help="Page title")
    p_html.add_argument("--output", required=True, help="Output .html file path")
    p_html.set_defaults(func=cmd_render_3d_viewer)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
