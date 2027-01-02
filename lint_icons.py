#!/usr/bin/env python3
import argparse
import json
import logging
import math
import heapq
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, asdict
from enum import Enum, IntEnum
from pathlib import Path
from typing import Callable, List, Dict, Optional, Any, Type

try:
    from svgelements import (
        SVG,
        Path as SVGPath,
        SimpleLine,
        Polyline,
        Polygon,
        Rect,
        Circle,
        Ellipse,
    )
    HAS_SVGELEMENTS = True
except ImportError:
    HAS_SVGELEMENTS = False
    SVG = None
    SVGPath = None
    SimpleLine = None
    Polyline = None
    Polygon = None
    Rect = None
    Circle = None
    Ellipse = None

# --- Configuration ---
logging.basicConfig(format='%(levelname)s: %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)


class Status(Enum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    REVIEW = "REVIEW"


class Speed(IntEnum):
    # Regex / String only
    FAST = 1
    # XML Tree
    MEDIUM = 2
    # svgelements / Geometry
    SLOW = 3


@dataclass(frozen=True)
class Outcome:
    id: str
    name: str
    output: str


@dataclass(frozen=True)
class RuleDefinition:
    id: str
    name: str
    description: str
    outcomes: Any  # Namespace class or Dict[str, Outcome]
    category: str = "Core"


@dataclass(frozen=True)
class Finding:
    outcome: Outcome
    metadata: Dict[str, Any] = field(default_factory=dict)
    status: Status = Status.FAIL


@dataclass
class CheckContext:
    filename: str
    raw_content: str
    xml_tree: Optional[ET.Element] = None
    svg_doc: Optional[Any] = None
    raster_mask: Optional[bytearray] = None


RULES_REGISTRY: List[tuple[Callable, RuleDefinition]] = []


def register_rule(id: str, name: str, outcomes: Any, description: str = "", category: str = "Core"):
    """Decorator to register a rule with structured outcomes."""

    def decorator(func):
        rule_def = RuleDefinition(id, name, description, outcomes, category)
        RULES_REGISTRY.append((func, rule_def))
        return func

    return decorator


@dataclass(frozen=True)
class CheckResult:
    id: str
    name: str
    category: str
    status: Status
    outcome_id: Optional[str] = None
    outcome_name: Optional[str] = None
    message: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0


@dataclass
class FileReport:
    file_path: str
    results: List[CheckResult] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def has_failure(self):
        return any(r.status == Status.FAIL for r in self.results)


# --- Helper Functions ---
STYLE_PAIR_RE = re.compile(r'([\w-]+)\s*:\s*([^;]+)')


def parse_style_attribute(style_str: Optional[str]) -> Dict[str, str]:
    if not style_str:
        return {}
    return {k: v.strip() for k, v in STYLE_PAIR_RE.findall(style_str.lower())}

def _fmt_size(v: float):
    """Format a size value: integer if whole, one decimal otherwise."""
    r = round(v, 1)
    return int(r) if r.is_integer() else r

def _visual_dimensions(svg) -> Optional[tuple[float, float, float, float]]:
    """Return (total_w, total_h, max_side, min_side) including stroke-width."""
    min_x = min_y = float('inf')
    max_x = max_y = float('-inf')

    for el in svg.elements():
        if isinstance(el, SVG):
            continue
        try:
            sw = float(el.values.get('stroke-width', 0) or 0)
        except (TypeError, ValueError):
            sw = 0.0
        el_bbox = el.bbox()
        if not el_bbox:
            continue
        min_x = min(min_x, el_bbox[0] - sw / 2)
        min_y = min(min_y, el_bbox[1] - sw / 2)
        max_x = max(max_x, el_bbox[2] + sw / 2)
        max_y = max(max_y, el_bbox[3] + sw / 2)

    if min_x == float('inf'):
        return None

    total_w = max_x - min_x
    total_h = max_y - min_y
    return total_w, total_h, max(total_w, total_h), min(total_w, total_h)

def _path_subpaths(el) -> list[tuple[list, bool]]:
    """Split a svgelements Path into subpaths: (segments, is_closed)."""
    subpaths = []
    current = []
    for seg in el:
        name = seg.__class__.__name__
        if name == 'Move':
            if current:
                subpaths.append((current, False))
            current = [seg]
        elif name == 'Close':
            current.append(seg)
            subpaths.append((current, True))
            current = []
        else:
            current.append(seg)
    if current:
        subpaths.append((current, False))

    # Treat start ≈ end as closed even without an explicit Close.
    result = []
    for segs, closed in subpaths:
        if not closed and len(segs) > 1:
            start = segs[0].end
            end = segs[-1].end
            if start and end and abs(start.x - end.x) < 1 and abs(start.y - end.y) < 1:
                closed = True
        result.append((segs, closed))
    return result


# --- Rules Implementation ---

# --- Core Rules ---

class C01Outcomes:
    WRONG_SIZE = Outcome("WRONG_SIZE", "Wrong canvas size", "canvas: {width}×{height} px")
    MISSING = Outcome("MISSING", "No canvas", "no canvas")
    MALFORMED = Outcome("MALFORMED", "Malformed viewBox", "canvas: malformed viewBox '{vb}'")


@register_rule(
    id="C01",
    name="Canvas size",
    description="Ensures canvas is exactly 192x192.",
    outcomes=C01Outcomes
)
def rule_canvas_size(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM:
        return []
    if ctx.xml_tree is None:
        return [Finding(C01Outcomes.MISSING)]

    vb_str = ctx.xml_tree.get('viewBox', '')
    vb = vb_str.split()
    w = ctx.xml_tree.get('width', '').strip('px ')
    h = ctx.xml_tree.get('height', '').strip('px ')

    if vb == ['0', '0', '192', '192'] or (w == '192' and h == '192'):
        return []

    if not vb and not (w or h):
        return [Finding(C01Outcomes.MISSING)]

    if vb and len(vb) != 4:
        return [Finding(C01Outcomes.MALFORMED, {"vb": vb_str})]

    return [Finding(C01Outcomes.WRONG_SIZE, {"width": w or "?", "height": h or "?"})]


class C02Outcomes:
    WRONG_SIZE = Outcome("WRONG_SIZE", "Wrong icon size", "icon size: {width}×{height} px")


@register_rule(
    id="C02",
    name="Icon size",
    description="Checks visual icon size including stroke-width (valid: 160px max side or 154×154 square).",
    outcomes=C02Outcomes
)
def rule_icon_size(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    dims = _visual_dimensions(ctx.svg_doc)
    if dims is None:
        return []

    _, _, max_side, min_side = dims

    is_160 = abs(max_side - 160) < 0.1
    is_154 = abs(max_side - 154) < 0.1 and abs(min_side - 154) < 0.1

    if is_160 or is_154:
        return []

    return [Finding(C02Outcomes.WRONG_SIZE, {
        "width": _fmt_size(max_side),
        "height": _fmt_size(min_side),
    })]


class C03Outcomes:
    SQUARE_TOO_BIG = Outcome("SQUARE_TOO_BIG", "Square icon too large", "square icon size: {size}×{size} px")


@register_rule(
    id="C03",
    name="Square size",
    description="Square icons should be 154×154, not 160×160.",
    outcomes=C03Outcomes
)
def rule_square_size(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    svg = ctx.svg_doc

    dims = _visual_dimensions(svg)
    if dims is None:
        return []

    total_w, total_h, max_side, min_side = dims

    # Skip icons that are not valid sizes (C02 handles those).
    is_160 = abs(max_side - 160) < 0.1
    is_154 = abs(max_side - 154) < 0.1 and abs(min_side - 154) < 0.1
    if not is_160 and not is_154:
        return []

    # 154×154 icons are square by definition.
    if is_154:
        return []

    # Only check square-looking icons; non-square 160×N are valid abstract icons.
    if abs(total_w - total_h) > 3:
        return []

    # A square icon is never wider than it is tall.  Landscape icons (e.g. a
    # monitor or a wide speech bubble) are abstract icons whose 160 px max side
    # is already validated by C02.  The 1 px tolerance absorbs floating-point
    # noise in the visual dimensions.
    if total_w - total_h > 1:
        return []

    bbox = svg.bbox()
    if not bbox:
        return []

    bw = bbox[2] - bbox[0]
    bh = bbox[3] - bbox[1]

    content_area = int(round(max_side))
    perimeter = 4 * content_area
    if perimeter <= 0:
        return []

    sides_found: set[str] = set()
    total_fill = 0.0

    for el in svg.elements():
        if not isinstance(el, SVGPath):
            continue

        try:
            sw = float(el.values.get('stroke-width', 0) or 0)
        except (TypeError, ValueError):
            sw = 0.0
        if sw == 0:
            continue

        for subpath, subpath_closed in _path_subpaths(el):
            for seg in subpath:
                if seg.start is None or seg.end is None:
                    continue

                x1, y1 = seg.start.x, seg.start.y
                x2, y2 = seg.end.x, seg.end.y
                seg_len = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5

                # Credit a near-full side as the whole side only for closed
                # outlines: there, the missing part is covered by rounded
                # corners.  A free-standing line (e.g. the top line of douban)
                # has no corners to fill the gap.
                if abs(y1 - y2) < 2:
                    if abs(y1 - bbox[1]) < 5 and 'top' not in sides_found:
                        total_fill += (bw + sw) if subpath_closed and seg_len >= 0.9 * bw else (seg_len + sw)
                        sides_found.add('top')
                    elif abs(y1 - bbox[3]) < 5 and 'bottom' not in sides_found:
                        total_fill += (bw + sw) if subpath_closed and seg_len >= 0.9 * bw else (seg_len + sw)
                        sides_found.add('bottom')

                if abs(x1 - x2) < 2:
                    if abs(x1 - bbox[0]) < 5 and 'left' not in sides_found:
                        total_fill += (bh + sw) if subpath_closed and seg_len >= 0.9 * bh else (seg_len + sw)
                        sides_found.add('left')
                    elif abs(x1 - bbox[2]) < 5 and 'right' not in sides_found:
                        total_fill += (bh + sw) if subpath_closed and seg_len >= 0.9 * bh else (seg_len + sw)
                        sides_found.add('right')

    pct = total_fill / perimeter * 100
    if pct >= 50:
        return [Finding(C03Outcomes.SQUARE_TOO_BIG, {"size": content_area})]

    return []


class C04Outcomes:
    FORBIDDEN_EFFECT = Outcome("FORBIDDEN_EFFECT", "Forbidden effect", "{effect}: yes")
    OPACITY = Outcome("OPACITY", "Opacity", "opacity: {opacity}%")


@register_rule(
    id="C04",
    name="Effects",
    description="Bans transparency and opacity effects.",
    outcomes=C04Outcomes
)
def rule_effects(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    findings = []
    forbidden_attrs = ['opacity', 'fill-opacity', 'stroke-opacity', 'stop-opacity', 'filter']
    forbidden_style_props = set(forbidden_attrs)

    def parse_opacity(val: str) -> Optional[int]:
        val = val.strip().lower()
        try:
            if val.endswith('%'):
                return int(float(val[:-1]))
            opacity_val = float(val)
            if opacity_val >= 1.0:
                return None
            return int(opacity_val * 100)
        except ValueError:
            return None

    effects = set()
    opacities = set()

    for el in ctx.xml_tree.iter():
        tag = el.tag.split('}')[-1]
        if tag == 'filter':
            effects.add('filter')
        elif tag.startswith('fe'):
            effects.add('shadow or effect')

        for attr in forbidden_attrs:
            val = el.get(attr)
            if not val:
                continue

            normalized = val.strip().lower()
            if 'opacity' in attr:
                opacity_pct = parse_opacity(normalized)
                if opacity_pct is not None:
                    opacities.add(opacity_pct)
                continue

            if attr == 'filter':
                effects.add("shadow or effect" if any(x in normalized for x in ["shadow", "blur"]) else "filter")
            else:
                effects.add(attr)

        style_val = el.get('style')
        if style_val:
            style_map = parse_style_attribute(style_val)
            for prop, value in style_map.items():
                if prop not in forbidden_style_props:
                    continue

                normalized = value.strip().lower()
                if 'opacity' in prop:
                    opacity_pct = parse_opacity(normalized)
                    if opacity_pct is not None:
                        opacities.add(opacity_pct)
                    continue

                if prop == 'filter':
                    effects.add("shadow or effect" if any(x in normalized for x in ["shadow", "blur"]) else "filter")
                else:
                    effects.add(prop)

    for op in sorted(opacities):
        findings.append(Finding(C04Outcomes.OPACITY, {"opacity": op}))

    if effects:
        if "shadow or effect" in effects:
            findings.append(Finding(C04Outcomes.FORBIDDEN_EFFECT, {"effect": "shadow or effect"}))
        elif "filter" in effects:
            findings.append(Finding(C04Outcomes.FORBIDDEN_EFFECT, {"effect": "filter"}))
        else:
            for effect in sorted(effects):
                findings.append(Finding(C04Outcomes.FORBIDDEN_EFFECT, {"effect": effect}))

    return findings


C05_ALLOWED_WEIGHTS = (6.0, 8.0, 10.0, 12.0, 14.0)
C05_CORE_WEIGHTS = frozenset((10.0, 12.0, 14.0))
C05_WEIGHT_TOLERANCE = 0.010  # px: accept 11.990..12.010 as nominal 12


def _c05_snap_weight(value: float) -> float:
    """Snap near-nominal stroke widths to their allowed value."""
    for allowed in C05_ALLOWED_WEIGHTS:
        if abs(value - allowed) <= C05_WEIGHT_TOLERANCE + 1e-9:
            return allowed
    return value


def _c05_is_dot_icon(ctx: CheckContext) -> bool:
    """True if the icon is composed only of tiny dot/point marks (geometry)."""
    if ctx.svg_doc is None:
        return False
    try:
        from svgelements import SVG
    except Exception:  # noqa: BLE001
        return False

    found_stroked = False
    for index, el in enumerate(ctx.svg_doc.elements()):
        if isinstance(el, SVG):
            continue
        values = getattr(el, 'values', {}) or {}
        stroke = values.get('stroke')
        if stroke is None or str(stroke).strip().lower() == 'none':
            continue
        try:
            sw = float(values.get('stroke-width', 0) or 0)
        except (TypeError, ValueError):
            sw = 0.0
        if sw <= 0:
            continue
        found_stroked = True
        _ends, segments = _c07_collect(el, index)
        if not segments:
            try:
                bbox = el.bbox()
            except Exception:  # noqa: BLE001
                return False
            if not bbox:
                return False
            max_side = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
            # Strict: only very small point markers
            if max_side > (sw * 1.6 + 3.0):
                return False
            continue
        for _sid, _points, _seg_sw, _conn_start, _conn_end, bbox, length in segments:
            max_side = max(bbox[2] - bbox[0], bbox[3] - bbox[1])
            # Strict: point-like markers must be tiny
            if max_side > (sw * 1.6 + 3.0) or length > (sw * 1.4 + 2.0):
                return False
    return found_stroked


class C05Outcomes:
    FORBIDDEN_WEIGHT = Outcome("FORBIDDEN_WEIGHT", "Forbidden stroke weight", "stroke: {weight} px")
    NON_NUMERIC = Outcome("NON_NUMERIC", "Non-numeric stroke weight", "stroke: {weight}")
    MINIMAL_ICON = Outcome("MINIMAL_ICON", "Minimal icon", "stroke: {weight} px (review)")
    ONLY_THIN_STROKES = Outcome("ONLY_THIN_STROKES", "Only thin strokes", "stroke: 6/8px only not allowed")


@register_rule(
    id="C05",
    name="Stroke weight",
    description="Validates stroke weights (6,8,10,12,14px).",
    outcomes=C05Outcomes
)
def rule_stroke_weight(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    allowed_any = set(C05_ALLOWED_WEIGHTS)
    allowed_core = set(C05_CORE_WEIGHTS)

    strokes = []
    findings = []
    for el in ctx.xml_tree.iter():
        # Check attribute first, then style
        sw_raw = el.get('stroke-width')
        if not sw_raw:
            style_map = parse_style_attribute(el.get('style'))
            sw_raw = style_map.get('stroke-width')
        if sw_raw:
            try:
                val = float(str(sw_raw).replace('px', '').strip())
                strokes.append(_c05_snap_weight(val))
            except ValueError:
                findings.append(Finding(C05Outcomes.NON_NUMERIC, {"weight": sw_raw}))

    if not strokes:
        return findings

    unique_weights = set(strokes)

    forbidden = unique_weights - allowed_any
    has_core = bool(unique_weights & allowed_core)

    forbidden_str = ", ".join(map(str, sorted(forbidden)))

    # Stage 1: forbidden weights
    if forbidden:
        findings.append(Finding(C05Outcomes.FORBIDDEN_WEIGHT, {"weight": forbidden_str}))
        return findings

    # Stage 1 (continued): 6/8px only (no core). If this is a dot/marker icon, skip ONLY_THIN_STROKES.
    if not has_core:
        if max_speed >= Speed.SLOW and _c05_is_dot_icon(ctx):
            pass
        else:
            findings.append(Finding(C05Outcomes.ONLY_THIN_STROKES))
            # Continue to stage 2 (e.g. MINIMAL_ICON may still be relevant).

    # Stage 2: remaining checks
    if max_speed >= Speed.SLOW and _c05_is_dot_icon(ctx):
        return findings

    if len(strokes) == 1:
        weight = strokes[0]
        if weight in {10.0, 14.0}:
            findings.append(Finding(C05Outcomes.MINIMAL_ICON, {"weight": weight}, Status.REVIEW))
    elif any(w < 12.0 for w in unique_weights):
        findings.append(Finding(C05Outcomes.MINIMAL_ICON,
                                {"weight": ", ".join(map(str, sorted(unique_weights)))},
                                Status.REVIEW))

    return findings


class C06Outcomes:
    NON_BLACK_STROKE = Outcome("NON_BLACK_STROKE", "Non-black stroke", "color: {color}")
    IMPLICIT_FILL = Outcome("IMPLICIT_FILL", "Implicit fill", "fill: implicit black")
    UNAUTHORIZED_FILL = Outcome("UNAUTHORIZED_FILL", "Unauthorized fill", "fill: {fill}")
    HAS_FILL = Outcome("HAS_FILL", "Fill", "fill: yes")


@register_rule(
    id="C06",
    name="Fill color",
    description="Checks fill state (expects 'none', no stroke, or black color).",
    outcomes=C06Outcomes
)
def rule_fill_color(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    allowed_colors = {'none', 'transparent', '#000000', '#000', 'black'}
    findings = []

    # The default SVG initial value for fill is technically 'black'
    root = ctx.xml_tree.getroot() if hasattr(ctx.xml_tree, 'getroot') else ctx.xml_tree

    root_style = parse_style_attribute(root.get('style'))
    root_fill = root_style.get('fill') or root.get('fill', 'black').lower()

    stack = [(root, root_fill)]

    has_fill = False

    while stack:
        el, inherited_fill = stack.pop()
        tag = el.tag.split('}')[-1]

        local_style = parse_style_attribute(el.get('style'))

        local_stroke = local_style.get('stroke') or el.get('stroke')
        if local_stroke:
            local_stroke = local_stroke.lower()

        local_fill = local_style.get('fill') or el.get('fill')
        current_fill = local_fill.lower() if local_fill else inherited_fill

        if tag in ['defs', 'style', 'clipPath', 'linearGradient', 'radialGradient', 'g', 'svg']:
            for child in el:
                stack.append((child, current_fill))
            continue

        if current_fill not in {'none', 'transparent'}:
            has_fill = True

        if current_fill not in allowed_colors:
            findings.append(Finding(C06Outcomes.UNAUTHORIZED_FILL, {"fill": current_fill}))

        if local_stroke:
            if local_stroke not in allowed_colors:
                findings.append(Finding(C06Outcomes.NON_BLACK_STROKE, {"color": local_stroke}))

            if not local_fill and current_fill == 'black':
                findings.append(Finding(C06Outcomes.IMPLICIT_FILL))

        for child in el:
            stack.append((child, current_fill))

    if has_fill:
        findings.append(Finding(C06Outcomes.HAS_FILL))

    return findings


class RoundingOutcomes:
    MISSING_CAP = Outcome("MISSING_CAP", "Missing round cap", "cap: square/butt")
    MISSING_JOIN = Outcome("MISSING_JOIN", "Missing round join", "join: miter/bevel")
    MISSING_RECT_ROUND = Outcome("MISSING_RECT_ROUND", "Rect missing rounding", "rect: no rx")
    INVALID_RECT_ROUND = Outcome("INVALID_RECT_ROUND", "Invalid rect rounding", "rect rx: {rx}")


class C07Outcomes:
    BAD_CAP = Outcome("BAD_CAP", "Wrong stroke-linecap", "rounded caps: no")


_C07_SAMPLE_STEP = 3.0
_C07_COVER_MARGIN = 1.0


def _c07_number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# Segment sampling is cached per file.  svgelements' ``point()`` imports numpy
# on every call, so repeated sampling of the same segment is disproportionately
# expensive (especially when numpy is not installed).
_C07_SEG_POINTS_CACHE: dict = {}
_C07_COLLECT_CACHE: dict = {}
_C09_SAMPLES_CACHE: dict = {}


def _reset_segment_caches() -> None:
    _C07_SEG_POINTS_CACHE.clear()
    _C07_COLLECT_CACHE.clear()
    _C09_SAMPLES_CACHE.clear()


def _point_xy(p) -> tuple[float, float]:
    if isinstance(p, tuple):
        return p
    try:
        return (float(p.x), float(p.y))
    except AttributeError:
        return (float(p[0]), float(p[1]))


def _seg_points_at(seg: Any, ts: list) -> list[tuple[float, float]]:
    """Sample one segment at all ``ts`` with a single ``npoint`` call."""
    npoint = getattr(seg, 'npoint', None)
    if npoint is not None:
        try:
            raw = npoint(ts)
        except Exception:
            raw = None
        if raw is not None:
            try:
                return [_point_xy(p) for p in raw]
            except Exception:
                pass

    points = []
    for t in ts:
        try:
            points.append(_point_xy(seg.point(t)))
        except Exception:
            return []
    return points


def _seg_samples(seg: Any, count: int) -> list[tuple[float, float]]:
    return _seg_points_at(seg, [i / count for i in range(count + 1)])


def _svgelements_segment(seg: Any) -> bool:
    """Only cache real svgelements segments, not tiny local shims."""
    return type(seg).__module__.startswith('svgelements')


def _c07_seg_points(seg: Any) -> list[tuple[float, float, float]]:
    cacheable = _svgelements_segment(seg)
    if cacheable:
        cached = _C07_SEG_POINTS_CACHE.get(id(seg))
        if cached is not None:
            return cached[1]

    # CubicBezier.length() is very slow in svgelements; the bbox is enough here.
    try:
        bbox = seg.bbox()
        span = math.hypot(bbox[2] - bbox[0], bbox[3] - bbox[1])
    except Exception:
        try:
            p0, p1 = seg.point(0), seg.point(1)
            span = math.hypot(p1.x - p0.x, p1.y - p0.y)
        except Exception:
            span = 0.0

    count = max(2, min(200, int(span / _C07_SAMPLE_STEP) + 1))
    xy = _seg_samples(seg, count)
    points = [(x, y, i / count) for i, (x, y) in enumerate(xy)]

    if cacheable:
        _C07_SEG_POINTS_CACHE[id(seg)] = (seg, points)
    return points


def _c07_make_seg(sid: int, points: list, sw: float,
                  conn_start: bool, conn_end: bool) -> tuple:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    length = math.hypot(points[-1][0] - points[0][0],
                        points[-1][1] - points[0][1])
    return (sid, points, sw, conn_start, conn_end,
            (min(xs), min(ys), max(xs), max(ys)), length)


def _c07_collect(el: Any, owner: int) -> tuple[list, list]:
    """Collect free ends and sampled strokes for one SVG element."""
    cache_key = (id(el), owner)
    cached = _C07_COLLECT_CACHE.get(cache_key)
    if cached is not None:
        return cached[1], cached[2]

    ends: list = []
    segments: list = []
    values = getattr(el, 'values', {}) or {}
    sw = _c07_number(values.get('stroke-width'))
    cap = str(values.get('stroke-linecap', 'butt') or 'butt').strip().lower()

    if isinstance(el, SVGPath):
        for sub_idx, (sub_segs, closed) in enumerate(_path_subpaths(el)):
            real = [s for s in sub_segs if s.__class__.__name__ != 'Move']
            sids: list[int] = []
            for j, seg in enumerate(real):
                points = _c07_seg_points(seg)
                if not points:
                    continue
                sid = owner * 1000000 + sub_idx * 1000 + j
                segments.append(_c07_make_seg(
                    sid, points, sw,
                    closed or j > 0,
                    closed or j < len(real) - 1,
                ))
                sids.append(sid)
            if not closed and sids:
                ends.append((float(real[0].start.x), float(real[0].start.y),
                             cap, sids[0], True))
                ends.append((float(real[-1].end.x), float(real[-1].end.y),
                             cap, sids[-1], False))

    elif isinstance(el, SimpleLine):
        points = _c07_seg_points(el)
        if points:
            sid = owner * 1000000
            segments.append(_c07_make_seg(sid, points, sw, False, False))
            ends.append((points[0][0], points[0][1], cap, sid, True))
            ends.append((points[-1][0], points[-1][1], cap, sid, False))

    elif isinstance(el, Polyline):
        points_attr = list(getattr(el, 'points', []) or [])
        sids: list[int] = []
        for j, (a, b) in enumerate(zip(points_attr, points_attr[1:])):
            class _Segment:
                def length(self):
                    return math.hypot(b.x - a.x, b.y - a.y)

                def point(self, t):
                    return a * (1 - t) + b * t

                def bbox(self):
                    return (min(a.x, b.x), min(a.y, b.y),
                            max(a.x, b.x), max(a.y, b.y))

            points = _c07_seg_points(_Segment())
            if points:
                sid = owner * 1000000 + j
                segments.append(_c07_make_seg(
                    sid, points, sw, j > 0, j < len(points_attr) - 2))
                sids.append(sid)
        if sids:
            ends.append((float(points_attr[0].x), float(points_attr[0].y),
                         cap, sids[0], True))
            ends.append((float(points_attr[-1].x), float(points_attr[-1].y),
                         cap, sids[-1], False))

    elif isinstance(el, (Circle, Ellipse, Rect, Polygon)):
        points = _c07_seg_points(el)
        if points:
            sid = owner * 1000000
            segments.append(_c07_make_seg(sid, points, sw, True, True))

    _C07_COLLECT_CACHE[cache_key] = (el, ends, segments)
    return ends, segments


def _c07_point_in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    for i, (ax, ay) in enumerate(poly):
        bx, by = poly[(i + 1) % len(poly)]
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            inside = not inside
    return inside


def _c07_near_edge(x: float, y: float, poly: list[tuple[float, float]],
                   margin: float) -> bool:
    for i, (ax, ay) in enumerate(poly):
        bx, by = poly[(i + 1) % len(poly)]
        dx, dy = bx - ax, by - ay
        den = dx * dx + dy * dy
        t = 0.0 if den == 0 else max(0.0, min(1.0,
            ((x - ax) * dx + (y - ay) * dy) / den))
        if math.hypot(x - (ax + t * dx), y - (ay + t * dy)) <= margin:
            return True
    return False


def _c07_build_groups(segments: list) -> dict:
    groups: dict = {}
    for seg in segments:
        groups.setdefault(seg[0] // 1000, []).append(seg)
    for group in groups.values():
        group.sort(key=lambda s: s[0] % 1000)
    return groups


def _c07_covered(x: float, y: float, segments: list, skip_sid: int,
                 groups: dict) -> bool:
    """Is the point covered by a stroke other than skip_sid?"""
    for group in groups.values():
        margin = group[0][2] / 2 + _C07_COVER_MARGIN

        if group[0][3] and group[-1][4]:
            poly = []
            for seg in group:
                poly.extend((p[0], p[1]) for p in seg[1])
            if len(poly) >= 4:
                xs, ys = zip(*poly)
                if (min(xs) - margin <= x <= max(xs) + margin and
                        min(ys) - margin <= y <= max(ys) + margin):
                    if (_c07_point_in_polygon(x, y, poly) or
                            _c07_near_edge(x, y, poly, margin)):
                        return True

        for sid, points, sw, conn_start, conn_end, bbox, length in group:
            if sid == skip_sid:
                continue
            if (x < bbox[0] - margin or x > bbox[2] + margin or
                    y < bbox[1] - margin or y > bbox[3] + margin):
                continue
            for px, py, t in points:
                if math.hypot(px - x, py - y) <= margin:
                    return True
    return False


def _c07_hidden(x: float, y: float, segments: list, by_sid: dict, groups: dict,
                sid: int, at_start: bool) -> bool:
    """End is hidden if it or its square-cap tip is inside another stroke."""
    if _c07_covered(x, y, segments, sid, groups):
        return True

    seg = by_sid.get(sid)
    if seg is None:
        return False
    points = seg[1]
    if at_start:
        dx = points[-1][0] - points[0][0]
        dy = points[-1][1] - points[0][1]
    else:
        dx = points[0][0] - points[-1][0]
        dy = points[0][1] - points[-1][1]
    norm = math.hypot(dx, dy) or 1.0
    reach = seg[2] / 2
    qx, qy = x - dx / norm * reach, y - dy / norm * reach
    return _c07_covered(qx, qy, segments, sid, groups)


def _c07_uncovered_ends(svg_doc: Any) -> bool:
    """Stage 2: detect exposed square/butt ends by geometry."""
    ends: list = []
    segments: list = []
    for index, el in enumerate(svg_doc.elements()):
        el_ends, el_segments = _c07_collect(el, index)
        ends.extend(el_ends)
        segments.extend(el_segments)

    if not any(seg[2] > 0 for seg in segments):
        return False

    groups = _c07_build_groups(segments)
    by_sid = {seg[0]: seg for seg in segments}
    for x, y, cap, sid, at_start in ends:
        if cap == 'round':
            continue
        if not _c07_hidden(x, y, segments, by_sid, groups, sid, at_start):
            return True
    return False


@register_rule(
    id="C07",
    name="Rounding caps",
    description="Validates 'round' stroke-linecap.",
    outcomes=C07Outcomes
)
def rule_rounding_caps(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    root = ctx.xml_tree.getroot() if hasattr(ctx.xml_tree, 'getroot') else ctx.xml_tree
    findings: List[Finding] = []

    # Stage 1: explicit stroke-linecap only; inherited values are not flagged.
    stack = [root]
    while stack:
        el = stack.pop()

        style_map = parse_style_attribute(el.get('style'))
        cap = el.get('stroke-linecap') or style_map.get('stroke-linecap')

        if cap is not None and cap.strip().lower() != 'round':
            findings.append(Finding(C07Outcomes.BAD_CAP))

        for child in el:
            stack.append(child)

    # Stage 2 runs only when stage 1 found nothing.
    if not findings and max_speed >= Speed.SLOW and ctx.svg_doc is not None:
        if _c07_uncovered_ends(ctx.svg_doc):
            findings.append(Finding(C07Outcomes.BAD_CAP))

    return findings


_C08_MIN_TURN_DEG = 15.0
_C08_COVER_MARGIN = 0.0


def _c08_dense_points(seg: Any) -> list[tuple[float, float, float]]:
    # Sample very close to both ends to get an accurate tangent at the join.
    ts = (0.0, 0.002, 0.02, 0.2, 0.5, 0.8, 0.98, 0.998, 1.0)
    xy = _seg_points_at(seg, list(ts))
    return [(x, y, t) for (x, y), t in zip(xy, ts)]


def _c08_tangent(points: list, at_start: bool) -> Optional[tuple[float, float]]:
    if len(points) < 2:
        return None
    if at_start:
        ax, ay = points[0][:2]
        bx, by = points[1][:2]
    else:
        ax, ay = points[-2][:2]
        bx, by = points[-1][:2]
    dx, dy = bx - ax, by - ay
    norm = math.hypot(dx, dy)
    if not norm:
        return None
    return dx / norm, dy / norm


def _c08_join_info(prev_points: list, curr_points: list,
                   sw: float) -> Optional[tuple]:
    incoming = _c08_tangent(prev_points, False)
    outgoing = _c08_tangent(curr_points, True)
    if incoming is None or outgoing is None:
        return None

    # 0° is a smooth continuation; larger values are visible corners.
    cos = max(-1.0, min(1.0,
        incoming[0] * outgoing[0] + incoming[1] * outgoing[1]))
    turn = math.degrees(math.acos(cos))
    if turn < _C08_MIN_TURN_DEG:
        return None

    # The bisector of the two outward vectors points to the miter tip.
    u = (-incoming[0], -incoming[1])
    v = outgoing
    bx, by = u[0] + v[0], u[1] + v[1]
    norm = math.hypot(bx, by) or 1.0
    half = math.radians(turn / 2)
    reach = min(sw / 2 / max(math.sin(half), 0.1), sw * 2)
    vx, vy = curr_points[0][:2]
    return (vx, vy, vx + bx / norm * reach, vy + by / norm * reach, turn)


def _c08_collect(el: Any, owner: int) -> tuple[list, list]:
    """Collect sharp joins and sampled strokes for one stroked element."""
    values = getattr(el, 'values', {}) or {}
    stroke = values.get('stroke')
    if stroke is None or str(stroke).strip().lower() == 'none':
        return [], []

    sw = _c07_number(values.get('stroke-width'))
    join = str(values.get('stroke-linejoin', 'miter') or 'miter').strip().lower()

    joins: list = []
    segments: list = []

    if isinstance(el, SVGPath):
        for sub_idx, (sub_segs, closed) in enumerate(_path_subpaths(el)):
            real = [s for s in sub_segs if s.__class__.__name__ != 'Move']
            drawn = [s for s in real if s.__class__.__name__ != 'Close']
            sids: list[int] = []
            join_points: list = []
            for j, seg in enumerate(drawn):
                points = _c07_seg_points(seg)
                dense = _c08_dense_points(seg)
                if not points or not dense:
                    continue
                sid = owner * 1000000 + sub_idx * 1000 + j
                segments.append(_c07_make_seg(
                    sid, points, sw,
                    closed or j > 0,
                    closed or j < len(drawn) - 1,
                ))
                sids.append(sid)
                join_points.append(dense)

            pairs = []
            if closed and len(join_points) > 1:
                pairs.append((len(join_points) - 1, 0))
            pairs.extend((i - 1, i) for i in range(1, len(join_points)))
            for prev_i, curr_i in pairs:
                info = _c08_join_info(join_points[prev_i],
                                      join_points[curr_i], sw)
                if info:
                    joins.append((*info, join, sids[prev_i], sids[curr_i]))

    elif isinstance(el, Polyline):
        points_attr = list(getattr(el, 'points', []) or [])
        sids: list[int] = []
        join_points: list = []
        for j, (a, b) in enumerate(zip(points_attr, points_attr[1:])):
            class _Segment:
                def bbox(self):
                    return (min(a.x, b.x), min(a.y, b.y),
                            max(a.x, b.x), max(a.y, b.y))

                def point(self, t):
                    return a * (1 - t) + b * t

            points = _c07_seg_points(_Segment())
            dense = _c08_dense_points(_Segment())
            if not points or not dense:
                continue
            sid = owner * 1000000 + j
            segments.append(_c07_make_seg(
                sid, points, sw, j > 0, j < len(points_attr) - 2))
            sids.append(sid)
            join_points.append(dense)
        for i in range(1, len(join_points)):
            info = _c08_join_info(join_points[i - 1], join_points[i], sw)
            if info:
                joins.append((*info, join, sids[i - 1], sids[i]))

    elif isinstance(el, (Circle, Ellipse, Rect, Polygon)):
        points = _c07_seg_points(el)
        if points:
            segments.append(_c07_make_seg(
                owner * 1000000, points, sw, True, True))

    return joins, segments


def _c08_covered(x: float, y: float, segments: list, skip_sids: set,
                 groups: dict) -> bool:
    """Is the point covered by a stroke other than the two join segments?"""
    for group in groups.values():
        margin = group[0][2] / 2 + _C08_COVER_MARGIN

        own_group = any(seg[0] in skip_sids for seg in group)
        if not own_group and group[0][3] and group[-1][4]:
            poly = []
            for seg in group:
                poly.extend((p[0], p[1]) for p in seg[1])
            if len(poly) >= 4:
                xs, ys = zip(*poly)
                if (min(xs) - margin <= x <= max(xs) + margin and
                        min(ys) - margin <= y <= max(ys) + margin):
                    if (_c07_point_in_polygon(x, y, poly) or
                            _c07_near_edge(x, y, poly, margin)):
                        return True

        for sid, points, sw, conn_start, conn_end, bbox, length in group:
            if sid in skip_sids:
                continue
            if (x < bbox[0] - margin or x > bbox[2] + margin or
                    y < bbox[1] - margin or y > bbox[3] + margin):
                continue
            for px, py, t in points:
                if math.hypot(px - x, py - y) <= margin:
                    return True
    return False


def _c08_visible_sharp_join(svg_doc: Any) -> bool:
    """Stage 2: detect visible sharp joins by geometry."""
    joins: list = []
    segments: list = []
    for index, el in enumerate(svg_doc.elements()):
        el_joins, el_segments = _c08_collect(el, index)
        joins.extend(el_joins)
        segments.extend(el_segments)

    if not any(seg[2] > 0 for seg in segments):
        return False

    groups = _c07_build_groups(segments)
    for x, y, qx, qy, turn, join_type, sid_prev, sid_curr in joins:
        if join_type == 'round':
            continue
        skip = {sid_prev, sid_curr}
        if (_c08_covered(x, y, segments, skip, groups) or
                _c08_covered(qx, qy, segments, skip, groups)):
            continue
        return True
    return False


class C08Outcomes:
    BAD_JOIN = Outcome("BAD_JOIN", "Wrong stroke-linejoin", "rounded joins: no")


@register_rule(
    id="C08",
    name="Rounding joints",
    description="Validates 'round' stroke-linejoin.",
    outcomes=C08Outcomes
)
def rule_rounding_joints(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    root = ctx.xml_tree.getroot() if hasattr(ctx.xml_tree, 'getroot') else ctx.xml_tree
    findings: List[Finding] = []

    # Stage 1: explicit stroke-linejoin only; inherited values are not flagged.
    stack = [root]
    while stack:
        el = stack.pop()

        style_map = parse_style_attribute(el.get('style'))
        join = el.get('stroke-linejoin') or style_map.get('stroke-linejoin')

        if join is not None and join.strip().lower() != 'round':
            findings.append(Finding(C08Outcomes.BAD_JOIN))

        for child in el:
            stack.append(child)

    # Stage 2 runs only when stage 1 found nothing.
    if not findings and max_speed >= Speed.SLOW and ctx.svg_doc is not None:
        if _c08_visible_sharp_join(ctx.svg_doc):
            findings.append(Finding(C08Outcomes.BAD_JOIN))

    return findings


# --- C09 stage 2: visible 90° corners ---
C09_MIN_RADIUS = 6.0
C09_EPS = 0.5
C09_SHORT_LEG = 16.0
C09_MIN_TURN = 88.0
C09_MAX_TURN = 92.0
C09_ALIGN_TOL = 20.0
C09_BRANCH_TOL = 15.0
C09_BRANCH_DIST = 1.0

C09_LINE_NAMES = {'Line', 'SimpleLine', '_C09LineSegment'}
C09_CURVE_NAMES = {'Arc', 'CubicBezier', 'QuadraticBezier'}


class _C09LineSegment:
    def __init__(self, a, b):
        self.start = _c09_xy(a)
        self.end = _c09_xy(b)

    def point(self, t):
        return (
            self.start[0] * (1 - t) + self.end[0] * t,
            self.start[1] * (1 - t) + self.end[1] * t,
        )


def _c09_xy(p):
    return _point_xy(p)


def _c09_samples(seg, count=48):
    cacheable = _svgelements_segment(seg)
    cache_key = (id(seg), count)
    if cacheable:
        cached = _C09_SAMPLES_CACHE.get(cache_key)
        if cached is not None:
            return cached[1]

    points = _seg_samples(seg, count)

    if cacheable:
        _C09_SAMPLES_CACHE[cache_key] = (seg, points)
    return points


def _c09_length(seg):
    points = _c09_samples(seg, 24)
    return sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(points, points[1:]))


def _c09_endpoint(seg, at_start):
    if hasattr(seg, 'start') and hasattr(seg, 'end'):
        p = seg.start if at_start else seg.end
        if callable(p):
            p = p()
        return _c09_xy(p)
    points = _c09_samples(seg, 2)
    return points[0] if at_start else points[-1]


def _c09_closing_segment(segs):
    """The straight segment drawn by Z, from last end to first start."""
    if not segs:
        # A subpath like `M x y Z` has no drawable segments; Z adds nothing.
        return None
    segment = _C09LineSegment(_c09_endpoint(segs[-1], False),
                              _c09_endpoint(segs[0], True))
    if _c09_length(segment) < 0.1:
        return None
    return segment


def _c09_prev_segment(segs, i, closed):
    if closed and i == 0:
        closing = _c09_closing_segment(segs)
        if closing is not None:
            return closing
    return segs[i - 1]


def _c09_incoming_segment(segs, a, b, closed):
    if closed and b == 0:
        closing = _c09_closing_segment(segs)
        if closing is not None:
            return closing
    return segs[a]


def _c09_adjacent_before(segs, i, closed):
    if i <= 0:
        if closed:
            return _c09_closing_segment(segs)
        return None
    return segs[i - 1]


def _c09_adjacent_after(segs, i, closed):
    j = i + 1
    if j < len(segs):
        return segs[j]
    if closed:
        return segs[0]
    return None


def _c09_effective_leg_lengths(prev, curr, prev_adj, curr_adj):
    """Count an adjacent rounding as part of the leg when present on both sides."""
    prev_len = _c09_length(prev)
    curr_len = _c09_length(curr)
    if (prev_adj is not None and prev_adj.__class__.__name__ == 'Arc' and
            curr_adj is not None and curr_adj.__class__.__name__ == 'Arc'):
        prev_len += _c09_length(prev_adj)
        curr_len += _c09_length(curr_adj)
    return prev_len, curr_len


def _c09_tangent(seg, at_start):
    points = _c09_samples(seg, 24)
    if len(points) < 2:
        return None
    if at_start:
        a, b = points[0], points[1]
    else:
        a, b = points[-2], points[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    norm = math.hypot(dx, dy)
    if not norm:
        return None
    return dx / norm, dy / norm


def _c09_angle(u, v):
    if u is None or v is None:
        return 0.0
    cos = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
    return math.degrees(math.acos(cos))


def _c09_negate(direction):
    if direction is None:
        return None
    return -direction[0], -direction[1]


def _c09_same_stroke(a, b):
    """Same segment, or a duplicate with the same geometry."""
    if a is b:
        return True
    a0, a1 = _c09_endpoint(a, True), _c09_endpoint(a, False)
    b0, b1 = _c09_endpoint(b, True), _c09_endpoint(b, False)
    same = math.hypot(a0[0] - b0[0], a0[1] - b0[1]) <= 0.5
    same = same and math.hypot(a1[0] - b1[0], a1[1] - b1[1]) <= 0.5
    if not same:
        same = (math.hypot(a0[0] - b1[0], a0[1] - b1[1]) <= 0.5 and
                math.hypot(a1[0] - b0[0], a1[1] - b0[1]) <= 0.5)
    if not same:
        return False
    try:
        am = _c09_xy(a.point(0.5))
        bm = _c09_xy(b.point(0.5))
    except Exception:
        return False
    return math.hypot(am[0] - bm[0], am[1] - bm[1]) <= 0.5


def _c09_opposite(u, v):
    """Directions point to opposite sides of the same line."""
    if u is None or v is None:
        return False
    return _c09_angle(u, v) >= 180.0 - C09_BRANCH_TOL


def _c09_all_strokes(doc):
    """Every stroked segment, including the implicit line drawn by Z."""
    strokes = []
    for el in doc.elements():
        values = getattr(el, 'values', {}) or {}
        stroke = values.get('stroke')
        if stroke is None or str(stroke).strip().lower() == 'none':
            continue
        for segs, closed, _sub_idx in _c09_subpaths(el):
            strokes.extend((seg, _c09_samples(seg, 48)) for seg in segs)
            if closed:
                closing = _c09_closing_segment(segs)
                if closing is not None:
                    strokes.append((closing, _c09_samples(closing, 48)))
    return strokes


def _c09_local_rays(points, point):
    """Directions in which the stroke leaves the point.

    An endpoint gives one ray; a point in the middle gives both.
    """
    if len(points) < 2:
        return None
    best = min(range(len(points)),
               key=lambda i: math.hypot(points[i][0] - point[0],
                                        points[i][1] - point[1]))
    if math.hypot(points[best][0] - point[0],
                  points[best][1] - point[1]) > C09_BRANCH_DIST:
        return None
    lo = max(0, best - 1)
    hi = min(len(points) - 1, best + 1)
    if lo == hi:
        return None
    dx, dy = points[hi][0] - points[lo][0], points[hi][1] - points[lo][1]
    norm = math.hypot(dx, dy)
    if not norm:
        return None
    tangent = (dx / norm, dy / norm)
    start_dist = math.hypot(points[0][0] - point[0],
                            points[0][1] - point[1])
    end_dist = math.hypot(points[-1][0] - point[0],
                          points[-1][1] - point[1])
    if start_dist <= C09_BRANCH_DIST:
        return [tangent]
    if end_dist <= C09_BRANCH_DIST:
        return [(-tangent[0], -tangent[1])]
    return [tangent, (-tangent[0], -tangent[1])]


def _c09_cross2(u, v):
    return u[0] * v[1] - u[1] * v[0]


def _c09_ray_inside_wedge(ray, leg_a, leg_b):
    """Is ray inside the corner wedge (the inner side of the 90° corner)?

    A third stroke entering the wedge goes inside the corner shape, so the
    outer corner edge remains visible and rounding is still required.
    A third stroke on the outer side (outside the wedge) hides the outer
    corner edge, so rounding is not visually required.
    """
    cr = _c09_cross2(leg_a, leg_b)
    c1 = _c09_cross2(leg_a, ray)
    c2 = _c09_cross2(ray, leg_b)
    if abs(cr) < 1e-9:
        return False
    # Strictly inside the wedge (not on boundary/collinear).
    return c1 != 0 and c2 != 0 and ((c1 > 0) == (cr > 0)) and ((c2 > 0) == (cr > 0))


def _c09_has_junction_branch(point, legs, strokes):
    """A third stroke passes through the corner on its outer (visible) side.

    Such a 3-way/T-junction hides the outer corner radius, so rounding is not
    visually required. If the third stroke enters the inner side of the corner
    wedge instead, the outer corner remains visible and is still flagged.
    ``legs`` holds (segment, ray-away-from-corner) pairs.
    """
    if len(legs) != 2:
        return False
    leg_a = legs[0][1]
    leg_b = legs[1][1]
    for seg, points in strokes:
        if any(_c09_same_stroke(seg, leg) for leg, _ray in legs):
            continue
        rays = _c09_local_rays(points, point)
        if rays is None:
            continue
        # A stroke that passes through the inner side of the corner wedge does
        # not hide the outer corner edge. A stroke that only passes on the
        # outer side/boundary (including collinear T-junction continuation)
        # does hide it.
        if any(_c09_ray_inside_wedge(ray, leg_a, leg_b) for ray in rays):
            continue
        return True
    return False


def _c09_intersect(p0, u, p1, v):
    """Intersection of infinite lines p0+t*u and p1+s*v."""
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    det = v[0] * u[1] - u[0] * v[1]
    if abs(det) < 1e-9:
        return ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
    t = (-dx * v[1] + v[0] * dy) / det
    return (p0[0] + t * u[0], p0[1] + t * u[1])


def _c09_curve_info(seg):
    """Estimate radius of a curve that replaces a sharp corner."""
    points = _c09_samples(seg)
    if len(points) < 3:
        return None

    d0 = (points[1][0] - points[0][0], points[1][1] - points[0][1])
    d1 = (points[-1][0] - points[-2][0], points[-1][1] - points[-2][1])
    turn = _c09_angle(d0, d1)
    if not C09_MIN_TURN < turn < C09_MAX_TURN:
        return None

    chord = (points[-1][0] - points[0][0], points[-1][1] - points[0][1])
    chord_len = math.hypot(*chord)
    if not chord_len:
        return None

    max_dev = 0.0
    for p in points:
        px, py = p[0] - points[0][0], p[1] - points[0][1]
        dev = abs(chord[0] * py - chord[1] * px) / chord_len
        max_dev = max(max_dev, dev)

    denom = 1 - math.cos(math.radians(turn / 2))
    if denom < 1e-6:
        return None

    if (seg.__class__.__name__ == 'Arc' and
            hasattr(seg, 'rx') and hasattr(seg, 'ry')):
        # Arc carries its radius explicitly; chord math distorts it when the
        # corner is split across several arcs.
        radius = min(float(seg.rx), float(seg.ry))
    else:
        radius = max_dev / denom
    corner = _c09_intersect(points[0], d0, points[-1], d1)
    return corner, radius, turn


def _c09_subpaths(el):
    if isinstance(el, SVGPath):
        return [
            ([s for s in sub
              if s.__class__.__name__ not in ('Move', 'Close')],
             closed, sub_idx)
            for sub_idx, (sub, closed) in enumerate(_path_subpaths(el))
        ]
    if isinstance(el, Polyline):
        pts = list(getattr(el, 'points', []) or [])
        return [([_C09LineSegment(a, b) for a, b in zip(pts, pts[1:])], False, 0)]
    if isinstance(el, Polygon):
        pts = list(getattr(el, 'points', []) or [])
        return [([_C09LineSegment(a, b) for a, b in zip(pts, pts[1:])], True, 0)]
    return []


def _c09_coverage_segments(doc):
    """Sampled strokes with owner/subpath IDs, for coverage checks."""
    coverage = []
    for index, el in enumerate(doc.elements()):
        _, segments = _c07_collect(el, index)
        for sid, points, stroke_width, _cs, _ce, bbox, _c09_length in segments:
            owner = sid // 1000000
            sub_idx = (sid % 1000000) // 1000
            coverage.append((owner, sub_idx, points, stroke_width, bbox))
    return coverage


def _c09_covered_by_other_subpath(x, y, skip, coverage):
    """Is the point inside a stroke from a subpath not listed in skip?"""
    for seg_owner, seg_sub, points, stroke_width, bbox in coverage:
        if (seg_owner, seg_sub) in skip:
            continue
        # A stroke ending at this point is part of the same free-end
        # junction, not a stroke covering the corner.
        if points and (
                math.hypot(points[0][0] - x, points[0][1] - y) <= 0.5 or
                math.hypot(points[-1][0] - x, points[-1][1] - y) <= 0.5):
            continue
        margin = stroke_width / 2
        if (x < bbox[0] - margin or x > bbox[2] + margin or
                y < bbox[1] - margin or y > bbox[3] + margin):
            continue
        for px, py, _t in points:
            if math.hypot(px - x, py - y) <= margin:
                return True
    return False


def _c09_tip_covered_by_other_subpath(point, leg_a, leg_b, skip, coverage):
    """Is the corner's outer tip buried inside another stroke's paint?

    The tip of a 90° corner points opposite the bisector of the two legs.
    The corner point itself may sit a bit away from the covering stroke, but
    the tip can still enter that stroke's paint. Probe along the tip direction.
    Strokes connected to the same corner point are ignored because junction
    visibility is handled separately.
    """
    bx = -(leg_a[0] + leg_b[0])
    by = -(leg_a[1] + leg_b[1])
    bn = math.hypot(bx, by)
    if bn < 1e-9:
        return False
    tip = (bx / bn, by / bn)
    for dist in (2.0, 4.0, 6.0, 8.0):
        px = point[0] + tip[0] * dist
        py = point[1] + tip[1] * dist
        for seg_owner, seg_sub, points, stroke_width, bbox in coverage:
            if (seg_owner, seg_sub) in skip:
                continue
            if points and (math.hypot(points[0][0] - point[0], points[0][1] - point[1]) <= 0.5 or
                           math.hypot(points[-1][0] - point[0], points[-1][1] - point[1]) <= 0.5):
                continue
            if any(math.hypot(sx - point[0], sy - point[1]) <= 0.5 for sx, sy, _t in points):
                continue
            margin = stroke_width / 2 + 1.0
            if (px < bbox[0] - margin or px > bbox[2] + margin or
                    py < bbox[1] - margin or py > bbox[3] + margin):
                continue
            for sx, sy, _t in points:
                relx = sx - point[0]
                rely = sy - point[1]
                if relx * tip[0] + rely * tip[1] <= 0.5:
                    continue
                d = math.hypot(sx - px, sy - py)
                if d <= margin:
                    return True
                if d <= stroke_width and math.hypot(sx - point[0], sy - point[1]) <= stroke_width + 2.0:
                    return True
    return False


def _c09_free_endpoint(item):
    """Is this point a free end of its subpath (no in-path continuation)?"""
    _owner, _sub, _seg, segs, closed, j, at_start, _point = item
    if closed:
        return False
    if at_start:
        return j == 0
    return j == len(segs) - 1


def _c09_is_bbox_corner(x, y, coverage, tol=1.0):
    """Is the point at a corner of the whole drawn bounding box?"""
    if not coverage:
        return False
    bboxes = [item[4] for item in coverage]
    min_x = min(b[0] for b in bboxes)
    min_y = min(b[1] for b in bboxes)
    max_x = max(b[2] for b in bboxes)
    max_y = max(b[3] for b in bboxes)
    return ((abs(x - min_x) <= tol or abs(x - max_x) <= tol) and
            (abs(y - min_y) <= tol or abs(y - max_y) <= tol))


def _c09_cross_subpath_corners(line_items, coverage, strokes):
    """Right angles formed by line ends from different subpaths."""
    endpoints: dict = {}
    for owner, sub_idx, seg, segs, closed, j in line_items:
        for at_start, point in ((True, _c09_endpoint(seg, True)),
                                (False, _c09_endpoint(seg, False))):
            key = (round(point[0]), round(point[1]))
            endpoints.setdefault(key, []).append(
                (owner, sub_idx, seg, segs, closed, j, at_start, point))

    bad = []
    seen = set()
    for items in endpoints.values():
        for ai, a in enumerate(items):
            for bi in range(ai + 1, len(items)):
                b = items[bi]
                if (a[0], a[1]) == (b[0], b[1]):
                    continue
                if not _c09_free_endpoint(a) or not _c09_free_endpoint(b):
                    continue
                if math.hypot(a[7][0] - b[7][0],
                              a[7][1] - b[7][1]) > 0.5:
                    continue

                da = _c09_tangent(a[2], a[6])
                db = _c09_tangent(b[2], b[6])
                if da is None or db is None:
                    continue
                if not a[6]:
                    da = (-da[0], -da[1])
                if not b[6]:
                    db = (-db[0], -db[1])
                turn = _c09_angle(da, db)
                if not C09_MIN_TURN < turn < C09_MAX_TURN:
                    continue

                # A third stroke passing through the point (T/3-way junction)
                # hides the corner radius; rounding is not visible.
                if _c09_has_junction_branch(
                        a[7], [(a[2], da), (b[2], db)], strokes):
                    continue

                adj_a = (_c09_adjacent_before(a[3], a[5], a[4]) if a[6] else
                         _c09_adjacent_after(a[3], a[5], a[4]))
                adj_b = (_c09_adjacent_before(b[3], b[5], b[4]) if b[6] else
                         _c09_adjacent_after(b[3], b[5], b[4]))
                len_a, len_b = _c09_effective_leg_lengths(
                    a[2], b[2], adj_a, adj_b)
                if min(len_a, len_b) <= C09_SHORT_LEG:
                    continue

                point = a[7]
                skip = {(a[0], a[1]), (b[0], b[1])}
                if (_c09_covered_by_other_subpath(
                        point[0], point[1], skip, coverage) and
                        not _c09_is_bbox_corner(point[0], point[1], coverage)):
                    continue
                if _c09_tip_covered_by_other_subpath(point, da, db, skip, coverage):
                    continue
                key = (round(point[0], 1), round(point[1], 1))
                if key in seen:
                    continue
                seen.add(key)
                bad.append((point[0], point[1], 0.0, turn))
    return bad


def _c09_analyze(doc):
    bad = []
    line_items = []
    coverage = _c09_coverage_segments(doc)
    strokes = _c09_all_strokes(doc)

    for index, el in enumerate(doc.elements()):
        values = getattr(el, 'values', {}) or {}
        stroke = values.get('stroke')
        if stroke is None or str(stroke).strip().lower() == 'none':
            continue

        for segs, closed, sub_idx in _c09_subpaths(el):
            n = len(segs)
            if not n:
                continue

            for j, seg in enumerate(segs):
                if seg.__class__.__name__ in C09_LINE_NAMES:
                    line_items.append((index, sub_idx, seg, segs, closed, j))

            # A rounded 90° corner is one curve between two compatible lines.
            for i, seg in enumerate(segs):
                if n < 3 or seg.__class__.__name__ not in C09_CURVE_NAMES:
                    continue
                # An open subpath has no connection across the start/end
                # boundary, so a curve at either end cannot form a corner with
                # the wrapped-around segment.
                if not closed and (i == 0 or i == n - 1):
                    continue
                prev = _c09_prev_segment(segs, i, closed)
                nxt = segs[(i + 1) % n]
                if (prev.__class__.__name__ not in C09_LINE_NAMES or
                        nxt.__class__.__name__ not in C09_LINE_NAMES):
                    continue

                prev_dir = _c09_tangent(prev, False)
                next_dir = _c09_tangent(nxt, True)
                expected = _c09_angle(prev_dir, next_dir)
                if not C09_MIN_TURN < expected < C09_MAX_TURN:
                    continue
                if abs(_c09_angle(_c09_tangent(seg, True), prev_dir)) > C09_ALIGN_TOL:
                    continue
                if abs(_c09_angle(_c09_tangent(seg, False), next_dir)) > C09_ALIGN_TOL:
                    continue

                info = _c09_curve_info(seg)
                if info is None:
                    continue
                _, radius, turn = info
                if abs(turn - expected) > C09_ALIGN_TOL:
                    continue
                if radius >= C09_MIN_RADIUS - C09_EPS:
                    continue
                prev_len, nxt_len = _c09_effective_leg_lengths(
                    prev, nxt,
                    _c09_adjacent_before(segs, i, closed),
                    _c09_adjacent_after(segs, (i + 1) % n, closed))
                if min(prev_len, nxt_len) <= C09_SHORT_LEG:
                    continue

                corner = _c09_intersect(
                    _c09_endpoint(prev, False), prev_dir,
                    _c09_endpoint(nxt, True), next_dir)
                skip = {(index, sub_idx)}
                if _c09_covered_by_other_subpath(
                        corner[0], corner[1], skip, coverage):
                    continue
                if _c09_tip_covered_by_other_subpath(
                        corner, _c09_negate(prev_dir), next_dir, skip, coverage):
                    continue
                bad.append((corner[0], corner[1], radius, turn))

            # A sharp 90° corner is two straight lines meeting directly.
            pairs = []
            if closed and n > 1:
                pairs.append((n - 1, 0))
                pairs.append((n - 1, n))
            pairs.extend((i - 1, i) for i in range(1, n))
            for a, b in pairs:
                if b == n:
                    curr = _c09_closing_segment(segs)
                    if curr is None:
                        continue
                    prev = segs[a]
                else:
                    prev = _c09_incoming_segment(segs, a, b, closed)
                    curr = segs[b]
                if (prev.__class__.__name__ not in C09_LINE_NAMES or
                        curr.__class__.__name__ not in C09_LINE_NAMES):
                    continue
                turn = _c09_angle(_c09_tangent(prev, False), _c09_tangent(curr, True))
                if not C09_MIN_TURN < turn < C09_MAX_TURN:
                    continue
                prev_len, curr_len = _c09_effective_leg_lengths(
                    prev, curr,
                    _c09_adjacent_before(segs, a, closed),
                    _c09_adjacent_after(segs, b, closed))
                if min(prev_len, curr_len) <= C09_SHORT_LEG:
                    continue
                point = _c09_endpoint(curr, True)
                skip = {(index, sub_idx)}
                if _c09_covered_by_other_subpath(
                        point[0], point[1], skip, coverage):
                    continue
                leg_prev = _c09_negate(_c09_tangent(prev, False))
                leg_curr = _c09_tangent(curr, True)
                if _c09_has_junction_branch(
                        point,
                        [(prev, leg_prev), (curr, leg_curr)],
                        strokes):
                    continue
                if _c09_tip_covered_by_other_subpath(
                        point, leg_prev, leg_curr, skip, coverage):
                    continue
                bad.append((point[0], point[1], 0.0, turn))

    cross = _c09_cross_subpath_corners(line_items, coverage, strokes)
    filtered = []
    for x, y, radius, turn in cross:
        key = (round(x), round(y))
        legs = []
        skip = set()
        for owner, sub_idx, seg, segs, closed, j in line_items:
            for at_start, point in ((True, _c09_endpoint(seg, True)),
                                    (False, _c09_endpoint(seg, False))):
                if (round(point[0]), round(point[1])) != key:
                    continue
                if math.hypot(point[0] - x, point[1] - y) > 0.6:
                    continue
                d = _c09_tangent(seg, at_start)
                if d is None:
                    continue
                # Tangent points along the direction of travel: away from the
                # corner when the corner is the segment start, toward it when
                # the corner is the segment end.
                if not at_start:
                    d = _c09_negate(d)
                legs.append(d)
                skip.add((owner, sub_idx))
        uniq = []
        for d in legs:
            if not any(math.hypot(d[0] - u[0], d[1] - u[1]) < 0.2 for u in uniq):
                uniq.append(d)
        if len(uniq) >= 2 and _c09_tip_covered_by_other_subpath(
                (x, y), uniq[0], uniq[1], skip, coverage):
            continue
        filtered.append((x, y, radius, turn))
    bad.extend(filtered)

    deduped = []
    seen = set()
    for item in bad:
        key = (round(item[0], 1), round(item[1], 1))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


class C09Outcomes:
    UNROUNDED = Outcome("UNROUNDED", "Unrounded corners", "unrounded 90° corners: yes")


@register_rule(
    id="C09",
    name="Rounded corners",
    description="Validates 90° corner rounding (min 6px).",
    outcomes=C09Outcomes
)
def rule_rounded_corners(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.MEDIUM or ctx.xml_tree is None:
        return []

    unrounded = False

    for el in ctx.xml_tree.iter():
        tag = el.tag.split('}')[-1]
        if tag != 'rect':
            continue

        style_map = parse_style_attribute(el.get('style'))
        rx = el.get('rx') or style_map.get('rx')
        ry = el.get('ry') or style_map.get('ry')

        # Only check rects with exactly one of rx/ry set.
        if (rx is None) == (ry is None):
            continue

        raw = rx if rx is not None else ry
        try:
            val = float(raw.replace('px', '').strip())
        except (TypeError, ValueError):
            continue

        if val < 6:
            unrounded = True

    # Stage 2 runs only when stage 1 found nothing.
    if not unrounded and max_speed >= Speed.SLOW and ctx.svg_doc is not None:
        unrounded = bool(_c09_analyze(ctx.svg_doc))

    return [Finding(C09Outcomes.UNROUNDED)] if unrounded else []


# --- Quality Rules ---

_Q01_MIN_DIFF = 4.0
_Q01_PAIR_DIST = 1.0


_Q01_CLOSED_TAGS = ('Rect', 'Circle', 'Ellipse', 'Polygon')


def _q01_eligible(el) -> bool:
    """Shapes that may be reported as a thin stroke.

    Line-like closed primitives are filtered out separately in
    ``_q01_collect`` because that depends on the actual stroke width.
    """
    tag = el.__class__.__name__
    if tag in _Q01_CLOSED_TAGS:
        return True
    if tag in ('Line', 'SimpleLine', 'Polyline'):
        return True
    return isinstance(el, SVGPath)


def _q01_line_like(el, sw) -> bool:
    """Closed shape that is essentially a line (flat ellipse/rect).

    Fine details such as an inner-rim ellipse 56x6 at 6 px or a narrow 7x32
    ellipse at 8 px are allowed. Full circles/ellipses are structural and
    remain stroke-weight candidates.
    """
    if el.__class__.__name__ not in _Q01_CLOSED_TAGS:
        return False
    try:
        bbox = el.bbox()
    except Exception:  # noqa: BLE001
        return False
    if not bbox:
        return False
    return min(bbox[2] - bbox[0], bbox[3] - bbox[1]) <= sw + 1e-6


def _q01_collect(svg) -> tuple[dict, dict]:
    """Group sampled segments by stroke width.

    Returns ``(thin candidates, separators)``. Line-like closed primitives
    (flat ellipses/rects whose smaller bbox side fits in one stroke width)
    are fine details and go only into ``separators``. Round closed shapes stay
    candidates, so e.g. two circles at 10/14 px are still reported.
    """
    widths: dict = {}
    separators: dict = {}

    for index, el in enumerate(svg.elements()):
        if isinstance(el, SVG):
            continue
        try:
            sw = float(el.values.get('stroke-width', 0) or 0)
        except (TypeError, ValueError):
            sw = 0.0
        if not sw:
            continue

        tag = el.__class__.__name__
        eligible = _q01_eligible(el) and not _q01_line_like(el, sw)
        if not eligible and tag not in _Q01_CLOSED_TAGS:
            continue

        _ends, segments = _c07_collect(el, index)
        if not segments:
            continue

        for sid, points, _seg_sw, _start, _end, bbox, length in segments:
            entry = (sid, points, bbox, length)
            separators.setdefault(sw, []).append(entry)
            if eligible:
                widths.setdefault(sw, []).append(entry)

    return widths, separators


def _q01_min_distance(items_a, items_b) -> float:
    best = math.inf
    for _sid_a, points_a, _bbox_a, _len_a in items_a:
        for _sid_b, points_b, _bbox_b, _len_b in items_b:
            for pa in points_a:
                for pb in points_b:
                    d = math.hypot(pa[0] - pb[0], pa[1] - pb[1])
                    if d < best:
                        best = d
    return best


def _q01_direction(points):
    if len(points) < 2:
        return None
    dx = points[-1][0] - points[0][0]
    dy = points[-1][1] - points[0][1]
    norm = math.hypot(dx, dy)
    if not norm:
        return None
    return dx / norm, dy / norm


def _q01_parallel(a, b, tol=35.0) -> bool:
    da, db = _q01_direction(a), _q01_direction(b)
    if da is None or db is None:
        return False
    cos = abs(da[0] * db[0] + da[1] * db[1])
    return math.degrees(math.acos(max(-1.0, min(1.0, cos)))) <= tol


def _q01_side_by_side(bbox_a, bbox_b, direction) -> bool:
    """True when the pair is offset across the stroke, not continued end-to-end."""
    ca = ((bbox_a[0] + bbox_a[2]) / 2, (bbox_a[1] + bbox_a[3]) / 2)
    cb = ((bbox_b[0] + bbox_b[2]) / 2, (bbox_b[1] + bbox_b[3]) / 2)
    mx, my = cb[0] - ca[0], cb[1] - ca[1]
    along = abs(mx * direction[0] + my * direction[1])
    across = abs(mx * -direction[1] + my * direction[0])
    return across > along and across >= 1.0


def _q01_is_dot(items, sw) -> bool:
    """Every thin subpath is a compact point-like detail.

    Single dots count: one subpath (e.g. a small circle or a short tick) is
    enough, as long as every subpath fits inside a ``sw * 4`` square and no
    segment is longer than that. Using the larger bbox side (not the
    diagonal) keeps narrow vertical/horizontal details from failing by a few
    tenths of a pixel.
    """
    limit = sw * 4
    subpaths = {}
    for sid, _points, bbox, length in items:
        key = (sid // 1000000, (sid % 1000000) // 1000)
        box = subpaths.setdefault(key, [bbox[0], bbox[1], bbox[2], bbox[3], 0.0])
        box[0] = min(box[0], bbox[0])
        box[1] = min(box[1], bbox[1])
        box[2] = max(box[2], bbox[2])
        box[3] = max(box[3], bbox[3])
        box[4] = max(box[4], length)

    for box in subpaths.values():
        if box[4] > limit:
            return False
        if max(box[2] - box[0], box[3] - box[1]) > limit:
            return False
    return True


def _q01_is_paired(items, sw) -> bool:
    """Two parallel thin strokes from different subpaths that continue each other."""
    for i, (sid_a, points_a, bbox_a, len_a) in enumerate(items):
        for sid_b, points_b, bbox_b, len_b in items[i + 1:]:
            owner_a, sub_a = sid_a // 1000000, (sid_a % 1000000) // 1000
            owner_b, sub_b = sid_b // 1000000, (sid_b % 1000000) // 1000
            if (owner_a, sub_a) == (owner_b, sub_b):
                continue
            if len_a < 1 or len_b < 1:
                continue
            if max(len_a, len_b) > sw * 4:
                continue
            if max(len_a, len_b) / min(len_a, len_b) > 1.5:
                continue
            if not _q01_parallel(points_a, points_b):
                continue
            direction = _q01_direction(points_a)
            if direction is None or not _q01_side_by_side(
                    bbox_a, bbox_b, direction):
                continue
            if (bbox_a[2] < bbox_b[0] - _Q01_PAIR_DIST or
                    bbox_b[2] < bbox_a[0] - _Q01_PAIR_DIST or
                    bbox_a[3] < bbox_b[1] - _Q01_PAIR_DIST or
                    bbox_b[3] < bbox_a[1] - _Q01_PAIR_DIST):
                continue
            if _q01_min_distance(
                    [items[i]], [(sid_b, points_b, bbox_b, len_b)]) <= max(
                    _Q01_PAIR_DIST, sw / 2):
                return True
    return False


class Q01Outcomes:
    STROKE_DIFF = Outcome(
        "STROKE_DIFF", "Stroke weight jump",
        "stroke weight jump: {thin} / {core} px"
    )


@register_rule(id="Q01", name="Stroke weight jumps", outcomes=Q01Outcomes,
               description="Checks for large differences between adjacent stroke weights; intermediate lines, point-like details and paired transitions are allowed.",
               category="Quality")
def rule_adjacent_stroke_weight(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    widths, separators = _q01_collect(ctx.svg_doc)
    if not widths or not separators:
        return []

    core = max(separators)
    core_items = separators[core]
    findings: List[Finding] = []

    for thin in sorted(widths):
        if core - thin < _Q01_MIN_DIFF:
            continue

        core_dist = _q01_min_distance(widths[thin], core_items)

        # An intermediate stroke close to both sides separates the thin
        # stroke from the core, so it is not an adjacent difference.
        separated = False
        for middle in sorted(separators):
            if not thin < middle < core:
                continue
            if middle - thin >= _Q01_MIN_DIFF:
                continue
            middle_dist = _q01_min_distance(widths[thin], separators[middle])
            if middle_dist >= core_dist:
                continue
            middle_core_dist = _q01_min_distance(
                separators[middle], core_items)
            if middle_dist + middle_core_dist < core_dist * 0.75:
                continue
            separated = True
            break

        if separated or _q01_is_dot(widths[thin], thin):
            continue

        paired = _q01_is_paired(widths[thin], thin)
        status = Status.WARN if paired and core_dist >= thin * 2 else Status.FAIL
        findings.append(Finding(Q01Outcomes.STROKE_DIFF, {
            "thin": _fmt_size(thin),
            "core": _fmt_size(core),
        }, status))

    return findings


_Q02_MIN_RADIUS = 15.0
_Q02_SCALE = 2
_Q02_CANVAS = 192
_Q02_W = _Q02_CANVAS * _Q02_SCALE
_Q02_SAMPLE_STEP = 2.0
_Q02_ORTHO = 1.0
_Q02_DIAG = math.sqrt(2.0)
_Q02_INF = 1e9
_Q02_OFFSETS: Dict[int, list] = {}


def _q02_disk_offsets(radius: float) -> list:
    key = int(round(radius))
    if key not in _Q02_OFFSETS:
        rr = key * key
        _Q02_OFFSETS[key] = [
            (dx, dy)
            for dy in range(-key, key + 1)
            for dx in range(-key, key + 1)
            if dx * dx + dy * dy <= rr
        ]
    return _Q02_OFFSETS[key]


def _q02_rasterize(svg) -> bytearray:
    """Rasterize strokes once with 2x supersampling."""
    width = _Q02_W
    scale = _Q02_SCALE
    step = _Q02_SAMPLE_STEP
    mask = bytearray(width * width)
    for index, el in enumerate(svg.elements()):
        if isinstance(el, SVG):
            continue
        _ends, segments = _c07_collect(el, index)
        for _sid, points, sw, _c_start, _c_end, _bbox, _length in segments:
            if sw <= 0:
                continue
            offsets = _q02_disk_offsets(sw / 2 * scale)
            for p, q in zip(points, points[1:]):
                ax, ay = p[0], p[1]
                bx, by = q[0], q[1]
                dist = math.hypot(bx - ax, by - ay)
                n = max(1, math.ceil(dist / step))
                for k in range(n + 1):
                    t = k / n
                    x = int(round((ax + (bx - ax) * t) * scale))
                    y = int(round((ay + (by - ay) * t) * scale))
                    for dx, dy in offsets:
                        px, py = x + dx, y + dy
                        if 0 <= px < width and 0 <= py < width:
                            mask[py * width + px] = 1
    return mask


def _get_raster(ctx: CheckContext) -> bytearray:
    """Rasterize once per file; Q02, Q03 and Q04 share the same mask."""
    if ctx.raster_mask is None:
        ctx.raster_mask = _q02_rasterize(ctx.svg_doc)
    return ctx.raster_mask


def _q02_distance_to_white(mask: bytearray) -> list:
    """Chamfer distance in cells from each black pixel to nearest white pixel."""
    width = _Q02_W
    ortho = _Q02_ORTHO
    diag = _Q02_DIAG
    inf = _Q02_INF
    dist = [0.0 if not mask[i] else inf for i in range(width * width)]

    for y in range(width):
        row = y * width
        for x in range(width):
            i = row + x
            if not mask[i]:
                continue
            best = dist[i]
            if x and dist[i - 1] + ortho < best:
                best = dist[i - 1] + ortho
            if y:
                up = i - width
                if dist[up] + ortho < best:
                    best = dist[up] + ortho
                if x and dist[up - 1] + diag < best:
                    best = dist[up - 1] + diag
                if x < width - 1 and dist[up + 1] + diag < best:
                    best = dist[up + 1] + diag
            dist[i] = best

    for y in range(width - 1, -1, -1):
        row = y * width
        for x in range(width - 1, -1, -1):
            i = row + x
            if not mask[i]:
                continue
            best = dist[i]
            if x < width - 1 and dist[i + 1] + ortho < best:
                best = dist[i + 1] + ortho
            if y < width - 1:
                down = i + width
                if dist[down] + ortho < best:
                    best = dist[down] + ortho
                if x and dist[down - 1] + diag < best:
                    best = dist[down - 1] + diag
                if x < width - 1 and dist[down + 1] + diag < best:
                    best = dist[down + 1] + diag
            dist[i] = best

    return dist


def _q02_max_inscribed_radius(svg, mask: Optional[bytearray] = None) -> float:
    if mask is None:
        mask = _q02_rasterize(svg)
    return max(_q02_distance_to_white(mask)) / _Q02_SCALE


class Q02Outcomes:
    BLACK_SPOT = Outcome("BLACK_SPOT", "Black spot", "black spots: reduce")


@register_rule(id="Q02", name="Black spots", outcomes=Q02Outcomes,
               description="Flags solid black spots that should be reduced where possible.",
               category="Quality")
def rule_black_spots(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    radius = _q02_max_inscribed_radius(ctx.svg_doc, _get_raster(ctx))
    if radius >= _Q02_MIN_RADIUS:
        return [Finding(Q02Outcomes.BLACK_SPOT,
                        {"radius": _fmt_size(radius)}, Status.REVIEW)]
    return []


# --- Q03: density (lines too close) ---
_Q03_SCALE = 2
_Q03_CANVAS = 192
_Q03_W = _Q03_CANVAS * _Q03_SCALE
_Q03_MIN_CLEAR = 8.0
_Q03_MIN_RADIUS_CELLS = int(_Q03_MIN_CLEAR / 2 * _Q03_SCALE)
_Q03_CLUSTER_RADIUS = 12 * _Q03_SCALE
_Q03_INF = 1e9
_Q03_ANGLE_STEP = 1.0
_Q03_MIN_FIT_CLEAR = 2.0  # cells (1 px) of slack around a fitting 8x8 square
_Q03_LOCAL_FIT_RADIUS = 9.0  # px: look for a fit around a peak
_Q03_DEDUP_DIST = 14.0  # px: nearby peaks in one white region are one problem
# Stage 4: sub-pixel slivers between different ink components.  These are
# below the stage-0 local-maximum threshold, but are real white gaps.
_Q03_SLIVER_MAX_D = 1  # cells: widest half-gap considered (1 px)
_Q03_SLIVER_OPPOSITE_SUM = 3  # cells: ink-to-ink distance across the sliver
_Q03_SLIVER_MIN_CELLS = 6  # cells: ignore single-cell raster notches
_Q03_ENABLED_STAGES = {0, 1, 2, 3, 4, 5}
_Q03_DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1),
             (-1, 0), (-1, -1), (0, -1), (1, -1)]
# Horizontal and vertical gaps are the most common; check them first.
_Q03_AXIS_ORDER = (0, 2, 1, 3)
_Q03_H = _Q03_MIN_RADIUS_CELLS
_Q03_BASE = [-_Q03_H + 2 * _Q03_H * i / 8 for i in range(9)]

# Any gap below 8 px has a point whose nearest-ink distance is < 8 cells.
# Eight grid rays cover every direction up to 22.5 degrees; their crossing
# distances are at most 1/cos(22.5 deg) times the perpendicular gap.
_Q03_OPPOSITE_SUM = 2 * _Q03_MIN_RADIUS_CELLS + 2


def _q03_build_fit_tables():
    """Precompute rotated-square offsets once instead of on every probe."""
    exact, floaty = [], []
    for angle in range(90):
        rad = math.radians(angle)
        co, si = math.cos(rad), math.sin(rad)
        pts = []
        for a in _Q03_BASE:
            for b in _Q03_BASE:
                aco, bsi = a * co, b * si
                asi, bco = a * si, b * co
                pts.append((a, b, aco, bsi, asi, bco))
        pts.sort(key=lambda p: (max(abs(p[0]), abs(p[1])),
                                abs(p[0]) + abs(p[1])), reverse=True)
        ix, iy, fx, fy = [], [], [], []
        for a, b, aco, bsi, asi, bco in pts:
            off = (int(round(aco - bsi)), int(round(asi + bco)))
            ix.append(off)
            fx.append((aco, bsi, asi, bco))
            if abs(a) == _Q03_H or abs(b) == _Q03_H:
                iy.append(off)
                fy.append(fx[-1])
        exact.append((ix, iy))
        floaty.append((fx, fy))
    return exact, floaty


_Q03_FIT_EXACT, _Q03_FIT_FLOAT = _q03_build_fit_tables()


def _q03_chebyshev_to_ink(mask: bytearray) -> list:
    """Distance in cells from each white cell to nearest ink cell (max norm)."""
    width = _Q03_W
    inf = _Q03_INF
    dist = [0.0 if mask[i] else inf for i in range(width * width)]
    for y in range(width):
        row = y * width
        for x in range(width):
            i = row + x
            if mask[i]:
                continue
            best = dist[i]
            if x:
                v = dist[i - 1] + 1
                if v < best:
                    best = v
            if y:
                up = i - width
                v = dist[up] + 1
                if v < best:
                    best = v
                if x:
                    v = dist[up - 1] + 1
                    if v < best:
                        best = v
                if x < width - 1:
                    v = dist[up + 1] + 1
                    if v < best:
                        best = v
            dist[i] = best
    for y in range(width - 1, -1, -1):
        row = y * width
        for x in range(width - 1, -1, -1):
            i = row + x
            if mask[i]:
                continue
            best = dist[i]
            if x < width - 1:
                v = dist[i + 1] + 1
                if v < best:
                    best = v
            if y < width - 1:
                down = i + width
                v = dist[down] + 1
                if v < best:
                    best = v
                if x:
                    v = dist[down - 1] + 1
                    if v < best:
                        best = v
                if x < width - 1:
                    v = dist[down + 1] + 1
                    if v < best:
                        best = v
            dist[i] = best
    return dist


def _q03_has_opposite_ink(mask: bytearray, x: int, y: int, d: float) -> bool:
    """True when ink bounds the pocket from at least two opposite sides."""
    hits = []
    for dx, dy in _Q03_DIRS:
        found = False
        for radius in (max(1, int(d) - 1), int(d), int(d) + 1, int(d) + 2):
            px, py = x + dx * radius, y + dy * radius
            if 0 <= px < _Q03_W and 0 <= py < _Q03_W and mask[py * _Q03_W + px]:
                found = True
                break
        hits.append(found)
    return any(hits[i] and hits[i + 4] for i in range(4))


def _q03_local_maxima(mask: bytearray, dist: list) -> list:
    """Fast heuristic peaks; stage 0 confirms them with a guaranteed probe."""
    peaks = []
    width = _Q03_W
    last = width - 1
    min_radius = _Q03_MIN_RADIUS_CELLS
    neighbors = ((-1, -1), (-1, 0), (-1, 1), (0, -1),
                 (0, 1), (1, -1), (1, 0), (1, 1))
    for y in range(1, last):
        row = y * width
        for x in range(1, last):
            i = row + x
            d = dist[i]
            if not 2 <= d < min_radius:
                continue
            is_peak = True
            for dy, dx in neighbors:
                if dist[i + dy * width + dx] > d:
                    is_peak = False
                    break
            if is_peak and _q03_has_opposite_ink(mask, x, y, d):
                peaks.append((x, y, d))
    return peaks


def _q03_cluster_peaks(peaks: list) -> list:
    clusters = []
    for x, y, d in peaks:
        for cluster in clusters:
            if math.hypot(x - cluster['x'], y - cluster['y']) <= _Q03_CLUSTER_RADIUS:
                cluster['xs'].append(x)
                cluster['ys'].append(y)
                cluster['x'] = sum(cluster['xs']) / len(cluster['xs'])
                cluster['y'] = sum(cluster['ys']) / len(cluster['ys'])
                cluster['d'] = max(cluster['d'], d)
                break
        else:
            clusters.append({'x': float(x), 'y': float(y), 'd': d,
                             'px': x, 'py': y,
                             'xs': [x], 'ys': [y]})
    return clusters


def _q03_ray_label(mask: bytearray, ids: list, x: int, y: int,
                   dx: int, dy: int, limit: int):
    """Nearest ink component and distance along one grid ray."""
    for radius in range(1, limit + 1):
        px, py = x + dx * radius, y + dy * radius
        if not (0 <= px < _Q03_W and 0 <= py < _Q03_W):
            return None
        i = py * _Q03_W + px
        if mask[i]:
            return ids[i], radius
    return None


def _q03_has_short_opposite_gap(mask: bytearray, x: int, y: int,
                                d: int = 1) -> bool:
    """True when opposite rays hit ink within the minimum-clearance budget.

    ``d`` is the Chebyshev distance to the nearest ink cell, so no ray can hit
    ink earlier and the scan starts there.
    """
    width = _Q03_W
    limit = _Q03_OPPOSITE_SUM
    start = max(1, int(d))
    if start >= limit:
        return False
    for i in _Q03_AXIS_ORDER:
        dx, dy = _Q03_DIRS[i]
        near = None
        for radius in range(start, limit):
            px, py = x + dx * radius, y + dy * radius
            if not (0 <= px < width and 0 <= py < width):
                break
            if mask[py * width + px]:
                near = radius
                break
        if near is None:
            continue
        ex, ey = _Q03_DIRS[i + 4]
        for radius in range(start, limit - near + 1):
            px, py = x + ex * radius, y + ey * radius
            if not (0 <= px < width and 0 <= py < width):
                break
            if mask[py * width + px]:
                return True
    return False


def _q03_short_gap_map(mask: bytearray) -> bytearray:
    """Mark white cells that sit between ink less than a min-clearance apart.

    Equivalent to probing every cell with opposite rays, but computed in linear
    time: along each of the four grid axes the ink-to-ink distance is constant
    between two consecutive ink cells, so the gaps only need to be walked once.
    """
    width = _Q03_W
    limit = _Q03_OPPOSITE_SUM
    short = bytearray(width * width)
    one = b'\x01'

    # Axis (1, 0): horizontal.
    last = [-1] * width
    for y in range(width):
        row = y * width
        for x in range(width):
            if mask[row + x]:
                px = last[y]
                if px >= 0 and x - px <= limit:
                    short[row + px + 1: row + x] = one * (x - px - 1)
                last[y] = x

    # Axis (0, 1): vertical.
    last = [-1] * width
    for x in range(width):
        for y in range(width):
            if mask[y * width + x]:
                py = last[x]
                if py >= 0 and y - py <= limit:
                    for yy in range(py + 1, y):
                        short[yy * width + x] = 1
                last[x] = y

    size = 2 * width - 1

    # Axis (1, 1): main diagonal.
    last = [-1] * size
    for y in range(width):
        row = y * width
        for x in range(width):
            if mask[row + x]:
                key = y - x + (width - 1)
                px = last[key]
                if px >= 0 and x - px <= limit:
                    dy = y - x
                    for xx in range(px + 1, x):
                        short[(xx + dy) * width + xx] = 1
                last[key] = x

    # Axis (-1, 1): anti-diagonal.
    last = [-1] * size
    for y in range(width):
        row = y * width
        for x in range(width - 1, -1, -1):
            if mask[row + x]:
                key = x + y
                px = last[key]
                if px >= 0 and px - x <= limit:
                    for xx in range(x + 1, px):
                        short[(key - xx) * width + xx] = 1
                last[key] = x

    return short


def _q03_cluster_candidates(cells: list) -> list:
    """Group candidate cells; keep the widest cell of each pocket as anchor."""
    clusters = []
    for x, y, d in cells:
        for cluster in clusters:
            if math.hypot(x - cluster['px'], y - cluster['py']) <= _Q03_CLUSTER_RADIUS:
                cluster['xs'].append(x)
                cluster['ys'].append(y)
                if d > cluster['d']:
                    cluster['d'] = d
                    cluster['px'] = x
                    cluster['py'] = y
                break
        else:
            clusters.append({'x': float(x), 'y': float(y), 'd': d,
                             'px': x, 'py': y,
                             'xs': [x], 'ys': [y]})
    for cluster in clusters:
        cluster['x'] = float(cluster['px'])
        cluster['y'] = float(cluster['py'])
    return clusters


def _q03_sliver_cells(mask: bytearray, dist: list, ids: list) -> list:
    """White cells in sub-pixel gaps between two different ink components."""
    cells = []
    for y in range(1, _Q03_W - 1):
        row = y * _Q03_W
        for x in range(1, _Q03_W - 1):
            i = row + x
            if mask[i] or dist[i] > _Q03_SLIVER_MAX_D:
                continue
            rays = [_q03_ray_label(mask, ids, x, y, dx, dy,
                                   _Q03_SLIVER_OPPOSITE_SUM)
                    for dx, dy in _Q03_DIRS]
            for k in range(4):
                near, far = rays[k], rays[k + 4]
                if (near is not None and far is not None and
                        near[0] != far[0] and
                        near[1] + far[1] <= _Q03_SLIVER_OPPOSITE_SUM):
                    cells.append((x, y, dist[i]))
                    break
    return cells


def _q03_white_components(mask: bytearray, dist: list,
                          seeds=None) -> list:
    """Connected white regions with their max square radius and border flag."""
    width = _Q03_W
    last = width - 1
    seen = bytearray(width * width)
    comps = []
    if seeds is None:
        seeds = range(width * width)
    for start in seeds:
        if mask[start] or seen[start]:
            continue
        stack = [start]
        seen[start] = 1
        cells = []
        touches_border = False
        max_d = 0.0
        while stack:
            i = stack.pop()
            cells.append(i)
            d = dist[i]
            if d > max_d:
                max_d = d
            x, y = i % width, i // width
            if x == 0 or x == last or y == 0 or y == last:
                touches_border = True
            for k in (i - 1 if x else -1,
                      i + 1 if x < last else -1,
                      i - width if y else -1,
                      i + width if y < last else -1):
                if k >= 0 and not seen[k] and not mask[k]:
                    seen[k] = 1
                    stack.append(k)
        comps.append((cells, max_d, touches_border))
    return comps


def _q03_square_fits(mask: bytearray, x: float, y: float,
                     h: float = _Q03_MIN_RADIUS_CELLS,
                     dist: list | None = None) -> tuple[bool, float]:
    """Can a square of radius h cells fit at (x,y)? Return fit and clearance."""
    if h == _Q03_H and x == int(x) and y == int(y):
        xi, yi = int(x), int(y)
        for points, border in _Q03_FIT_EXACT:
            ok = True
            for dx, dy in points:
                px, py = xi + dx, yi + dy
                if (not 0 <= px < _Q03_W or not 0 <= py < _Q03_W or
                        mask[py * _Q03_W + px]):
                    ok = False
                    break
            if ok:
                clearance = (min(dist[(yi + dy) * _Q03_W + xi + dx]
                                 for dx, dy in border) if dist else 0.0)
                return True, clearance
        return False, 0.0

    if h == _Q03_H:
        for points, border in _Q03_FIT_FLOAT:
            ok = True
            for aco, bsi, asi, bco in points:
                px = int(round(x + aco - bsi))
                py = int(round(y + asi + bco))
                if (not 0 <= px < _Q03_W or not 0 <= py < _Q03_W or
                        mask[py * _Q03_W + px]):
                    ok = False
                    break
            if ok:
                if dist:
                    clearance = min(
                        dist[int(round(y + asi + bco)) * _Q03_W +
                             int(round(x + aco - bsi))]
                        for aco, bsi, asi, bco in border)
                else:
                    clearance = 0.0
                return True, clearance
        return False, 0.0

    offsets = [-h + 2 * h * i / 8 for i in range(9)]
    angle = 0.0
    while angle < 90.0:
        rad = math.radians(angle)
        co, si = math.cos(rad), math.sin(rad)
        points = []
        ok = True
        for a in offsets:
            for b in offsets:
                px = int(round(x + a * co - b * si))
                py = int(round(y + a * si + b * co))
                if (not 0 <= px < _Q03_W or not 0 <= py < _Q03_W or
                        mask[py * _Q03_W + px]):
                    ok = False
                    break
                if abs(a) == h or abs(b) == h:
                    points.append(py * _Q03_W + px)
            if not ok:
                break
        if ok:
            clearance = min(dist[i] for i in points) if dist else 0.0
            return True, clearance
        angle += _Q03_ANGLE_STEP
    return False, 0.0


def _q03_best_fit_clearance(mask: bytearray, dist: list, c: dict,
                            radius: float = 5.0) -> float:
    """Best clearance of an 8x8 square near the tightest point."""
    r = int(radius * _Q03_SCALE)
    xg = int(round(c['x']))
    yg = int(round(c['y']))
    best = 0.0
    for y in range(max(0, yg - r), min(_Q03_W, yg + r + 1)):
        row = y * _Q03_W
        for x in range(max(0, xg - r), min(_Q03_W, xg + r + 1)):
            if dist[row + x] <= 2:
                continue
            fits, clearance = _q03_square_fits(mask, x, y, dist=dist)
            if fits and clearance > best:
                best = clearance
    return best


def _q03_hole_has_fit(mask: bytearray, dist: list, cells: list) -> bool:
    """Can a rotated 8x8 square fit anywhere inside an enclosed hole?"""
    for i in cells:
        if dist[i] <= 2:
            continue
        x, y = i % _Q03_W, i // _Q03_W
        fits, clearance = _q03_square_fits(mask, x, y, dist=dist)
        if fits and clearance >= 1:
            return True
    return False


def _q03_ink_components(mask: bytearray) -> tuple[list, int]:
    """Label connected ink components with 8-connectivity."""
    ids = [-1] * (_Q03_W * _Q03_W)
    seen = bytearray(_Q03_W * _Q03_W)
    count = 0
    for start in range(_Q03_W * _Q03_W):
        if not mask[start] or seen[start]:
            continue
        stack = [start]
        seen[start] = 1
        while stack:
            i = stack.pop()
            ids[i] = count
            x, y = i % _Q03_W, i // _Q03_W
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == dy == 0:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < _Q03_W and 0 <= ny < _Q03_W:
                        k = ny * _Q03_W + nx
                        if mask[k] and not seen[k]:
                            seen[k] = 1
                            stack.append(k)
        count += 1
    return ids, count


def _q03_adjacent_components(mask: bytearray, ids: list, c: dict) -> list:
    """Ink components facing the tightest point of a pocket."""
    found = []
    for dx, dy in _Q03_DIRS:
        hit = None
        for radius in (int(c['d']) + 1, int(c['d']) + 2, int(c['d']) + 3):
            px = int(round(c['x'])) + dx * radius
            py = int(round(c['y'])) + dy * radius
            if 0 <= px < _Q03_W and 0 <= py < _Q03_W and mask[py * _Q03_W + px]:
                hit = ids[py * _Q03_W + px]
                break
        if hit is not None and hit not in found:
            found.append(hit)
    return found


def _q03_finding(c: dict) -> tuple:
    return (c['d'] * 2 / _Q03_SCALE,
            (round(c['x'] / _Q03_SCALE, 1), round(c['y'] / _Q03_SCALE, 1)))


def _q03_guaranteed_cells(mask: bytearray, dist: list, stop_early: bool):
    """White cells that provably sit between ink less than 8 px apart."""
    width = _Q03_W
    min_radius = _Q03_MIN_RADIUS_CELLS

    if stop_early:
        # Usually the first few rows already contain a candidate, so probing
        # cells directly is cheaper than building the full gap map.
        for y in range(width):
            row = y * width
            for x in range(width):
                i = row + x
                if mask[i] or dist[i] > min_radius:
                    continue
                if _q03_has_short_opposite_gap(mask, x, y, dist[i]):
                    return [(x, y, dist[i])]
        return []

    short = _q03_short_gap_map(mask)
    cells = []
    for y in range(width):
        row = y * width
        for x in range(width):
            i = row + x
            if mask[i] or dist[i] > min_radius or not short[i]:
                continue
            cells.append((x, y, dist[i]))
    return cells


def _q03_stage0_candidates(mask: bytearray, dist: list) -> list:
    """Stage 0: guaranteed gate; local maxima preferred when present."""
    peaks = _q03_local_maxima(mask, dist)
    if stop := _q03_guaranteed_cells(mask, dist, stop_early=bool(peaks)):
        if peaks:
            return _q03_cluster_peaks(peaks)
        return _q03_cluster_candidates(stop)
    return []


def _q03_zone_index(mask: bytearray, dist: list) -> tuple:
    """Map every white cell to its region; mark regions with no 8x8 fit."""
    comps = _q03_white_components(mask, dist)
    owner = [-1] * (_Q03_W * _Q03_W)
    bad = set()
    for cid, (cells, max_d, touches_border) in enumerate(comps):
        for i in cells:
            owner[i] = cid
        if touches_border or len(cells) <= 20:
            continue
        if max_d <= _Q03_MIN_RADIUS_CELLS and not _q03_hole_has_fit(mask, dist, cells):
            bad.add(cid)
    return comps, owner, bad


def _q03_stage1_zones(clusters: list, comps: list, owner: list,
                      bad: set, dist: list) -> tuple:
    """Stage 1: report tight spots in enclosed zones without a fitting square."""
    findings = []
    covered = set()
    for c in clusters:
        cid = owner[c['py'] * _Q03_W + c['px']]
        if cid in bad:
            findings.append((_q03_finding(c), cid))
            covered.add(cid)
    for cid in sorted(bad - covered):
        cells, _max_d, _tb = comps[cid]
        i = max(cells, key=lambda k: dist[k])
        c = {'d': dist[i], 'x': float(i % _Q03_W), 'y': float(i // _Q03_W)}
        findings.append((_q03_finding(c), cid))
    return findings


def _q03_stage2_open(mask: bytearray, dist: list, c: dict, ink_info) -> bool:
    """Stage 2: is a contour gap a sustained channel rather than a wedge?"""
    if c['d'] < 2 * _Q03_SCALE:
        return False
    x0, x1 = min(c['xs']), max(c['xs'])
    y0, y1 = min(c['ys']), max(c['ys'])
    plateau = sum(
        1 for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)
        if not mask[y * _Q03_W + x] and dist[y * _Q03_W + x] >= c['d'] - 1
    )
    span = max(x1 - x0, y1 - y0)
    # Long narrow channels can have a small plateau but are still real gaps.
    if plateau < 8 * _Q03_SCALE:
        return False
    if plateau < 12 * _Q03_SCALE and span < 20 * _Q03_SCALE:
        return False
    # Small-span but dense pockets can still be real tight spots.
    if span < 5 * _Q03_SCALE:
        return False
    if span < 8 * _Q03_SCALE and (span >= 6 * _Q03_SCALE or plateau < 14 * _Q03_SCALE):
        return False
    if (plateau >= 40 * _Q03_SCALE and
            _q03_best_fit_clearance(mask, dist, c, 8.0) > 0):
        return False
    if (_q03_square_fits(mask, c['x'], c['y'], dist=dist)[0] or
            _q03_square_fits(mask, c['px'], c['py'], dist=dist)[0]):
        return False
    ids, sizes, total_ink = ink_info()
    adjacent = _q03_adjacent_components(mask, ids, c)
    dominant_adjacent = any(sizes[label] > 0.6 * total_ink for label in adjacent)
    if dominant_adjacent:
        # Small dense pocket with weak fit evidence can still be real even when
        # one adjacent ink component dominates the local mask.
        if not (span < 8 * _Q03_SCALE and plateau >= 14 * _Q03_SCALE and
                len(adjacent) >= 2 and _q03_best_fit_clearance(mask, dist, c, 8.0) <= 1.0):
            return False
    radii = [dist[y * _Q03_W + x] for x, y in zip(c['xs'], c['ys'])]
    if len(adjacent) == 1:
        if max(radii) - min(radii) > 1.0:
            return False
        if _q03_best_fit_clearance(mask, dist, c) > 0:
            return False
    else:
        near = _q03_best_fit_clearance(mask, dist, c)
        wide = _q03_best_fit_clearance(mask, dist, c, 8.0)
        if near >= _Q03_MIN_FIT_CLEAR or (near >= 1 and wide <= 3):
            return False
    return True


def _q03_stage3_enclosed(mask: bytearray, dist: list, c: dict,
                         cells: list, max_d: float) -> bool:
    """Stage 3: a tight spot in a fitting zone is a wedge near the peak."""
    # A one- or two-cell white pocket is a rasterization pinhole inside solid
    # ink, not a gap between lines.  Real stage-3 findings are larger zones.
    if len(cells) <= 2:
        return False
    if (_q03_square_fits(mask, c['x'], c['y'], dist=dist)[0] or
            _q03_square_fits(mask, c['px'], c['py'], dist=dist)[0]):
        return False
    if len(cells) <= 1500:
        if max_d < _Q03_MIN_RADIUS_CELLS and not _q03_hole_has_fit(mask, dist, cells):
            return True
        return False

    # Large zone: wedge vs intrusion is ambiguous from local fit radius alone.
    return False


def _q03_dedup(out):
    deduped = []
    for finding, region in sorted(out, reverse=True):
        (gap, center) = finding
        if any(region == other and
               math.hypot(center[0] - other_center[0],
                          center[1] - other_center[1]) <= _Q03_DEDUP_DIST
               for (_, other_center), other in deduped):
            continue
        deduped.append((finding, region))
    return [finding for finding, _ in deduped]

def _q03_sample_subpaths(el, step=0.75):
    """Sample stroked path/subpath polylines for geometric gap checks."""
    try:
        sw = float(el.values.get('stroke-width', 0) or 0)
    except (AttributeError, TypeError, ValueError):
        sw = 0.0
    if sw <= 0:
        return []
    if SVGPath is None:
        return []
    try:
        path = SVGPath(el)
        path.reify()
    except Exception:
        return []
    parts = []
    cur = []

    def flush():
        if len(cur) >= 2:
            parts.append((sw, cur[:]))

    for seg in path:
        name = seg.__class__.__name__
        if name == 'Move':
            flush()
            try:
                cur = [(seg.end.x, seg.end.y)]
            except Exception:
                cur = []
        elif name == 'Close':
            try:
                cur.append((seg.end.x, seg.end.y))
            except Exception:
                pass
            if cur:
                try:
                    cur.append((seg.start.x, seg.start.y))
                except Exception:
                    pass
            flush()
            cur = []
        else:
            try:
                length = seg.length(error=1e-2)
            except Exception:
                length = 0.0
            n = max(3, int((length or 0.0) / step))
            for i in range(1, n + 1):
                try:
                    pt = seg.point(i / n)
                    cur.append((pt.x, pt.y))
                except Exception:
                    pass
    flush()
    return parts


def _q03_point_in_polygon(px: float, py: float, pts: list) -> bool:
    """Ray casting for a sampled SVG subpath polygon."""
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > py) != (yj > py)) and (
                px < (xj - xi) * (py - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _q03_closed_chord_has_fit(svg, mask: bytearray, dist: list,
                              center: tuple) -> bool:
    """True when a tight spot is a chord of a closed figure with an 8x8 fit.

    Clean icons often split a closed polygon with an internal chord; the raster
    gap near the chord endpoint is inside a large face where an 8x8 square fits.
    Require a sustained chord right at the pocket so isolated crossings are not
    suppressed.
    """
    endpoint_tol = 2.5
    near_window = 14.0
    min_near = 30
    fit_step = 4
    min_fit_samples = 8
    local_fit_radius = 20.0

    parts = []
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.75):
            if len(pts) < 2:
                continue
            arc = [0.0]
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                arc.append(arc[-1] + math.hypot(x1 - x0, y1 - y0))
            closed = math.hypot(pts[0][0] - pts[-1][0],
                                pts[0][1] - pts[-1][1]) < 2.0
            parts.append((sw, pts, arc, closed))
    if not parts:
        return False

    cx, cy = center

    def point_to_polyline(p, poly):
        return min(math.hypot(p[0] - x, p[1] - y) for x, y in poly)

    def face_fit_count(poly):
        minx = min(p[0] for p in poly)
        maxx = max(p[0] for p in poly)
        miny = min(p[1] for p in poly)
        maxy = max(p[1] for p in poly)
        count = 0
        local = 0
        for y in range(int(miny) + fit_step, int(maxy) - fit_step + 1, fit_step):
            for x in range(int(minx) + fit_step, int(maxx) - fit_step + 1, fit_step):
                if not _q03_point_in_polygon(x, y, poly):
                    continue
                gx = int(round(x * _Q03_SCALE))
                gy = int(round(y * _Q03_SCALE))
                if 0 <= gx < _Q03_W and 0 <= gy < _Q03_W:
                    if dist[gy * _Q03_W + gx] >= _Q03_MIN_RADIUS_CELLS:
                        count += 1
                        if abs(x - cx) <= local_fit_radius and abs(y - cy) <= local_fit_radius:
                            local += 1
        # The wide pass must be near the reported endpoint; a fit far away in the
        # same face is not evidence that this local chord endpoint is safe.
        return count if local > 0 else 0

    for sw_l, pts_l, arc_l, closed_l in parts:
        if closed_l:
            continue
        near_count = sum(1 for x, y in pts_l
                         if abs(x - cx) < near_window and abs(y - cy) < near_window)
        if near_count < min_near:
            continue
        for sw_c, pts_c, arc_c, closed_c in parts:
            if not closed_c:
                continue
            tol = (sw_l + sw_c) / 2.0 + endpoint_tol
            if (point_to_polyline(pts_l[0], pts_c) > tol or
                    point_to_polyline(pts_l[-1], pts_c) > tol):
                continue
            i0 = min(range(len(pts_c)),
                     key=lambda k: math.hypot(pts_c[k][0] - pts_l[0][0],
                                              pts_c[k][1] - pts_l[0][1]))
            i1 = min(range(len(pts_c)),
                     key=lambda k: math.hypot(pts_c[k][0] - pts_l[-1][0],
                                              pts_c[k][1] - pts_l[-1][1]))
            if i0 > i1:
                i0, i1 = i1, i0
            if i1 <= i0:
                continue
            face_a = pts_c[i0:i1 + 1] + list(reversed(pts_l))
            face_b = pts_c[i1:] + pts_c[:i0 + 1] + list(reversed(pts_l))
            if _q03_point_in_polygon(cx, cy, face_a):
                return face_fit_count(face_a) >= min_fit_samples
            if _q03_point_in_polygon(cx, cy, face_b):
                return face_fit_count(face_b) >= min_fit_samples
    return False


def _q03_geom_clearance(svg, center, window=12.0):
    """Min geometric ink gap between different sampled stroke parts near center.

    Returns (gap_px, part_count, tight_pairs). Only considers points within a
    square window around the reported raster pocket. A large gap means the raster
    finding is a sampling/rounding artifact (common on tight curves/ellipses).
    tight_pairs counts near-minimum pairs (within 0.3 px of best) as evidence of a
    long parallel run vs a single local pinch.
    """
    cx, cy = center
    parts = []
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.5):
            near = [p for p in pts if abs(p[0] - cx) < window and abs(p[1] - cy) < window]
            if len(near) >= 2:
                parts.append((sw, near))
    best = math.inf
    for i, (swa, a) in enumerate(parts):
        for swb, b in parts[i + 1:]:
            for ax, ay in a:
                for bx, by in b:
                    d = math.hypot(ax - bx, ay - by) - swa / 2 - swb / 2
                    if d < best:
                        best = d
    tight_pairs = 0
    if math.isfinite(best):
        limit = best + 0.3
        for i, (swa, a) in enumerate(parts):
            for swb, b in parts[i + 1:]:
                for ax, ay in a:
                    for bx, by in b:
                        d = math.hypot(ax - bx, ay - by) - swa / 2 - swb / 2
                        if d <= limit:
                            tight_pairs += 1
    return best, len(parts), tight_pairs



def _q03_corridor_opens_to_fit(mask: bytearray, dist: list, owner: list,
                               cid: int, center, max_steps: int = 40,
                               min_fit: float = 2.0,
                               require_two_sided: bool = False) -> bool:
    """True when the same-component white corridor from center reaches a real 8x8 fit.

    Local probe only: starts at the reported point and walks the connected
    same-component corridor, preferring higher distance-to-ink cells (opening
    direction). Bounded by max_steps; this is NOT a global "wide pass exists
    somewhere in the zone" check.

    When require_two_sided is True, the narrow part of the path must stay
    constrained by ink on both sides (same channel), preventing escapes into a
    different wide part of the same component.
    """
    w = _Q03_W
    sx = int(round(center[0] * _Q03_SCALE))
    sy = int(round(center[1] * _Q03_SCALE))
    if not (0 <= sx < w and 0 <= sy < w):
        return False
    if cid >= 0 and owner[sy * w + sx] != cid:
        return False
    if mask[sy * w + sx]:
        found = None
        for rad in range(1, 8):
            for dy in range(-rad, rad + 1):
                for dx in range(-rad, rad + 1):
                    if abs(dx) != rad and abs(dy) != rad:
                        continue
                    xx, yy = sx + dx, sy + dy
                    if not (0 <= xx < w and 0 <= yy < w):
                        continue
                    if mask[yy * w + xx]:
                        continue
                    if cid >= 0 and owner[yy * w + xx] != cid:
                        continue
                    d = dist[yy * w + xx]
                    if found is None or d > found[0]:
                        found = (d, xx, yy)
            if found:
                break
        if not found:
            return False
        _, sx, sy = found

    away = None
    if require_two_sided:
        dirs = []
        for ang in range(0, 360, 10):
            rad = math.radians(ang)
            dxr, dyr = math.cos(rad), math.sin(rad)
            hit_d = 20
            for step in range(1, 21):
                xi = int(round(sx + dxr * step))
                yi = int(round(sy + dyr * step))
                if not (0 <= xi < w and 0 <= yi < w):
                    hit_d = step
                    break
                if mask[yi * w + xi]:
                    hit_d = step
                    break
            dirs.append((hit_d, ang))
        dirs.sort()
        a1 = dirs[0][1]
        a2 = None
        for hit_d, ang in dirs[1:]:
            diff = min((ang - a1) % 360, (a1 - ang) % 360)
            if diff > 120:
                a2 = ang
                break
        if a2 is None:
            a2 = dirs[1][1]
        v1 = (math.cos(math.radians(a1)), math.sin(math.radians(a1)))
        v2 = (math.cos(math.radians(a2)), math.sin(math.radians(a2)))
        av = (-(v1[0] + v2[0]), -(v1[1] + v2[1]))
        an = math.hypot(*av)
        if an == 0:
            av = (-v1[1], v1[0])
            an = 1.0
        away = (av[0] / an, av[1] / an)

    seen = {(sx, sy)}
    q = [(-dist[sy * w + sx], 0, sx, sy)]
    parent = {(sx, sy): None}
    while q:
        nd, steps, x, y = heapq.heappop(q)
        d = -nd
        if d >= _Q03_MIN_RADIUS_CELLS:
            c = {'x': float(x), 'y': float(y), 'xs': [x], 'ys': [y],
                 'd': float(d), 'px': x, 'py': y}
            if _q03_best_fit_clearance(mask, dist, c, 8.0) >= min_fit:
                if not require_two_sided:
                    return True
                path = []
                cur = (x, y)
                while cur is not None:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()
                ok = True
                for i, (px, py) in enumerate(path):
                    dd = dist[py * w + px]
                    if dd >= _Q03_MIN_RADIUS_CELLS:
                        break
                    if i == 0:
                        tvx, tvy = away
                    else:
                        tvx = px - path[i - 1][0]
                        tvy = py - path[i - 1][1]
                        tn = math.hypot(tvx, tvy)
                        if tn == 0:
                            continue
                        tvx, tvy = tvx / tn, tvy / tn
                    perp = (-tvy, tvx)
                    side_ds = []
                    for sgn in (1, -1):
                        ang = math.degrees(math.atan2(perp[1] * sgn, perp[0] * sgn))
                        rad = math.radians(ang)
                        dxr, dyr = math.cos(rad), math.sin(rad)
                        hit_d = 20
                        hit = False
                        for step_r in range(1, 21):
                            xi = int(round(px + dxr * step_r))
                            yi = int(round(py + dyr * step_r))
                            if not (0 <= xi < w and 0 <= yi < w):
                                hit_d = step_r
                                hit = False
                                break
                            if mask[yi * w + xi]:
                                hit_d = step_r
                                hit = True
                                break
                        side_ds.append((hit_d, hit))
                    limit = max(14, dd + 8)
                    d1, h1 = side_ds[0]
                    d2, h2 = side_ds[1]
                    if (not h1 or d1 > limit) or (not h2 or d2 > limit):
                        ok = False
                        break
                if ok:
                    return True
                # The nearest/first fit path wasn't the same two-sided channel.
                # Don't keep searching alternate escapes from the same point.
                return False
        if steps >= max_steps:
            continue
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (1, -1), (-1, 1), (-1, -1)):
            nx, ny = x + dx, y + dy
            if (nx, ny) in seen:
                continue
            if not (0 <= nx < w and 0 <= ny < w):
                continue
            if mask[ny * w + nx]:
                continue
            if cid >= 0 and owner[ny * w + nx] != cid:
                continue
            seen.add((nx, ny))
            parent[(nx, ny)] = (x, y)
            nd2 = dist[ny * w + nx]
            heapq.heappush(q, (-nd2, steps + 1, nx, ny))
    return False

def _q03_apex_divergence_has_fit(svg, mask: bytearray, dist: list,
                                   center) -> bool:
    """True if a near-touching contour pair opens into a sustained wide gap.

    The reported pocket is then the origin of diverging lines: the closest
    samples touch/overlap, but walking away along both tangents quickly reaches
    a long corridor where an 8x8 square really fits. Requires the corridor to
    stay open (>=8 px for >=16 px of arc) and a real placement near it, so a
    lone locally wide spot or a deep overlap is not enough.
    """
    cx, cy = center
    parts = []
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.5):
            near = [i for i, p in enumerate(pts)
                    if abs(p[0] - cx) < 12.0 and abs(p[1] - cy) < 12.0]
            if len(near) < 2:
                continue
            s = [0.0]
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                s.append(s[-1] + math.hypot(x1 - x0, y1 - y0))
            parts.append((sw, pts, s, near))
    if len(parts) < 2:
        return False
    best = None
    for ai, (swa, _pa, _sa, ia) in enumerate(parts):
        for bi in range(ai + 1, len(parts)):
            swb, pb, _sb, ib = parts[bi]
            for i in ia:
                for j in ib:
                    ax, ay = _pa[i]
                    bx, by = pb[j]
                    d = math.hypot(ax - bx, ay - by) - (swa + swb) / 2
                    if best is None or d < best[0]:
                        best = (d, ai, bi, i, j)
    if best is None:
        return False
    min_clear, ai, bi, i, j = best
    # A true apex is tangential/slightly overlapping. Deep overlaps are a
    # different artifact and are handled by the existing overlap logic.
    if not -3.0 <= min_clear <= 0.5:
        return False
    swa, pa, sa, _ = parts[ai]
    swb, pb, sb, _ = parts[bi]
    ax, ay = pa[i]
    bx, by = pb[j]

    def _tangent(pts, idx):
        i0 = max(0, idx - 1)
        i1 = min(len(pts) - 1, idx + 1)
        dx = pts[i1][0] - pts[i0][0]
        dy = pts[i1][1] - pts[i0][1]
        l = math.hypot(dx, dy) or 1.0
        return dx / l, dy / l

    ta = _tangent(pa, i)
    tb = _tangent(pb, j)
    signa = 1 if ta[0] * (ax - bx) + ta[1] * (ay - by) >= 0 else -1
    signb = 1 if tb[0] * (bx - ax) + tb[1] * (by - ay) >= 0 else -1

    def _point_at(pts, s, idx, t, sign):
        target = s[idx] + sign * t
        if target < 0 or target > s[-1]:
            return None
        lo, hi = 0, len(s) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if s[mid] <= target:
                lo = mid
            else:
                hi = mid
        if s[hi] - s[lo] <= 0:
            return pts[lo]
        f = (target - s[lo]) / (s[hi] - s[lo])
        return (pts[lo][0] + (pts[hi][0] - pts[lo][0]) * f,
                pts[lo][1] + (pts[hi][1] - pts[lo][1]) * f)

    run = []
    best_run = []
    t = 2.0
    while t <= 48.0:
        a = _point_at(pa, sa, i, t, signa)
        b = _point_at(pb, sb, j, t, signb)
        if a is None or b is None:
            if len(run) > len(best_run):
                best_run = run
            run = []
        else:
            clear = math.hypot(a[0] - b[0], a[1] - b[1]) - (swa + swb) / 2
            if clear >= 8.0:
                run.append((clear, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
            elif run:
                if len(run) > len(best_run):
                    best_run = run
                run = []
        t += 2.0
    if len(run) > len(best_run):
        best_run = run
    if not best_run:
        return False
    peak = max(best_run, key=lambda p: p[0])
    # 8 samples * 2 px = 16 px of sustained opening; allow a slightly shorter
    # run when it clearly opens wide and reaches path end (apex/divergence).
    strong_open = len(best_run) >= 5 and peak[0] >= 10.0
    if len(best_run) < 8 and not strong_open:
        return False
    fit_need = 4.0 if strong_open else 8.0
    probe_pts = [(peak[1], peak[2]), (best_run[0][1], best_run[0][2])]
    mid = best_run[len(best_run) // 2]
    probe_pts.append((mid[1], mid[2]))
    for x, y in probe_pts:
        c = {'x': x * _Q03_SCALE, 'y': y * _Q03_SCALE,
             'xs': [int(round(x * _Q03_SCALE))],
             'ys': [int(round(y * _Q03_SCALE))],
             'd': 8.0, 'px': int(round(x * _Q03_SCALE)),
             'py': int(round(y * _Q03_SCALE))}
        if _q03_best_fit_clearance(mask, dist, c, 8.0) >= fit_need:
            return True
    return False


def _q03_stage5_geom(svg, mask, clusters):
    """Stage 5: sustained geometric near-gap confirmed by a white corridor.

    Catches tight stroke runs inside large white zones that have an 8x8 fit
    elsewhere (so stages 1-3 skip them) and self-gaps within one subpath
    (which _q03_geom_clearance does not compare). Confirmation is a straight
    white corridor between close sample points, which rejects junctions/corners.
    """
    parts = []
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.75):
            if len(pts) < 2:
                continue
            s = [0.0]
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                s.append(s[-1] + math.hypot(x1 - x0, y1 - y0))
            parts.append((sw, pts, s))
    if not parts:
        return []

    def white_between(a, b, wa, wb):
        length = math.hypot(a[0] - b[0], a[1] - b[1])
        if length <= 0:
            return False
        t0 = (wa / 2) / length
        t1 = 1.0 - (wb / 2) / length
        if t1 <= t0:
            return False
        for k in range(1, 5):
            t = t0 + (t1 - t0) * k / 5.0
            x = int(round((a[0] + (b[0] - a[0]) * t) * _Q03_SCALE))
            y = int(round((a[1] + (b[1] - a[1]) * t) * _Q03_SCALE))
            if not (0 <= x < _Q03_W and 0 <= y < _Q03_W):
                return False
            if mask[y * _Q03_W + x]:
                return False
        return True

    window = 14.0
    arc_sep = 16.0
    found = []
    for c in clusters:
        cx = c['x'] / _Q03_SCALE
        cy = c['y'] / _Q03_SCALE
        near = []
        for pi, (sw, pts, s) in enumerate(parts):
            idx = [i for i, p in enumerate(pts)
                   if abs(p[0] - cx) < window and abs(p[1] - cy) < window]
            if len(idx) >= 2:
                near.append((pi, sw, pts, s, idx))
        if not near:
            continue
        hits = []
        for a_i in range(len(near)):
            pi, swa, pa, sa, ia = near[a_i]
            for b_i in range(a_i, len(near)):
                pj, swb, pb, sb, ib = near[b_i]
                same = pi == pj
                for i in ia:
                    ax, ay = pa[i]
                    for j in ib:
                        if same and j <= i:
                            continue
                        arc_dist = abs(sa[i] - sa[j]) if same else 0.0
                        if same and arc_dist < arc_sep:
                            continue
                        bx, by = pb[j]
                        distp = math.hypot(ax - bx, ay - by)
                        d = distp - swa / 2 - swb / 2
                        if d < 0.2 or d >= _Q03_MIN_CLEAR - 0.02:
                            continue
                        if not white_between((ax, ay), (bx, by), swa, swb):
                            continue
                        hits.append((d, (ax + bx) / 2, (ay + by) / 2,
                                     pi, pj, i, j, arc_dist))
        if len(hits) < 8:
            continue
        groups = []
        for h in sorted(hits):
            for g in groups:
                if math.hypot(h[1] - g['x'], h[2] - g['y']) <= 6.0:
                    g['hits'].append(h)
                    g['n'] += 1
                    if h[0] < g['d']:
                        g['d'] = h[0]
                        g['x'] = h[1]
                        g['y'] = h[2]
                        g['best'] = h
                    break
            else:
                groups.append({'x': h[1], 'y': h[2], 'd': h[0], 'n': 1,
                               'hits': [h], 'best': h})
        for g in groups:
            if g['n'] < 8:
                continue
            # Reject false positives. A real "two lines too close" gap is a
            # white corridor between two stroke walls facing each other.
            geom_gap, part_count, _tight_pairs = _q03_geom_clearance(svg, (g['x'], g['y']))
            # (1) Crossing/overlap: geometric gap is strongly negative.
            if geom_gap < -2.0:
                continue
            # For a same-subpath group, require the evidence to be sustained
            # (a real narrow channel) rather than a few incidental corner hits.
            best_h = g['best']
            if best_h[3] == best_h[4] and g['n'] < 30:
                continue
            h = g['best']
            pi, pj, i, j, arc_dist = h[3], h[4], h[5], h[6], h[7]
            _, _, pa, _, _ = next(x for x in near if x[0] == pi)
            _, _, pb, _, _ = next(x for x in near if x[0] == pj)

            def _tan(pts, idx):
                i0 = max(0, idx - 1)
                i1 = min(len(pts) - 1, idx + 1)
                dx = pts[i1][0] - pts[i0][0]
                dy = pts[i1][1] - pts[i0][1]
                l = math.hypot(dx, dy) or 1.0
                return dx / l, dy / l

            ta = _tan(pa, i)
            tb = _tan(pb, j)
            ax, ay = pa[i]
            bx, by = pb[j]
            abx, aby = bx - ax, by - ay
            abl = math.hypot(abx, aby) or 1.0
            abx, aby = abx / abl, aby / abl
            # normal ( -ty, tx ); positive dot means chord goes along normal
            da = abx * (-ta[1]) + aby * ta[0]
            db = -abx * (-tb[1]) - aby * tb[0]

            # (2) Not facing walls: a real narrow gap has the chord aligned
            # with local stroke normals on both sides. Reject incidental
            # corner/crossing chords.
            dot = ta[0] * tb[0] + ta[1] * tb[1]
            if abs(da) < 0.5 or abs(db) < 0.5:
                continue
            facing = (da >= 0.5 and db >= 0.5)
            if dot > -0.55:
                # Same-direction / non-opposing walls.
                # Allow only clear cross-subpath parallel-stroke evidence.
                if pi == pj:
                    continue
                if dot < 0.75 or g['n'] < 30:
                    continue
                # Need a clear geometric gap; reject overlaps/incidental proximity.
                if geom_gap < 5.0 or geom_gap >= _Q03_MIN_CLEAR - 0.02:
                    continue
            else:
                # Opposing tangents but chord not on the facing-wall side => corner.
                if not facing:
                    continue

            # (3) Same-subpath corner chord: close along the path (a concave
            # corner/pocket), not a long fold-back channel. Also treat as a
            # corner when the two points are near the opposite ends of the same
            # closed contour (a seam/chord across the join), not a mid-contour
            # fold-back.
            if pi == pj:
                # need total arc length for the part
                total_arc = None
                for pidx, _swp, _pp, sp, _idxs in near:
                    if pidx == pi:
                        total_arc = sp[-1]
                        break
                if total_arc is None:
                    total_arc = arc_dist + 1.0
                seam_dist = total_arc - arc_dist
                # Real fold-back channel: both ways around the contour are long
                # enough (not a local corner and not a seam across the join).
                if arc_dist < 120.0 or seam_dist < 40.0:
                    continue
                if min(arc_dist, seam_dist) < 130.0 and g['n'] < 40:
                    continue

            # (4) Corridor must be centered between walls, not hugging one side.
            # A real gap has white space on both sides of the chord midpoint;
            # a wall-hugging false positive has one side almost immediately ink.
            # Same-subpath fold-backs can still be asymmetric at a wide end, so
            # use a softer threshold there.
            mx, my = (ax + bx) / 2, (ay + by) / 2
            pxp, pyp = -aby, abx  # perpendicular to chord (unit)

            def _march(sx, sy, dx, dy):
                for step in range(1, 120):
                    x = int(round((sx + dx * step * 0.5) * _Q03_SCALE))
                    y = int(round((sy + dy * step * 0.5) * _Q03_SCALE))
                    if not (0 <= x < _Q03_W and 0 <= y < _Q03_W):
                        return step * 0.5
                    if mask[y * _Q03_W + x]:
                        return step * 0.5
                return 60.0

            side_a = _march(mx, my, pxp, pyp)
            side_b = _march(mx, my, -pxp, -pyp)
            min_side = min(side_a, side_b)
            if pi == pj:
                if min_side <= 6.0:
                    continue
            else:
                if min_side <= 2.0:
                    continue

            found.append((round(g['d'], 1),
                          (round(g['x'], 1), round(g['y'], 1))))
    out = []
    for gap, center in sorted(found):
        if any(math.hypot(center[0] - oc[0], center[1] - oc[1]) <= _Q03_DEDUP_DIST
               for _, oc in out):
            continue
        out.append((gap, center))
    return out


def _q03_analyze(svg, mask: Optional[bytearray] = None,
                 dist: Optional[list] = None,
                 clusters: Optional[list] = None,
                 badge_boxes: Optional[list] = None) -> list:
    """Return Q03 pockets as (gap_px, (x_px, y_px)); all stages are active."""
    if mask is None:
        mask = _q02_rasterize(svg)
    if dist is None:
        dist = _q03_chebyshev_to_ink(mask)

    ids_cache = None

    def ink_ids():
        nonlocal ids_cache
        if ids_cache is None:
            ids_cache = _q03_ink_components(mask)
        return ids_cache

    if clusters is None:
        clusters = [c for c in _q03_stage0_candidates(mask, dist)
                    if c['d'] < _Q03_MIN_RADIUS_CELLS]

    if clusters:
        comps, owner, bad = _q03_zone_index(mask, dist)
        ink_cache = None

        def ink_info():
            nonlocal ink_cache
            if ink_cache is None:
                ids, count = ink_ids()
                sizes = [0] * count
                for label in ids:
                    if label >= 0:
                        sizes[label] += 1
                ink_cache = (ids, sizes, sum(sizes))
            return ink_cache

        if 1 in _Q03_ENABLED_STAGES:
            out = _q03_stage1_zones(clusters, comps, owner, bad, dist)
            if out:
                if badge_boxes:
                    out = [(f, cid) for (f, cid) in out
                           if not _q03_point_in_boxes(f[1], badge_boxes, pad=0.0)]
                if out:
                    return _q03_dedup(out)
                # Badge bad-zones masked all stage1 findings; continue to
                # later stages so real non-badge pockets can still be found.

        stage2_out = []
        for c in clusters:
            cid = owner[c['py'] * _Q03_W + c['px']]
            if cid < 0 or cid in bad:
                continue
            cells, max_d, touches_border = comps[cid]
            if touches_border:
                if 2 in _Q03_ENABLED_STAGES and _q03_stage2_open(mask, dist, c, ink_info):
                    finding = _q03_finding(c)
                    gap, center = finding
                    geom_gap, part_count, tight_pairs = _q03_geom_clearance(svg, center)
                    suppressible = (part_count >= 2 and math.isfinite(geom_gap) and
                                    geom_gap >= _Q03_MIN_CLEAR - 0.02 and tight_pairs >= 8)
                    if suppressible:
                        stage2_out.append((finding, cid))
                        continue
                    return _q03_dedup([(finding, cid)])
            elif (3 in _Q03_ENABLED_STAGES and
                  _q03_stage3_enclosed(mask, dist, c, cells, max_d)):
                return _q03_dedup([(_q03_finding(c), cid)])
        if stage2_out:
            return _q03_dedup(stage2_out)

        # Stage 3b: medium enclosed zone with a no-fit pocket but with 8x8
        # clearance elsewhere in the same zone.  Keep only a sustained plateau
        # (not a pinched corner) with some geometric evidence.
        if 3 in _Q03_ENABLED_STAGES:
            out3b = []
            for c in clusters:
                cid = owner[c['py'] * _Q03_W + c['px']]
                if cid < 0 or cid in bad:
                    continue
                cells, max_d, touches_border = comps[cid]
                if touches_border or len(cells) <= 2 or len(cells) > 1500:
                    continue
                # Stage 1/3 already handled whole-zone no-fit.
                if max_d < _Q03_MIN_RADIUS_CELLS and not _q03_hole_has_fit(mask, dist, cells):
                    continue
                if (_q03_square_fits(mask, c['x'], c['y'], dist=dist)[0] or
                        _q03_square_fits(mask, c['px'], c['py'], dist=dist)[0]):
                    continue
                if _q03_best_fit_clearance(mask, dist, c, 8.0) >= 2.0:
                    continue
                x0, x1 = min(c['xs']), max(c['xs'])
                y0, y1 = min(c['ys']), max(c['ys'])
                plateau = sum(
                    1 for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)
                    if not mask[y * _Q03_W + x] and dist[y * _Q03_W + x] >= c['d'] - 1
                )
                span = max(x1 - x0, y1 - y0)
                if plateau < 60 or span < 16:
                    continue
                finding = _q03_finding(c)
                gap, center = finding
                geom_gap, part_count, tight_pairs = _q03_geom_clearance(svg, center)
                if part_count < 2 or geom_gap < -2.0:
                    continue
                # Small overlap/tangent artifact with no sustained parallel run:
                # don't let it block stage5/large-zone fallback; rule-level overlap
                # suppression would otherwise hide a better pocket (e.g. iitc).
                # Use < -0.5 (real overlap) rather than < 0.0 to avoid changing
                # borderline tangent cases (e.g. argovpn) that old stage3b->rule
                # suppression already handled as NONE.
                if geom_gap < -0.5 and tight_pairs < 8:
                    continue
                # If the wide end of the same zone is a clean divergence apex,
                # prefer suppression over this medium-zone fallback.
                if _q03_apex_divergence_has_fit(svg, mask, dist, center):
                    continue
                out3b.append((finding, cid))
            if out3b:
                return _q03_dedup(out3b)

        if 5 in _Q03_ENABLED_STAGES:
            out = _q03_stage5_geom(svg, mask, clusters)
            if out:
                filtered = []
                for gap, center in out:
                    if _q03_apex_divergence_has_fit(svg, mask, dist, center):
                        continue
                    filtered.append((gap, center))
                if filtered:
                    return filtered
                # all stage5 pockets were apex-divergence artifacts; continue
                # to large-zone fallback so a real missed pocket can be reported.
            # Fallback for large enclosed zones: stage 3 skips ambiguous big zones,
            # but a sustained no-fit channel near the raster peak is still a real
            # tight gap (e.g. self-fold necks where stroke sampling misses the wall).
            out = []
            for c in clusters:
                cid = owner[c['py'] * _Q03_W + c['px']]
                if cid < 0 or cid in bad:
                    continue
                cells, max_d, touches_border = comps[cid]
                if touches_border:
                    continue
                if len(cells) <= 1500:
                    continue
                if (_q03_square_fits(mask, c['x'], c['y'], dist=dist)[0] or
                        _q03_square_fits(mask, c['px'], c['py'], dist=dist)[0]):
                    continue
                x0, x1 = min(c['xs']), max(c['xs'])
                y0, y1 = min(c['ys']), max(c['ys'])
                plateau = sum(
                    1 for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)
                    if not mask[y * _Q03_W + x] and dist[y * _Q03_W + x] >= c['d'] - 1
                )
                span = max(x1 - x0, y1 - y0)
                _self_contour_neck = False
                if plateau < 10 * _Q03_SCALE or span < 8 * _Q03_SCALE:
                    # mixplorer_beta-like: enclosed self-contour waist/neck (one
                    # continuous figure) where the whole zone has 8x8 fit elsewhere
                    # but the point is a real narrow waist. Strict local evidence.
                    if (not touches_border and max_d <= 14.0 and
                            200 <= len(cells) <= 8000 and
                            10 <= plateau <= 60 and 12 <= span <= 40):
                        _bf8_neck = _q03_best_fit_clearance(mask, dist, c, 8.0)
                        _gap_neck, _center_neck = _q03_finding(c)
                        _geom_neck, _pc_neck, _tp_neck = _q03_geom_clearance(svg, _center_neck)
                        _self_contour_neck = (
                            _bf8_neck <= 1.0 and _gap_neck <= 7.0 and _pc_neck < 2
                        )
                        if _self_contour_neck:
                            bf16 = _bf8_neck
                            finding = (_gap_neck, _center_neck)
                            gap, center = finding
                            geom_gap, part_count, _tight_pairs = _geom_neck, _pc_neck, _tp_neck
                        else:
                            continue
                    else:
                        continue
                else:
                    bf16 = _q03_best_fit_clearance(mask, dist, c, 8.0)
                # Allow a borderline near-miss (bf16==1) only with strong
                # geometric evidence of a real two-wall corridor (thunderbird-like).
                if bf16 > 1.0:
                    continue
                if not _self_contour_neck:
                    finding = _q03_finding(c)
                    gap, center = finding
                    geom_gap, part_count, _tight_pairs = _q03_geom_clearance(svg, center)
                axis_like = False
                if bf16 > 0 and not _self_contour_neck:
                    strong_near_miss = (part_count >= 2 and _tight_pairs >= 20 and plateau >= 40 and
                                        math.isfinite(geom_gap) and 6.5 <= geom_gap < 8.2)
                    axis_like = (part_count >= 2 and _tight_pairs >= 8 and
                                 10 * _Q03_SCALE <= plateau < 12 * _Q03_SCALE and
                                 math.isfinite(geom_gap) and 1.5 <= geom_gap < 7.0 and
                                 bf16 == 1.0)
                    if not strong_near_miss and not axis_like:
                        continue
                    # fall through to existing checks/reporting below
                # Geometric sanity check: avoid raster-only artifacts where
                # there is no real tight gap between two distinct stroke parts
                # (single-part self-pocket/corner) or where geometry shows an
                # overlap/crossing rather than a narrow channel.
                if part_count < 2 or geom_gap < -2.0:
                    # Narrow exception: enclosed self-contour waist/neck (e.g. a
                    # stylized hourglass X) where raster shows a real tight pocket
                    # but geometry sampling sees one continuous subpath. Keep the
                    # evidence strict; Case 1 will decide FAIL/REVIEW/NONE.
                    _sc_neck = _self_contour_neck or (
                        part_count < 2 and
                        not touches_border and
                        max_d <= 14.0 and
                        200 <= len(cells) <= 8000 and
                        10 <= plateau <= 60 and
                        12 <= span <= 40 and
                        _q03_best_fit_clearance(mask, dist, c, 8.0) <= 1.0 and
                        gap <= 7.0
                    )
                    if not _sc_neck:
                        continue
                # Also require facing-wall evidence: the closest cross-part pair
                # near the pocket should have roughly opposite tangents and the
                # chord aligned with local stroke normals (not same-direction or
                # incidental corner proximity).
                cx, cy = center
                parts = []
                for el in svg.elements():
                    for sw, pts in _q03_sample_subpaths(el, 0.75):
                        near = [(i, p) for i, p in enumerate(pts)
                                if abs(p[0] - cx) < 12.0 and abs(p[1] - cy) < 12.0]
                        if len(near) >= 2:
                            parts.append((sw, pts, near))
                best_pair = None
                for a_i, (swa, pa, na) in enumerate(parts):
                    for b_i in range(a_i + 1, len(parts)):
                        swb, pb, nb = parts[b_i]
                        for ia, (ax, ay) in na:
                            for ib, (bx, by) in nb:
                                d = math.hypot(ax - bx, ay - by) - swa / 2 - swb / 2
                                if best_pair is None or d < best_pair[0]:
                                    best_pair = (d, pa, ia, pb, ib)
                if best_pair is not None:
                    _d, pa, ia, pb, ib = best_pair
                    def _tan2(pts, idx):
                        i0 = max(0, idx - 1)
                        i1 = min(len(pts) - 1, idx + 1)
                        dx = pts[i1][0] - pts[i0][0]
                        dy = pts[i1][1] - pts[i0][1]
                        l = math.hypot(dx, dy) or 1.0
                        return dx / l, dy / l
                    ta = _tan2(pa, ia)
                    tb = _tan2(pb, ib)
                    ax, ay = pa[ia]
                    bx, by = pb[ib]
                    abx, aby = bx - ax, by - ay
                    abl = math.hypot(abx, aby) or 1.0
                    abx, aby = abx / abl, aby / abl
                    da = abx * (-ta[1]) + aby * ta[0]
                    db = -abx * (-tb[1]) - aby * tb[0]
                    dot = ta[0] * tb[0] + ta[1] * tb[1]
                    facing = da >= 0.5 and db >= 0.5
                    opposite = dot <= -0.55 and facing
                    # Same-direction parallel strokes: real dense corridor
                    # (iitc/thunderbird-like). Corridor-between => normals point
                    # across the gap (opposite signs) rather than same-side.
                    corridor_between = abs(da) >= 0.5 and abs(db) >= 0.5 and (da * db < 0)
                    parallel_run = (dot >= 0.85 and corridor_between and _tight_pairs >= 20 and
                                    math.isfinite(geom_gap) and 6.5 <= geom_gap < 8.2 and
                                    plateau >= 40)
                    if not (opposite or parallel_run):
                        if not (axis_like and best_pair is not None and
                                _d >= 1.5 and _d <= 6.0):
                            continue
                out.append((finding, cid))
            if out:
                return _q03_dedup(out)

    if 4 in _Q03_ENABLED_STAGES:
        ids, _count = ink_ids()
        sliver_cells = _q03_sliver_cells(mask, dist, ids)
        slivers = [c for c in _q03_cluster_candidates(sliver_cells)
                   if len(c['xs']) >= _Q03_SLIVER_MIN_CELLS]
        if slivers:
            slivers.sort(key=lambda c: (len(c['xs']), c['x'], c['y']),
                         reverse=True)
            return [_q03_finding(c) for c in slivers]
    return []


def _q03_point_in_boxes(center, boxes, pad=8.0):
    x, y = center
    for x0, y0, x1, y1 in boxes:
        if x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad:
            return True
    return False


def _q03_endpoint_pockets(svg, existing_centers=()) -> list:
    """Detect tight near-parallel gaps between stroked subpath endpoints.

    Raster stage0 can miss short parallel endpoints whose white pocket is
    too small to form a cluster. Confirm both the measured 12 px and 20 px
    geometry before reporting a candidate.
    """
    ends = []
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.5):
            if len(pts) < 4 or sw <= 0:
                continue
            n = len(pts)
            for idx in (0, n - 1):
                i0 = max(0, idx - 1)
                i1 = min(n - 1, idx + 1)
                dx, dy = pts[i1][0] - pts[i0][0], pts[i1][1] - pts[i0][1]
                length = math.hypot(dx, dy) or 1.0
                ends.append((pts[idx][0], pts[idx][1], sw,
                             dx / length, dy / length, id(pts)))
    grid = {}
    for idx, e in enumerate(ends):
        grid.setdefault((int(e[0] // 16), int(e[1] // 16)), []).append(idx)
    cands = []
    seen = [tuple(c) for c in existing_centers]
    for i, e in enumerate(ends):
        ax, ay, swa, tax, tay, ida = e
        gx, gy = int(ax // 16), int(ay // 16)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for j in grid.get((gx + dx, gy + dy), ()):
                    if j <= i:
                        continue
                    f = ends[j]
                    bx, by, swb, tbx, tby, idb = f
                    if ida == idb:
                        continue
                    dist_c = math.hypot(ax - bx, ay - by)
                    if dist_c <= 0:
                        continue
                    d = dist_c - swa / 2 - swb / 2
                    if not (7.3 <= d < _Q03_MIN_CLEAR):
                        continue
                    dot = tax * tbx + tay * tby
                    if abs(dot) < 0.90:
                        continue
                    nx, ny = (bx - ax) / dist_c, (by - ay) / dist_c
                    da = nx * (-tay) + ny * tax
                    db = -nx * (-tby) - ny * tby
                    if abs(da) < 0.85 or abs(db) < 0.85:
                        continue
                    mx, my = (ax + bx) / 2, (ay + by) / 2
                    center = (round(mx, 1), round(my, 1))
                    if any(math.hypot(center[0] - sx, center[1] - sy) < 6.0
                           for sx, sy in seen):
                        continue
                    g12, pc, _tp = _q03_geom_clearance(svg, center, 12.0)
                    if pc < 2 or not (7.3 <= g12 < _Q03_MIN_CLEAR):
                        continue
                    g20, _, _ = _q03_geom_clearance(svg, center, 20.0)
                    if not (math.isfinite(g20) and g20 >= 7.0 and g20 >= g12 - 0.5):
                        continue
                    seen.append(center)
                    cands.append((round(g12, 1), center))
    return cands


def _q03_passage_pockets(svg, mask, dist, clusters) -> list:
    """Detect narrow open passages with parallel walls missed by stage0.

    Requires a white interior chord between two nearly parallel strokes,
    local geometric confirmation, and no nearby two-sided corridor to an
    8x8 fit (so diverging-start artifacts stay suppressed).
    """
    cand_cs = []
    for c in clusters:
        gap, center = _q03_finding(c)
        if 4.5 <= gap <= 7.5:
            cand_cs.append((c, gap, center))
    if not cand_cs:
        return []

    comps, owner, bad = _q03_zone_index(mask, dist)
    valid_c = []
    for c, gap, center in cand_cs:
        cx, cy = center
        cid = owner[int(round(cy * _Q03_SCALE)) * _Q03_W + int(round(cx * _Q03_SCALE))]
        if cid < 0 or cid in bad:
            continue
        if not comps[cid][2]:
            continue
        valid_c.append((gap, center))
    if not valid_c:
        return []

    parts = []
    pgrid = {}
    for el in svg.elements():
        for sw, pts in _q03_sample_subpaths(el, 0.5):
            if len(pts) < 2:
                continue
            tans = []
            for k in range(len(pts)):
                i0, i1 = max(0, k - 1), min(len(pts) - 1, k + 1)
                dx, dy = pts[i1][0] - pts[i0][0], pts[i1][1] - pts[i0][1]
                n = math.hypot(dx, dy) or 1.0
                tans.append((dx / n, dy / n))
            pi = len(parts)
            parts.append((sw, pts, tans))
            for i, p in enumerate(pts):
                pgrid.setdefault((int(p[0] // 11), int(p[1] // 11)), []).append((pi, i))

    out = []
    for gap, center in valid_c:
        cx, cy = center
        if any(math.hypot(cx - o[1][0], cy - o[1][1]) <= 8.0 for o in out):
            continue
        gx, gy = int(cx // 11), int(cy // 11)
        cand_pts = []
        for ax_g in (gx - 1, gx, gx + 1):
            for ay_g in (gy - 1, gy, gy + 1):
                cand_pts.extend(pgrid.get((ax_g, ay_g), ()))
        r2 = 11.0 * 11.0
        grouped = {}
        for pi, i in cand_pts:
            p = parts[pi][1][i]
            if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 < r2:
                grouped.setdefault(pi, []).append(i)
        grouped = {pi: loc for pi, loc in grouped.items() if len(loc) >= 2}
        keys = sorted(grouped.keys())
        if len(keys) < 2:
            continue

        best = None
        for ai in range(len(keys)):
            pi = keys[ai]
            swa, pa, ta = parts[pi]
            ia = grouped[pi]
            for bi in range(ai + 1, len(keys)):
                pj = keys[bi]
                swb, pb, tb_list = parts[pj]
                ib = grouped[pj]
                off = swa / 2 + swb / 2
                max_dc = off + 8.0
                max_dc2 = max_dc * max_dc
                for i in ia:
                    ax, ay = pa[i]
                    for j in ib:
                        bx, by = pb[j]
                        ddx, ddy = ax - bx, ay - by
                        dc2 = ddx * ddx + ddy * ddy
                        if dc2 >= max_dc2:
                            continue
                        d = math.sqrt(dc2) - off
                        if d < 1.0 or d >= 8.0:
                            continue
                        if best is None or d < best[0]:
                            best = (d, ax, ay, bx, by, ta[i], tb_list[j], swa, swb)
        if best is None:
            continue
        d, ax, ay, bx, by, tva, tvb, swa, swb = best
        mx, my = (ax + bx) / 2, (ay + by) / 2
        if math.hypot(mx - cx, my - cy) > 2.5:
            continue
        dot = tva[0] * tvb[0] + tva[1] * tvb[1]
        if abs(dot) < 0.85:
            continue
        abl = math.hypot(bx - ax, by - ay) or 1.0
        nx, ny = (bx - ax) / abl, (by - ay) / abl
        da = nx * (-tva[1]) + ny * tva[0]
        db = -nx * (-tvb[1]) - ny * tvb[0]
        if abs(da) < 0.80 or abs(db) < 0.80:
            continue

        e1x, e1y = ax + nx * (swa / 2.0), ay + ny * (swa / 2.0)
        e2x, e2y = bx - nx * (swb / 2.0), by - ny * (swb / 2.0)
        ok_w = True
        for k in (1, 2, 3, 4, 5):
            t = k / 6.0
            xx = int(round((e1x + (e2x - e1x) * t) * _Q03_SCALE))
            yy = int(round((e1y + (e2y - e1y) * t) * _Q03_SCALE))
            if not (0 <= xx < _Q03_W and 0 <= yy < _Q03_W) or mask[yy * _Q03_W + xx]:
                ok_w = False
                break
        if not ok_w:
            continue

        mcenter = (round(mx, 1), round(my, 1))
        gg, pc, _tp = _q03_geom_clearance(svg, mcenter, 12.0)
        if pc < 2 or not math.isfinite(gg) or gg < 1.0 or gg >= _Q03_MIN_CLEAR - 0.05:
            continue
        if _q03_corridor_opens_to_fit(mask, dist, owner, cid, mcenter,
                                      max_steps=40, min_fit=2.0,
                                      require_two_sided=True):
            continue
        out.append((7.0, mcenter))
    return out


class Q03Outcomes:
    LINES_TOO_CLOSE = Outcome("LINES_TOO_CLOSE", "Lines too close",
                              "density: lines too close")


def _q03_beta_badge_boxes(svg):
    pat = re.compile(r'a9 9 0 [01] 0 0-18', re.I)
    boxes = []
    for el in svg.elements():
        d = (getattr(el, 'values', {}) or {}).get('d', '')
        if not d:
            continue
        arcs = pat.findall(d)
        # Real BETA badge glyph has two B-counter arcs; single-arc matches
        # are unrelated glyph fragments (e.g. ballpark/hbo_max/my_pixel).
        if len(arcs) < 2:
            continue
        pts = []
        for _sw, pl in _q03_sample_subpaths(el, 2.0):
            for pt in pl:
                pts.append(pt)
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            boxes.append((min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2))
    return boxes


def _q03_in_beta_badge(center, boxes, pad=8.0):
    return _q03_point_in_boxes(center, boxes, pad=pad)


@register_rule(id="Q03", name="Strokes too close", outcomes=Q03Outcomes,
               description="Flags line gaps below 8 px.", category="Quality")
def rule_strokes_too_close(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    mask = _get_raster(ctx)
    dist = _q03_chebyshev_to_ink(mask)
    clusters = [c for c in _q03_stage0_candidates(mask, dist)
                if c['d'] < _Q03_MIN_RADIUS_CELLS]
    beta_boxes = _q03_beta_badge_boxes(ctx.svg_doc)

    if beta_boxes:
        # The "BETA" badge glyph creates tiny enclosed counters that are not
        # real density issues. Drop only bad-zone clusters inside the badge box
        # so other real pockets in the same icon can still be reported.
        _comps_b, _owner_b, _bad_b = _q03_zone_index(mask, dist)
        filtered_clusters = []
        for c in clusters:
            _g, _c = _q03_finding(c)
            if _q03_in_beta_badge(_c, beta_boxes):
                _cx = int(round(_c[0] * _Q03_SCALE))
                _cy = int(round(_c[1] * _Q03_SCALE))
                _cid = (_owner_b[_cy * _Q03_W + _cx]
                        if 0 <= _cx < _Q03_W and 0 <= _cy < _Q03_W else -1)
                if _cid in _bad_b:
                    continue
            filtered_clusters.append(c)
        clusters = filtered_clusters

    base_pockets = list(_q03_analyze(ctx.svg_doc, mask, dist, clusters, beta_boxes))
    pockets = [p for p in base_pockets if not _q03_in_beta_badge(p[1], beta_boxes, pad=0.0)] if beta_boxes else list(base_pockets)

    # Extra candidate generators are appended last so existing pocket
    # suppression and FAIL/REVIEW points stay unchanged. Gate on raster
    # tight clusters so PASS icons pay no vector sampling cost.
    if any(4.5 <= _q03_finding(c)[0] <= 7.5 for c in clusters):
        extra = _q03_passage_pockets(ctx.svg_doc, mask, dist, clusters)
        if beta_boxes:
            extra = [p for p in extra if not _q03_in_beta_badge(p[1], beta_boxes)]
        pockets.extend(extra)
        if not base_pockets and not pockets:
            ep = _q03_endpoint_pockets(ctx.svg_doc, base_pockets)
            if beta_boxes:
                ep = [p for p in ep if not _q03_in_beta_badge(p[1], beta_boxes)]
            pockets.extend(ep)

    # BETA-badge borderline fallback (REVIEW-only): no pocket survived normal
    # analysis, but there is a tight gap near the badge edge outside the badge
    # bbox. User priority for borderline beta cases: avoid ISSUES NONE > avoid
    # CLEAN Unexpected. Local to detected-beta icons only; never FAIL.
    if not pockets and beta_boxes:
        _comps_nb, _owner_nb, _bad_nb = _q03_zone_index(mask, dist)
        for c in clusters:
            _gap_nb, _ctr_nb = _q03_finding(c)
            if _gap_nb < 6.8 or _gap_nb > 7.0:
                continue
            if _q03_in_beta_badge(_ctr_nb, beta_boxes, pad=0.0):
                continue
            _near_box = False
            for x0, y0, x1, y1 in beta_boxes:
                dx = max(x0 - _ctr_nb[0], 0, _ctr_nb[0] - x1)
                dy = max(y0 - _ctr_nb[1], 0, _ctr_nb[1] - y1)
                if math.hypot(dx, dy) <= 12.0:
                    _near_box = True
                    break
            if not _near_box:
                continue
            _cx_nb = int(round(_ctr_nb[0] * _Q03_SCALE))
            _cy_nb = int(round(_ctr_nb[1] * _Q03_SCALE))
            _cid_nb = (_owner_nb[_cy_nb * _Q03_W + _cx_nb]
                       if 0 <= _cx_nb < _Q03_W and 0 <= _cy_nb < _Q03_W else -1)
            if _cid_nb < 0 or _cid_nb in _bad_nb:
                continue
            if _q03_square_fits(mask, _cx_nb, _cy_nb, dist=dist)[0]:
                continue
            _geom_nb, _pc_nb, _tp_nb = _q03_geom_clearance(ctx.svg_doc, _ctr_nb)
            if _pc_nb < 2:
                continue
            return [Finding(Q03Outcomes.LINES_TOO_CLOSE,
                            {"gap": _fmt_size(_gap_nb),
                             "x": _fmt_size(_ctr_nb[0]),
                             "y": _fmt_size(_ctr_nb[1])},
                            Status.REVIEW)]

    if not pockets:
        return []

    # Precompute zone info lazily for self-contour suppression checks.
    zone_info = None


    for gap, center in pockets:
        # Raster sampling can under-measure clearance on tight curves/ellipses.
        # If geometric stroke-to-stroke distance near the pocket is clearly >= 8 px,
        # treat it as a measurement artifact.
        geom_gap, part_count, tight_pairs = _q03_geom_clearance(ctx.svg_doc, center)
        # Raster undershoots on tight curves/ellipses; suppress only when geometry
        # clearly confirms ~8 px clearance. Require several near-minimum pairs so a
        # single pinch point (real narrow spot) is not suppressed.
        if (part_count >= 2 and math.isfinite(geom_gap) and
                geom_gap >= _Q03_MIN_CLEAR - 0.02 and tight_pairs >= 8):
            continue

        # Borderline measurements (close to the 8 px limit) are sensitive to raster
        # precision. Keep visible, but mark as REVIEW instead of FAIL.
        status = Status.FAIL if gap <= 7.0 else Status.REVIEW

        def _zone_info():
            nonlocal zone_info
            if zone_info is None:
                mask = _get_raster(ctx)
                dist = _q03_chebyshev_to_ink(mask)
                comps, owner, bad = _q03_zone_index(mask, dist)
                zone_info = (comps, owner, bad, dist)
            return zone_info

        def _has_near_no_fit_zone() -> bool:
            comps, owner, bad, _dist = _zone_info()
            cx = int(round(center[0] * _Q03_SCALE))
            cy = int(round(center[1] * _Q03_SCALE))
            if 0 <= cx < _Q03_W and 0 <= cy < _Q03_W:
                cid = owner[cy * _Q03_W + cx]
                if cid in bad:
                    return True
            r = 24  # ~8px in mask cells
            x0 = max(0, cx - r); x1 = min(_Q03_W, cx + r + 1)
            y0 = max(0, cy - r); y1 = min(_Q03_W, cy + r + 1)
            for yy in range(y0, y1):
                row = yy * _Q03_W
                for xx in range(x0, x1):
                    cid2 = owner[row + xx]
                    if cid2 in bad:
                        return True
            return False



        # Case 1: closed/self-contour (single-part) pocket.
        # Real Q03 only when the closed figure has no 8x8 fit.
        # Confirmed near no-fit 8x8 zone => FAIL. If 8x8 fits in this area => NONE.
        if part_count < 2:
            _geom20, part_count20, _tight20 = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
            if part_count20 < 2:
                if _has_near_no_fit_zone():
                    status = Status.FAIL
                else:
                    # No nearby no-fit zone, but the reported point itself may still be
                    # a real narrowing (e.g. a neck where 8x8 cannot fit locally).
                    _comps1, _owner1, _bad1, _dist1 = _zone_info()
                    _cx1 = int(round(center[0] * _Q03_SCALE))
                    _cy1 = int(round(center[1] * _Q03_SCALE))
                    _c1 = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                           'xs': [_cx1], 'ys': [_cy1], 'd': gap / 2 * _Q03_SCALE,
                           'px': _cx1, 'py': _cy1}
                    _fit8_1 = _q03_best_fit_clearance(_get_raster(ctx), _dist1, _c1, 8.0)
                    if _fit8_1 >= 2.0:
                        # Closed/single-part area, but 8x8 clearly fits at this point.
                        # Very borderline pockets can still be worth a manual look.
                        if gap >= 7.5 and _fit8_1 <= 3.0:
                            status = Status.REVIEW
                        else:
                            continue
                    if _fit8_1 >= 1.0 and _fit8_1 < 2.0:
                        # Borderline local fit: keep visible as REVIEW at most.
                        # mixplorer_beta-like enclosed self-contour waist/neck
                        # (single continuous figure, 8x8 doesn't fit at point,
                        # only borderline fit nearby): real Q03 => FAIL.
                        _cid1n = _owner1[_cy1 * _Q03_W + _cx1] if 0 <= _cx1 < _Q03_W and 0 <= _cy1 < _Q03_W else -1
                        _tb1n = False
                        _maxd1n = 0
                        _area1n = 0
                        _plateau1n = 0
                        _span1n = 0
                        if _cid1n >= 0:
                            _cells1n, _maxd1n, _tb1n = _comps1[_cid1n]
                            _area1n = len(_cells1n)
                            if not _tb1n and _maxd1n <= 14.0 and 200 <= _area1n <= 8000:
                                _xs1n = []
                                _ys1n = []
                                _limd1n = max(0.0, gap / 2 * _Q03_SCALE - 1.0)
                                _rowW = _Q03_W
                                _mask1n = _get_raster(ctx)
                                for _i1n in _cells1n:
                                    if _mask1n[_i1n]:
                                        continue
                                    if _dist1[_i1n] >= _limd1n:
                                        _plateau1n += 1
                                        _yy1n = _i1n // _rowW
                                        _xx1n = _i1n % _rowW
                                        _xs1n.append(_xx1n); _ys1n.append(_yy1n)
                                if _xs1n:
                                    _span1n = max(max(_xs1n) - min(_xs1n), max(_ys1n) - min(_ys1n))
                        _self_contour_neck = (
                            not _tb1n and _maxd1n <= 14.0 and
                            200 <= _area1n <= 8000 and
                            10 <= _plateau1n <= 60 and 12 <= _span1n <= 40 and
                            gap <= 7.0 and _fit8_1 <= 1.0
                        )
                        if _self_contour_neck:
                            status = Status.FAIL
                        else:
                            status = Status.REVIEW
                    # 8x8 does not fit at the point: keep as FAIL/REVIEW by gap.
                    # Diverging single contour/apex: point is near the start of opening,
                    # but the same white component quickly becomes clearly wide nearby.
                    # Do not suppress real pockets: require no near no-fit zone and a
                    # clearly wide fit in the same component within 16 SVG px.
                    if status == Status.FAIL and gap < 6.0:
                        _cid1 = _owner1[_cy1 * _Q03_W + _cx1] if 0 <= _cx1 < _Q03_W and 0 <= _cy1 < _Q03_W else -1
                        _best_open1 = _fit8_1
                        _lim1 = 32  # 16 SVG px
                        _maxd16_1 = 0
                        _cnt8_16_1 = 0
                        for _dy1 in range(-_lim1, _lim1 + 1, 2):
                            for _dx1 in range(-_lim1, _lim1 + 1, 2):
                                _xx1 = _cx1 + _dx1
                                _yy1 = _cy1 + _dy1
                                if not (0 <= _xx1 < _Q03_W and 0 <= _yy1 < _Q03_W):
                                    continue
                                if _get_raster(ctx)[_yy1 * _Q03_W + _xx1]:
                                    continue
                                if _cid1 >= 0 and _owner1[_yy1 * _Q03_W + _xx1] != _cid1:
                                    continue
                                _d1n = _dist1[_yy1 * _Q03_W + _xx1]
                                if _d1n > _maxd16_1:
                                    _maxd16_1 = _d1n
                                if _d1n >= 8:
                                    _cnt8_16_1 += 1
                                    _c1n = {'x': float(_xx1), 'y': float(_yy1),
                                            'xs': [_xx1], 'ys': [_yy1], 'd': float(_d1n),
                                            'px': _xx1, 'py': _yy1}
                                    _f1n = _q03_best_fit_clearance(_get_raster(ctx), _dist1, _c1n, 8.0)
                                    if _f1n > _best_open1:
                                        _best_open1 = _f1n
                        # Same component opens wide nearby: treat as diverging/opening.
                        # REVIEW only (manual-safe), never NONE.
                        if _best_open1 >= 14.0:
                            status = Status.REVIEW
                        elif gap < 5.0 and _maxd16_1 >= 12.0 and _cnt8_16_1 >= 100:
                            # Opens clearly (wide same-component area) but 8x8 fit is
                            # borderline because of local shape; keep as REVIEW.
                            status = Status.REVIEW
                    # Reported point is at the start of divergence: the same local
                    # white channel (constrained on both sides) opens to a real 8x8 fit.
                    # Bounded/local to the reported point; not "wide pass somewhere".
                    if status == Status.FAIL and not _has_near_no_fit_zone() and part_count < 2 and tight_pairs <= 24:
                        _cid1o = _owner1[_cy1 * _Q03_W + _cx1] if 0 <= _cx1 < _Q03_W and 0 <= _cy1 < _Q03_W else -1
                        if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist1, _owner1, _cid1o, center,
                                                      max_steps=120, min_fit=2.0, require_two_sided=True):
                            continue
                        # Open/closed local zone where divergence starts at reported point:
                        # corridor from reported point reaches a real 8x8 fit inside the
                        # same local component. Guarded to avoid escaping into a large
                        # background component (ISSUES gordon_now/hotlink/lovebox/mcon).
                        # Skip very tight gaps (<2px): those are real close pairs even if
                        # the same component opens much later (meetup regression).
                        _tb1o = False
                        _maxd1o = 0
                        _touches1o = False
                        if _cid1o >= 0:
                            _cells1o, _maxd1o, _tb1o = _comps1[_cid1o]
                            _r1o = _get_raster(ctx)
                            for _i1o in range(_Q03_W):
                                for _j1o in (0, _Q03_W - 1):
                                    if _owner1[_j1o * _Q03_W + _i1o] == _cid1o and not _r1o[_j1o * _Q03_W + _i1o]:
                                        _touches1o = True
                                    if _owner1[_i1o * _Q03_W + _j1o] == _cid1o and not _r1o[_i1o * _Q03_W + _j1o]:
                                        _touches1o = True
                        if (gap >= 2.0 and not _touches1o and not _tb1o and _maxd1o <= 40 and
                                _q03_corridor_opens_to_fit(_get_raster(ctx), _dist1, _owner1, _cid1o, center,
                                                           max_steps=120, min_fit=2.0, require_two_sided=False)):
                            continue
            else:
                # Single-part at 12px but multi-part in wider context (or other pc20>=2 case).
                # If the local channel from the reported point opens to a real 8x8 fit while
                # staying two-sided, it's a diverging-start false positive (reported at apex).
                if not _has_near_no_fit_zone() and tight_pairs <= 24:
                    _comps1b, _owner1b, _bad1b, _dist1b = _zone_info()
                    _cx1b = int(round(center[0] * _Q03_SCALE))
                    _cy1b = int(round(center[1] * _Q03_SCALE))
                    _cid1b = _owner1b[_cy1b * _Q03_W + _cx1b] if 0 <= _cx1b < _Q03_W and 0 <= _cy1b < _Q03_W else -1
                    _tb1bo = False
                    _maxd1bo = 0
                    _touches1bo = False
                    if _cid1b >= 0:
                        _cells1bo, _maxd1bo, _tb1bo = _comps1b[_cid1b]
                        _r1bo = _get_raster(ctx)
                        for _i1bo in range(_Q03_W):
                            for _j1bo in (0, _Q03_W - 1):
                                if _owner1b[_j1bo * _Q03_W + _i1bo] == _cid1b and not _r1bo[_j1bo * _Q03_W + _i1bo]:
                                    _touches1bo = True
                                if _owner1b[_i1bo * _Q03_W + _j1bo] == _cid1b and not _r1bo[_i1bo * _Q03_W + _j1bo]:
                                    _touches1bo = True
                    if math.isfinite(_geom20) and _geom20 < -1.0:
                        # Overlap-like wider geometry: only suppress when point already fits.
                        _c1b = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                                'xs': [_cx1b], 'ys': [_cy1b], 'd': gap / 2 * _Q03_SCALE,
                                'px': _cx1b, 'py': _cy1b}
                        _fit8_1b = _q03_best_fit_clearance(_get_raster(ctx), _dist1b, _c1b, 8.0)
                        if _fit8_1b >= 1.0:
                            continue
                        # Real narrow pocket despite overlap-like wider geometry.
                        # But if it's a small/local open zone diverging from reported point,
                        # same guarded plain-corridor fallback as pc1 case.
                        if (status == Status.FAIL and gap >= 2.0 and not _touches1bo and not _tb1bo and _maxd1bo <= 40 and
                                _q03_corridor_opens_to_fit(_get_raster(ctx), _dist1b, _owner1b, _cid1b, center,
                                                           max_steps=120, min_fit=2.0, require_two_sided=False)):
                            continue
                    elif status == Status.FAIL:
                        if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist1b, _owner1b, _cid1b, center,
                                                      max_steps=120, min_fit=2.0, require_two_sided=True):
                            continue
                        if (gap >= 2.0 and not _touches1bo and not _tb1bo and _maxd1bo <= 40 and
                                _q03_corridor_opens_to_fit(_get_raster(ctx), _dist1b, _owner1b, _cid1b, center,
                                                           max_steps=120, min_fit=2.0, require_two_sided=False)):
                            continue


        # Case 2: open diverging lines / corner opening (multi-part).
        # No closed no-fit 8x8 zone nearby and an 8x8 square fits at the reported
        # point itself => opening/divergence (the measured point is already wide
        # enough for 8x8). Closed pockets keep FAIL/REVIEW via no-fit zone evidence.
        if part_count >= 2 and not _has_near_no_fit_zone():
            _parallel_dense = (math.isfinite(geom_gap) and geom_gap >= 0 and
                               abs(geom_gap - gap) <= 2.0 and tight_pairs >= 20)
            _case2_geom_ok = (not math.isfinite(geom_gap) or geom_gap < 2.0)
            if not _case2_geom_ok and not _parallel_dense and gap < 7.0 and tight_pairs <= 24 and math.isfinite(geom_gap) and geom_gap < 4.0:
                _g20c, _pc20c, _tp20c = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
                # Narrow extension: slightly-positive 12px geom but 20px already opens/crosses,
                # and the same local channel is two-sided to a real 8x8 fit.
                if math.isfinite(_g20c) and _g20c < 2.0:
                    _comps2c, _owner2c, _bad2c, _dist2c = _zone_info()
                    _cx2c = int(round(center[0] * _Q03_SCALE))
                    _cy2c = int(round(center[1] * _Q03_SCALE))
                    _cid2c = _owner2c[_cy2c * _Q03_W + _cx2c] if 0 <= _cx2c < _Q03_W and 0 <= _cy2c < _Q03_W else -1
                    if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist2c, _owner2c, _cid2c, center,
                                                  max_steps=120, min_fit=2.0, require_two_sided=True):
                        _case2_geom_ok = True
            if not _parallel_dense and gap < 7.0 and tight_pairs <= 24 and _case2_geom_ok:
                _comps2, _owner2, _bad2, _dist2 = _zone_info()
                _cx = int(round(center[0] * _Q03_SCALE))
                _cy = int(round(center[1] * _Q03_SCALE))
                _cid2 = _owner2[_cy * _Q03_W + _cx] if 0 <= _cx < _Q03_W and 0 <= _cy < _Q03_W else -1
                _tb2 = False
                _maxd2 = 0
                if _cid2 >= 0:
                    _cells2, _maxd2, _tb2 = _comps2[_cid2]
                _c2 = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                       'xs': [_cx], 'ys': [_cy], 'd': gap / 2 * _Q03_SCALE,
                       'px': _cx, 'py': _cy}
                _fit8 = _q03_best_fit_clearance(_get_raster(ctx), _dist2, _c2, 8.0)
                _big_tb2 = _tb2 and _maxd2 > 40
                # fit8>=1.0 means an 8x8 fits at this point (with small slack/touch allowed
                # by clearance grid). Keep dense border-touching layouts conservative.
                if _fit8 >= 1.0 and not _big_tb2:
                    continue
                # Start-of-divergence at reported point: 8x8 doesn't fit exactly here,
                # but the same local two-sided channel opens to a real 8x8 fit nearby.
                # Bounded/local corridor from reported point; no global wide-pass rule.
                if _fit8 < 2.0 and not _big_tb2:
                    if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist2, _owner2, _cid2, center,
                                                  max_steps=120, min_fit=2.0, require_two_sided=True):
                        continue
                # Diverging corner/apex: the reported point can sit near the start of
                # divergence while the same white zone quickly becomes wide enough.
                # Look a bit around the point in the same component for a real 8x8 fit.
                _best_fit8_near = _fit8
                _lim2 = 32  # 16 SVG px
                _maxd16_2 = 0
                _cnt8_16_2 = 0
                for _dy2 in range(-_lim2, _lim2 + 1, 2):
                    for _dx2 in range(-_lim2, _lim2 + 1, 2):
                        _xx2 = _cx + _dx2
                        _yy2 = _cy + _dy2
                        if not (0 <= _xx2 < _Q03_W and 0 <= _yy2 < _Q03_W):
                            continue
                        if _get_raster(ctx)[_yy2 * _Q03_W + _xx2]:
                            continue
                        if _cid2 >= 0 and _owner2[_yy2 * _Q03_W + _xx2] != _cid2:
                            continue
                        _d2n = _dist2[_yy2 * _Q03_W + _xx2]
                        if _d2n > _maxd16_2:
                            _maxd16_2 = _d2n
                        if _d2n < 8:
                            continue
                        _cnt8_16_2 += 1
                        _c2n = {'x': float(_xx2), 'y': float(_yy2),
                                'xs': [_xx2], 'ys': [_yy2], 'd': float(_d2n),
                                'px': _xx2, 'py': _yy2}
                        _f2n = _q03_best_fit_clearance(_get_raster(ctx), _dist2, _c2n, 8.0)
                        if _f2n > _best_fit8_near:
                            _best_fit8_near = _f2n
                # Same component opens wide nearby: treat as diverging/opening, not a
                # sustained narrow pocket. Require a clearly wide fit to avoid masking
                # real dense cases that only barely open.
                if _best_fit8_near >= 8.0:
                    if not _big_tb2:
                        continue
                    # Big border-touching zones used to stay conservative because a
                    # wide fit somewhere can coexist with a real dense pocket.  Allow
                    # suppression only for a sustained opening close to the apex:
                    # several tight pairs, a clearly wider same-component area and
                    # enough cells that actually place an 8x8 square.
                    if (tight_pairs >= 4 and _maxd16_2 >= 9.0 and
                            _cnt8_16_2 >= 10):
                        continue
                if not _big_tb2:
                    # Zone opens by distance/area but 8x8 placement is borderline
                    # (corner/shape constraints). Keep as REVIEW, not FAIL.
                    if gap < 5.0 and _maxd16_2 >= 12.0 and _cnt8_16_2 >= 100:
                        status = Status.REVIEW
                    # Almost-open apex: 8x8 nearly fits nearby in same component.
                    # Keep as REVIEW (borderline), not FAIL/NONE.
                    elif gap < 5.0 and _best_fit8_near >= 7.0 and _cnt8_16_2 >= 10:
                        status = Status.REVIEW
                # Apex at the start of diverging lines: the closest contour
                # samples touch, but both sides keep opening into a sustained
                # corridor with a real 8x8 placement. The reported tight point
                # is an artifact of measuring at the divergence origin.
                if _q03_apex_divergence_has_fit(ctx.svg_doc, _get_raster(ctx),
                                                  _dist2, center):
                    continue

        # Chord across a closed figure: the near contour pair bounds a face with
        # enough room for 8x8, so the tight endpoint is not a Q03 problem.
        if part_count >= 2 and not _has_near_no_fit_zone():
            if _q03_closed_chord_has_fit(ctx.svg_doc, _get_raster(ctx),
                                         _zone_info()[3], center):
                continue

        # Two-sided bounded corridor from reported point reaches a real 8x8 fit:
        # local proof the reported point is at divergence start (same channel opens).
        # Applies even when component is big/touching border (corridor is bounded/local).
        # corr2 itself is strong local evidence (walk stays two-sided then reaches fit),
        # so do not require non-parallel_dense here.
        _fitv = None
        _compsv = _ownerv = _distv = None
        _cidv = -1
        if (status == Status.FAIL and part_count >= 2 and not _has_near_no_fit_zone() and
                gap < 7.0 and tight_pairs <= 52):
            _compsv, _ownerv, _badv, _distv = _zone_info()
            _cxv = int(round(center[0] * _Q03_SCALE))
            _cyv = int(round(center[1] * _Q03_SCALE))
            _cidv = _ownerv[_cyv * _Q03_W + _cxv] if 0 <= _cxv < _Q03_W and 0 <= _cyv < _Q03_W else -1
            _cv = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                   'xs': [_cxv], 'ys': [_cyv], 'd': gap / 2 * _Q03_SCALE,
                   'px': _cxv, 'py': _cyv}
            _fitv = _q03_best_fit_clearance(_get_raster(ctx), _distv, _cv, 8.0)
            if _fitv < 2.0 and _q03_corridor_opens_to_fit(_get_raster(ctx), _distv, _ownerv, _cidv, center,
                                                          max_steps=120, min_fit=2.0, require_two_sided=True):
                continue
            # If two-sided proof fails but plain corridor reaches fit quickly and
            # geometry clearly opens, treat as divergence-start (local) not a tight pocket.
            # Guarded: no near no-fit, small/medium gap, opening geometry, short path.
            _geom20v, _pc20v, _tp20v = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
            if (_fitv < 2.0 and gap >= 2.0 and gap <= 5.5 and tight_pairs <= 32 and
                    math.isfinite(geom_gap) and geom_gap >= 1.0 and
                    (not math.isfinite(_geom20v) or _geom20v <= geom_gap + 1.0)):
                _tbv = False
                _maxdv = 0
                _touchv = False
                if _cidv >= 0:
                    _cellsv, _maxdv, _tbv = _compsv[_cidv]
                    _rv = _get_raster(ctx)
                    for _iv in range(_Q03_W):
                        for _jv in (0, _Q03_W - 1):
                            if _ownerv[_jv * _Q03_W + _iv] == _cidv and not _rv[_jv * _Q03_W + _iv]:
                                _touchv = True
                            if _ownerv[_iv * _Q03_W + _jv] == _cidv and not _rv[_iv * _Q03_W + _jv]:
                                _touchv = True
                _corrP_v = _q03_corridor_opens_to_fit(_get_raster(ctx), _distv, _ownerv, _cidv, center,
                                                      max_steps=80, min_fit=2.0, require_two_sided=False)
                if _corrP_v and not _tbv and not _touchv and _maxdv <= 80:
                    continue
                # Border-touching/tb big component: only when corridor opens very quickly
                # (local divergence start), not a far-away background escape.
                if _corrP_v and (_tbv or _touchv) and _maxdv <= 140 and gap >= 3.0 and gap <= 5.5:
                    # For larger/touching components require opening geometry but still short path.
                    if _q03_corridor_opens_to_fit(_get_raster(ctx), _distv, _ownerv, _cidv, center,
                                                  max_steps=80, min_fit=2.0, require_two_sided=False):
                        continue

        # Borderline FAIL (gap==7) at a divergence mouth: local geometry opens/crosses
        # in wider context (g20 strongly negative vs small g12) and a plain corridor from
        # the reported point reaches a real 8x8 fit in the same local component.
        # Narrow: non-bad zone, local non-touching component, few tight pairs.
        # Prevents apex false positives (e.g. hdfc_sky) without masking dense parallel gaps.
        if (status == Status.FAIL and part_count >= 2 and not _has_near_no_fit_zone() and
                6.8 <= gap <= 7.0 and tight_pairs <= 8):
            _compsm, _ownerm, _badm, _distm = _zone_info()
            _cxm = int(round(center[0] * _Q03_SCALE))
            _cym = int(round(center[1] * _Q03_SCALE))
            _cidm = _ownerm[_cym * _Q03_W + _cxm] if 0 <= _cxm < _Q03_W and 0 <= _cym < _Q03_W else -1
            _tbm = False
            _maxdm = 0
            _touchm = False
            if _cidm >= 0:
                _cellsm, _maxdm, _tbm = _compsm[_cidm]
                _rm = _get_raster(ctx)
                for _im in range(_Q03_W):
                    for _jm in (0, _Q03_W - 1):
                        if _ownerm[_jm * _Q03_W + _im] == _cidm and not _rm[_jm * _Q03_W + _im]:
                            _touchm = True
                        if _ownerm[_im * _Q03_W + _jm] == _cidm and not _rm[_im * _Q03_W + _jm]:
                            _touchm = True
            if not _touchm and not _tbm and _maxdm <= 16:
                _cm = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                       'xs': [_cxm], 'ys': [_cym], 'd': gap / 2 * _Q03_SCALE,
                       'px': _cxm, 'py': _cym}
                _fitm = _q03_best_fit_clearance(_get_raster(ctx), _distm, _cm, 8.0)
                _geom20m, _pc20m, _tp20m = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
                _opens_wider = (math.isfinite(_geom20m) and _geom20m <= -2.0 and
                                math.isfinite(geom_gap) and 0.0 <= geom_gap <= 3.0)
                if (_fitm < 1.0 and _opens_wider and
                        _q03_corridor_opens_to_fit(_get_raster(ctx), _distm, _ownerm, _cidm, center,
                                                   max_steps=120, min_fit=2.0, require_two_sided=False)):
                    continue

        # Multi-part but ambiguous evidence: only a tiny pinch (<=2 near-min pairs)
        # and no confirmed no-fit 8x8 zone nearby. Keep as REVIEW.
        # Deep multi-part overlap with a sustained tight cluster in the 20px
        # window: real dense junction (e.g. ISSUES triple_j at 74,88), even when
        # the 12px window has <=2 near-min pairs.
        _deep_dense_junction = False
        if (status == Status.FAIL and part_count >= 2 and
                math.isfinite(geom_gap) and geom_gap < -5.0 and
                not _has_near_no_fit_zone()):
            _gd20j, _pc20j, _tp20j = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
            _deep_dense_junction = (math.isfinite(_gd20j) and _pc20j >= 3 and _tp20j >= 5)

        if status == Status.FAIL and part_count >= 2 and tight_pairs <= 2:
            if not _has_near_no_fit_zone() and not _deep_dense_junction:
                # Positive local geometry with a real sub-7 gap is not a pure
                # tangent/overlap pinch (meowdoku-like). Keep FAIL.
                if not (math.isfinite(geom_gap) and geom_gap >= 2.0 and gap <= 6.5):
                    status = Status.REVIEW

        # Multi-part overlap/tangent artifact: no confirmed no-fit 8x8 zone nearby
        # and geometry indicates overlap/tangent rather than a real white gap.
        if part_count >= 2 and math.isfinite(geom_gap) and not _has_near_no_fit_zone():
            _geom20b, _pc20b, _tight20b = _q03_geom_clearance(ctx.svg_doc, center, window=20.0)
            _geom30b, _pc30b, _tight30b = _q03_geom_clearance(ctx.svg_doc, center, window=30.0)
            # Diverging-start / overlap-origin artifact (common CLEAN false positive):
            # local geom is negative and keeps getting more negative in wider windows,
            # while the same-component corridor from the reported point opens to a real
            # 8x8 fit within a short local walk. This is a point-at-origin case, not a
            # sustained narrow gap zone. Require actual deepening (not flat deep overlap
            # like multi-stroke junctions where geom stays the same across windows).
            if (geom_gap < 0.0 and
                    math.isfinite(_geom20b) and _geom20b < -2.0 and
                    math.isfinite(_geom30b) and _geom30b < -4.0 and
                    (geom_gap - _geom20b) > 1.0):
                _comps_o, _owner_o, _bad_o, _dist_o = _zone_info()
                _cx_o = int(round(center[0] * _Q03_SCALE))
                _cy_o = int(round(center[1] * _Q03_SCALE))
                _cid_o = _owner_o[_cy_o * _Q03_W + _cx_o] if 0 <= _cx_o < _Q03_W and 0 <= _cy_o < _Q03_W else -1
                # Extended walk only when geometry keeps deepening from 20px to 30px;
                # flat deep overlap (g20 == g30) is a real narrow zone, not an origin
                # (e.g. ISSUES triple_j).
                _deep30_o = (math.isfinite(_geom20b) and math.isfinite(_geom30b) and
                             (_geom20b - _geom30b) > 1.0)
                if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist_o, _owner_o, _cid_o, center,
                                              max_steps=(120 if _deep30_o else 40), min_fit=2.0):
                    continue
            # Open/diverging-start (pc2+, no closed-form needed): local geometry at
            # 12px may still be slightly positive, but wider windows show strong
            # overlap/crossing context while the same-component corridor from the
            # reported point opens to a real 8x8 fit nearby. This is the origin of
            # diverging lines, not a sustained narrow zone.
            # Conservative extra guards: open shape (component touches raster border),
            # large same-component wide area, and clearly deep opening by 20/30px.
            # This avoids regressions on ISSUES where a real narrow problem sits inside
            # a component that also opens elsewhere (crossy_road/e_segurnet/google_assistant_go/simpl).
            _comp_white_o = 0
            _comp_wide_o = 0
            _touches_border_o = False
            if 0 <= int(round(center[1] * _Q03_SCALE)) < _Q03_W and 0 <= int(round(center[0] * _Q03_SCALE)) < _Q03_W:
                _cx_ob = int(round(center[0] * _Q03_SCALE))
                _cy_ob = int(round(center[1] * _Q03_SCALE))
                _comps_tmp, _owner_tmp, _bad_tmp, _dist_tmp = _zone_info()
                _cid_ob = _owner_tmp[_cy_ob * _Q03_W + _cx_ob]
                if _cid_ob >= 0:
                    _r_ob = _get_raster(ctx)
                    for _iob in range(_Q03_W * _Q03_W):
                        if _owner_tmp[_iob] != _cid_ob or _r_ob[_iob]:
                            continue
                        _comp_white_o += 1
                        if _dist_tmp[_iob] >= 8:
                            _comp_wide_o += 1
                    for _iob in range(_Q03_W):
                        for _job in (0, _Q03_W - 1):
                            if _owner_tmp[_job * _Q03_W + _iob] == _cid_ob and not _r_ob[_job * _Q03_W + _iob]:
                                _touches_border_o = True
                            if _owner_tmp[_iob * _Q03_W + _job] == _cid_ob and not _r_ob[_iob * _Q03_W + _job]:
                                _touches_border_o = True
            _wide_ratio_o = (_comp_wide_o / _comp_white_o) if _comp_white_o > 0 else 0.0
            if (math.isfinite(geom_gap) and geom_gap < 5.5 and
                    math.isfinite(_geom20b) and _geom20b < -3.5 and
                    math.isfinite(_geom30b) and _geom30b < -9.0 and
                    (geom_gap - _geom20b) > 2.0 and
                    _touches_border_o and _wide_ratio_o >= 0.75 and
                    not (tight_pairs >= 50 and geom_gap >= 2.0 and gap >= 6.5)):
                _comps_o, _owner_o, _bad_o, _dist_o = _zone_info()
                _cx_o = int(round(center[0] * _Q03_SCALE))
                _cy_o = int(round(center[1] * _Q03_SCALE))
                _cid_o = _owner_o[_cy_o * _Q03_W + _cx_o] if 0 <= _cx_o < _Q03_W and 0 <= _cy_o < _Q03_W else -1
                if _q03_corridor_opens_to_fit(_get_raster(ctx), _dist_o, _owner_o, _cid_o, center,
                                              max_steps=120, min_fit=2.0):
                    continue

            _sustained_overlap = ((tight_pairs >= 8 and gap <= 7.0) or
                                  (tight_pairs >= 5 and gap <= 6.5))
            if geom_gap < 0.0:
                # Clear overlap in both local/wider context, no no-fit zone.
                # But keep as evidence when raster sees a real sustained narrow gap
                # (manual Q03 density issue near an overlap/tangent), not a lone touch.
                # gap>=7.0 stays borderline (REVIEW) by existing rule; still better than NONE for true ISSUES.
                if math.isfinite(_geom20b) and _geom20b < -1.0:
                    if not _sustained_overlap and not _deep_dense_junction:
                        if tight_pairs <= 2 and gap <= 7.0:
                            status = Status.REVIEW
                        else:
                            continue
                else:
                    status = Status.REVIEW
            if status == Status.FAIL:
                if geom_gap < 1.0 and math.isfinite(_geom20b) and _geom20b < -1.0:
                    # Sustained real narrow pocket near overlap: keep.
                    if not _sustained_overlap and not _deep_dense_junction:
                        continue
                # Small positive signed clearance at 12px but wider context overlaps.
                if 0.0 <= geom_gap < 2.0 and tight_pairs >= 5 and math.isfinite(_geom20b) and _geom20b < -2.0:
                    if not (gap <= 6.5):
                        continue
                if 0.0 <= geom_gap < 2.0 and tight_pairs >= 5 and math.isfinite(_geom20b) and _geom20b < 0.0:
                    status = Status.REVIEW
                # Positive geom at 12px but much smaller than measured raster gap and
                # wider context becomes overlap/tangent; no confirmed no-fit zone.
                # Catches overlaid/curved shapes that raster misreads as narrow pocket
                # while preserving true dense parallel strokes (geom ~= gap).
                if 0.0 <= geom_gap < 4.5 and geom_gap < gap - 1.0 and tight_pairs >= 5:
                    # Borderline 7.0 px pockets with strong overlap in both wider
                    # windows and sustained tight geometry stay visible as REVIEW;
                    # weaker 7.0 px candidates are still dropped as raster artifacts.
                    _strong7 = (tight_pairs >= 20 and
                                math.isfinite(_geom20b) and _geom20b < -5.0 and
                                math.isfinite(_geom30b) and _geom30b < -5.0)
                    if math.isfinite(_geom20b) and _geom20b < -2.0:
                        if gap > 7.0:
                            continue
                        if gap > 6.5:
                            if _strong7:
                                status = Status.REVIEW
                            else:
                                continue
                    if math.isfinite(_geom30b) and _geom30b < -1.0:
                        if gap > 7.0:
                            continue
                        if gap > 6.5:
                            if _strong7:
                                status = Status.REVIEW
                            else:
                                continue
                    if math.isfinite(_geom20b) and _geom20b < 0.0 or (math.isfinite(_geom30b) and _geom30b < 0.0):
                        if gap > 6.5:
                            status = Status.REVIEW
            # Borderline REVIEW: clear overlap in both windows, no no-fit zone.
            # Keep only when there's no sustained real narrow-gap evidence.
            # For gap==7.0 with sustained tight pairs, keep REVIEW (borderline) rather than losing a real ISSUE.
            if status == Status.REVIEW and geom_gap < 0.0 and math.isfinite(_geom20b) and _geom20b < -1.0:
                if not _sustained_overlap and tight_pairs > 2:
                    continue

        # Small local closed-like pocket: no near no-fit zone, but no 8x8-fit evidence
        # in same component and no corridor-to-fit. User-marked borderline cases
        # (drops/durak/rakuten-like): keep as REVIEW, not FAIL/NONE.
        if status == Status.FAIL and not _has_near_no_fit_zone():
            _compsr, _ownerr, _badr, _distr = _zone_info()
            _cxr = int(round(center[0] * _Q03_SCALE))
            _cyr = int(round(center[1] * _Q03_SCALE))
            _cidr = _ownerr[_cyr * _Q03_W + _cxr] if 0 <= _cxr < _Q03_W and 0 <= _cyr < _Q03_W else -1
            _tbr = False
            _maxdr = 0
            _touchr = False
            _has_fit8_comp = False
            if _cidr >= 0:
                _cellsr, _maxdr, _tbr = _compsr[_cidr]
                for _ir in range(_Q03_W):
                    for _jr in (0, _Q03_W - 1):
                        if _ownerr[_jr * _Q03_W + _ir] == _cidr and not _get_raster(ctx)[_jr * _Q03_W + _ir]:
                            _touchr = True
                        if _ownerr[_ir * _Q03_W + _jr] == _cidr and not _get_raster(ctx)[_ir * _Q03_W + _jr]:
                            _touchr = True
                for _ir in _cellsr:
                    if _get_raster(ctx)[_ir]:
                        continue
                    _dr = _distr[_ir]
                    if _dr < 8:
                        continue
                    _yyr = _ir // _Q03_W
                    _xxr = _ir % _Q03_W
                    _cr = {'x': float(_xxr), 'y': float(_yyr), 'xs': [_xxr], 'ys': [_yyr], 'd': float(_dr), 'px': _xxr, 'py': _yyr}
                    if _q03_best_fit_clearance(_get_raster(ctx), _distr, _cr, 8.0) >= 2.0:
                        _has_fit8_comp = True
                        break
            if (not _touchr and not _tbr and _maxdr <= 10 and not _has_fit8_comp and
                    (_cidr < 0 or _cidr not in _badr) and
                    not _q03_corridor_opens_to_fit(_get_raster(ctx), _distr, _ownerr, _cidr, center,
                                                   max_steps=120, min_fit=2.0, require_two_sided=False)):
                status = Status.REVIEW

        # Raster over-measurement on curved/overlapping strokes: an 8x8 square
        # fits at the reported point with slack, the vector geometry shows a
        # clearly smaller gap than the raster, and no enclosed no-fit zone is near.
        if (gap > 7.0 and not _has_near_no_fit_zone() and
                math.isfinite(geom_gap) and geom_gap < gap - 1.0):
            _compsf, _ownerf, _badf, _distf = _zone_info()
            _cxf = int(round(center[0] * _Q03_SCALE))
            _cyf = int(round(center[1] * _Q03_SCALE))
            _cf = {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                   'xs': [_cxf], 'ys': [_cyf], 'd': gap / 2 * _Q03_SCALE,
                   'px': _cxf, 'py': _cyf}
            if _q03_best_fit_clearance(_get_raster(ctx), _distf, _cf, 8.0) >= 1.0:
                continue

        # Deep multi-part overlap inside a large open white component with a
        # sub-7 px raster pocket is a real dense junction rather than a lone
        # tangent artifact.
        if (status == Status.REVIEW and gap <= 7.0 and part_count >= 2 and
                math.isfinite(geom_gap) and geom_gap < 2.0 and
                not _has_near_no_fit_zone()):
            _compsj, _ownerj, _badj, _distj = _zone_info()
            _cxj = int(round(center[0] * _Q03_SCALE))
            _cyj = int(round(center[1] * _Q03_SCALE))
            _cidj = (_ownerj[_cyj * _Q03_W + _cxj]
                     if 0 <= _cxj < _Q03_W and 0 <= _cyj < _Q03_W else -1)
            if _cidj >= 0 and _compsj[_cidj][1] >= 50.0:
                status = Status.FAIL

        # A sustained parallel gap confirmed by geometry below 8 px is a real
        # narrow pocket even when raster quantization rounds gap above 7 px.
        # Applied last so suppression logic is never bypassed.
        if (status == Status.REVIEW and 7.0 < gap < _Q03_MIN_CLEAR and
                part_count >= 2 and math.isfinite(geom_gap) and
                abs(geom_gap - gap) <= 0.35 and tight_pairs >= 8 and
                not _has_near_no_fit_zone()):
            status = Status.FAIL

        # Diverging-start artifact: the reported point is where two lines have
        # only just begun to separate, while the same-component corridor reaches
        # an 8x8 fit with slack within a short local walk.
        if status == Status.REVIEW and not _has_near_no_fit_zone():
            _compsc, _ownerc, _badc, _distc = _zone_info()
            _cxc = int(round(center[0] * _Q03_SCALE))
            _cyc = int(round(center[1] * _Q03_SCALE))
            _cidc = (_ownerc[_cyc * _Q03_W + _cxc]
                     if 0 <= _cxc < _Q03_W and 0 <= _cyc < _Q03_W else -1)
            _fit8c = _q03_best_fit_clearance(
                _get_raster(ctx), _distc,
                {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                 'xs': [_cxc], 'ys': [_cyc], 'd': gap / 2 * _Q03_SCALE,
                 'px': _cxc, 'py': _cyc}, 8.0)
            if _fit8c < 1.0 and _q03_corridor_opens_to_fit(
                    _get_raster(ctx), _distc, _ownerc, _cidc,
                    center, max_steps=80, min_fit=2.0):
                # Sustained dense multi-part parallel runs (e.g. papercraft)
                # are real pockets even though a local corridor opens to a fit.
                if not (part_count >= 2 and tight_pairs >= 40 and
                        math.isfinite(geom_gap) and geom_gap >= 2.0 and
                        math.isfinite(_geom20b) and _geom20b < -5.0 and
                        math.isfinite(_geom30b) and -10.0 <= _geom30b and
                        _geom30b <= _geom20b + 1.0):
                    continue

        # Sustained near-parallel gap (>=9 near-minimum pairs) with positive
        # local clearance and no flat deep overlap is a real dense pocket.
        if (status == Status.REVIEW and part_count >= 2 and
                not _has_near_no_fit_zone() and
                tight_pairs >= 9 and math.isfinite(geom_gap) and
                geom_gap >= -1.0 and math.isfinite(_geom30b) and
                _geom30b >= -10.0):
            status = Status.FAIL

        # A single stroked subpath with no parallel partner and only a tiny
        # local white pocket is raster rounding of one curved stroke, not two
        # lines close together.
        if (status == Status.REVIEW and part_count == 1 and
                not _has_near_no_fit_zone()):
            _compss, _owners, _bads, _dists = _zone_info()
            _cxs = int(round(center[0] * _Q03_SCALE))
            _cys = int(round(center[1] * _Q03_SCALE))
            _cids = (_owners[_cys * _Q03_W + _cxs]
                     if 0 <= _cxs < _Q03_W and 0 <= _cys < _Q03_W else -1)
            _maxds = _compss[_cids][1] if _cids >= 0 else 0.0
            _fit8s = _q03_best_fit_clearance(
                _get_raster(ctx), _dists,
                {'x': center[0] * _Q03_SCALE, 'y': center[1] * _Q03_SCALE,
                 'xs': [_cxs], 'ys': [_cys], 'd': gap / 2 * _Q03_SCALE,
                 'px': _cxs, 'py': _cys}, 8.0)
            # mixplorer_beta-like enclosed self-contour waist/neck: one
            # continuous figure pinches below 8x8 with no local 8x8 fit.
            # Keep only the tight/bounded case as FAIL.
            _area_s = len(_compss[_cids][0]) if _cids >= 0 else 0
            _tb_s = _compss[_cids][2] if _cids >= 0 else True
            _self_contour_neck = (
                _cids >= 0 and not _tb_s and
                gap <= 7.0 and _fit8s <= 1.0 and
                12.0 <= _maxds <= 14.0 and 1500 <= _area_s <= 5000
            )
            if _self_contour_neck:
                status = Status.FAIL
            elif _fit8s < 1.0 and _maxds <= 10.0:
                continue

        # Multi-part junction whose wider vector context is flat deep overlap
        # and whose local clearance has collapsed: crossing, not a narrow gap.
        if (status == Status.REVIEW and part_count >= 2 and
                not _has_near_no_fit_zone() and
                math.isfinite(geom_gap) and geom_gap <= 1.0 and
                math.isfinite(_geom30b) and _geom30b <= -10.5):
            continue

        return [Finding(Q03Outcomes.LINES_TOO_CLOSE,
                        {"gap": _fmt_size(gap),
                         "x": _fmt_size(center[0]),
                         "y": _fmt_size(center[1])},
                        status)]

    return []

# --- Q04: visual alignment (shape-aware) ---
_Q04_CENTER = 96.0
_Q04_PRIMITIVE_COVERAGE = 0.75  # share of the icon bbox a primitive must cover
_Q04_PRIMITIVE_TOL = 0.75       # px: max(|dx|, |dy|) of a dominant primitive
_Q04_EXCESS_TOL = 6.0           # px: offset beyond the shape's own asymmetry
_Q04_GROSS_TOL = 14.5           # px: absolute bbox offset that is always wrong
_Q04_SYMMETRY_NEAR = 0.3        # px: centroid~bbox; the mass justifies no shift
_Q04_DRIFT_MIN = 0.75           # px: smaller drift is a rasterization artefact
_Q04_DRIFT_MAX = 2.5            # px: larger drift is no longer a subtle case
_Q04_TRACK_TOL = 2.1            # px: ink center still follows its own bbox
_Q04_TRACK_TOL_LOOSE = 3.2      # px: wider tolerance, confirmed by a robust bbox
_Q04_TRACK_ROBUST = 2.5         # px: robust bbox offset that supports the shift
_Q04_TRACK_TRIM = 0.05          # share of ink trimmed on each side for the robust bbox
_Q04_TRACK_OFFSET = 4.0         # px: bbox offset no longer excused when symmetric
_Q04_TRACK_ASPECT = 0.85        # near-square silhouette (no wide/tall excuse)
_Q04_FAR_OFFSET = 4.0           # px: bbox and ink both shifted the same way
_Q04_FAR_MASS = 12.0            # px: ink center far from the canvas center
_Q04_PINNED = 158.5             # px: axis nearly spans the canvas
_Q04_PRIMITIVES = tuple(t for t in (Circle, Ellipse, Rect) if t is not None)


@dataclass(frozen=True)
class _Q04Box:
    min_x: float
    min_y: float
    max_x: float
    max_y: float


def _q04_element_bbox(el) -> Optional[_Q04Box]:
    """Element bbox including half of its stroke, in px."""
    try:
        sw = float(el.values.get('stroke-width', 0) or 0)
    except (AttributeError, TypeError, ValueError):
        sw = 0.0
    try:
        b = el.bbox()
    except (AttributeError, TypeError):
        return None
    if not b:
        return None
    return _Q04Box(b[0] - sw / 2, b[1] - sw / 2, b[2] + sw / 2, b[3] + sw / 2)


def _q04_overall_bbox(svg) -> Optional[_Q04Box]:
    boxes = [_q04_element_bbox(el) for el in svg.elements()
             if not isinstance(el, SVG)]
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return _Q04Box(min(b.min_x for b in boxes), min(b.min_y for b in boxes),
                   max(b.max_x for b in boxes), max(b.max_y for b in boxes))


def _q04_dominant_primitive_offset(
        svg, whole: Optional[_Q04Box] = None) -> Optional[tuple[float, float]]:
    """Center offset of the largest circle/ellipse/rect, in px.

    Only a primitive that forms the whole silhouette counts: every other
    element must lie inside it.  Such a symmetric shape has no optical reason
    to leave the geometric center (e.g. the oval in mercado_libre), while a
    circle with a tail or a stand legitimately sits off-center.
    """
    if not _Q04_PRIMITIVES:
        return None
    whole = whole or _q04_overall_bbox(svg)
    if whole is None:
        return None
    width = whole.max_x - whole.min_x
    height = whole.max_y - whole.min_y
    if width <= 0 or height <= 0:
        return None
    boxes = [(el, _q04_element_bbox(el)) for el in svg.elements()
             if not isinstance(el, SVG)]
    boxes = [(el, b) for el, b in boxes if b is not None]
    best: Optional[tuple[float, tuple[float, float]]] = None
    for el, box in boxes:
        if not isinstance(el, _Q04_PRIMITIVES):
            continue
        coverage = min((box.max_x - box.min_x) / width,
                       (box.max_y - box.min_y) / height)
        if coverage < _Q04_PRIMITIVE_COVERAGE:
            continue
        if any(o.min_x < box.min_x - 1 or o.max_x > box.max_x + 1 or
               o.min_y < box.min_y - 1 or o.max_y > box.max_y + 1
               for _, o in boxes):
            continue
        center = ((box.min_x + box.max_x) / 2 - _Q04_CENTER,
                  (box.min_y + box.max_y) / 2 - _Q04_CENTER)
        if best is None or coverage > best[0]:
            best = (coverage, center)
    return None if best is None else best[1]


def _q04_ink_center(mask: bytearray) -> Optional[tuple[float, float]]:
    sx = sy = count = 0
    for i, ink in enumerate(mask):
        if not ink:
            continue
        sx += i % _Q02_W
        sy += i // _Q02_W
        count += 1
    if not count:
        return None
    return (sx / count / _Q02_SCALE, sy / count / _Q02_SCALE)


def _q04_robust_center(mask: bytearray,
                       trim: float = _Q04_TRACK_TRIM) -> Optional[tuple[float, float]]:
    """Center of the bbox that keeps the middle (1 - 2 * trim) of the ink.

    Thin appendages barely move it, so an offset of this bbox is a shift of the
    icon body rather than of a protruding detail.
    """
    xs = [0] * _Q02_W
    ys = [0] * _Q02_W
    count = 0
    for i, ink in enumerate(mask):
        if not ink:
            continue
        xs[i % _Q02_W] += 1
        ys[i // _Q02_W] += 1
        count += 1
    if not count:
        return None
    lo = int(count * trim)
    hi = count - 1 - lo

    def value_at(index: int, histogram: list) -> int:
        seen = 0
        for value, hits in enumerate(histogram):
            seen += hits
            if seen > index:
                return value
        return len(histogram) - 1

    return ((value_at(lo, xs) + value_at(hi, xs)) / 2 / _Q02_SCALE - _Q04_CENTER,
            (value_at(lo, ys) + value_at(hi, ys)) / 2 / _Q02_SCALE - _Q04_CENTER)


def _q04_analyze(svg, mask: Optional[bytearray] = None) -> Optional[tuple[int, float, float]]:
    """Return (stage, dx, dy); stage 1 = hard error, stage 2 = needs a check."""
    whole = _q04_overall_bbox(svg)
    if whole is None:
        return None
    box = ((whole.min_x + whole.max_x) / 2 - _Q04_CENTER,
           (whole.min_y + whole.max_y) / 2 - _Q04_CENTER)
    if mask is None:
        mask = _q02_rasterize(svg)
    mass = _q04_ink_center(mask)
    if mass is None:
        return None
    bx, by = box
    mx, my = mass[0] - _Q04_CENTER, mass[1] - _Q04_CENTER
    rel_x, rel_y = mx - bx, my - by
    offset = max(abs(bx), abs(by))
    asymmetry = math.hypot(rel_x, rel_y)
    width = whole.max_x - whole.min_x
    height = whole.max_y - whole.min_y
    aspect = min(width, height) / max(width, height) if max(width, height) else 0.0

    prim_off = _q04_dominant_primitive_offset(svg, whole)
    if (prim_off is not None and
            max(abs(prim_off[0]), abs(prim_off[1])) > _Q04_PRIMITIVE_TOL):
        return 1, prim_off[0], prim_off[1]

    # Allow offset only as far as the shape's own asymmetry explains; hard-flag
    # gross absolute offsets.
    dx_excess = abs(bx) - abs(rel_x)
    dy_excess = abs(by) - abs(rel_y)
    if offset > _Q04_GROSS_TOL or max(dx_excess, dy_excess) > _Q04_EXCESS_TOL:
        return 1, bx, by

    # A near-square bbox whose ink stays centered inside it has no optical
    # reason to be shifted: the whole silhouette is simply off the center.
    if aspect >= _Q04_TRACK_ASPECT and offset >= _Q04_TRACK_OFFSET:
        track = max(abs(rel_x), abs(rel_y))
        if track <= _Q04_TRACK_TOL:
            return 1, bx, by
        # Slightly off-center ink can still be a real shift.  Accept it only
        # when the robust bbox agrees: otherwise the offset comes from a small
        # appendage (e.g. a badge on one side) while the body stays centered.
        if track <= _Q04_TRACK_TOL_LOOSE:
            robust = _q04_robust_center(mask)
            if robust is not None and max(abs(robust[0]), abs(robust[1])) >= _Q04_TRACK_ROBUST:
                return 1, bx, by

    # Both the bbox and the ink are far from the center in the same direction:
    # that is too much shift to pass as an optical correction.
    if ((width < _Q04_PINNED and abs(bx) >= _Q04_FAR_OFFSET and
         abs(mx) >= _Q04_FAR_MASS) or
            (height < _Q04_PINNED and abs(by) >= _Q04_FAR_OFFSET and
             abs(my) >= _Q04_FAR_MASS)):
        return 1, bx, by

    if asymmetry <= _Q04_SYMMETRY_NEAR and _Q04_DRIFT_MIN < offset <= _Q04_DRIFT_MAX:
        return 2, bx, by
    return None


class Q04Outcomes:
    GEOMETRIC_OFF = Outcome("GEOMETRIC_OFF", "Icon off the geometric center",
                            "alignment: off")
    OPTICAL_OFF = Outcome("OPTICAL_OFF", "Alignment needs a check",
                          "alignment: needs check")


@register_rule(id="Q04", name="Visual alignment", outcomes=Q04Outcomes,
               description="Checks that the visual bounding box, and any dominant "
                           "symmetric shape, is centered; subtle drift is advisory.",
               category="Quality")
def rule_visual_alignment(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    if max_speed < Speed.SLOW or ctx.svg_doc is None:
        return []

    result = _q04_analyze(ctx.svg_doc, _get_raster(ctx))
    if result is None:
        return []

    stage, _dx, _dy = result
    if stage == 1:
        return [Finding(Q04Outcomes.GEOMETRIC_OFF, {}, Status.FAIL)]
    return [Finding(Q04Outcomes.OPTICAL_OFF, {}, Status.REVIEW)]


class O01Outcomes:
    TOO_LARGE = Outcome("TOO_LARGE", "SVG too large", "size: {size} KB")


@register_rule(id="O01", name="SVG size", outcomes=O01Outcomes,
               description="Flags SVGs larger than 3KB.", category="Optimization")
def rule_svg_size(ctx: CheckContext, max_speed: Speed) -> List[Finding]:
    size_kb = len(ctx.raw_content.encode('utf-8')) / 1024
    if size_kb > 3:
        return [Finding(O01Outcomes.TOO_LARGE, {"size": round(size_kb, 1)}, Status.FAIL)]
    return []


# --- Output System (Modular) ---

class OutputHandler(ABC):
    """Base class for modular output formats."""

    def __init__(self, dest: Any = sys.stdout, verbose: bool = False):
        self.dest = dest
        self.verbose = verbose
        self.failed_count = 0

    @abstractmethod
    def start(self): pass

    @abstractmethod
    def process(self, report: FileReport): pass

    @abstractmethod
    def finish(self): pass


class ConsoleOutput(OutputHandler):
    COLORS = {
        Status.PASS: "\033[92m",  # Green
        Status.WARN: "\033[93m",  # Yellow
        Status.FAIL: "\033[91m",  # Red
        Status.REVIEW: "\033[95m",  # Magenta
    }
    RESET = "\033[0m"

    def start(self):
        pass

    def process(self, report: FileReport):
        if report.error:
            print(f"{self.COLORS[Status.FAIL]}ERR{self.RESET} {report.file_path}: {report.error}",
                  file=self.dest)
            self.failed_count += 1
            return

        actionable = [r for r in report.results if r.status != Status.PASS]
        if any(r.status == Status.FAIL for r in report.results):
            self.failed_count += 1

        if not self.verbose and not actionable:
            return

        print(f"\n{report.file_path}", file=self.dest)
        for r in report.results:
            if not self.verbose and r.status == Status.PASS:
                continue
            color = self.COLORS.get(r.status, "")
            timing = f" ({r.duration_ms:.1f} ms)" if self.verbose else ""
            print(
                f"  [{color}{r.status.name:6}{self.RESET}] [{r.category}: {r.id}] {r.message}{timing}",
                file=self.dest)

    def finish(self):
        print(f"\nAnalysis complete. Failed files: {self.failed_count}", file=self.dest)


class JsonOutput(OutputHandler):
    def start(self):
        self.dest.write("[\n")
        self.first = True

    def process(self, report: FileReport):
        if any(r.status == Status.FAIL for r in report.results):
            self.failed_count += 1

        actionable = [r for r in report.results if r.status != Status.PASS]
        if not self.verbose and not actionable and not report.error:
            return

        if not self.first:
            self.dest.write(",\n")
        self.first = False

        data = asdict(report)
        for r in data['results']:
            r['status'] = r['status'].value

        if not self.verbose:
            data['results'] = [r for r in data['results'] if r['status'] != "PASS"]

        self.dest.write(json.dumps(data))

    def finish(self):
        self.dest.write("\n]\n")


OUTPUT_FACTORIES: Dict[str, Type[OutputHandler]] = {
    'text': ConsoleOutput,
    'json': JsonOutput,
}


# --- Worker Logic ---


def analyze_file(filepath_str: str, max_speed: Speed,
                 rule_ids: Optional[set] = None,
                 cpu_load: int = 100) -> FileReport:
    path = Path(filepath_str)
    report = FileReport(filepath_str)
    filename = path.name
    t_file_start = time.perf_counter()
    _reset_segment_caches()

    # 1. Load context
    try:
        raw = path.read_text(encoding='utf-8')
    except Exception as e:
        report.error = f"Read Error: {e}"
        return report

    ctx = CheckContext(filename=filename, raw_content=raw)

    # Lazy Load parsing based on max_speed
    if max_speed >= Speed.MEDIUM:
        try:
            ctx.xml_tree = ET.fromstring(raw)
        except ET.ParseError:
            pass  # Handled inside rules that require XML

    if max_speed >= Speed.SLOW and HAS_SVGELEMENTS and ctx.xml_tree is not None:
        try:
            from io import BytesIO
            ctx.svg_doc = SVG.parse(  # type: ignore
                BytesIO(raw.encode('utf-8')))  # type: ignore
        except Exception:
            pass

    # 2. Execute Rules sequentially
    for rule_func, rule_def in RULES_REGISTRY:
        if rule_ids is not None and rule_def.id not in rule_ids:
            continue
        t0 = time.perf_counter()

        try:
            findings = rule_func(ctx, max_speed)
        except Exception as e:
            findings = [Finding(Outcome("EXCEPTION", "Rule Exception", str(e)), status=Status.FAIL)]

        # Prefer a single fill message in reports when fill is present.
        if rule_def.id == "C06":
            outcome_ids = {f.outcome.id for f in findings}
            if "HAS_FILL" in outcome_ids and "IMPLICIT_FILL" in outcome_ids:
                findings = [f for f in findings if f.outcome.id != "IMPLICIT_FILL"]

        dt = (time.perf_counter() - t0) * 1000

        if not findings:
            report.results.append(CheckResult(
                id=rule_def.id,
                name=rule_def.name,
                category=rule_def.category,
                status=Status.PASS,
                duration_ms=dt
            ))
            continue

        for f in findings:
            status = f.status
            msg = f.outcome.output.format(**f.metadata)

            report.results.append(CheckResult(
                id=rule_def.id,
                name=rule_def.name,
                category=rule_def.category,
                status=status,
                outcome_id=f.outcome.id,
                outcome_name=f.outcome.name,
                message=msg,
                metadata=f.metadata,
                duration_ms=dt
            ))

    if cpu_load < 100:
        cpu_load = max(1, min(100, int(cpu_load)))
        busy = time.perf_counter() - t_file_start
        pause = busy * (100 - cpu_load) / cpu_load
        if pause > 0:
            time.sleep(pause)

    return report


# --- Main ---


def _parse_rule_list(values: Optional[List[str]]) -> List[str]:
    """Flatten repeated or comma-separated rule arguments."""
    rules: List[str] = []
    for value in values or []:
        for part in value.split(","):
            rule = part.strip().upper()
            if rule and rule not in rules:
                rules.append(rule)
    return rules


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def _load_report(report_path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"Report not found: {report_path}", file=sys.stderr)
        raise SystemExit(2)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Cannot read report {report_path}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    if not isinstance(data, dict):
        print(f"Invalid report: {report_path}", file=sys.stderr)
        raise SystemExit(2)
    if not isinstance(data.get("icons", []), list):
        print(f"Invalid report, 'icons' is not a list: {report_path}",
              file=sys.stderr)
        raise SystemExit(2)
    return data


def _svg_index(svgs_dir: Path) -> Dict[str, Path]:
    index: Dict[str, Path] = {}
    for path in svgs_dir.rglob("*.svg"):
        index.setdefault(path.name, path)
    return index


def _report_targets(data: Dict[str, Any], svgs_dir: Path,
                    rules: List[str]) -> tuple[List[str], List[str], int]:
    """Select SVGs listed in a low-quality report for the given rules."""
    by_name = _svg_index(svgs_dir)

    selected: List[str] = []
    missing: List[str] = []
    seen: set[str] = set()
    for icon in data.get("icons", []):
        if not isinstance(icon, dict):
            continue
        problems = icon.get("problems")
        if not isinstance(problems, list):
            continue
        if not any(rule in problems for rule in rules):
            continue
        name = icon.get("file")
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        path = by_name.get(name)
        if path is None:
            missing.append(name)
            continue
        selected.append(_display_path(path))
    return selected, missing, len(seen)


_REPORT_PREFIX_ORDER = {"C": 0, "Q": 1, "O": 2, "ERROR": 3}


def _report_rule_key(rule_id: str) -> tuple:
    match = re.fullmatch(r"([A-Z]+)(\d+)", rule_id)
    if not match:
        return (99, 0, rule_id)
    prefix, number = match.groups()
    return (_REPORT_PREFIX_ORDER.get(prefix, 50), int(number), prefix)


def _outcome_patterns(rule_def: RuleDefinition) -> List[re.Pattern]:
    outcomes = rule_def.outcomes
    values = (outcomes.values() if isinstance(outcomes, dict)
              else vars(outcomes).values())
    patterns = []
    for outcome in values:
        if not isinstance(outcome, Outcome):
            continue
        pieces = re.split(r"\{[^}]*\}", outcome.output)
        regex = ".*?".join(re.escape(piece) for piece in pieces)
        patterns.append(re.compile("^" + regex + r"(?: \(review\))?$"))
    return patterns


def _rule_reported(result: CheckResult) -> bool:
    if not result.message:
        return False
    if result.id in {"Q02", "Q03", "Q04"}:
        return result.status in (Status.FAIL, Status.REVIEW)
    return result.status == Status.FAIL


def _result_feedback(result: CheckResult) -> str:
    message = result.message or ""
    if result.status == Status.REVIEW and result.id not in {"Q03", "Q04"}:
        return f"{message} (review)"
    return message


def _rule_feedback(results: List[CheckResult]) -> List[str]:
    """Build feedback lines the same way low_quality_icons.py does."""
    items = []
    seen = set()
    for result in results:
        feedback = _result_feedback(result)
        advisory = result.status == Status.REVIEW
        key = (feedback, result.category, advisory)
        if key in seen:
            continue
        seen.add(key)
        items.append((advisory, feedback))
    items.sort(key=lambda item: item[0])
    return [feedback for _advisory, feedback in items]


def _feedback_owners(line: str, problems: List[str],
                     patterns_by_rule: Dict[str, List[re.Pattern]]) -> set:
    return {
        rule for rule in problems
        if any(pattern.match(line)
               for pattern in patterns_by_rule.get(rule, []))
    }


def _problem_names(problems: List[str], feedback: List[str],
                   rule_names: Dict[str, str]) -> List[str]:
    names: List[str] = []
    for rule in problems:
        if rule == "C06":
            has_color = any(text.lower().startswith("color:") for text in feedback)
            has_fill = any("fill:" in text.lower() for text in feedback)
            if has_color:
                names.append("Color")
            if has_fill or not has_color:
                names.append("Fill")
            continue
        names.append(rule_names.get(rule, rule))

    unique: List[str] = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return unique


def _observed_rule_names(icons: List[Any]) -> Dict[str, str]:
    names: Dict[str, str] = {}
    for icon in icons:
        if not isinstance(icon, dict):
            continue
        problems = icon.get("problems")
        problem_names = icon.get("problem_names")
        if (isinstance(problems, list) and isinstance(problem_names, list)
                and len(problems) == len(problem_names)):
            for rule, name in zip(problems, problem_names):
                if isinstance(rule, str) and isinstance(name, str):
                    names.setdefault(rule, name)
    return names


def _update_report(data: Dict[str, Any], reports: List[FileReport],
                   rules: List[str], *, all_scope: bool,
                   rule_names: Dict[str, str],
                   patterns_by_rule: Dict[str, List[re.Pattern]],
                   total_icons: Optional[int] = None) -> Dict[str, int]:
    """Apply rule results to a low-quality report in place."""
    by_file: Dict[str, Dict[str, Any]] = {}
    for icon in data.get("icons", []):
        if isinstance(icon, dict) and isinstance(icon.get("file"), str):
            by_file[icon["file"]] = icon
    old_names = set(by_file)

    stats = {"flagged": 0, "clean": 0, "errors": 0,
             "updated": 0, "removed": 0, "added": 0}

    for report in reports:
        if report.error:
            stats["errors"] += 1
            continue

        name = Path(report.file_path).name
        entry = by_file.get(name)
        hits = {
            rule: [result for result in report.results
                   if result.id == rule and _rule_reported(result)]
            for rule in rules
        }
        if any(hits.values()):
            stats["flagged"] += 1
        else:
            stats["clean"] += 1

        if entry is None and not all_scope:
            continue

        if entry is None:
            problems: List[str] = []
            feedback: List[str] = []
        else:
            problems = [p for p in entry.get("problems", []) if isinstance(p, str)]
            feedback = [f for f in entry.get("feedback", []) if isinstance(f, str)]

        old_problems = list(problems)
        changed = False

        for rule in rules:
            present = rule in problems
            current = _rule_feedback(hits[rule])
            if hits[rule]:
                if not present:
                    problems.append(rule)
                    feedback.extend(current)
                    changed = True
                else:
                    owned = [
                        line for line in feedback
                        if _feedback_owners(line, old_problems,
                                            patterns_by_rule) == {rule}
                    ]
                    if sorted(owned) != sorted(current):
                        feedback = [line for line in feedback
                                    if line not in owned]
                        feedback.extend(current)
                        changed = True
            elif present:
                problems.remove(rule)
                feedback = [
                    line for line in feedback
                    if _feedback_owners(line, old_problems,
                                        patterns_by_rule) != {rule}
                ]
                changed = True

        if entry is not None and not changed:
            continue

        if not problems:
            if entry is not None:
                del by_file[name]
                stats["removed"] += 1
            continue

        if entry is None:
            entry = {"file": name}
            stats["added"] += 1
        else:
            stats["updated"] += 1

        problems = sorted(problems, key=_report_rule_key)
        entry["problems"] = problems
        entry["group"] = "".join(problems)
        entry["feedback"] = feedback
        entry["problem_names"] = _problem_names(problems, feedback, rule_names)
        by_file[name] = entry

    data["icons"] = sorted(by_file.values(), key=lambda icon: icon["file"])

    summary = data.setdefault("summary", {})
    if isinstance(summary, dict):
        groups: Dict[str, int] = {}
        for icon in data["icons"]:
            group = icon.get("group", "")
            groups[group] = groups.get(group, 0) + 1
        summary["problem_icons"] = len(data["icons"])
        if groups:
            summary["groups"] = dict(sorted(groups.items()))
        else:
            summary.pop("groups", None)
        if total_icons is not None:
            summary["total_icons"] = total_icons

    recheck = data.setdefault("recheck", {})
    if not isinstance(recheck, dict):
        recheck = {}
        data["recheck"] = recheck
    remaining = recheck.get("remaining", [])
    if not isinstance(remaining, list):
        remaining = []
    remaining = [name for name in remaining
                 if isinstance(name, str) and name in by_file]
    remaining.extend(sorted(set(by_file) - old_names))
    recheck["remaining"] = sorted(set(remaining))

    data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return stats


def _write_report(report_path: Path, data: Dict[str, Any]) -> None:
    tmp_path = report_path.with_name(report_path.name + ".tmp")
    tmp_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    tmp_path.replace(report_path)


def main():
    parser = argparse.ArgumentParser(
        description="SVG Linter & Optimizer",
        epilog=(
            "Examples:\n"
            "  python3 lint_icons.py svgs/\n"
            "  python3 lint_icons.py --recheck C09\n"
            "  python3 lint_icons.py --recheck C09 --all\n"
            "  python3 lint_icons.py --full\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("inputs", nargs="*",
                        help="One or more SVG files and/or directories")
    parser.add_argument("--verbose", action="store_true",
                        help="Show all checks, including PASS")
    parser.add_argument("--format", choices=OUTPUT_FACTORIES.keys(),
                        default="text", help="Output format")
    parser.add_argument(
        "--output-file", help="Write output to file instead of stdout")
    parser.add_argument(
        "--speed", choices=["fast", "medium", "slow"], default="slow", help="Max check complexity")
    parser.add_argument("--workers", type=int, default=4,
                        help="Parallel processes")
    parser.add_argument("--cpu-load", type=int, default=100, metavar="PCT",
                        help="Target CPU load in percent (1-100). Adds a pause "
                             "after each check so busy/(busy+pause) ~= PCT. "
                             "Use with --workers 1 for predictable total load.")
    parser.add_argument(
        "--rule", action="append", metavar="RULE",
        help="Run only selected rule(s). Repeat or comma-separate.")
    parser.add_argument(
        "--recheck", action="append", metavar="RULE",
        help="Recheck icons listed for this problem in low-quality-icons.json "
             "and update the report. Repeat or comma-separate for several "
             "rules.")
    parser.add_argument(
        "--all", action="store_true",
        help="With --recheck, scan every SVG instead of only the listed icons. "
             "Only the selected rules are updated; use --full for all rules.")
    parser.add_argument(
        "--full", action="store_true",
        help="Scan every SVG against all rules and update the report. "
             "Shorthand for --recheck <all rules> --all.")
    parser.add_argument(
        "--report",
        default=str(Path(__file__).resolve().parent / "low-quality-icons.json"),
        help="Report used by --recheck/--full (default: low-quality-icons.json "
             "next to this script).")

    args = parser.parse_args()

    if args.full and (args.recheck or args.inputs):
        parser.error(
            "--full cannot be combined with --recheck or positional inputs")
    if args.full:
        args.all = True
    if args.recheck and args.inputs:
        parser.error("--recheck cannot be combined with positional inputs")
    if args.all and not (args.recheck or args.full):
        parser.error("--all requires --recheck or --full")
    if not args.inputs and not (args.recheck or args.full):
        parser.error("the following arguments are required: inputs")
    if not (1 <= args.cpu_load <= 100):
        parser.error("--cpu-load must be between 1 and 100")

    known_rules = {rule_def.id for _func, rule_def in RULES_REGISTRY}
    if args.full:
        recheck_rules = [rule_def.id for _func, rule_def in RULES_REGISTRY]
    else:
        recheck_rules = _parse_rule_list(args.recheck)
    selected_rules = _parse_rule_list(getattr(args, 'rule', None))
    unknown = sorted((set(recheck_rules) | set(selected_rules)) - known_rules)
    if unknown:
        parser.error(f"unknown rule(s): {', '.join(unknown)}")
    if recheck_rules and selected_rules:
        parser.error("--rule cannot be combined with --recheck/--full")
    only_rules = set(recheck_rules or selected_rules) or None

    speed_map = {
        "fast": Speed.FAST,
        "medium": Speed.MEDIUM,
        "slow": Speed.SLOW
    }
    max_speed = Speed.SLOW if (recheck_rules or only_rules) else speed_map[args.speed]

    files: List[str] = []
    seen: set[str] = set()
    for raw_input in args.inputs:
        input_path = Path(raw_input)
        if input_path.is_file():
            candidates = [input_path]
        elif input_path.is_dir():
            candidates = list(input_path.rglob("*.svg"))
        else:
            print(f"Input not found: {input_path}")
            sys.exit(2)

        for candidate in candidates:
            candidate_str = str(candidate)
            if candidate_str in seen:
                continue
            seen.add(candidate_str)
            files.append(candidate_str)

    if recheck_rules:
        report_data = _load_report(Path(args.report))
        svgs_dir = Path(__file__).resolve().parent / "svgs"
        if not svgs_dir.is_dir():
            print(f"SVG directory not found: {svgs_dir}", file=sys.stderr)
            sys.exit(2)

        listed_paths, missing, listed = _report_targets(
            report_data, svgs_dir, recheck_rules)

        if args.all:
            all_paths = sorted(
                path for path in svgs_dir.rglob("*.svg") if path.is_file())
            names_seen: set[str] = set()
            duplicates: set[str] = set()
            for path in all_paths:
                if path.name in names_seen:
                    duplicates.add(path.name)
                names_seen.add(path.name)
            if duplicates:
                preview = ", ".join(sorted(duplicates)[:10])
                print(
                    f"Duplicate SVG filenames cannot be updated by basename: "
                    f"{preview}",
                    file=sys.stderr)
                sys.exit(2)
            files = [_display_path(path) for path in all_paths]
            if args.full:
                print(
                    f"Full recheck: scanning all {len(files)} SVG(s) against "
                    f"all {len(recheck_rules)} rule(s) in {svgs_dir}.",
                    file=sys.stderr)
            else:
                print(
                    f"Recheck {', '.join(recheck_rules)}: scanning all "
                    f"{len(files)} SVG(s) in {svgs_dir}.",
                    file=sys.stderr)
        else:
            files = listed_paths
            print(
                f"Recheck {', '.join(recheck_rules)}: report lists {listed} "
                f"icon(s), {len(listed_paths)} found, {len(missing)} missing.",
                file=sys.stderr)
            if missing:
                preview = ", ".join(missing[:10])
                if len(missing) > 10:
                    preview += ", ..."
                print(f"Missing from {svgs_dir}: {preview}", file=sys.stderr)

    if not files:
        print("No SVG files found.")
        sys.exit(0)

    out_stream = sys.stdout
    if args.output_file:
        out_stream = open(args.output_file, 'w', encoding='utf-8')
    handler = OUTPUT_FACTORIES[args.format](
        out_stream, verbose=args.verbose)

    handler.start()

    # imap_unordered is crucial for large file counts: it yields results as they finish.
    # We use a chunksize to reduce IPC overhead.
    workers = max(1, args.workers)

    # Cap the chunk so results (and progress) stream steadily instead of
    # waiting for a huge first chunk on large scans.
    chunk_size = max(1, min(100, len(files) // (workers * 4)))
    cpu_load = max(1, min(100, int(args.cpu_load)))

    reports: List[FileReport] = []
    if args.full:
        progress_label = "Full recheck"
    elif recheck_rules:
        progress_label = "Recheck"
    else:
        progress_label = "Check"
    with ProcessPoolExecutor(max_workers=workers) as executor:
        # We use a partial or a list comprehension approach
        futures = executor.map(
            analyze_file,
            files, [max_speed] * len(files),
            [only_rules] * len(files), [cpu_load] * len(files),
            chunksize=chunk_size
        )

        for report in futures:
            reports.append(report)
            handler.process(report)
            if len(reports) % 100 == 0:
                print(
                    f"{progress_label} progress: "
                    f"{len(reports)}/{len(files)}",
                    file=sys.stderr, flush=True)

    handler.finish()

    if args.output_file:
        out_stream.close()

    if recheck_rules:
        rule_defs = {rule_def.id: rule_def for _func, rule_def in RULES_REGISTRY}
        rule_names = {
            rule_id: rule_def.name for rule_id, rule_def in rule_defs.items()
        }
        rule_names.update(_observed_rule_names(report_data.get("icons", [])))
        patterns_by_rule = {
            rule: _outcome_patterns(rule_defs[rule])
            for rule in recheck_rules
        }
        stats = _update_report(
            report_data,
            reports,
            recheck_rules,
            all_scope=args.all,
            rule_names=rule_names,
            patterns_by_rule=patterns_by_rule,
            total_icons=len(files) if args.all else None,
        )

        _write_report(Path(args.report), report_data)
        print(f"Report updated: {args.report}", file=sys.stderr)

        label = ("Full recheck" if args.full
                 else f"Recheck {', '.join(recheck_rules)}")
        print(
            f"{label}: {len(reports)} checked, "
            f"{stats['flagged']} still flagged, {stats['clean']} clean"
            + (f", {stats['errors']} error(s)" if stats["errors"] else "")
            + ".",
            file=sys.stderr,
        )
        print(
            f"Report changes: {stats['updated']} updated, "
            f"{stats['removed']} removed, {stats['added']} added.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
