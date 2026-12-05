#!/usr/bin/env python3
"""Track icons that the review bot would flag.

The review bot includes every FAIL finding and the REVIEW findings for Q02
and Q04.  Naming issues are handled by a separate checker and are excluded
here.  This script mirrors that filter and stores the result in a single
``low-quality-icons.json`` file at the repository root.

The file contains only currently problematic icons, content hashes for
incremental checks and a recheck queue.  It never stores SVG copies; the
dashboard reads the JSON and keeps the SVGs.

Typical usage:

    python3 .github/scripts/low_quality_icons.py update --limit 100
    python3 .github/scripts/low_quality_icons.py full --cpu-percent 30
    python3 .github/scripts/low_quality_icons.py status

``update`` checks new and modified icons first and fills the rest of the
batch with icons from the recheck queue.  ``full`` checks every SVG locally
and can be resumed with ``--continue`` or started at a specific icon.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
sys.path.insert(0, str(REPO_ROOT))

import lint_icons  # noqa: E402  (path is set above)

DATA_FILE_NAME = "low-quality-icons.json"
DATA_VERSION = 1
ACTION_MAX_BATCH = 100

CRITERIA = (
    "Same as the review bot: every FAIL finding, plus REVIEW findings for "
    "Q02 and Q04. Naming issues are excluded."
)

PREFIX_ORDER = {"C": 0, "Q": 1, "O": 2, "ERROR": 3}

# Rule names from "Review bot specs" in docs/design_guidelines.md.
# Keep IDs as stable machine keys; names are for dashboard filters/UI.
PROBLEM_NAMES = {
    "C01": "Canvas size",
    "C02": "Icon size",
    "C03": "Outside content",
    "C04": "Square icon size",
    "C05": "Effects",
    "C06": "Stroke weight",
    "C08": "Rounded caps",
    "C09": "Rounded joints",
    "C10": "Rounded 90° corners",
    "Q01": "Stroke weight jumps",
    "Q02": "Black spots",
    "Q03": "Density",
    "Q04": "Alignment",
    "O01": "SVG size",
    "NR01": "Orphaned file",
    "NR02": "Missing file",
    "NR03": "Naming mismatch",
    "ERROR": "Lint error",
}

# C07 has two spec rows (Color / Fill) under one rule ID.
C07_COLOR_OUTCOMES = {"NON_BLACK_STROKE"}
C07_FILL_OUTCOMES = {"IMPLICIT_FILL", "UNAUTHORIZED_FILL", "HAS_FILL"}


def problem_names_for_report(rules: List[str], outcomes_by_rule: Dict[str, Set[str]]) -> List[str]:
    names: List[str] = []
    for rule in rules:
        if rule == "C07":
            outcomes = outcomes_by_rule.get("C07", set())
            if outcomes & C07_COLOR_OUTCOMES:
                names.append("Color")
            if outcomes & C07_FILL_OUTCOMES or not (outcomes & C07_COLOR_OUTCOMES):
                # Default to Fill when C07 is present but outcome kind is unknown.
                if not (outcomes & C07_FILL_OUTCOMES) and (outcomes & C07_COLOR_OUTCOMES):
                    pass
                elif "Fill" not in names:
                    names.append("Fill")
            # If only color was detected, don't add Fill.
            if (outcomes & C07_COLOR_OUTCOMES) and not (outcomes & C07_FILL_OUTCOMES):
                names = [n for n in names if n != "Fill"]
            continue
        names.append(PROBLEM_NAMES.get(rule, rule))
    # Deduplicate while preserving order.
    seen: Set[str] = set()
    out: List[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def problem_names_from_feedback(problems: List[str], feedback: List[str]) -> List[str]:
    names: List[str] = []
    for rule in problems:
        if rule == "C07":
            has_color = any(isinstance(f, str) and f.lower().startswith("color:") for f in feedback)
            has_fill = any(isinstance(f, str) and (f.lower().startswith("fill:") or "fill:" in f.lower()) for f in feedback)
            if has_color:
                names.append("Color")
            if has_fill:
                names.append("Fill")
            if not has_color and not has_fill:
                names.append("Fill")
            continue
        names.append(PROBLEM_NAMES.get(rule, rule))
    seen: Set[str] = set()
    out: List[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out

class UserError(RuntimeError):
    """An error that should be shown without a traceback."""


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserError(f"Cannot read {path}: {exc}") from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def resolve_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def list_svgs(svgs_dir: Path) -> List[Path]:
    if not svgs_dir.is_dir():
        raise UserError(f"SVG directory not found: {svgs_dir}")
    return sorted(path for path in svgs_dir.rglob("*.svg") if path.is_file())


def rule_sort_key(rule_id: str) -> Tuple[int, int, str]:
    match = re.fullmatch(r"([A-Z]+)(\d+)", rule_id)
    if not match:
        return (99, 0, rule_id)
    prefix, number = match.groups()
    return (PREFIX_ORDER.get(prefix, 50), int(number), prefix)


def is_bot_issue(result: Any) -> bool:
    if not getattr(result, "message", ""):
        return False
    if getattr(result, "category", "") == "Naming":
        return False
    if result.status == lint_icons.Status.FAIL:
        return True
    return (
        result.status == lint_icons.Status.REVIEW
        and getattr(result, "id", "") in {"Q02", "Q04"}
    )


def icon_from_report(report: Any, source: Path) -> Optional[Dict[str, Any]]:
    """Build a compact problem entry for the dashboard."""
    items: List[Tuple[bool, str]] = []
    rules: Set[str] = set()
    outcomes_by_rule: Dict[str, Set[str]] = {}
    seen: Set[Tuple[str, str, bool]] = set()

    if getattr(report, "error", None):
        message = report.error
        items.append((False, message))
        rules.add("ERROR")
        seen.add((message, "Core", False))

    for result in report.results:
        if not is_bot_issue(result):
            continue
        advisory = result.status == lint_icons.Status.REVIEW
        message = result.message or ""
        feedback = message
        if advisory and result.id != "Q04":
            feedback = f"{message} (review)"
        key = (feedback, result.category, advisory)
        if key in seen:
            continue
        seen.add(key)
        items.append((advisory, feedback))
        rules.add(result.id)
        outcome_id = getattr(result, "outcome_id", None)
        if outcome_id:
            outcomes_by_rule.setdefault(result.id, set()).add(outcome_id)

    if not items:
        return None

    # The bot prints general findings first and advisory findings afterwards.
    items.sort(key=lambda item: item[0])

    problems = sorted(rules, key=rule_sort_key)
    return {
        "file": source.name,
        "group": "".join(problems),
        "problems": problems,
        "problem_names": problem_names_for_report(problems, outcomes_by_rule),
        "feedback": [text for _, text in items],
    }


def load_exceptions(path: Path) -> Dict[str, List[str]]:
    if not path.exists():
        return {}
    data = load_json(path, {})
    if not isinstance(data, dict):
        raise UserError(f"Exceptions file must contain a JSON object: {path}")
    return data


def apply_niceness(nice_value: int) -> None:
    if nice_value <= 0:
        return
    if not hasattr(os, "nice"):
        print("WARNING: os.nice() is unavailable; ignoring --nice", file=sys.stderr)
        return
    try:
        os.nice(nice_value)
    except OSError as exc:
        print(f"WARNING: cannot set niceness: {exc}", file=sys.stderr)


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def analyze_paths(
    paths: Sequence[Path],
    *,
    nice: int,
    cpu_percent: float,
    progress_every: int,
    exceptions: Dict[str, List[str]],
    on_icon: Optional[Callable[[int, Path, Any], None]] = None,
) -> List[Any]:
    if not paths:
        return []

    progress_every = max(1, progress_every)
    apply_niceness(nice)

    sleep_multiplier = 0.0
    if 0 < cpu_percent < 100:
        # After every icon, sleep proportionally to the time it took.
        sleep_multiplier = max(0.0, (100.0 / cpu_percent) - 1.0)

    speed = lint_icons.Speed.SLOW
    total = len(paths)
    started = time.monotonic()
    problem_count = 0
    reports: List[Any] = []

    throttle_text = ""
    if sleep_multiplier > 0:
        throttle_text = (
            f", CPU target {cpu_percent:g}% (pause ×{sleep_multiplier:.2f})"
        )

    print(
        f"Checking {total} icon(s) sequentially "
        f"(slow checks, progress every {progress_every}{throttle_text}).",
        file=sys.stderr,
    )

    for index, path in enumerate(paths, start=1):
        icon_started = time.monotonic()
        report = lint_icons.analyze_file(str(path), speed, exceptions)
        reports.append(report)
        if icon_from_report(report, path) is not None:
            problem_count += 1

        if on_icon is not None:
            on_icon(index, path, report)

        if sleep_multiplier > 0 and index < total:
            time.sleep((time.monotonic() - icon_started) * sleep_multiplier)

        if index % progress_every == 0 or index == total:
            elapsed = time.monotonic() - started
            rate = index / elapsed if elapsed > 0 else 0.0
            remaining = (total - index) / rate if rate > 0 else 0.0
            percent = (index / total * 100) if total else 100.0
            print(
                f"progress {index}/{total} ({percent:5.1f}%) | "
                f"problem icons: {problem_count} | "
                f"elapsed {format_duration(elapsed)} | "
                f"left ~{format_duration(remaining)}",
                file=sys.stderr,
            )

    return reports


def new_data() -> Dict[str, Any]:
    return {
        "version": DATA_VERSION,
        "updated_at": utc_now(),
        "criteria": CRITERIA,
        "linter_sha256": "",
        "summary": {},
        "icons": [],
        "checked": {},
        "recheck": {"remaining": []},
    }


def load_data(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return new_data()

    data = load_json(path)
    if not isinstance(data, dict):
        raise UserError(f"Invalid low-quality data file: {path}")

    icons = data.get("icons", [])
    if not isinstance(icons, list):
        raise UserError(f"Invalid icons list in {path}")
    data["icons"] = [
        normalize_icon(icon)
        for icon in icons
        if isinstance(icon, dict) and isinstance(icon.get("file"), str)
    ]
    for icon in data["icons"]:
        for key in ("first_seen", "last_seen", "last_checked"):
            icon.pop(key, None)
    data.pop("history", None)

    checked = data.get("checked", {})
    if not isinstance(checked, dict):
        raise UserError(f"Invalid checked map in {path}")
    data["checked"] = {
        str(name): str(digest) for name, digest in checked.items()
    }

    recheck = data.get("recheck", {})
    remaining = recheck.get("remaining", []) if isinstance(recheck, dict) else []
    if not isinstance(remaining, list):
        remaining = []
    data["recheck"] = {
        "remaining": [name for name in remaining if isinstance(name, str)]
    }

    data["version"] = DATA_VERSION
    data["criteria"] = CRITERIA
    return data


def normalize_icon(icon: Dict[str, Any]) -> Dict[str, Any]:
    problems = icon.get("problems")
    feedback = icon.get("feedback")
    if isinstance(problems, list):
        icon["problems"] = [p for p in problems if isinstance(p, str)]
        fb = [f for f in feedback if isinstance(f, str)] if isinstance(feedback, list) else []
        icon["problem_names"] = problem_names_from_feedback(icon["problems"], fb)
    return icon


def icons_by_file(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {icon["file"]: normalize_icon(icon) for icon in data["icons"]}


def set_summary(
    data: Dict[str, Any],
    total_icons: int,
    *,
    checked_icons: Optional[int] = None,
    start_file: Optional[str] = None,
    last_file: Optional[str] = None,
    complete: Optional[bool] = None,
) -> None:
    icons = data["icons"]
    groups: Dict[str, int] = {}
    for icon in icons:
        group = icon.get("group", "")
        groups[group] = groups.get(group, 0) + 1

    checked = len(data["checked"]) if checked_icons is None else checked_icons
    summary: Dict[str, Any] = {
        "total_icons": total_icons,
        "checked_icons": checked,
        "problem_icons": len(icons),
    }
    if groups:
        summary["groups"] = dict(sorted(groups.items()))
    if start_file is not None:
        summary["start_file"] = start_file
    if last_file is not None:
        summary["last_file"] = last_file
    if complete is not None:
        summary["complete"] = complete
    data["summary"] = summary


def save_data(path: Path, data: Dict[str, Any]) -> None:
    data["version"] = DATA_VERSION
    data["updated_at"] = utc_now()
    data["criteria"] = CRITERIA
    data["icons"] = sorted(data["icons"], key=lambda icon: icon["file"])
    checked = data["checked"]
    data["checked"] = {name: checked[name] for name in sorted(checked)}
    queue = data.get("recheck", {}).get("remaining", [])
    data["recheck"] = {"remaining": sorted(set(queue))}
    write_json(path, data)


def current_hashes(paths: Sequence[Path]) -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    for path in paths:
        if path.name in hashes:
            raise UserError(f"Duplicate SVG filename: {path.name}")
        hashes[path.name] = file_sha256(path)
    return hashes


def ensure_linter_compatible(data: Dict[str, Any], linter_sha256: str) -> None:
    previous = data.get("linter_sha256")
    if previous and previous != linter_sha256:
        raise UserError(
            "lint_icons.py changed since the last run. "
            f"Run `full` locally to rebuild {DATA_FILE_NAME}."
        )


def summarize_icons(icons: Iterable[Dict[str, Any]]) -> str:
    groups: Dict[str, int] = {}
    for icon in icons:
        group = icon.get("group", "")
        groups[group] = groups.get(group, 0) + 1
    if not groups:
        return "No problematic icons."
    return ", ".join(f"{group}: {count}" for group, count in sorted(groups.items()))


def common_paths(args: argparse.Namespace) -> Tuple[Path, Path, Path, Path]:
    return (
        resolve_path(args.json),
        resolve_path(args.svgs_dir),
        resolve_path(args.lint_script),
        resolve_path(args.exceptions),
    )


def cmd_update(args: argparse.Namespace) -> int:
    data_path, svgs_dir, lint_script, exceptions_path = common_paths(args)
    data = load_data(data_path)

    linter_sha256 = file_sha256(lint_script)
    ensure_linter_compatible(data, linter_sha256)

    paths = list_svgs(svgs_dir)
    if not paths:
        raise UserError(f"No SVG files found in {svgs_dir}")
    by_name = {path.name: path for path in paths}
    hashes = current_hashes(paths)

    icons = icons_by_file(data)
    checked = data["checked"]

    removed = sorted((set(checked) | set(icons)) - set(hashes))
    for name in removed:
        checked.pop(name, None)
        icons.pop(name, None)

    changed = sorted(
        name for name, digest in hashes.items() if checked.get(name) != digest
    )

    limit = max(0, args.limit)
    selected = changed[:limit] if limit else list(changed)
    selected_set = set(selected)

    recheck = [
        name
        for name in data["recheck"]["remaining"]
        if name in by_name and name in icons and name not in selected_set
    ]
    if not recheck and icons:
        # Start a new recheck cycle over the currently known problems.
        recheck = sorted(name for name in icons if name not in selected_set)

    if limit:
        room = max(0, limit - len(selected))
        selected.extend(recheck[:room])
    else:
        selected.extend(recheck)

    if not selected and not removed:
        print("No icons to check.", file=sys.stderr)
        print(summarize_icons(icons.values()), file=sys.stderr)
        return 0

    old_icons = dict(icons)
    new_count = 0
    fixed_count = 0

    reports = analyze_paths(
        [by_name[name] for name in selected],
        nice=args.nice,
        cpu_percent=args.cpu_percent,
        progress_every=args.progress_every,
        exceptions=load_exceptions(exceptions_path),
    )

    for name, report in zip(selected, reports):
        checked[name] = hashes[name]
        icon = icon_from_report(report, by_name[name])
        if icon is None:
            if name in old_icons:
                fixed_count += 1
            icons.pop(name, None)
            continue

        if name not in old_icons:
            new_count += 1
        icons[name] = icon

    problem_set = set(icons)
    selected_set = set(selected)
    queued = set(recheck)
    remaining = [
        name
        for name in recheck
        if name not in selected_set and name in problem_set
    ]
    # Icons that became problematic after the current cycle started still
    # join it, so every known problem is eventually rechecked.
    remaining.extend(
        sorted(
            name
            for name in problem_set
            if name not in selected_set and name not in queued
        )
    )

    data["icons"] = list(icons.values())
    data["checked"] = checked
    data["recheck"] = {"remaining": remaining}
    data["linter_sha256"] = linter_sha256
    set_summary(data, len(paths))
    save_data(data_path, data)

    pending_changes = max(0, len(changed) - len(selected_set & set(changed)))
    print(
        f"Update complete: {len(selected)} checked, {new_count} new, "
        f"{fixed_count} fixed, {len(removed)} removed.",
        file=sys.stderr,
    )
    print(f"New or modified icons left: {pending_changes}", file=sys.stderr)
    print(
        f"Recheck queue remaining: {len(remaining)}",
        file=sys.stderr,
    )
    print(summarize_icons(icons.values()), file=sys.stderr)
    print(f"Results: {data_path}", file=sys.stderr)
    return 0


def cmd_full(args: argparse.Namespace) -> int:
    data_path, svgs_dir, lint_script, exceptions_path = common_paths(args)
    data = load_data(data_path)

    paths = list_svgs(svgs_dir)
    if not paths:
        raise UserError(f"No SVG files found in {svgs_dir}")
    if len({path.name for path in paths}) != len(paths):
        raise UserError(f"Duplicate SVG filenames found in {svgs_dir}")

    linter_sha256 = file_sha256(lint_script)
    hashes = current_hashes(paths)
    names = [path.name for path in paths]
    by_name = {path.name: path for path in paths}

    data["checked"] = {
        name: digest for name, digest in data["checked"].items() if name in by_name
    }
    data["recheck"]["remaining"] = [
        name for name in data["recheck"]["remaining"] if name in by_name
    ]
    icons = {
        icon["file"]: icon
        for icon in data["icons"]
        if icon["file"] in by_name
    }

    summary = data.get("summary", {})
    resumable = (
        data.get("linter_sha256") == linter_sha256
        and summary.get("complete") is False
        and isinstance(summary.get("last_file"), str)
    )
    try:
        previous_checked = max(0, int(summary.get("checked_icons", 0) or 0))
    except (TypeError, ValueError):
        previous_checked = 0
    previous_last = summary.get("last_file")
    previous_start = summary.get("start_file")

    start_index = 0
    base_checked = 0
    last_checked: Optional[str] = None

    if args.continue_scan:
        if resumable and previous_last in by_name:
            start_index = names.index(previous_last) + 1
            base_checked = min(previous_checked, start_index)
            last_checked = previous_last
        else:
            print(
                "WARNING: no unfinished full scan for this linter version "
                "found; starting from the beginning.",
                file=sys.stderr,
            )
    elif args.start_file:
        target = Path(args.start_file).name
        if target not in by_name:
            raise UserError(f"Icon not found: {target}")
        start_index = names.index(target)
        if start_index:
            last_checked = names[start_index - 1]
        if resumable:
            base_checked = min(previous_checked, start_index)

    scan_start_index = start_index if args.start_file else 0
    if (
        args.continue_scan
        and resumable
        and isinstance(previous_start, str)
        and previous_start in by_name
    ):
        scan_start_index = names.index(previous_start)
    scan_start_name = names[scan_start_index] if names else None
    coverage_complete = scan_start_index == 0

    paths_to_check = paths[start_index:]
    if args.continue_scan or args.start_file:
        if not paths_to_check:
            print(
                "The previous scan is already at the end; "
                "finalizing existing results.",
                file=sys.stderr,
            )
        else:
            print(
                f"Starting at {paths_to_check[0].name} "
                f"({start_index + 1}/{len(paths)}).",
                file=sys.stderr,
            )

    progress_every = max(1, args.progress_every)
    processed: Set[str] = set()

    def save_partial() -> None:
        data["icons"] = list(icons.values())
        data["linter_sha256"] = linter_sha256
        set_summary(
            data,
            len(paths),
            checked_icons=min(base_checked + len(processed), len(paths)),
            start_file=scan_start_name,
            last_file=last_checked,
            complete=False,
        )
        save_data(data_path, data)

    def record(index: int, path: Path, report: Any) -> None:
        nonlocal last_checked
        data["checked"][path.name] = hashes[path.name]
        processed.add(path.name)
        last_checked = path.name

        icon = icon_from_report(report, path)
        if icon is None:
            icons.pop(path.name, None)
        else:
            icons[path.name] = icon

        if index % progress_every == 0:
            save_partial()

    try:
        analyze_paths(
            paths_to_check,
            nice=args.nice,
            cpu_percent=args.cpu_percent,
            progress_every=args.progress_every,
            exceptions=load_exceptions(exceptions_path),
            on_icon=record,
        )
    except KeyboardInterrupt:
        save_partial()
        raise

    checked_count = min(base_checked + len(processed), len(paths))
    complete = coverage_complete and checked_count >= len(paths)

    data["icons"] = list(icons.values())
    data["linter_sha256"] = linter_sha256
    data["recheck"] = {"remaining": [] if complete else data["recheck"]["remaining"]}
    set_summary(
        data,
        len(paths),
        checked_icons=checked_count,
        start_file=scan_start_name,
        last_file=last_checked,
        complete=complete,
    )
    save_data(data_path, data)

    print(
        f"Checked {checked_count}/{len(paths)} icons, "
        f"{len(icons)} problematic.",
        file=sys.stderr,
    )
    if not complete:
        print(
            "Results are partial: some icons before the start position "
            "were not checked.",
            file=sys.stderr,
        )
    print(summarize_icons(icons.values()), file=sys.stderr)
    print(f"Results: {data_path}", file=sys.stderr)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    data_path, svgs_dir, lint_script, _ = common_paths(args)
    data = load_data(data_path)

    paths = list_svgs(svgs_dir)
    hashes = current_hashes(paths)
    icons = icons_by_file(data)
    checked = data["checked"]
    linter_sha256 = file_sha256(lint_script)

    changed = sorted(
        name for name, digest in hashes.items() if checked.get(name) != digest
    )
    removed = sorted((set(checked) | set(icons)) - set(hashes))
    remaining = data["recheck"]["remaining"]

    print(f"SVG files in repository: {len(paths)}")
    print(f"Checked icons in JSON: {len(checked)}")
    print(f"Problem icons in JSON: {len(icons)}")
    print(f"New or modified icons pending: {len(changed)}")
    print(f"Deleted icons pending removal: {len(removed)}")
    print(f"Recheck queue remaining: {len(remaining)}")
    if data.get("linter_sha256") not in (None, "", linter_sha256):
        print("WARNING: lint_icons.py changed; run `full` locally.")
    print(summarize_icons(icons.values()))
    return 0


def add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        default=str(REPO_ROOT / DATA_FILE_NAME),
        help=f"Low quality data file (default: {DATA_FILE_NAME}).",
    )
    parser.add_argument(
        "--svgs-dir",
        default=str(REPO_ROOT / "svgs"),
        help="Directory with source SVG files (default: svgs).",
    )
    parser.add_argument(
        "--lint-script",
        default=str(REPO_ROOT / "lint_icons.py"),
        help="Path to lint_icons.py, used for its SHA-256 fingerprint.",
    )
    parser.add_argument(
        "--exceptions",
        default=str(REPO_ROOT / "exceptions.json"),
        help="Exceptions file passed to lint_icons (default: exceptions.json).",
    )
    parser.add_argument(
        "--nice",
        type=int,
        default=0,
        help="Increase process niceness to lower CPU priority (default: 0).",
    )
    parser.add_argument(
        "--cpu-percent",
        type=float,
        default=0.0,
        help=(
            "Target total CPU usage in percent, implemented with pauses "
            "between icons (0 disables; for example 30)."
        ),
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=50,
        help="Print progress every N icons (default: 50).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Track SVGs that the review bot would flag. "
            "The result is stored in a single JSON file."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    update = subparsers.add_parser(
        "update", help="Check new/modified icons and part of the recheck queue."
    )
    add_common_options(update)
    update.add_argument(
        "--limit",
        type=int,
        default=ACTION_MAX_BATCH,
        help=(
            "Maximum icons to check (default: 100; 0 checks all pending). "
            "GitHub Actions allows 1-100."
        ),
    )
    update.set_defaults(func=cmd_update)

    full = subparsers.add_parser(
        "full", help="Check every SVG locally."
    )
    add_common_options(full)
    resume = full.add_mutually_exclusive_group()
    resume.add_argument(
        "--continue",
        dest="continue_scan",
        action="store_true",
        help=(
            "Continue an interrupted full scan after the last checked icon "
            "recorded in the JSON file."
        ),
    )
    resume.add_argument(
        "--start-file",
        metavar="ICON",
        help=(
            "Start the full scan at this icon (file name or path) instead "
            "of the first icon."
        ),
    )
    full.set_defaults(func=cmd_full)

    status = subparsers.add_parser(
        "status", help="Show pending work without checking."
    )
    add_common_options(status)
    status.set_defaults(func=cmd_status)

    return parser


def validate_args(args: argparse.Namespace) -> None:
    if args.progress_every < 1:
        raise UserError("--progress-every must be at least 1")
    if not 0 <= args.cpu_percent <= 100:
        raise UserError("--cpu-percent must be between 0 and 100")
    if getattr(args, "limit", 0) < 0:
        raise UserError("--limit cannot be negative")

    if os.environ.get("GITHUB_ACTIONS") != "true":
        return

    if args.command == "full":
        raise UserError(
            "`full` is local-only and cannot run in GitHub Actions. "
            "Run it from a terminal instead."
        )
    if args.command == "status":
        return
    limit = getattr(args, "limit", 0)
    if limit < 1 or limit > ACTION_MAX_BATCH:
        raise UserError(
            f"In GitHub Actions --limit must be between 1 and {ACTION_MAX_BATCH}."
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        validate_args(args)
        if args.command in {"update", "full"}:
            if not lint_icons.HAS_SVGELEMENTS:
                raise UserError(
                    "svgelements is not installed. Run "
                    "`pip install -r .github/scripts/requirements.txt`."
                )
        return args.func(args)
    except UserError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
