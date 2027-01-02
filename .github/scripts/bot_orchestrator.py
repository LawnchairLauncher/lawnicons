import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

# --- Configuration ---
REPO_NAME = os.getenv("GITHUB_REPOSITORY")
PR_NUMBER_RAW = os.getenv("PR_NUMBER")
PR_NUMBER = int(PR_NUMBER_RAW) if PR_NUMBER_RAW else None
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
BASE_REF = os.getenv("BASE_REF")

# Assuming a standard project structure
SCRIPT_REPO_ROOT = Path(__file__).parent.parent.parent
DATA_REPO_ROOT = SCRIPT_REPO_ROOT

# We separate data repo root to prevent PWN attacks in the CI
APPFILTER_PATH = DATA_REPO_ROOT / "app/assets/appfilter.xml"
DRAWABLES_DIR = DATA_REPO_ROOT / "svgs/"
SVG_LINTER_PATH = SCRIPT_REPO_ROOT / "lint_icons.py"
NAME_CHECKER_PATH = SCRIPT_REPO_ROOT / ".github/scripts/name_checker.py"

BOT_SIGNATURE = "<!-- Linter bot report -->"
# No blocking findings; maintainers can review the PR.
BOT_OK_LABEL = "bot: ok"

DRAWABLE_RE = re.compile(r'drawable="([^"]+)"')
COMPONENT_RE = re.compile(r'component="(?:ComponentInfo[({])?([^}")]+)(?:[})])?"')
NAME_RE = re.compile(r'name="([^"]+)"')
DUPLICATES_HEADING = "## Duplicates"
SVGS_PREFIX = "svgs/"

# Icon and link limits per PR
MAX_ICONS_UNTRUSTED = 5
MAX_ICONS_TRUSTED = 10
MAX_LINKS_TRUSTED = 10
MAX_CONCURRENT_PRS_UNTRUSTED = 2
MAX_SVGS_FOR_LINT = 100
COLLABORATORS = {"x9136"}
TRUSTED_CONTRIBUTORS = {"Agroqirax", "airon-main", "asrieldashie", "Hamster45105"}

# (rule_id, outcome_id) -> spec line
SPEC_BY_RULE_OUTCOME = {
    ("C01", "WRONG_SIZE"): "canvas: 192×192 px",
    ("C01", "MISSING"): "canvas: 192×192 px",
    ("C01", "MALFORMED"): "canvas: 192×192 px",
    ("C02", "WRONG_SIZE"): "icon size: 160 px (W or H, incl. stroke)",
    ("C03", "SQUARE_TOO_BIG"): "square icon size: 154×154 px",
    ("C04", "OPACITY"): "opacity: 100%",
    ("C04", "FORBIDDEN_EFFECT"): "shadow or effect: none",
    ("C05", "FORBIDDEN_WEIGHT"): "stroke: 12 px (core)",
    ("C05", "NON_NUMERIC"): "stroke: 12 px (core)",
    ("C05", "ONLY_THIN_STROKES"): "stroke: 12 px (core)",
    ("C05", "MINIMAL_ICON"): "stroke: 12 px (core)",
    ("C06", "NON_BLACK_STROKE"): "color: #000000",
    ("C06", "IMPLICIT_FILL"): "fill: none",
    ("C06", "UNAUTHORIZED_FILL"): "fill: none",
    ("C06", "HAS_FILL"): "fill: none",
    ("C07", "BAD_CAP"): "caps and joins: rounded",
    ("C08", "BAD_JOIN"): "caps and joins: rounded",
    ("C09", "UNROUNDED"): "90° corners: rounded (6+ px)",
    ("Q01", "STROKE_DIFF"): "adjacent strokes: avoid drastic changes",
    ("Q02", "BLACK_SPOT"): "black spots: minimal",
    ("Q03", "LINES_TOO_CLOSE"): "density: 8+ px between lines",
    ("Q04", "GEOMETRIC_OFF"): "alignment: optical (shape-aware), within icon size bounds",
    ("Q04", "OPTICAL_OFF"): "alignment: optical (shape-aware), within icon size bounds",
    ("O01", "TOO_LARGE"): "size: max 3 KB",
}

# --- Main Logic ---


def configure_paths(data_repo_dir: str | None, script_repo_dir: str | None) -> None:
    """Override repository-relative paths for local testing runs."""
    global SCRIPT_REPO_ROOT, DATA_REPO_ROOT, APPFILTER_PATH, DRAWABLES_DIR, SVG_LINTER_PATH, NAME_CHECKER_PATH

    if script_repo_dir:
        SCRIPT_REPO_ROOT = Path(script_repo_dir).expanduser().resolve()
        SVG_LINTER_PATH = SCRIPT_REPO_ROOT / "lint_icons.py"
        NAME_CHECKER_PATH = SCRIPT_REPO_ROOT / ".github/scripts/name_checker.py"

    if data_repo_dir:
        DATA_REPO_ROOT = Path(data_repo_dir).expanduser().resolve()
    elif script_repo_dir:
        DATA_REPO_ROOT = SCRIPT_REPO_ROOT

    APPFILTER_PATH = DATA_REPO_ROOT / "app/assets/appfilter.xml"
    DRAWABLES_DIR = DATA_REPO_ROOT / "svgs/"


def run_git_diff(base_ref: str, *extra_args: str) -> str:
    """Run a triple-dot git diff against the base branch, failing loudly on git errors."""
    cmd = ["git", "diff", f"origin/{base_ref}...HEAD", *extra_args]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        cwd=DATA_REPO_ROOT,
    )
    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip() or "no output"
        message = f"git diff failed ({' '.join(cmd)}): {details}"
        if os.getenv("GITHUB_ACTIONS"):
            print(f"::error::{message}", file=sys.stderr)
        raise RuntimeError(message)
    return result.stdout


def get_changed_svgs(base_ref: str) -> list[str]:
    """
    Finds SVG files changed in this PR compared to the target branch.
    We use triple-dot here and in `get_added_appfilter_entries` to get only the changes
    introduced by the PR branch relative to the common ancestor.
    """
    drawables_pathspec = DRAWABLES_DIR.relative_to(DATA_REPO_ROOT).as_posix()
    diff_output = run_git_diff(
        base_ref, "--name-only", "--diff-filter=ACMR", "--", drawables_pathspec
    )
    changed_files = diff_output.strip().splitlines()
    return [
        str(DRAWABLES_DIR / Path(f).name)
        for f in changed_files if f.endswith(".svg") and (DRAWABLES_DIR / Path(f).name).exists()
    ]

def parse_appfilter_item(line: str) -> tuple[str, str, str] | None:
    """Return (drawable, component/app ID, name) for an appfilter <item> line."""
    drawable_match = DRAWABLE_RE.search(line)
    component_match = COMPONENT_RE.search(line)
    if not drawable_match or not component_match:
        return None
    name_match = NAME_RE.search(line)
    return drawable_match.group(1), component_match.group(1), (name_match.group(1) if name_match else "")


def parse_appfilter_additions(
    lines: list[str] | tuple[str, ...],
) -> tuple[list[str], list[str], list[tuple[str, str]], list[str], list[tuple[str, str]]]:
    """Return (drawables, app IDs, drawable/app-ID pairs, removed drawables, changed drawable/name pairs).

    Drawables/app IDs/entries describe *new* links (added and not a remap/reorder of the same
    component). Removed drawables describe links removed in this diff that are not remaps/reorders,
    so the orchestrator can catch icons left without an appfilter entry. Changed drawable/name pairs
    cover every added or edited item (including remaps), excluding pure reorders of an identical line.
    """
    added: list[tuple[str, str, str]] = []
    removed: list[tuple[str, str, str]] = []
    removed_components: dict[str, int] = {}
    added_components: dict[str, int] = {}

    for line in lines:
        if line.startswith('+++') or line.startswith('---'):
            continue
        if line.startswith('+'):
            item = parse_appfilter_item(line)
            if item:
                added.append(item)
                component = item[1]
                added_components[component] = added_components.get(component, 0) + 1
        elif line.startswith('-'):
            item = parse_appfilter_item(line)
            if item:
                removed.append(item)
                component = item[1]
                removed_components[component] = removed_components.get(component, 0) + 1

    drawables: list[str] = []
    app_ids: list[str] = []
    entries: list[tuple[str, str]] = []
    removed_components_for_added = removed_components.copy()
    for drawable, component, _ in added:
        # Same component was removed in this diff (reorder/remap/metadata edit) -> not a new link.
        if removed_components_for_added.get(component, 0) > 0:
            removed_components_for_added[component] -= 1
            continue
        drawables.append(drawable)
        app_ids.append(component)
        entries.append((drawable, component))

    removed_drawables: list[str] = []
    added_pairs = [(drawable, component) for drawable, component, _ in added]
    for drawable, component, _ in removed:
        # Same (drawable, component) was added back (reorder/metadata edit) -> not a real removal.
        pair = (drawable, component)
        if pair in added_pairs:
            added_pairs.remove(pair)
            continue
        removed_drawables.append(drawable)

    # Every item added or edited in this PR is relevant to the naming check,
    # including remaps/metadata edits; pure reorders of an identical line are not.
    removed_triples = removed.copy()
    added_names: list[tuple[str, str]] = []
    for drawable, component, name in added:
        triple = (drawable, component, name)
        if triple in removed_triples:
            removed_triples.remove(triple)
            continue
        if name:
            added_names.append((drawable, name))

    return drawables, app_ids, entries, removed_drawables, added_names


def parse_pr_title_stats(title: str) -> tuple[int, int, int]:
    """Return (icons, links, updates) counts parsed from a PR title."""
    icons = sum(int(x) for x in re.findall(r"\+?(\d+)\s*icons?", title, re.IGNORECASE))
    links = sum(int(x) for x in re.findall(r"\+?(\d+)\s*links?", title, re.IGNORECASE))
    updates = sum(int(x) for x in re.findall(r"\+?(\d+)\s*updates?", title, re.IGNORECASE))
    return icons, links, updates


def get_added_appfilter_entries(
    base_ref: str,
) -> tuple[list[str], list[str], list[tuple[str, str]], list[str], list[tuple[str, str]]]:
    """Extract added drawables/app IDs/names and removed drawables from appfilter.xml diff."""
    diff_output = run_git_diff(base_ref, "--", str(APPFILTER_PATH.as_posix()))
    return parse_appfilter_additions(diff_output.splitlines())


def get_added_or_removed_svg_names(base_ref: str) -> list[str]:
    """
    Returns the drawable names (file stems) of SVGs added to or deleted from the
    drawables directory by this PR.

    The name checker is otherwise driven only by `appfilter.xml` additions, so a PR
    that adds an SVG without linking it (or deletes one that is still linked) would
    never be checked. Renames are reported as a delete plus an add.
    """
    drawables_pathspec = DRAWABLES_DIR.relative_to(DATA_REPO_ROOT).as_posix()
    diff_output = run_git_diff(
        base_ref, "--name-only", "--no-renames", "--diff-filter=AD", "--", drawables_pathspec
    )
    return [
        Path(f).stem
        for f in diff_output.strip().splitlines() if f.endswith(".svg")
    ]


def run_linter(script_path: Path, args: list[str], accepted_exit_codes: set[int] | None = None) -> str:
    """Runs a linter script and returns its stdout."""
    if accepted_exit_codes is None:
        accepted_exit_codes = {0}

    try:
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"

        result = subprocess.run(
            [sys.executable, str(script_path)] + args,
            # check=False to capture output even on failure
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=child_env,
        )

        if result.returncode not in accepted_exit_codes:
            error_output = result.stderr or result.stdout or "No output captured."
            return (
                f"CRITICAL_ERROR: {script_path.name} exited with code "
                f"{result.returncode}: {error_output}"
            )

        return result.stdout.strip()
    except Exception as e:
        return f"CRITICAL_ERROR: Failed to run {script_path.name}: {e}"


def find_bot_comment(pr):
    """Finds a previous comment made by this bot."""
    for comment in pr.get_issue_comments():
        if BOT_SIGNATURE in comment.body:
            return comment
    return None


def chunk_for_command(values: list[str], fixed_args: list[str], max_chars: int = 7000) -> list[list[str]]:
    """Split dynamic CLI values into safe chunks to avoid command-line length errors."""
    if not values:
        return []

    chunks: list[list[str]] = []
    base_len = sum(len(arg) + 1 for arg in fixed_args)
    current_chunk: list[str] = []
    current_len = base_len

    for value in values:
        value_len = len(value) + 1
        if current_chunk and current_len + value_len > max_chars:
            chunks.append(current_chunk)
            current_chunk = [value]
            current_len = base_len + value_len
            continue

        current_chunk.append(value)
        current_len += value_len

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def resolve_base_ref(explicit_base_ref: str | None) -> str:
    def normalize_ref(ref: str) -> str:
        ref = ref.strip()
        if ref.startswith("refs/heads/"):
            return ref[len("refs/heads/"):]
        if ref.startswith("origin/"):
            return ref[len("origin/"):]
        return ref

    if explicit_base_ref:
        return normalize_ref(explicit_base_ref)

    if BASE_REF:
        return normalize_ref(BASE_REF)

    # Fallback for local CLI runs where BASE_REF is not set.
    result = subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        cwd=DATA_REPO_ROOT,
    )
    if result.returncode == 0:
        ref = result.stdout.strip()
        if "/" in ref:
            return ref.rsplit("/", 1)[-1]

    return "develop"


def collect_final_report(base_ref: str) -> tuple[
    dict[str, list[dict[str, str]]], int, set[str], set[str], set[str]
]:
    changed_svg_files = get_changed_svgs(base_ref)
    changed_svg_names = {Path(path).name for path in changed_svg_files}
    changed_svg_drawables = {name.removesuffix(".svg").casefold() for name in changed_svg_names}
    final_file_messages: dict[str, list[dict[str, str]]] = {}

    # 1. Run SVG Linter
    if changed_svg_files:
        print(f"Checking {len(changed_svg_files)} changed SVG files...")
        svg_base_args = ["--format", "json"]
        for svg_chunk in chunk_for_command(changed_svg_files, svg_base_args):
            raw_json = run_linter(SVG_LINTER_PATH, svg_base_args + svg_chunk)
            if not raw_json:
                continue
            try:
                reports = json.loads(raw_json)
                for report in reports:
                    filename = Path(report["file_path"]).name
                    for res in report["results"]:
                        status = res.get("status")
                        if not res.get("message"):
                            continue
                        if status == "FAIL":
                            advisory = False
                        elif status == "REVIEW" and res.get("id") in ("Q02", "Q03", "Q04"):
                            advisory = True
                        else:
                            # Other REVIEW findings stay in linter output only.
                            continue
                        msg_obj = {
                            "message": res["message"],
                            "category": res.get("category", "Core"),
                            "rule_id": res.get("id", ""),
                            "outcome_id": res.get("outcome_id", ""),
                            "advisory": advisory,
                        }
                        final_file_messages.setdefault(filename, []).append(msg_obj)
            except Exception as e:
                print(f"Error parsing SVG linter JSON: {e}")
                print(f"Raw JSON was: {raw_json[:100]}...")

    # 2. Run Name Checker
    print("Checking appfilter.xml consistency...")
    changed_drawables, changed_app_ids, changed_entries, removed_drawables, added_names = (
        get_added_appfilter_entries(base_ref)
    )
    link_only_app_ids = {
        app_id
        for drawable, app_id in changed_entries
        if drawable.casefold() not in changed_svg_drawables
    }
    # Also check SVGs that were added or deleted without a matching appfilter.xml
    # change, so unlinked icons are reported instead of silently skipped.
    # Also check drawables whose appfilter entry was removed in this PR (but the SVG
    # file was left behind) so the orphan is reported instead of silently skipped.
    changed_drawables = list(dict.fromkeys(
        changed_drawables + removed_drawables + get_added_or_removed_svg_names(base_ref)
    ))
    # Only names added/edited in this PR are checked for naming mismatches.
    changed_items: dict[str, list[str]] = {}
    for drawable, name in added_names:
        changed_items.setdefault(drawable, []).append(name)

    name_checker_args = [
        "--appfilter", str(APPFILTER_PATH),
        "--drawables-dir", str(DRAWABLES_DIR),
        "--format", "json",
    ]
    if changed_drawables:
        drawable_flag_args = name_checker_args + ["--changed-drawables"]
        items_payload_len = len(json.dumps(changed_items, ensure_ascii=False)) + len("--changed-items") + 2
        for drawable_chunk in chunk_for_command(
            changed_drawables, drawable_flag_args, max_chars=max(1000, 7000 - items_payload_len)
        ):
            chunk_drawables = set(drawable_chunk)
            chunk_items = {
                drawable: names
                for drawable, names in changed_items.items()
                if drawable in chunk_drawables
            }
            cmd_args = drawable_flag_args + drawable_chunk + [
                "--changed-items", json.dumps(chunk_items, ensure_ascii=False)
            ]
            raw_json = run_linter(NAME_CHECKER_PATH, cmd_args, accepted_exit_codes={0, 1})
            if not raw_json:
                continue
            try:
                report = json.loads(raw_json)
                for res in report.get("results", []):
                    if res.get("status") == "FAIL":
                        filename = res.get("target", "unknown.svg")
                        msg = res.get("message")
                        if msg:
                            msg_obj = {
                                "message": msg,
                                "category": res.get("category", "Naming"),
                                "rule_id": res.get("id", ""),
                                "outcome_id": res.get("outcome_id", ""),
                            }
                            final_file_messages.setdefault(filename, []).append(msg_obj)
            except Exception as e:
                print(f"Error parsing name checker JSON: {e}")

    return (
        final_file_messages,
        len(changed_svg_files),
        changed_svg_names,
        set(changed_app_ids),
        link_only_app_ids,
    )


def has_hard_errors(file_messages: dict[str, list[dict[str, str]]]) -> bool:
    """True if any message is blocking (not naming-only or advisory)."""
    for msgs in file_messages.values():
        for m in msgs:
            if m.get("advisory"):
                continue
            if m.get("category") != "Naming":
                return True
    return False


def has_blocking_errors(file_messages: dict[str, list[dict[str, str]]]) -> bool:
    """True if any finding prevents the bot: ok label."""
    return has_hard_errors(file_messages) or "_limit" in file_messages


def was_created_before(candidate: Any, current: Any) -> bool:
    """Compare PR creation time, falling back to PR numbers for incomplete data."""
    if candidate.number == current.number:
        return False
    candidate_created = getattr(candidate, "created_at", None)
    current_created = getattr(current, "created_at", None)
    if candidate_created is not None and current_created is not None:
        return candidate_created < current_created
    return candidate.number < current.number


def was_created_after(candidate: Any, current: Any) -> bool:
    if candidate.number == current.number:
        return False
    candidate_created = getattr(candidate, "created_at", None)
    current_created = getattr(current, "created_at", None)
    if candidate_created is not None and current_created is not None:
        return candidate_created > current_created
    return candidate.number > current.number


def get_open_pulls(repo: Any, base_ref: str | None) -> tuple[Any, bool]:
    """List open PRs, preferring creation order and the same base branch."""
    kwargs: dict[str, Any] = {"state": "open"}
    if base_ref:
        kwargs["base"] = base_ref
    try:
        return repo.get_pulls(sort="created", direction="asc", **kwargs), True
    except TypeError:
        return repo.get_pulls(**kwargs), False


def collect_duplicate_lines(
    repo: Any,
    pr: Any,
    changed_svg_names: set[str],
    changed_app_ids: set[str],
) -> list[str]:
    """Report icons/app IDs already added by earlier open PRs."""
    if not changed_svg_names and not changed_app_ids:
        return []

    base_ref = getattr(getattr(pr, "base", None), "ref", None)
    entries: set[tuple[str, int]] = set()

    pulls, sorted_by_created = get_open_pulls(repo, base_ref)
    for candidate in pulls:
        if not was_created_before(candidate, pr):
            # Pulls are ordered oldest first, so nothing after a newer PR is older.
            if sorted_by_created and was_created_after(candidate, pr):
                break
            continue

        candidate_svg_names: set[str] = set()
        candidate_app_ids: set[str] = set()
        try:
            files = candidate.get_files()
        except Exception as e:
            print(f"Cannot read files of #{candidate.number} for duplicate check: {e}")
            continue

        for file in files:
            filename = file.filename or ""
            if (
                filename.startswith(SVGS_PREFIX)
                and filename.endswith(".svg")
                and getattr(file, "status", None) == "added"
            ):
                candidate_svg_names.add(Path(filename).name)
            if filename.endswith("appfilter.xml") and getattr(file, "patch", None):
                _, app_ids, _, _, _ = parse_appfilter_additions(file.patch.splitlines())
                candidate_app_ids.update(app_ids)

        matched_names = sorted(changed_svg_names & candidate_svg_names)
        matched_ids = sorted(changed_app_ids & candidate_app_ids)

        if matched_names and matched_ids:
            for name in matched_names:
                entries.add((f"`{name} and app ID`", candidate.number))
        elif matched_names:
            for name in matched_names:
                entries.add((f"`{name}`", candidate.number))
        else:
            for app_id in matched_ids:
                entries.add((f"`{app_id}`", candidate.number))

    return [
        f"{display} in #{number}"
        for display, number in sorted(entries, key=lambda item: (item[1], item[0]))
    ]


def append_duplicates_section(lines: list[str], duplicate_lines: list[str] | None) -> None:
    if not duplicate_lines:
        return
    lines.append(DUPLICATES_HEADING)
    lines.extend(duplicate_lines)
    lines.append("")


def _pr_message(m: dict[str, str]) -> str:
    """Turn raw linter exceptions into a friendlier PR comment line."""
    message = m.get("message", "")
    if (m.get("outcome_id") == "EXCEPTION" and
            m.get("rule_id") in {"C02", "C03"}):
        return "icon size: can't verify (unsupported SVG markup)"
    return message


def build_concurrent_pr_warning(other_open_prs: list[int]) -> str | None:
    """Warn when a contributor already has too many open icon PRs."""
    if len(other_open_prs) < MAX_CONCURRENT_PRS_UNTRUSTED:
        return None
    pr_refs = ", ".join(f"#{n}" for n in other_open_prs[:MAX_CONCURRENT_PRS_UNTRUSTED])
    extra = len(other_open_prs) - min(len(other_open_prs), MAX_CONCURRENT_PRS_UNTRUSTED)
    more = f" (+{extra} more)" if extra > 0 else ""
    return (
        f"You already have {len(other_open_prs)} other open icon PR(s): {pr_refs}{more}. "
        f"Please finish or close them before opening another icon PR."
    )


def build_too_many_svgs_warning(icon_count: int) -> str | None:
    """Warn when a PR contains too many SVGs to lint safely."""
    if icon_count <= MAX_SVGS_FOR_LINT:
        return None
    return (
        f"The review bot doesn't check more than {MAX_SVGS_FOR_LINT} icons at a time. "
        f"Please trim your PR to {MAX_SVGS_FOR_LINT} icons or fewer."
    )


def build_comment_body(
    file_messages: dict[str, list[dict[str, str]]],
    duplicate_lines: list[str] | None = None,
    links_only: bool = False,
    has_svgs: bool = False,
) -> str:
    lines = []
    lines.append("Thanks for your contribution!\n")

    # Pre-check warnings skip lint results and use a short standalone format.
    precheck_keys = ("_concurrent_pr_limit", "_too_many_svgs")
    for key in precheck_keys:
        msgs = file_messages.get(key, [])
        if msgs and len(file_messages) == 1 and not duplicate_lines:
            msg = (msgs[0].get("message") or "").strip()
            lines.append("> [!WARNING]")
            lines.append("> **Icon PR limits** [Docs](https://github.com/LawnchairLauncher/lawnicons/blob/develop/docs/design_guidelines.md#icon-pr-limits)")
            for line in msg.splitlines():
                lines.append(f"> {line}" if line else ">")
            lines.append("")
            lines.append(BOT_SIGNATURE)
            return "\n".join(lines)

    if not file_messages and not duplicate_lines:
        lines.append("Please ensure Lawnicons builds correctly.\n")
    else:
        lines.append("Please fix all issues and ensure Lawnicons builds correctly.\n")

    if has_svgs and not has_blocking_errors(file_messages):
        lines.append("> [!TIP]")
        lines.append("> Aim to hold yourself to the highest quality standard. The review bot can't catch icons that fall apart, have lost recognizability without good reason, or have other significant quality issues. ")
        lines.append("")

    if not file_messages:
        append_duplicates_section(lines, duplicate_lines)
        lines.append(BOT_SIGNATURE)
        return "\n".join(lines)

    lines.append("## Bot-detected issues")

    concurrent_msgs = file_messages.get("_concurrent_pr_limit", [])
    if concurrent_msgs:
        for m in concurrent_msgs:
            msg = m.get("message", "").strip()
            if not msg:
                continue
            msg_lines = msg.splitlines()
            lines.append("> [!WARNING]")
            lines.append("> **Concurrent icon PR limit** [Docs](https://github.com/LawnchairLauncher/lawnicons/blob/develop/docs/design_guidelines.md#icon-pr-limits)")
            lines.extend(f"> {line}" if line else ">" for line in msg_lines)
            lines.append("")

    limit_msgs = file_messages.get("_limit", [])
    if limit_msgs:
        for m in limit_msgs:
            msg = m.get("message", "").strip()
            if not msg:
                continue
            msg_lines = msg.splitlines()
            lines.append("> [!WARNING]")
            lines.append("> **Icon PR limits** [Docs](https://github.com/LawnchairLauncher/lawnicons/blob/develop/docs/design_guidelines.md#icon-pr-limits)")
            lines.extend(f"> {line}" if line else ">" for line in msg_lines)
            lines.append("")

    # Collect relevant spec lines for the rules that actually fired.
    relevant = []
    seen_specs = set()
    for msgs in file_messages.values():
        for m in msgs:
            key = (m.get("rule_id", ""), m.get("outcome_id", ""))
            spec = SPEC_BY_RULE_OUTCOME.get(key)
            if spec and spec not in seen_specs:
                seen_specs.add(spec)
                relevant.append((key, spec))

    # Sort: C -> Q -> O -> N, then by rule id.
    def _spec_sort(item):
        rule_id, _ = item[0]
        prefix_order = {"C": 0, "Q": 1, "O": 2, "N": 3}
        return (prefix_order.get(rule_id[:1], 9), rule_id)

    relevant.sort(key=_spec_sort)

    if relevant:
        lines.append("> [!TIP]")
        lines.append("> **Spec** [Design guidelines](https://github.com/LawnchairLauncher/lawnicons/blob/develop/docs/design_guidelines.md)")
        lines.append("> " + " • ".join(spec for _, spec in relevant))
        lines.append("")

    for filename in sorted(file_messages.keys()):
        if filename in {"_limit", "_concurrent_pr_limit"}:
            continue

        all_msgs = file_messages[filename]

        # De-duplicate messages
        seen_msgs = set()
        unique_msgs = []
        for m in all_msgs:
            msg_key = (m["message"], m["category"], m.get("advisory", False))
            if msg_key not in seen_msgs:
                unique_msgs.append(m)
                seen_msgs.add(msg_key)

        general_msgs = [
            _pr_message(m) for m in unique_msgs
            if m["category"] != "Naming" and not m.get("advisory")
        ]
        advisory_msgs = [
            f"{_pr_message(m)} (verify, fix if confirmed)"
            for m in unique_msgs
            if m.get("advisory")
        ]
        naming_msgs = [_pr_message(m) for m in unique_msgs if m["category"] == "Naming"]

        lines.append(f"**{filename}**")
        if general_msgs:
            lines.append(" • ".join(general_msgs))
        if advisory_msgs:
            lines.append(" • ".join(advisory_msgs))

        for n_msg in naming_msgs:
            lines.append(n_msg)

        lines.append("")  # Empty line between files

    append_duplicates_section(lines, duplicate_lines)
    lines.append(BOT_SIGNATURE)
    return "\n".join(lines)


def is_links_only_pr(title: str, icon_count: int) -> bool:
    """True when the PR appears to contain only appfilter link additions."""
    icons, links, updates = parse_pr_title_stats(title or "")
    return links > 0 and icons == 0 and updates == 0 and icon_count == 0


def is_collaborator_test_pr(title: str) -> bool:
    """True when the PR title indicates a collaborator test."""
    return "collaborator test" in (title or "").casefold()


def count_links_from_app_ids(app_ids: set[str] | list[str]) -> int:
    """Count new appfilter links, collapsing entries that share the same package."""
    packages: set[str] = set()
    for app_id in app_ids:
        package = app_id.split("/", 1)[0].strip()
        if package:
            packages.add(package)
    return len(packages)


def collect_other_open_icon_pr_numbers(repo: Any, pr: Any) -> list[int]:
    """Return other open PR numbers by the same author that have the 'icons' label."""
    author = getattr(getattr(pr, "user", None), "login", None)
    if not author:
        return []

    base_ref = getattr(getattr(pr, "base", None), "ref", None)
    pulls, _sorted_by_created = get_open_pulls(repo, base_ref)
    numbers: list[int] = []
    for candidate in pulls:
        if candidate.number == pr.number:
            continue
        candidate_author = getattr(getattr(candidate, "user", None), "login", None)
        if candidate_author != author:
            continue
        try:
            labels = [label.name.casefold() for label in candidate.get_labels()]
        except Exception as e:
            print(f"Cannot read labels of #{candidate.number} for PR-limit check: {e}")
            continue
        if "icons" in labels:
            numbers.append(candidate.number)

    # Show oldest/smallest numbers first for stable messaging.
    return sorted(set(numbers))


def build_limit_warning(
    title: str,
    is_trusted: bool,
    icon_count: int,
    link_count: int,
) -> str | None:
    """Build a PR-scope warning based on the SVGs and added appfilter links in the PR."""
    max_icons = MAX_ICONS_TRUSTED if is_trusted else MAX_ICONS_UNTRUSTED
    max_links = MAX_LINKS_TRUSTED if is_trusted else 0
    collaborator_test = is_collaborator_test_pr(title)
    over_icon_limit = icon_count > max_icons and not collaborator_test
    over_link_limit = link_count > max_links

    # Links-only PRs get a dedicated short message without warning.
    if (icon_count == 0 and link_count > 0) or is_links_only_pr(title, icon_count):
        return None

    # Warning triggers on over-limit SVGs or links in the PR.
    if not over_icon_limit and not over_link_limit:
        return None

    lines = []
    # The icon-limit bullet is driven only by the actual SVG count in the PR.
    if over_icon_limit:
        lines.append(f"- Please keep no more than the {max_icons} icons you're most confident about in this PR.")
    # Trusted contributors may mix a limited number of links with icon work.
    if over_link_limit:
        lines.append("- Please put new links for existing icons in a separate PR, and fix the PR title if needed.")
    return "\n".join(lines)


def get_concurrent_pr_limit_warning_for_pr(repo: Any, pr: Any, icon_count: int) -> str | None:
    """Return a warning when a regular contributor has too many open icon PRs."""
    author_login = getattr(getattr(pr, "user", None), "login", None)
    if not author_login or author_login in COLLABORATORS or author_login in TRUSTED_CONTRIBUTORS:
        return None
    if icon_count <= 0:
        return None
    try:
        other_open_prs = collect_other_open_icon_pr_numbers(repo, pr)
    except Exception as e:
        print(f"Cannot check concurrent PR limit: {e}")
        return None
    return build_concurrent_pr_warning(other_open_prs)


def publish_precheck_warning_only(repo: Any, pr: Any, key: str, warning: str, has_svgs: bool) -> int:
    """Post only a pre-check warning and skip bot check results."""
    file_messages = {
        key: [{
            "message": warning,
            "category": "Core",
        }]
    }
    comment_body = build_comment_body(file_messages, has_svgs=has_svgs)
    bot_comment = find_bot_comment(pr)
    if bot_comment:
        print(f"Updating existing comment with {key} warning.")
        bot_comment.edit(comment_body)
    else:
        print(f"Posting {key} warning.")
        pr.create_issue_comment(comment_body)

    current_labels = [label.name for label in pr.get_labels()]
    if BOT_OK_LABEL in current_labels:
        pr.remove_from_labels(BOT_OK_LABEL)
    return 0


def publish_to_github(
    file_messages: dict[str, list[dict[str, str]]],
    icon_count: int,
    changed_svg_names: set[str],
    changed_app_ids: set[str],
    link_only_app_ids: set[str],
) -> int:
    if not (REPO_NAME and GITHUB_TOKEN and PR_NUMBER is not None):
        print("Missing GitHub environment variables for GitHub mode.")
        return 2

    from github import Github, Auth

    auth = Auth.Token(GITHUB_TOKEN)
    g = Github(auth=auth)
    repo = g.get_repo(REPO_NAME)
    pr = repo.get_pull(PR_NUMBER)

    # Enforce PR-scope rules (icon count + links separation).
    author_login = pr.user.login
    is_collaborator = author_login in COLLABORATORS
    is_trusted = author_login in TRUSTED_CONTRIBUTORS
    if not is_collaborator:
        # Only count app IDs that link to icons not included as SVGs in this PR.
        link_count = count_links_from_app_ids(link_only_app_ids)
        limit_warning = build_limit_warning(
            getattr(pr, "title", "") or "",
            is_trusted,
            icon_count,
            link_count,
        )
        if limit_warning:
            file_messages["_limit"] = [{
                "message": limit_warning,
                "category": "Core",
            }]

    duplicate_lines = collect_duplicate_lines(repo, pr, changed_svg_names, changed_app_ids)

    bot_comment = find_bot_comment(pr)
    # Trust the actual changes over the title: a links-only PR is one that
    # touches no SVGs and only adds appfilter links to existing icons.
    links_only = (icon_count == 0 and bool(link_only_app_ids)) or is_links_only_pr(
        getattr(pr, "title", "") or "", icon_count)
    comment_body = build_comment_body(
        file_messages,
        duplicate_lines,
        links_only=links_only,
        has_svgs=icon_count > 0,
    )

    # Duplicate reports are informational: they must not affect the bot: ok label.
    has_errors = has_blocking_errors(file_messages)

    if file_messages or duplicate_lines:
        if bot_comment:
            print("Updating existing comment.")
            bot_comment.edit(comment_body)
        else:
            print("Posting new comment.")
            pr.create_issue_comment(comment_body)
    else:
        print("All checks passed.")
        if bot_comment:
            print("Updating old comment to success.")
            bot_comment.edit(comment_body)
        else:
            print("Posting success comment.")
            pr.create_issue_comment(comment_body)

    current_labels = [label.name for label in pr.get_labels()]
    has_bot_ok = BOT_OK_LABEL in current_labels

    if has_errors:
        if has_bot_ok:
            pr.remove_from_labels(BOT_OK_LABEL)
    else:
        if not has_bot_ok:
            pr.add_to_labels(BOT_OK_LABEL)

    return 0


def run_cli_output(
    file_messages: dict[str, list[dict[str, str]]],
    duplicate_lines: list[str] | None = None,
    has_svgs: bool = False,
) -> int:
    print(build_comment_body(file_messages, duplicate_lines, has_svgs=has_svgs))
    return 1 if file_messages else 0


# --- Orchestration ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Run icon lint checks and publish to GitHub or print as CLI output."
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "github", "cli"],
        default="auto",
        help="Output mode. 'auto' uses GitHub mode if required env vars are present.",
    )
    parser.add_argument(
        "--data-repo-dir", "--repo-dir",
        dest="data_repo_dir",
        default=None,
        help="Data repository root directory (default: same as script repo).",
    )
    parser.add_argument(
        "--script-repo-dir",
        default=None,
        help="Script repository root directory (default: auto-detected from __file__).",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="Base branch to diff against (default: BASE_REF, origin/HEAD, or develop).",
    )
    args = parser.parse_args()

    configure_paths(args.data_repo_dir, args.script_repo_dir)
    base_ref = resolve_base_ref(args.base_ref)

    mode = args.mode
    if mode == "auto":
        mode = "github" if (REPO_NAME and GITHUB_TOKEN and PR_NUMBER is not None) else "cli"

    if mode == "github":
        if not (REPO_NAME and GITHUB_TOKEN and PR_NUMBER is not None):
            print("Missing GitHub environment variables for GitHub mode.")
            sys.exit(2)

        from github import Github, Auth

        auth = Auth.Token(GITHUB_TOKEN)
        g = Github(auth=auth)
        repo = g.get_repo(REPO_NAME)
        pr = repo.get_pull(PR_NUMBER)

        changed_svg_files = get_changed_svgs(base_ref)
        icon_count = len(changed_svg_files)

        concurrent_warning = get_concurrent_pr_limit_warning_for_pr(repo, pr, icon_count)
        if concurrent_warning:
            sys.exit(publish_precheck_warning_only(
                repo, pr, "_concurrent_pr_limit", concurrent_warning, has_svgs=True
            ))

        too_many_svgs_warning = build_too_many_svgs_warning(icon_count)
        if too_many_svgs_warning:
            sys.exit(publish_precheck_warning_only(
                repo, pr, "_too_many_svgs", too_many_svgs_warning, has_svgs=True
            ))

        file_messages, icon_count, changed_svg_names, changed_app_ids, link_only_app_ids = collect_final_report(base_ref)
        sys.exit(publish_to_github(
            file_messages, icon_count, changed_svg_names, changed_app_ids, link_only_app_ids
        ))

    file_messages, icon_count, changed_svg_names, changed_app_ids, link_only_app_ids = collect_final_report(base_ref)
    sys.exit(run_cli_output(file_messages, has_svgs=icon_count > 0))
