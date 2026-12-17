"""change-check: derive each change's lifecycle stage from its own files, and report what is missing.

The lifecycle (seven stages, every change, depth by tier):
  1 Idealize   proposal.md `## Ideal` (or change.md section 1)
  2 Research   research.md citing at least one source (a URL or a path:line)
  3 Plan       design.md + tasks.md with a `## Acceptance` section
  4 Audit plan audit-plan.md with a verdict (full tier: plus the operator's stage-4 approval in change.toml)
  5-6 Build / Implement   any `[x]` in tasks.md
  7 Audit actual         audit-actual.md marking every acceptance criterion MET or GAP

Derive, do not declare: the stage comes from the files. change.toml holds only what files cannot show (tier,
approvals, overrides). A missing change.toml is read as the strictest tier (full) and reported.

Legacy: a change listed as legacy in the frozen manifest is REPORTED, never failed, until it gains ticks beyond the
manifest's count; then it needs its plan audit like any change.

Stdlib only, deterministic, read-only, no network. Report mode is the default: it never fails a run. `gate=True`
makes non-legacy FAILs count, for the gates that come later.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field

STAGES = {1: "idealize", 2: "research", 3: "plan", 4: "audit-plan", 5: "build", 7: "audit-actual"}
_ACC_HEAD = r"^(acceptance|expected behaviou?r|success criteria)"
_ITEM = re.compile(r"^\s*(?:[-*]|\d+[.)]|\|)|\bAC\d+", re.M)
TIERS = ("trivial", "mini", "full")
MIN_WORDS = {"ideal": 15, "research": 40, "design": 40, "audit_plan": 40, "audit_actual": 30, "mini_section": 5}

_URL = re.compile(r"https?://\S+")
_PATHREF = re.compile(r"(?:^|[\s(`])(?:/|\./|~/|[\w.-]+/)[\w./-]+(?::\d+)?")
_TICK = re.compile(r"^\s*[-*]\s*\[[xX]\]", re.M)
_BOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]", re.M)
_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*$", re.M)
_AC = re.compile(r"\bAC\d+\b")
_VERDICT = re.compile(r"\b(verdict|ready|not ready|approved?|blockers?|resolved|no blocker|go\b|do not start)", re.I)
_STAMP = re.compile(r"\b(reviewer[_ ]session|InvocationID|runner[_ ]stamp)\b", re.I)
_MARK = re.compile(r"\b(MET|GAP)\b")
# mini/trivial change.md: a stage is a heading or a line starting with its number and name
_SINGLE = {
    1: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?1\b[\s.):-]*ideal", re.I | re.M),
    2: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?2\b[\s.):-]*research", re.I | re.M),
    3: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?3\b[\s.):-]*plan", re.I | re.M),
    4: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?4\b[\s.):-]*audit", re.I | re.M),
    5: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?5\b[\s.):-]*build", re.I | re.M),
    6: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?6\b[\s.):-]*implement", re.I | re.M),
    7: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?7\b[\s.):-]*audit", re.I | re.M),
}


@dataclass
class Finding:
    code: str
    severity: str          # FAIL | WARN | INFO   (legacy changes: FAIL is reported as LEGACY)
    detail: str


@dataclass
class ChangeReport:
    path: str
    tier: str
    tier_declared: bool
    legacy: bool
    archived: bool
    stage: int                      # highest stage k with 1..k all present (5 = building; 7 = audited)
    present: dict = field(default_factory=dict)
    ticks: int = 0
    findings: list = field(default_factory=list)

    def failing(self) -> bool:
        return any(f.severity == "FAIL" for f in self.findings)


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][\w'-]*", text or ""))


def section(text: str, title_re: str) -> str | None:
    """Body of the first heading matching title_re, up to the next heading of the same or higher level."""
    heads = list(_HEAD.finditer(text or ""))
    for i, m in enumerate(heads):
        if re.search(title_re, m.group(2), re.I):
            level = len(m.group(1))
            end = len(text)
            for n in heads[i + 1:]:
                if len(n.group(1)) <= level:
                    end = n.start()
                    break
            return text[m.end():end]
    return None


def sections(text: str, title_re: str) -> list[str]:
    """Bodies of EVERY heading matching title_re (a revised list may follow the first)."""
    out, heads = [], list(_HEAD.finditer(text or ""))
    for i, m in enumerate(heads):
        if re.search(title_re, m.group(2), re.I):
            level, end = len(m.group(1)), len(text)
            for n in heads[i + 1:]:
                if len(n.group(1)) <= level:
                    end = n.start()
                    break
            out.append(text[m.end():end])
    return out


def _earliest(change_dir: str) -> float:
    t = None
    for b, _ds, fs in os.walk(change_dir):
        for f in fs:
            try:
                m = os.stat(os.path.join(b, f)).st_mtime
            except OSError:
                continue
            t = m if t is None else min(t, m)
    return t or 0.0


def _single_sections(text: str) -> dict[int, str]:
    """Stage number -> its body in a mini/trivial change.md (a heading section, or the rest of a one-line stage)."""
    starts = []
    for k, rx in _SINGLE.items():
        m = rx.search(text)
        if m:
            starts.append((m.start(), k, m.end()))
    starts.sort()
    out = {}
    for i, (pos, k, body_start) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        out[k] = text[body_start:end]
    return out


def load_toml(path: str) -> tuple[dict, str | None]:
    raw = _read(path)
    if raw is None:
        return {}, None
    try:
        return tomllib.loads(raw), None
    except tomllib.TOMLDecodeError as e:
        return {}, f"change.toml does not parse: {e}"


def has_approval(meta: dict, stage: int) -> bool:
    for a in meta.get("approvals") or []:
        if isinstance(a, dict) and a.get("stage") == stage and str(a.get("by", "")).strip():
            return True
    return False


def analyze(change_dir: str, legacy_entry: dict | None = None, archived: bool = False,
            approval_rule_from: float | None = None) -> ChangeReport:
    """approval_rule_from: when the operator's stage-4 approval rule took effect (epoch seconds). A change first seen
    before it is warned, never failed, for a missing approval: the rule did not exist when it was planned."""
    j = lambda n: os.path.join(change_dir, n)  # noqa: E731
    meta, toml_err = load_toml(j("change.toml"))
    tier = meta.get("tier") if meta.get("tier") in TIERS else "full"
    rep = ChangeReport(path=change_dir, tier=tier, tier_declared=meta.get("tier") in TIERS,
                       legacy=bool(legacy_entry and legacy_entry.get("legacy")), archived=archived, stage=0)
    F = rep.findings
    if toml_err:
        F.append(Finding("TOML_INVALID", "WARN", toml_err))
    if not rep.tier_declared:
        F.append(Finding("NO_TIER", "INFO", "no change.toml tier: read as FULL (the strictest)"))

    single = _read(j("change.md"))
    p = rep.present
    if single is not None and tier in ("trivial", "mini"):
        secs = _single_sections(single)
        need = 1 if tier == "trivial" else MIN_WORDS["mini_section"]
        for k in (1, 2, 3, 4, 7):
            body = secs.get(k)
            p[k] = body is not None and _words(body) >= need
            if body is not None and not p[k]:
                F.append(Finding("HOLLOW", "FAIL", f"change.md stage {k} is empty"))
        rep.ticks = len(_TICK.findall(single))
        built = secs.get(5)
        p[5] = rep.ticks > 0 or (built is not None and _words(built) >= need)
        acs = []
    else:
        prop, research, design, tasks = (_read(j(n)) for n in ("proposal.md", "research.md", "design.md", "tasks.md"))
        try:
            plans = sorted(n for n in os.listdir(change_dir) if n.startswith("audit-plan") and n.endswith(".md"))
        except OSError:
            plans = []
        aplan = "\n".join(_read(j(n)) or "" for n in plans) if plans else None
        aact = _read(j("audit-actual.md"))
        ideal = section(prop or "", r"^ideal\b")
        p[1] = ideal is not None and _words(ideal) >= MIN_WORDS["ideal"]
        if ideal is not None and not p[1]:
            F.append(Finding("HOLLOW", "FAIL", "proposal.md `## Ideal` is too thin to be an ideal"))
        p[2] = research is not None and _words(research) >= MIN_WORDS["research"] and bool(
            _URL.search(research) or _PATHREF.search(research))
        if research is not None and not p[2]:
            F.append(Finding("HOLLOW", "FAIL", "research.md has no source (a URL or a path) or too little content"))
        acc = "\n".join(b for t in (tasks, design, prop) for b in sections(t or "", _ACC_HEAD))
        has_design = design is not None and _words(design) >= MIN_WORDS["design"]
        p[3] = (tasks is not None and bool(_ITEM.search(acc))
                and (has_design or _words(prop or "") >= 150))
        if (design is not None or tasks is not None) and not p[3]:
            F.append(Finding("HOLLOW", "FAIL", "plan incomplete: needs tasks.md, a design (design.md or a full proposal) "
                             "and acceptance criteria (expected behaviour) in tasks, design or proposal"))
        elif p[3] and not has_design and tier == "full":
            F.append(Finding("NO_DESIGN", "WARN", "full tier with no design.md: the design lives in the proposal"))
        p[4] = aplan is not None and _words(aplan) >= MIN_WORDS["audit_plan"] and bool(_VERDICT.search(aplan))
        if aplan is not None and not p[4]:
            F.append(Finding("HOLLOW", "FAIL", "audit-plan.md has no verdict or too little content"))
        if p[4] and not _STAMP.search(aplan or ""):
            F.append(Finding("NOT_INDEPENDENT", "INFO",
                             "plan audit has no review-runner stamp: its reviewers were briefed by the author"))
        rep.ticks = len(_TICK.findall(tasks or ""))
        p[5] = rep.ticks > 0
        acs = sorted(set(_AC.findall(acc or "")))
        if aact is not None:
            if acs:
                missing = [a for a in acs if not re.search(rf"\b{a}\b[^\n]*\b(MET|GAP)\b|\b(MET|GAP)\b[^\n]*\b{a}\b", aact)]
                p[7] = _words(aact) >= MIN_WORDS["audit_actual"] and not missing
                if missing:
                    F.append(Finding("AUDIT_INCOMPLETE", "FAIL", "audit-actual.md does not mark " + ", ".join(missing)))
            else:
                p[7] = _words(aact) >= MIN_WORDS["audit_actual"] and bool(_MARK.search(aact))
            if p[7] and re.search(r"\bGAP\b", aact):
                F.append(Finding("OPEN_GAP", "INFO", "audit-actual.md records a GAP"))
        else:
            p[7] = False

    # derived stage: contiguous from 1
    k = 0
    for s in (1, 2, 3, 4):
        if p.get(s):
            k = s
        else:
            break
    if k == 4 and p[5]:
        k = 5
    if k == 5 and p.get(7):
        k = 7
    rep.stage = k

    first_missing = next((s for s in (1, 2, 3, 4) if not p.get(s)), None)
    later = [s for s in (2, 3, 4, 7) if p.get(s) and first_missing and s > first_missing]
    if later:
        F.append(Finding("STAGE_SKIPPED", "FAIL",
                         f"stage {first_missing} ({STAGES[first_missing]}) is missing but stage(s) "
                         f"{', '.join(map(str, later))} exist"))
    if p[5] and not p.get(4):
        F.append(Finding("BUILT_BEFORE_PLAN_AUDIT", "FAIL", f"{rep.ticks} task(s) ticked with no plan audit (stage 4)"))
    if p[5] and p.get(4) and rep.tier == "full" and not has_approval(meta, 4):
        first_seen = _earliest(change_dir)
        frozen = (legacy_entry or {}).get("earliest")
        if frozen:                      # the A0 freeze saw it first: later edits do not make a change "new"
            try:
                from datetime import datetime as _dt
                first_seen = min(first_seen, _dt.strptime(frozen, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=__import__("datetime").timezone.utc).timestamp())
            except ValueError:
                pass
        if approval_rule_from is not None and first_seen < approval_rule_from:
            F.append(Finding("NO_STAGE4_APPROVAL", "WARN", "full tier, begun before the stage-4 approval rule: "
                             "record the operator's go in change.toml if one was given"))
        else:
            F.append(Finding("NO_STAGE4_APPROVAL", "FAIL",
                             "full tier: ticks exist but change.toml records no operator approval for stage 4"))
    if archived and not p.get(7):
        F.append(Finding("ARCHIVED_UNAUDITED", "FAIL", "archived without an actual-vs-expected audit (stage 7)"))

    if rep.legacy:
        base = int((legacy_entry or {}).get("x_count") or 0)
        new_ticks = rep.ticks - base
        for f in F:
            if f.severity == "FAIL":
                f.severity = "LEGACY"
        if new_ticks > 0 and not p.get(4):
            F.append(Finding("LEGACY_NEW_TICKS", "FAIL",
                             f"legacy change gained {new_ticks} tick(s) since the freeze with no plan audit"))
    return rep


def load_manifest(path: str) -> dict[str, dict]:
    """Frozen legacy manifest (A0): change_dir -> {x_count, earliest, legacy}."""
    out: dict[str, dict] = {}
    raw = _read(path)
    if raw is None:
        return out
    for line in raw.splitlines():
        if not line.startswith("C\t"):
            continue
        parts = line.split("\t")
        if len(parts) >= 5:
            out[parts[1]] = {"x_count": int(parts[2] or 0), "earliest": parts[3], "legacy": parts[4] == "yes"}
    return out


def discover(roots: list[str]) -> list[tuple[str, bool]]:
    """(change_dir, archived) for every change folder under each openspec root."""
    found = []
    for r in roots:
        cdir = os.path.join(r, "changes")
        if not os.path.isdir(cdir):
            continue
        for d in sorted(os.listdir(cdir)):
            full = os.path.join(cdir, d)
            if d == "archive" and os.path.isdir(full):
                for a in sorted(os.listdir(full)):
                    af = os.path.join(full, a)
                    if os.path.isdir(af) and not os.path.islink(af):
                        found.append((af, True))
            elif os.path.isdir(full) and not os.path.islink(full):
                found.append((full, False))
    return found


def discover_roots(base: str, max_depth: int = 3) -> list[str]:
    """Every openspec/ directory under base, at most max_depth levels down."""
    roots = []
    base = base.rstrip("/") or "/"
    for b, dirs, _files in os.walk(base):
        depth = b[len(base):].count(os.sep)
        if os.path.basename(b) == "openspec":
            roots.append(b)
            dirs[:] = []
            continue
        if depth >= max_depth or os.path.basename(b) in ("node_modules", ".git"):
            dirs[:] = []
    return sorted(roots)


def run(roots: list[str], manifest: dict[str, dict], approval_rule_from: float | None = None) -> list[ChangeReport]:
    return [analyze(d, manifest.get(d), archived, approval_rule_from) for d, archived in discover(roots)]


def summary(reports: list[ChangeReport]) -> dict:
    from collections import Counter
    codes = Counter()
    for r in reports:
        for f in r.findings:
            codes[f"{f.severity}:{f.code}"] += 1
    return {
        "changes": len(reports),
        "legacy": sum(r.legacy for r in reports),
        "by_stage": dict(sorted(Counter(r.stage for r in reports).items())),
        "failing_non_legacy": sum(1 for r in reports if r.failing()),
        "findings": dict(sorted(codes.items())),
    }
