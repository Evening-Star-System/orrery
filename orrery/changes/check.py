"""change-check: derive each change's lifecycle stage from its own files, and report what is missing.

The lifecycle (seven stages, every change, depth by tier):
  1 Idealize     proposal.md `## Ideal` (or change.md stage 1)
  2 Research     research.md citing at least one source: a URL, an absolute, ./ or ~/ path, or a file:line
  3 Plan         tasks.md, a design (design.md, or a proposal long enough to carry it), and acceptance criteria as
                 expected behaviour: a heading (acceptance / expected behaviour / success criteria) in tasks, design or
                 proposal, per-task `AC:` lines, or OpenSpec scenarios in specs/**/spec.md
  4 Audit plan   audit-plan*.md whose LAST `Verdict:` line passes (a blocking verdict is not a passed audit); full tier
                 also needs the operator's stage-4 approval in change.toml
  5-6 Build      any `[x]` (- * + or 1.) in tasks.md; in change.md, stages 5 and 6
  7 Audit actual audit-actual.md marking EVERY acceptance criterion MET or GAP; a change is done only when all are MET

Derive, do not declare: the stage comes from the files. change.toml holds only what files cannot show:
    tier = "trivial" | "mini" | "full"
    [[approvals]]  stage = 4, by = "...", date = "..."
    [[overrides]]  stage = N, by = "...", reason = "...", due = "YYYY-MM-DD"   (an emergency skip, to be backfilled)
A folder change with no tier is read as full; a change.md change with no tier as mini; both are reported.

Legacy: the frozen legacy manifest (tab-separated rows `C <dir> <ticks> <first-seen> <yes|no> <files>` and
`F <dir> <relpath> <sha256> <bytes>`) lists every change that existed when the rule began. A listed change marked
legacy is REPORTED, never failed, until it gains ticks beyond its frozen count or every one of its files is replaced.
A listed change also gets a warning, not a failure, for a missing stage-4 approval: it predates that rule.

Stdlib only, deterministic, read-only, no network; regular files only (no FIFOs, devices or symlinks), capped in size.
Report mode never fails a run; gate mode counts non-legacy failures.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

STAGES = {1: "idealize", 2: "research", 3: "plan", 4: "audit-plan", 5: "build", 6: "implement", 7: "audit-actual"}
TIERS = ("trivial", "mini", "full")
MAX_BYTES = 2_000_000
MIN = {"ideal_words": 8, "ideal_distinct": 5, "research": 40, "design": 40, "audit_plan": 40, "audit_actual": 30,
       "mini_section": 5, "full_proposal": 150}

_URL = re.compile(r"https?://\S+")
_SOURCE_PATH = re.compile(r"(?:^|[\s(`'\"])(?:/[\w.-]+/[\w./-]+|\./[\w./-]+|~/[\w./-]+|[\w./-]+\.\w{1,6}:\d+)")
_TICK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[xX]\]", re.M)
_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*$", re.M)
_ACC_HEAD = r"^(?:\*\*)?(acceptance|expected behaviou?r|success criteria)"
_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)]|\|(?!\s*-))", re.M)
_TASK_AC = re.compile(r"^\s*(?:[-*+]\s*)?(?:\*\*)?AC(?:\d+)?(?:\*\*)?\s*[:\-]\s*\S", re.M)
_SCENARIO = re.compile(r"^#{2,6}\s*Scenario\b", re.M | re.I)
_AC = re.compile(r"\bAC\d+\b")
_VERDICT_LINE = re.compile(r"^[\W_]*verdict[\w ()]*?[\W_]*[:\-]\s*(.+)$", re.M | re.I)
# A verdict PASSES only when its first clause starts with a passing word and nothing negates or conditions it.
_PASS_START = re.compile(r"^\W*(pass(?:es|ed)?|ready|approved?|go)\b", re.I)
_QUALIFIER = re.compile(r"\b(not|no|cannot|can't|\w+n't|but|before|until|once|unless|if|conditional(?:ly)?|"
                        r"first|pending|blocked|blockers?|rework|fix(?:es|ed)?|after|when|provided|assuming|subject)\b", re.I)
_CLEARED = re.compile(r"\b(?:no|zero|0)\s+(?:open\s+)?blockers?\b|\ball\s+blockers?\s+(?:fixed|resolved|closed)\b|"
                      r"\bnone\s+pending\b|\bno\s+(?:open\s+)?(?:findings|issues)\b", re.I)
# an approval WITH fixes or notes is an approval: the author folds them into the plan (that is stage 4's "fix the plan")
_WITH_FIXES = re.compile(r"^\s*with\s+(?:\w+\s+){0,2}(?:fixes|changes|notes|nits|edits|conditions)\b", re.I)
_STAMP = re.compile(r"\b(reviewer[_ ]session|review[_ -]run|InvocationID)\b", re.I)
_MARK = re.compile(r"\b(MET|GAP)\b(?!\s+(?:means|until|when|if|once|is|are|was|will|only|unless)\b)")
_MARK_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|\||\**AC\d+)")
_NOT_MET = re.compile(r"\bnot\b[^|\n]{0,24}\bmet\b|\bGAP\b", re.I)
_FUTURE = re.compile(r"\b(will|to be|todo|pending|later|tbd|after (?:the )?deploy)\b", re.I)
_PLACEHOLDER = re.compile(r"\bTBD\b|\bTODO\b|MET\s*/\s*GAP|GAP\s*/\s*MET")
_TIER_IN_MD = re.compile(r"\btier\s*[:=]\s*\**(trivial|mini|full)\b", re.I)
_SINGLE = {k: re.compile(r"^\s*(?:#{1,6}\s*)?(?:stage\s*)?%d\b[\s.):-]*%s" % (k, n), re.I | re.M)
           for k, n in ((1, "ideal"), (2, "research"), (3, "plan"), (4, "audit"), (5, "build"), (6, "implement"),
                        (7, "audit"))}
# a trivial change's stage 7 is its gates' RESULT: a pass word, or an empty/clean check ("git grep empty"), never a plan
_TRIVIAL_DONE = re.compile(r"\b(MET|pass(?:es|ed)?|green|ok|clean|empty|verified|confirmed|succeeded|0 (?:hits|errors|failures))\b", re.I)


@dataclass
class Finding:
    code: str
    severity: str          # FAIL | WARN | INFO | LEGACY (a FAIL on a legacy change)
    detail: str


@dataclass
class ChangeReport:
    path: str
    tier: str
    tier_declared: bool
    legacy: bool
    listed: bool
    archived: bool
    stage: int                      # highest k with 1..k all present (5 = building; 7 = audited)
    present: dict = field(default_factory=dict)
    ticks: int = 0
    findings: list = field(default_factory=list)

    def failing(self) -> bool:
        return any(f.severity == "FAIL" for f in self.findings)


def _read(path: str) -> str | None:
    """A regular file's text, capped; None for anything else (missing, symlink, FIFO, device, unreadable)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(MAX_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _hash(path: str) -> str | None:
    t = _read(path)
    return None if t is None else hashlib.sha256(t.encode("utf-8", "replace")).hexdigest()


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][\w'-]*", text or "")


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


def _single_sections(text: str) -> tuple[dict[int, str], bool]:
    """Stage -> body in a change.md, and whether the stages appear in order."""
    starts = []
    for k, rx in _SINGLE.items():
        m = rx.search(text)
        if m:
            end = m.end()
            if m.group(0).lstrip().startswith("#"):          # a heading: the stage's body starts on the next line
                nl = text.find("\n", end)
                end = len(text) if nl < 0 else nl + 1
            starts.append((m.start(), k, end))
    in_order = [k for _p, k, _e in sorted(starts)] == sorted(k for _p, k, _e in starts)
    starts.sort()
    out = {}
    for i, (_pos, k, body_start) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(text)
        out[k] = text[body_start:end]
    return out, in_order


def load_toml(path: str) -> tuple[dict, list[str]]:
    raw = _read(path)
    if raw is None:
        return {}, []
    try:
        meta = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as e:
        return {}, [f"change.toml does not parse: {e}"]
    problems = []
    if "tier" in meta and meta["tier"] not in TIERS:
        problems.append(f"change.toml tier must be one of {', '.join(TIERS)}")
    for key in ("approvals", "overrides"):
        v = meta.get(key)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, dict) for x in v)):
            problems.append(f"change.toml {key} must be a list of tables ([[{key}]])")
            meta[key] = []
    return meta, problems


def has_approval(meta: dict, stage: int) -> bool:
    return any(a.get("stage") == stage and str(a.get("by", "")).strip() for a in meta.get("approvals") or [])


def _day(v) -> date | None:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def overrides(meta: dict) -> tuple[dict[int, dict], list[str]]:
    """Valid overrides by stage, and why any were refused. An override needs a stage, who, why, the day it was given
    and a due day for the backfill no later than the next day (the rule allows 24 hours)."""
    out, bad = {}, []
    for o in meta.get("overrides") or []:
        given, due = _day(o.get("date")), _day(o.get("due"))
        if not (isinstance(o.get("stage"), int) and str(o.get("by", "")).strip() and str(o.get("reason", "")).strip()):
            bad.append("an override needs stage, by and reason")
        elif given is None or due is None:
            bad.append(f"the stage-{o.get('stage')} override needs a real date and due date (YYYY-MM-DD)")
        elif given > date.today():
            bad.append(f"the stage-{o.get('stage')} override is dated in the future ({given})")
        else:
            out[o["stage"]] = dict(o, due_day=min(due, given + timedelta(days=1)))
    return out, bad


def verdict(text: str, first_line_counts: bool = False) -> str:
    """The LAST `Verdict:` line decides: 'pass', 'block' or 'none'. In a change.md stage, a first line that itself
    starts with a verdict word ("PASS with two notes") counts as the verdict line."""
    lines = _VERDICT_LINE.findall(text or "")
    if not lines and first_line_counts:
        first = next((ln.strip(" #*") for ln in (text or "").splitlines() if ln.strip()), "")
        if _PASS_START.match(first) or re.match(r"^\W*(not|blocked|reject|no[- ]go|stop)\b", first, re.I):
            lines = [first]
    if not lines:
        return "none"
    # the verdict is its FIRST clause; an explanation after it ("PASS. Matches x, not y") is not a condition
    first = re.split(r"[.;]\s|\s[-\u2013\u2014]\s", lines[-1].strip(), maxsplit=1)[0]
    rest = _CLEARED.sub(" ", first)
    m = _PASS_START.match(rest)
    if m and not _QUALIFIER.search(_WITH_FIXES.sub(" ", rest[m.end():])):
        return "pass"
    return "block" if _QUALIFIER.search(rest) or re.search(r"\b(stop|reject(?:ed)?|fails?|no[- ]go)\b", rest, re.I) else "none"


def _acceptance(change_dir: str, texts: list[str | None]) -> tuple[int, list[str]]:
    """(number of acceptance items found, AC ids)."""
    body = "\n".join((sections(t or "", _ACC_HEAD) or [""])[-1] for t in texts)
    items = len(_ITEM.findall(body))
    tasks = texts[0] or ""
    items += len(_TASK_AC.findall(tasks))
    ids = set(_AC.findall(body)) | set(_AC.findall("\n".join(_TASK_AC.findall(tasks))))
    specs = os.path.join(change_dir, "specs")
    if os.path.isdir(specs) and not os.path.islink(specs):
        for b, ds, fs in os.walk(specs):
            ds[:] = [d for d in ds if not os.path.islink(os.path.join(b, d))]
            for f in fs:
                if f.endswith(".md"):
                    items += len(_SCENARIO.findall(_read(os.path.join(b, f)) or ""))
    return items, sorted(ids)


def _marked(aact: str, ac_ids: list[str], n_items: int) -> tuple[bool, list[str], bool]:
    """(every criterion marked, the ids not marked, any GAP). A placeholder or both marks on one line count as none."""
    lines = [ln for ln in (aact or "").splitlines()
             if _MARK_LINE.match(ln) and _MARK.search(ln) and not _PLACEHOLDER.search(ln)
             and not (re.search(r"\bMET\b", ln) and re.search(r"\bGAP\b", ln))]
    gap = any(_NOT_MET.search(ln) for ln in lines)
    if ac_ids:
        missing = [a for a in ac_ids if not any(re.search(rf"\b{a}\b", ln) for ln in lines)]
        return not missing, missing, gap
    return len(lines) >= max(1, n_items), [], gap


def load_manifest(path: str) -> dict:
    """{'by_path': realpath -> entry, 'by_id': (root, id) -> entry}. Entry: ticks, legacy, hashes."""
    by_path, by_id = {}, {}
    raw = _read(path)
    if raw is None:
        return {}
    for line in raw.splitlines():
        parts = line.split("\t")
        if parts[0] == "C" and len(parts) >= 5:
            try:
                ticks = int(parts[2] or 0)
            except ValueError:
                ticks = 0
            e = {"x_count": ticks, "first_seen": parts[3], "legacy": parts[4] == "yes", "hashes": set()}
            rp = os.path.realpath(parts[1])
            by_path[rp] = e
            by_id[_change_key(rp)] = e
        elif parts[0] == "F" and len(parts) >= 4:
            e = by_path.get(os.path.realpath(parts[1]))
            if e is not None:
                e["hashes"].add(parts[3])
                if parts[2] == "tasks.md":
                    e["tasks_hash"] = parts[3]
    return {"by_path": by_path, "by_id": by_id} if by_path else {}


def _change_key(change_dir: str) -> tuple[str, str]:
    """(openspec root, change id): archiving moves a change to changes/archive/<date>-<id> and keeps its key."""
    parts = change_dir.rstrip("/").split("/")
    cid = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", parts[-1])
    root_parts = parts[:-2] if len(parts) >= 3 and parts[-2] != "archive" else parts[:-3]
    return ("/".join(root_parts), cid)


def lookup(manifest: dict, change_dir: str) -> dict | None:
    if not manifest:
        return None
    rp = os.path.realpath(change_dir)
    return manifest["by_path"].get(rp) or manifest["by_id"].get(_change_key(rp))


def analyze(change_dir: str, entry: dict | None = None, archived: bool = False) -> ChangeReport:
    try:
        return _analyze(change_dir, entry, archived)
    except Exception as e:  # a check never dies on data: the change is reported unreadable, the run goes on
        r = ChangeReport(path=change_dir, tier="full", tier_declared=False, legacy=bool(entry and entry.get("legacy")),
                         listed=entry is not None, archived=archived, stage=0)
        r.findings.append(Finding("UNREADABLE", "LEGACY" if r.legacy else "FAIL", f"could not analyse: {type(e).__name__}"))
        return r


def _analyze(change_dir: str, entry: dict | None, archived: bool) -> ChangeReport:
    j = lambda n: os.path.join(change_dir, n)  # noqa: E731
    meta, toml_problems = load_toml(j("change.toml"))
    single = _read(j("change.md"))
    declared = meta.get("tier") if meta.get("tier") in TIERS else None
    if declared is None and single is not None:
        m = _TIER_IN_MD.search(single)
        declared = m.group(1).lower() if m else None
    tier = declared or ("mini" if single is not None else "full")
    rep = ChangeReport(path=change_dir, tier=tier, tier_declared=declared is not None, listed=entry is not None,
                       legacy=bool(entry and entry.get("legacy")), archived=archived, stage=0)
    F = rep.findings
    # a listed change whose frozen files were mostly replaced is a new change: decided FIRST, before any finding
    # that depends on being listed or legacy
    if entry is not None and entry.get("hashes"):
        now_hashes = set()
        for b, ds, fs in os.walk(change_dir):
            ds[:] = [d for d in ds if not os.path.islink(os.path.join(b, d))]
            for f in fs:
                h = _hash(os.path.join(b, f))
                if h:
                    now_hashes.add(h)
        kept = len((entry.get("hashes") or set()) & now_hashes)
        # resumed work ends a LEGACY change's grace; a change merely begun before the approval rule keeps its own
        tasks_changed = bool(entry.get("legacy") and entry.get("tasks_hash")) and _hash(j("tasks.md")) != entry.get("tasks_hash")
        if entry.get("hashes") and (kept * 2 < len(entry["hashes"]) or tasks_changed):
            rep.legacy = rep.listed = False
            F.append(Finding("LEGACY_REWRITTEN", "WARN", ("its tasks.md changed since the freeze" if tasks_changed else
                             f"only {kept} of {len(entry['hashes'])} frozen files remain")
                             + ": work resumed on this legacy change, so it is judged in full"))
    for p in toml_problems:
        F.append(Finding("TOML_INVALID", "WARN", p))
    if declared is None:
        F.append(Finding("NO_TIER", "WARN" if single is not None else "INFO",
                         "no tier declared: read as " + tier.upper() + (" (a change.md change)" if single else "")))
    folder_shape = any(os.path.exists(j(n)) for n in ("design.md", "audit-plan.md", "research.md"))
    if tier in ("trivial", "mini") and folder_shape:
        F.append(Finding("TIER_MISMATCH", "FAIL",
                         f"declared {tier} but written as a full folder: declare full, or write it as change.md"))
        tier = rep.tier = "full"

    p = rep.present
    ov, ov_bad = overrides(meta)
    for b in ov_bad:
        F.append(Finding("OVERRIDE_INVALID", "FAIL", b + ": not honoured"))
    for big in ("tasks.md", "change.md"):
        try:
            if os.lstat(j(big)).st_size > MAX_BYTES:
                F.append(Finding("TOO_LARGE", "FAIL", f"{big} is over {MAX_BYTES} bytes and was not fully read"))
        except OSError:
            pass
    if tier in ("trivial", "mini") and single is not None:
        secs, in_order = _single_sections(single)
        need = 1 if tier == "trivial" else MIN["mini_section"]
        filled = {k: (secs.get(k) is not None and len(_words(secs[k])) >= need) for k in range(1, 8)}
        last_filled = max([k for k, v in filled.items() if v], default=0)
        for k in range(1, 8):
            if secs.get(k) is not None and not filled[k] and k < last_filled:
                F.append(Finding("HOLLOW", "FAIL", f"change.md stage {k} is empty while a later stage is written"))
        if not in_order:
            F.append(Finding("STAGE_ORDER", "WARN", "change.md stages are not in order"))
        for k in (1, 2, 3, 4):
            p[k] = filled[k]
        s7 = secs.get(7) or ""
        p[7] = filled[7] and bool((_MARK if tier == "mini" else _TRIVIAL_DONE).search(s7)) \
            and not _PLACEHOLDER.search(s7) and not (tier == "trivial" and _FUTURE.search(s7))
        if filled[7] and not p[7]:
            F.append(Finding("AUDIT_INCOMPLETE", "FAIL", "change.md stage 7 records no result (MET/GAP"
                             + (")" if tier == "mini" else ", or the gates passing)")))
        rep.ticks = len(_TICK.findall(single)) + len(_TICK.findall(_read(j("tasks.md")) or ""))
        p[5] = rep.ticks > 0 or (filled[5] and filled[6])
        gap = bool(_NOT_MET.search(s7))
        s4 = secs.get(4) or ""
        v4 = verdict(s4, first_line_counts=True)
        if p[4] and (v4 == "block" or (tier == "mini" and v4 != "pass")):
            p[4] = False
            if v4 == "block":
                F.append(Finding("PLAN_AUDIT_BLOCKS", "INFO", "the stage-4 audit in change.md blocks the build"))
            else:
                F.append(Finding("HOLLOW", "FAIL", "change.md stage 4 has no `Verdict:` line that passes"))
    else:
        prop, research, design, tasks = (_read(j(n)) for n in ("proposal.md", "research.md", "design.md", "tasks.md"))
        try:
            plans = sorted(n for n in os.listdir(change_dir) if n.startswith("audit-plan") and n.endswith(".md"))
        except OSError:
            plans = []
        aplan = "\n".join(_read(j(n)) or "" for n in plans) if plans else None
        aact = _read(j("audit-actual.md"))
        ideal = (sections(prop or "", r"^ideal\b") or [None])[0]
        iw = _words(ideal or "")
        p[1] = ideal is not None and len(iw) >= MIN["ideal_words"] and len({w.lower() for w in iw}) >= MIN["ideal_distinct"]
        if ideal is not None and not p[1]:
            F.append(Finding("HOLLOW", "FAIL", "proposal.md `## Ideal` is too thin to be an ideal"))
        p[2] = research is not None and len(_words(research)) >= MIN["research"] and bool(
            _URL.search(research) or _SOURCE_PATH.search(research))
        if research is not None and not p[2]:
            F.append(Finding("HOLLOW", "FAIL", "research.md cites no source (a URL, a path or a file:line), or is too thin"))
        n_items, ac_ids = _acceptance(change_dir, [tasks, design, prop])
        has_design = design is not None and len(_words(design)) >= MIN["design"]
        p[3] = tasks is not None and n_items > 0 and (has_design or len(_words(prop or "")) >= MIN["full_proposal"])
        if (design is not None or tasks is not None) and not p[3]:
            F.append(Finding("HOLLOW", "FAIL", "plan incomplete: needs tasks.md, a design (design.md or a full proposal) "
                             "and acceptance criteria (a heading, AC: lines, or spec scenarios)"))
        elif p[3] and not has_design and tier == "full":
            F.append(Finding("NO_DESIGN", "WARN", "full tier with no design.md: the design lives in the proposal"))
        v = verdict(aplan or "")
        p[4] = aplan is not None and len(_words(aplan)) >= MIN["audit_plan"] and v == "pass"
        if aplan is not None and v == "block":
            F.append(Finding("PLAN_AUDIT_BLOCKS", "INFO", "the plan audit's last verdict blocks the build"))
        elif aplan is not None and not p[4]:
            F.append(Finding("HOLLOW", "FAIL", "audit-plan has no `Verdict:` line that passes, or too little content"))
        if p[4] and not _STAMP.search(aplan or ""):
            F.append(Finding("NOT_INDEPENDENT", "WARN", "plan audit carries no review-run stamp: its reviewers were "
                             "briefed by the author"))
        rep.ticks = len(_TICK.findall(tasks or ""))
        p[5] = rep.ticks > 0
        gap = False
        if aact is not None:
            ok, missing, gap = _marked(aact, ac_ids, n_items)
            p[7] = len(_words(aact)) >= MIN["audit_actual"] and ok
            if not ok:
                F.append(Finding("AUDIT_INCOMPLETE", "FAIL", "audit-actual.md does not mark every criterion MET or GAP"
                                 + (": " + ", ".join(missing) if missing else "")))
        else:
            p[7] = False
    if p.get(7) and gap:
        F.append(Finding("OPEN_GAP", "FAIL" if archived else "INFO",
                         "a criterion is a GAP" + (": an archived change is done only when every one is MET" if archived else "")))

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

    today = date.today()
    first_missing = next((s for s in (1, 2, 3, 4) if not p.get(s)), None)
    later = [s for s in (2, 3, 4, 7) if p.get(s) and first_missing and s > first_missing]
    if later:
        o = ov.get(first_missing)
        if o:
            F.append(Finding("STAGE_OVERRIDDEN", "WARN", f"stage {first_missing} skipped under an override by {o['by']}"
                             f" ({o['reason']}); backfill due {o['due_day']}"))
        else:
            F.append(Finding("STAGE_SKIPPED", "FAIL", f"stage {first_missing} ({STAGES[first_missing]}) is missing but "
                             f"stage(s) {', '.join(map(str, later))} exist"))
    if p[5] and not p.get(4) and not (4 in ov and ov[4]["due_day"] >= today):
        F.append(Finding("BUILT_BEFORE_PLAN_AUDIT", "FAIL", f"built ({rep.ticks} tick(s)) with no passed plan audit"))
    if p[5] and p.get(4) and tier == "full" and not has_approval(meta, 4):
        F.append(Finding("NO_STAGE4_APPROVAL", "WARN" if rep.listed else "FAIL",
                         "full tier with no operator stage-4 approval in change.toml"
                         + (" (begun before that rule)" if rep.listed else "")))
    for st, o in sorted(ov.items()):
        if not p.get(st) and o["due_day"] < today:
            F.append(Finding("OVERRIDE_OVERDUE", "FAIL", f"the stage-{st} backfill was due {o['due_day']} and is missing"))
    if archived and not p.get(7):
        F.append(Finding("ARCHIVED_UNAUDITED", "FAIL", "archived without an actual-vs-expected audit (stage 7)"))
    if archived and not p[5]:
        F.append(Finding("ARCHIVED_UNBUILT", "WARN", "archived with no recorded build"))

    if rep.legacy:
        for f in F:
            if f.severity == "FAIL":
                f.severity = "LEGACY"
        new_ticks = rep.ticks - int((entry or {}).get("x_count") or 0)
        if new_ticks > 0 and not p.get(4):
            F.append(Finding("LEGACY_NEW_TICKS", "FAIL",
                             f"legacy change gained {new_ticks} tick(s) since the freeze with no passed plan audit"))
    return rep


def discover(roots: list[str]) -> list[tuple[str, bool]]:
    """(change_dir, archived) for every change folder under each openspec root; unreadable dirs are skipped."""
    found = []
    for r in roots:
        cdir = os.path.join(r, "changes")
        try:
            names = sorted(os.listdir(cdir))
        except OSError:
            continue
        for d in names:
            full = os.path.join(cdir, d)
            if os.path.islink(full) or not os.path.isdir(full):
                continue
            if d == "archive":
                try:
                    for a in sorted(os.listdir(full)):
                        af = os.path.join(full, a)
                        if os.path.isdir(af) and not os.path.islink(af):
                            found.append((af, True))
                except OSError:
                    pass
            else:
                found.append((full, False))
    return found


def discover_roots(base: str, max_depth: int = 3) -> list[str]:
    """Every openspec/ directory under base, at most max_depth levels down."""
    roots = []
    base = os.path.realpath(base)
    for b, dirs, _files in os.walk(base, onerror=lambda e: None):
        depth = b[len(base):].count(os.sep)
        if os.path.basename(b) == "openspec":
            roots.append(b)
            dirs[:] = []
            continue
        if depth >= max_depth or os.path.basename(b) in ("node_modules", ".git"):
            dirs[:] = []
    return sorted(roots)


def run(roots: list[str], manifest: dict) -> list[ChangeReport]:
    return [analyze(d, lookup(manifest, d), archived) for d, archived in discover([os.path.realpath(r) for r in roots])]


def summary(reports: list[ChangeReport]) -> dict:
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
