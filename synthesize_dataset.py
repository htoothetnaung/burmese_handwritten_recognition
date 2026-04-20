#!/usr/bin/env python3

import argparse
import glob
import json
import math
import os
import random
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import uharfbuzz as hb
from fontTools.pens.basePen import BasePen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont


StrokePoint = Tuple[float, float, float]
Stroke = List[StrokePoint]
Strokes = List[Stroke]

LINE_FILE_RE = re.compile(r"^(\d+)-(\d+)\.txt$")


@dataclass
class GenerationStats:
    requested_lines: int = 0
    generated_lines: int = 0
    generated_files: int = 0
    skipped_missing_source: int = 0
    skipped_font_failures: int = 0


class PolylinePen(BasePen):
    def __init__(self, glyph_set, curve_steps: int = 14):
        super().__init__(glyph_set)
        self.curve_steps = max(4, curve_steps)
        self.contours: List[List[Tuple[float, float]]] = []
        self._current: List[Tuple[float, float]] = []

    def _moveTo(self, p0):
        if len(self._current) > 1:
            self.contours.append(self._current)
        self._current = [self._to_xy(p0)]

    def _lineTo(self, p1):
        self._current.append(self._to_xy(p1))

    def _curveToOne(self, p1, p2, p3):
        p0 = self._current[-1]
        c1 = self._to_xy(p1)
        c2 = self._to_xy(p2)
        p3_xy = self._to_xy(p3)
        for i in range(1, self.curve_steps + 1):
            t = i / self.curve_steps
            x = (
                (1 - t) ** 3 * p0[0]
                + 3 * (1 - t) ** 2 * t * c1[0]
                + 3 * (1 - t) * t * t * c2[0]
                + t ** 3 * p3_xy[0]
            )
            y = (
                (1 - t) ** 3 * p0[1]
                + 3 * (1 - t) ** 2 * t * c1[1]
                + 3 * (1 - t) * t * t * c2[1]
                + t ** 3 * p3_xy[1]
            )
            self._current.append((x, y))

    def _qCurveToOne(self, p1, p2):
        p0 = self._current[-1]
        c = self._to_xy(p1)
        p2_xy = self._to_xy(p2)
        for i in range(1, self.curve_steps + 1):
            t = i / self.curve_steps
            x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * c[0] + t * t * p2_xy[0]
            y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * c[1] + t * t * p2_xy[1]
            self._current.append((x, y))

    def _closePath(self):
        if self._current:
            if self._current[0] != self._current[-1]:
                self._current.append(self._current[0])
            if len(self._current) > 1:
                self.contours.append(self._current)
        self._current = []

    def _endPath(self):
        if len(self._current) > 1:
            self.contours.append(self._current)
        self._current = []

    @staticmethod
    def _to_xy(p) -> Tuple[float, float]:
        return float(p[0]), float(p[1])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate synthetic handwriting strokes from human samples and/or font outlines"
    )
    parser.add_argument("--dataset", default="dataset", help="Dataset directory")
    parser.add_argument("--textfile", default="syl.txt", help="Text file containing one class per line")
    parser.add_argument(
        "--mode",
        default="hybrid",
        choices=["augment", "font", "hybrid"],
        help="Generation mode",
    )
    parser.add_argument("--target-aug", default="auto_user_aug", help="Output user for augmentation")
    parser.add_argument("--target-font", default="auto_user_font", help="Output user for font synthesis")
    parser.add_argument("--variants-per-line", type=int, default=3, help="Generated files per class")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument(
        "--lines",
        default="",
        help="Optional line selection, e.g. 1-50,88,120-150",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=0,
        help="Optional max number of selected lines to process (0 = no limit)",
    )
    parser.add_argument("--font-path", default="", help="Explicit font path for outline synthesis")
    parser.add_argument(
        "--fallback-to-augment",
        action="store_true",
        help="In font mode, fallback to human augmentation if outline extraction fails for a line",
    )
    parser.add_argument(
        "--no-clear-targets",
        action="store_true",
        help="Do not clear existing generated target users before writing",
    )
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")
    return parser.parse_args()


def parse_line_selection(spec: str, max_line: int) -> List[int]:
    if not spec.strip():
        return list(range(1, max_line + 1))

    selected: set[int] = set()
    for part in [x.strip() for x in spec.split(",") if x.strip()]:
        if "-" in part:
            left, right = part.split("-", 1)
            if not left.isdigit() or not right.isdigit():
                raise ValueError(f"Invalid line range: {part}")
            start = int(left)
            end = int(right)
            if start > end:
                start, end = end, start
            for line_no in range(start, end + 1):
                if 1 <= line_no <= max_line:
                    selected.add(line_no)
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid line number: {part}")
            line_no = int(part)
            if 1 <= line_no <= max_line:
                selected.add(line_no)

    return sorted(selected)


def parse_stroke_file(path: Path) -> Strokes:
    strokes: Strokes = []
    current: Stroke = []
    synthetic_t = 0.0

    with path.open("r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                continue

            if line.startswith("STROKE"):
                if len(current) >= 2:
                    strokes.append(current)
                current = []
                continue

            parts = line.split()
            if len(parts) < 2:
                continue

            x = float(parts[0])
            y = float(parts[1])
            if len(parts) >= 3:
                t = float(parts[2])
            else:
                t = synthetic_t
                synthetic_t += 0.01
            current.append((x, y, t))

    if len(current) >= 2:
        strokes.append(current)

    return strokes


def write_stroke_file(path: Path, strokes: Strokes) -> None:
    cleaned = [s for s in strokes if len(s) >= 2]
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        for i, stroke in enumerate(cleaned, start=1):
            f.write(f"STROKE {i}\n")
            for x, y, t in stroke:
                f.write(f"{x:.3f} {y:.3f} {t:.6f}\n")
            f.write("\n")


def build_source_index(dataset_dir: Path, excluded_users: set[str]) -> Dict[int, List[Path]]:
    source_index: Dict[int, List[Path]] = {}
    for user_dir in sorted(dataset_dir.iterdir()):
        if not user_dir.is_dir():
            continue
        if user_dir.name in excluded_users:
            continue

        for fp in user_dir.iterdir():
            if not fp.is_file() or not fp.name.endswith(".txt"):
                continue
            m = LINE_FILE_RE.match(fp.name)
            if not m:
                continue
            line_no = int(m.group(1))
            source_index.setdefault(line_no, []).append(fp)
    return source_index


def stroke_distance(p0: StrokePoint, p1: StrokePoint) -> float:
    return math.hypot(p1[0] - p0[0], p1[1] - p0[1])


def resample_stroke(stroke: Stroke, factor: float) -> Stroke:
    if len(stroke) < 2:
        return stroke[:]

    target_count = max(2, int(round(len(stroke) * factor)))

    cumulative = [0.0]
    for i in range(1, len(stroke)):
        cumulative.append(cumulative[-1] + stroke_distance(stroke[i - 1], stroke[i]))
    total = cumulative[-1]

    if total <= 1e-9:
        t0 = stroke[0][2]
        t1 = stroke[-1][2]
        if t1 <= t0:
            t1 = t0 + 0.01 * (target_count - 1)
        out = []
        for i in range(target_count):
            ratio = i / (target_count - 1)
            t = t0 + ratio * (t1 - t0)
            out.append((stroke[0][0], stroke[0][1], t))
        return out

    samples = [i * (total / (target_count - 1)) for i in range(target_count)]
    out: Stroke = []
    seg = 0
    for s in samples:
        while seg < len(cumulative) - 2 and cumulative[seg + 1] < s:
            seg += 1
        left = cumulative[seg]
        right = cumulative[seg + 1]
        ratio = 0.0 if right <= left else (s - left) / (right - left)
        p0 = stroke[seg]
        p1 = stroke[seg + 1]
        x = p0[0] + ratio * (p1[0] - p0[0])
        y = p0[1] + ratio * (p1[1] - p0[1])
        t = p0[2] + ratio * (p1[2] - p0[2])
        out.append((x, y, t))

    return out


def apply_resampling(strokes: Strokes, rng: random.Random) -> Strokes:
    factor = rng.uniform(0.82, 1.28)
    return [resample_stroke(stroke, factor) for stroke in strokes if len(stroke) >= 2]


def stroke_centroid(strokes: Strokes) -> Tuple[float, float]:
    xs = [p[0] for stroke in strokes for p in stroke]
    ys = [p[1] for stroke in strokes for p in stroke]
    if not xs:
        return 0.0, 0.0
    return sum(xs) / len(xs), sum(ys) / len(ys)


def apply_affine_and_jitter(strokes: Strokes, rng: random.Random, stronger: bool = False) -> Strokes:
    if not strokes:
        return []

    cx, cy = stroke_centroid(strokes)
    rot_deg = rng.uniform(-10.0, 10.0) if stronger else rng.uniform(-7.0, 7.0)
    theta = math.radians(rot_deg)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)

    sx = rng.uniform(0.90, 1.12) if stronger else rng.uniform(0.94, 1.08)
    sy = rng.uniform(0.90, 1.12) if stronger else rng.uniform(0.94, 1.08)
    shear = rng.uniform(-0.16, 0.16) if stronger else rng.uniform(-0.11, 0.11)
    tx = rng.uniform(-10.0, 10.0) if stronger else rng.uniform(-6.0, 6.0)
    ty = rng.uniform(-10.0, 10.0) if stronger else rng.uniform(-6.0, 6.0)
    jitter_sigma = rng.uniform(0.9, 2.2) if stronger else rng.uniform(0.4, 1.6)

    out: Strokes = []
    for stroke in strokes:
        transformed: Stroke = []
        for x, y, t in stroke:
            x0 = (x - cx) * sx
            y0 = (y - cy) * sy

            xs = x0 + shear * y0
            ys = y0

            xr = xs * cos_t - ys * sin_t
            yr = xs * sin_t + ys * cos_t

            xn = xr + cx + tx + rng.gauss(0.0, jitter_sigma)
            yn = yr + cy + ty + rng.gauss(0.0, jitter_sigma)
            transformed.append((xn, yn, t))

        if len(transformed) >= 2:
            out.append(transformed)

    return out


def time_warp(strokes: Strokes, rng: random.Random) -> Strokes:
    if not strokes:
        return []

    first_t = strokes[0][0][2]
    warp = rng.uniform(0.78, 1.28)
    warped: Strokes = []

    for stroke in strokes:
        s: Stroke = []
        for x, y, t in stroke:
            t2 = first_t + (t - first_t) * warp
            s.append((x, y, t2))
        warped.append(s)

    return enforce_monotonic_time(warped)


def enforce_monotonic_time(strokes: Strokes, min_dt: float = 0.004) -> Strokes:
    out: Strokes = []
    prev_t: Optional[float] = None
    for stroke in strokes:
        fixed: Stroke = []
        for x, y, t in stroke:
            if prev_t is None:
                tt = t
            else:
                tt = max(t, prev_t + min_dt)
            fixed.append((x, y, tt))
            prev_t = tt
        if len(fixed) >= 2:
            out.append(fixed)
    return out


def normalize_to_canvas(strokes_xy: List[List[Tuple[float, float]]], width: float = 600.0, height: float = 400.0, padding: float = 44.0) -> List[List[Tuple[float, float]]]:
    if not strokes_xy:
        return []

    xs = [x for stroke in strokes_xy for x, _ in stroke]
    ys = [y for stroke in strokes_xy for _, y in stroke]
    if not xs:
        return []

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max_x - min_x
    span_y = max_y - min_y
    if span_x <= 0:
        span_x = 1.0
    if span_y <= 0:
        span_y = 1.0

    scale = min((width - 2 * padding) / span_x, (height - 2 * padding) / span_y)

    normed: List[List[Tuple[float, float]]] = []
    for stroke in strokes_xy:
        nstroke = [((x - min_x) * scale, (y - min_y) * scale) for x, y in stroke]
        if len(nstroke) >= 2:
            normed.append(nstroke)

    xs2 = [x for stroke in normed for x, _ in stroke]
    ys2 = [y for stroke in normed for _, y in stroke]
    min_x2, max_x2 = min(xs2), max(xs2)
    min_y2, max_y2 = min(ys2), max(ys2)

    off_x = (width - (max_x2 - min_x2)) / 2 - min_x2
    off_y = (height - (max_y2 - min_y2)) / 2 - min_y2

    out: List[List[Tuple[float, float]]] = []
    for stroke in normed:
        out.append([(x + off_x, y + off_y) for x, y in stroke])
    return out


def synthesize_time_for_xy(strokes_xy: List[List[Tuple[float, float]]], rng: random.Random) -> Strokes:
    if not strokes_xy:
        return []

    base_t = time.time() + rng.uniform(-60.0, 60.0)
    speed = rng.uniform(120.0, 250.0)
    warp = rng.uniform(0.80, 1.30)

    out: Strokes = []
    current_t = base_t
    for stroke in strokes_xy:
        if len(stroke) < 2:
            continue
        current_t += rng.uniform(0.015, 0.090)
        converted: Stroke = []
        prev = stroke[0]
        converted.append((prev[0], prev[1], current_t))
        for x, y in stroke[1:]:
            dist = math.hypot(x - prev[0], y - prev[1])
            dt = max(0.004, min(0.080, (dist / speed) * warp))
            current_t += dt
            converted.append((x, y, current_t))
            prev = (x, y)
        out.append(converted)

    return enforce_monotonic_time(out)


def strokes_to_xy(strokes: Strokes) -> List[List[Tuple[float, float]]]:
    return [[(x, y) for x, y, _ in stroke] for stroke in strokes if len(stroke) >= 2]


def xy_to_strokes(xy_strokes: List[List[Tuple[float, float]]], rng: random.Random) -> Strokes:
    return synthesize_time_for_xy(xy_strokes, rng)


def augment_human_strokes(strokes: Strokes, rng: random.Random) -> Strokes:
    if not strokes:
        return []
    s1 = apply_resampling(strokes, rng)
    s2 = apply_affine_and_jitter(s1, rng, stronger=False)
    s3 = time_warp(s2, rng)
    return [stroke for stroke in s3 if len(stroke) >= 2]


def augment_font_strokes(strokes: Strokes, rng: random.Random) -> Strokes:
    if not strokes:
        return []
    s1 = apply_resampling(strokes, rng)
    s2 = apply_affine_and_jitter(s1, rng, stronger=True)
    s3 = time_warp(s2, rng)
    return [stroke for stroke in s3 if len(stroke) >= 2]


def find_font_path(explicit_path: str, text_lines: Sequence[str], verbose: bool = False) -> Optional[Path]:
    if explicit_path:
        p = Path(explicit_path)
        if p.exists() and p.is_file():
            return p
        raise FileNotFoundError(f"Font file not found: {explicit_path}")

    win_fonts = Path("C:/Windows/Fonts")
    if not win_fonts.exists():
        return None

    preferred_names = [
        "NotoSansMyanmar-Regular.ttf",
        "NotoSansMyanmarUI-Regular.ttf",
        "Myanmar Text.ttf",
        "Nirmala.ttf",
        "Padauk-Regular.ttf",
    ]

    candidates: List[Path] = []
    for name in preferred_names:
        p = win_fonts / name
        if p.exists():
            candidates.append(p)

    if not candidates:
        for pattern in ["*Myanmar*.ttf", "*Myanmar*.otf", "*Noto*Myanmar*.ttf"]:
            for path in glob.glob(str(win_fonts / pattern)):
                candidates.append(Path(path))

    if not candidates:
        for path in glob.glob(str(win_fonts / "*.ttf")):
            candidates.append(Path(path))

    required_chars = {ch for line in text_lines for ch in line if ch.strip()}
    required_chars = {ch for ch in required_chars if ord(ch) >= 0x1000}

    best_path: Optional[Path] = None
    best_score = -1.0

    for path in candidates:
        try:
            score = font_coverage_score(path, required_chars)
        except Exception:
            continue
        if verbose:
            print(f"font candidate: {path.name} coverage={score:.3f}")
        if score > best_score:
            best_score = score
            best_path = path
        if score >= 0.995:
            return path

    return best_path


def font_coverage_score(font_path: Path, chars: Iterable[str]) -> float:
    char_list = list(chars)
    if not char_list:
        return 1.0

    tt = TTFont(str(font_path), lazy=True)
    cmap = {}
    for table in tt["cmap"].tables:
        cmap.update(table.cmap)
    covered = sum(1 for ch in char_list if ord(ch) in cmap)
    tt.close()
    return covered / len(char_list)


def load_font_engines(font_path: Path):
    tt = TTFont(str(font_path), lazy=False)
    glyph_set = tt.getGlyphSet()

    blob = font_path.read_bytes()
    hb_face = hb.Face(blob)
    hb_font = hb.Font(hb_face)
    upem = hb_face.upem
    hb_font.scale = (upem, upem)
    hb.ot_font_set_funcs(hb_font)

    return tt, glyph_set, hb_font


def outline_for_text(
    text: str,
    tt: TTFont,
    glyph_set,
    hb_font,
    curve_steps: int = 14,
) -> List[List[Tuple[float, float]]]:
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hb_font, buf)

    infos = buf.glyph_infos
    positions = buf.glyph_positions
    if not infos:
        return []

    glyph_order = tt.getGlyphOrder()

    x_cursor = 0
    y_cursor = 0
    contours: List[List[Tuple[float, float]]] = []

    for info, pos in zip(infos, positions):
        gid = info.codepoint
        if gid < 0 or gid >= len(glyph_order):
            x_cursor += pos.x_advance
            y_cursor += pos.y_advance
            continue

        glyph_name = glyph_order[gid]
        glyph = glyph_set[glyph_name]

        dx = x_cursor + pos.x_offset
        dy = y_cursor + pos.y_offset

        pen = PolylinePen(glyph_set, curve_steps=curve_steps)
        tpen = TransformPen(pen, (1.0, 0.0, 0.0, 1.0, float(dx), float(dy)))
        glyph.draw(tpen)

        for contour in pen.contours:
            flipped = [(x, -y) for x, y in contour]
            if len(flipped) >= 2:
                contours.append(flipped)

        x_cursor += pos.x_advance
        y_cursor += pos.y_advance

    return contours


def ensure_user_dir(
    repo_root: Path,
    dataset_dir: Path,
    user_name: str,
    clear_first: bool,
) -> Path:
    user_dir = dataset_dir / user_name
    user_dir.mkdir(parents=True, exist_ok=True)

    if clear_first:
        for fp in user_dir.glob("*.txt"):
            fp.unlink(missing_ok=True)
        (user_dir / "user_info.json").unlink(missing_ok=True)

        for mode in ["single", "stroke", "time"]:
            cache_dir = repo_root / mode / user_name
            if cache_dir.exists() and cache_dir.is_dir():
                shutil.rmtree(cache_dir)

    return user_dir


def write_user_info(user_dir: Path, user_name: str, mode_desc: str) -> None:
    info = {
        "name": user_name,
        "age": "",
        "sex": "",
        "education": "synthetic",
        "source": "generated",
        "mode": mode_desc,
    }
    with (user_dir / "user_info.json").open("w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False)


def invalidate_cached_images(repo_root: Path, user_name: str, base_name: str) -> None:
    for mode in ["single", "stroke", "time"]:
        img = repo_root / mode / user_name / f"{base_name}.png"
        if img.exists():
            img.unlink()


def generate_augmented_user(
    repo_root: Path,
    dataset_dir: Path,
    user_name: str,
    line_numbers: Sequence[int],
    source_index: Dict[int, List[Path]],
    variants_per_line: int,
    rng: random.Random,
    clear_target: bool,
    verbose: bool,
) -> GenerationStats:
    stats = GenerationStats(requested_lines=len(line_numbers))
    user_dir = ensure_user_dir(repo_root, dataset_dir, user_name, clear_target)
    write_user_info(user_dir, user_name, "augmentation")

    for line_no in line_numbers:
        sources = source_index.get(line_no, [])
        if not sources:
            stats.skipped_missing_source += 1
            if verbose:
                print(f"[augment] skip line {line_no}: no human source")
            continue

        generated_this_line = 0
        for sample_no in range(1, variants_per_line + 1):
            src = rng.choice(sources)
            base_strokes = parse_stroke_file(src)
            if not base_strokes:
                continue

            synthesized = augment_human_strokes(base_strokes, rng)
            if not synthesized:
                continue

            out_name = f"{line_no}-{sample_no}"
            out_path = user_dir / f"{out_name}.txt"
            write_stroke_file(out_path, synthesized)
            invalidate_cached_images(repo_root, user_name, out_name)
            generated_this_line += 1
            stats.generated_files += 1

        if generated_this_line > 0:
            stats.generated_lines += 1

    return stats


def generate_font_user(
    repo_root: Path,
    dataset_dir: Path,
    user_name: str,
    line_numbers: Sequence[int],
    text_lines: Sequence[str],
    variants_per_line: int,
    rng: random.Random,
    clear_target: bool,
    font_path: Path,
    source_index: Dict[int, List[Path]],
    fallback_to_augment: bool,
    verbose: bool,
) -> GenerationStats:
    stats = GenerationStats(requested_lines=len(line_numbers))
    user_dir = ensure_user_dir(repo_root, dataset_dir, user_name, clear_target)
    write_user_info(user_dir, user_name, f"font-outline ({font_path.name})")

    tt, glyph_set, hb_font = load_font_engines(font_path)

    try:
        for line_no in line_numbers:
            text = text_lines[line_no - 1]

            try:
                contours_xy = outline_for_text(text, tt, glyph_set, hb_font)
            except Exception as e:
                contours_xy = []
                if verbose:
                    print(f"[font] line {line_no} shaping error: {e}")

            if not contours_xy:
                if fallback_to_augment and source_index.get(line_no):
                    generated_this_line = 0
                    for sample_no in range(1, variants_per_line + 1):
                        src = rng.choice(source_index[line_no])
                        base = parse_stroke_file(src)
                        out = augment_human_strokes(base, rng)
                        if not out:
                            continue
                        out_name = f"{line_no}-{sample_no}"
                        write_stroke_file(user_dir / f"{out_name}.txt", out)
                        invalidate_cached_images(repo_root, user_name, out_name)
                        generated_this_line += 1
                        stats.generated_files += 1
                    if generated_this_line > 0:
                        stats.generated_lines += 1
                    else:
                        stats.skipped_font_failures += 1
                    continue

                stats.skipped_font_failures += 1
                if verbose:
                    print(f"[font] skip line {line_no}: no outline")
                continue

            base_xy = normalize_to_canvas(contours_xy)
            base_strokes = xy_to_strokes(base_xy, rng)

            generated_this_line = 0
            for sample_no in range(1, variants_per_line + 1):
                out = augment_font_strokes(base_strokes, rng)
                if not out:
                    continue
                out_name = f"{line_no}-{sample_no}"
                write_stroke_file(user_dir / f"{out_name}.txt", out)
                invalidate_cached_images(repo_root, user_name, out_name)
                generated_this_line += 1
                stats.generated_files += 1

            if generated_this_line > 0:
                stats.generated_lines += 1
            else:
                stats.skipped_font_failures += 1
    finally:
        tt.close()

    return stats


def summarize(mode: str, user_name: str, stats: GenerationStats) -> None:
    print(
        f"\n[{mode}] user={user_name} lines={stats.generated_lines}/{stats.requested_lines} "
        f"files={stats.generated_files} missing_source={stats.skipped_missing_source} "
        f"font_failures={stats.skipped_font_failures}"
    )


def main() -> None:
    args = parse_args()
    rng = random.Random(args.seed)

    dataset_dir = Path(args.dataset).resolve()
    text_file = Path(args.textfile).resolve()
    repo_root = dataset_dir.parent

    if not dataset_dir.exists() or not dataset_dir.is_dir():
        raise FileNotFoundError(f"Dataset directory not found: {dataset_dir}")
    if not text_file.exists() or not text_file.is_file():
        raise FileNotFoundError(f"Text file not found: {text_file}")
    if args.variants_per_line < 1:
        raise ValueError("--variants-per-line must be >= 1")

    with text_file.open("r", encoding="utf-8") as f:
        text_lines = [line.strip() for line in f if line.strip()]

    selected_lines = parse_line_selection(args.lines, len(text_lines))
    if args.max_lines > 0:
        selected_lines = selected_lines[: args.max_lines]

    if not selected_lines:
        print("No lines selected. Nothing to do.")
        return

    excluded = {args.target_aug, args.target_font}
    source_index = build_source_index(dataset_dir, excluded)

    print(f"Dataset: {dataset_dir}")
    print(f"Text file: {text_file} (classes={len(text_lines)})")
    print(f"Mode: {args.mode}")
    print(f"Selected lines: {len(selected_lines)}")
    print(f"Variants per line: {args.variants_per_line}")
    print(f"Seed: {args.seed}")

    clear_targets = not args.no_clear_targets

    if args.mode in {"augment", "hybrid"}:
        aug_stats = generate_augmented_user(
            repo_root=repo_root,
            dataset_dir=dataset_dir,
            user_name=args.target_aug,
            line_numbers=selected_lines,
            source_index=source_index,
            variants_per_line=args.variants_per_line,
            rng=rng,
            clear_target=clear_targets,
            verbose=args.verbose,
        )
        summarize("augment", args.target_aug, aug_stats)

    if args.mode in {"font", "hybrid"}:
        font_path = find_font_path(args.font_path, text_lines, verbose=args.verbose)
        if not font_path:
            print("\n[font] no suitable font found. Skipping font generation.")
            return
        print(f"[font] using font: {font_path}")

        font_stats = generate_font_user(
            repo_root=repo_root,
            dataset_dir=dataset_dir,
            user_name=args.target_font,
            line_numbers=selected_lines,
            text_lines=text_lines,
            variants_per_line=args.variants_per_line,
            rng=rng,
            clear_target=clear_targets,
            font_path=font_path,
            source_index=source_index,
            fallback_to_augment=args.fallback_to_augment,
            verbose=args.verbose,
        )
        summarize("font", args.target_font, font_stats)


if __name__ == "__main__":
    main()
