"""credential-liveness: each machine credential a box declares matches its service's record, as its probe last saw.

The probe (`bin/orrery-credential-probe`) runs ON the box that holds the credential and checks the service's own
record of it without ever sending it. It writes a report with no value in it. This check reads those reports through
the read-only Box, so it works locally and over ssh. It holds no credential of its own; over ssh it uses whatever
identity the operator's ssh does.

This is the engine's VIEW, for runs and the deck. It is not the alert path: the probe's own systemd units fail on
the box, and the fleet alerter emails from that.

The discipline is `vault-capability`'s, copied on purpose:
- No report is a FAIL. Nothing measuring is how every silent outage started.
- A stale report is DRIFT, judged BEFORE its verdict: a stale OK is not an OK.
- "The probe could not assess" (probe_ok=false) is a WARN about the probe, never a claim about the credential.
- Pins (sha256 of each declaration and of the probe program, kept in the profile) make a hand edit on the box visible.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from ..box import Box
from ..model import Finding, Severity

ID = "credential-liveness"
TITLE = "declared machine credentials match their services' records, as their on-box probe last saw them"

_DECL_DIR = "/etc/orrery/credentials"
_REPORT_DIR = "/var/lib/orrery/credentials"
_STALE_MIN = 20                    # the probe runs every 5 minutes; same constant as the probe
_FUTURE_MIN = 5
_TS = "%Y-%m-%dT%H:%M:%SZ"
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")

# Short glosses; the probe's journal line carries the full wording.
_FAIL = {
    "BAD_DECLARATION": "the declaration is invalid or the store is unsafe to execute",
    "MISSING_VALUE": "the value is missing from the store",
    "BAD_VALUE": "the value has the wrong shape",
    "REVOKED": "the service has no such token (deleted)",
    "MISMATCH": "the store holds an old secret (regenerated or replaced)",
    "NO_OWNER": "no team, or not a user's token",
    "EXPIRED": "expired",
    "PAUSED": "paused",
    "NOT_IN_TEAM": "user or app not in the token's team",
    "ROLE_LIMITED": "its user is no longer owner or admin of the team",
    "INSUFFICIENT": "lacks an ability its consumers need",
    "SCOPE_UNVERIFIED": "scoped, and the scope is not verified to cover the consumers",
    "API_DISABLED": "the service's API is switched off",
    "ALLOWLIST_UNVERIFIED": "an address allowlist is set and not verified to admit the consumers",
}
_UNASSESSED = {"METADATA_UNAVAILABLE", "STORE_BROKEN"}   # nothing known (may pass); every other non-OK is a FAIL


class CredentialLivenessCheck:
    id = ID
    title = TITLE
    option_keys = frozenset({"dir", "report_dir", "pins"})
    required_keys: frozenset[str] = frozenset()

    def run(self, options: dict, box: Box) -> list[Finding]:
        decl_dir = options.get("dir", _DECL_DIR)
        report_dir = options.get("report_dir", _REPORT_DIR)
        pins = options.get("pins") or {}
        findings: list[Finding] = []

        files = box.list_files(decl_dir)
        top = decl_dir.rstrip("/") + "/"
        # Only files directly in the directory, as the probe itself lists them (a parked backups/ subdir is not live).
        names = sorted({f[len(top):-5] for f in (files or [])
                        if f.startswith(top) and f.endswith(".toml") and "/" not in f[len(top):]})
        if not names:
            return [Finding(ID, Severity.FAIL, decl_dir,
                            "no credential declarations, or the box could not be read: nothing is being checked",
                            expected="at least one <name>.toml", observed="none")]

        probe_pin = pins.get("probe")
        box_pin = (box.read_text(decl_dir.rstrip("/") + "/probe.sha256") or "").strip()
        if probe_pin and box_pin != probe_pin:
            findings.append(Finding(ID, Severity.DRIFT, "probe program",
                                    "the box's program pin differs from the profile's: the probe was changed by hand",
                                    expected=probe_pin[:12], observed=(box_pin[:12] or "absent")))

        for name in names:
            findings.extend(self._one(name, decl_dir, report_dir, pins, probe_pin, box))
        return findings

    def _one(self, name, decl_dir, report_dir, pins, probe_pin, box) -> list[Finding]:
        subject = f"credential {name}"
        out: list[Finding] = []
        if not _NAME.match(name) or name == "probe":
            return [Finding(ID, Severity.WARN, subject, "declaration file name is not a valid credential name")]

        decl_text = box.read_text(f"{decl_dir.rstrip('/')}/{name}.toml")
        want = pins.get(name)
        if decl_text is not None and want and _SHA.match(str(want)):
            have = hashlib.sha256(decl_text.encode("utf-8")).hexdigest()
            if have != want:
                out.append(Finding(ID, Severity.DRIFT, subject,
                                   "the declaration on the box differs from the pinned one",
                                   expected=want[:12], observed=have[:12]))
        elif decl_text is not None and not want:
            out.append(Finding(ID, Severity.WARN, subject, "the declaration is not pinned in the profile"))

        raw = box.read_text(f"{report_dir.rstrip('/')}/{name}.json")
        if raw is None:
            out.append(Finding(ID, Severity.FAIL, subject,
                               "no report (or the box could not be read): nothing is exercising this credential",
                               expected=f"a report refreshed within {_STALE_MIN}m", observed="absent"))
            return out
        try:
            rep = json.loads(raw)
        except ValueError:
            out.append(Finding(ID, Severity.WARN, subject, "report is not valid JSON"))
            return out
        if not isinstance(rep, dict) or rep.get("schema") != 1 or rep.get("name") != name:
            out.append(Finding(ID, Severity.WARN, subject, "report has the wrong schema or name"))
            return out

        age = self._age_minutes(rep.get("checked_at"))
        if age is None:
            out.append(Finding(ID, Severity.WARN, subject, "report has no usable checked_at"))
        elif age > _STALE_MIN:
            out.append(Finding(ID, Severity.DRIFT, subject,
                               "report is stale; its verdict is not current and the probe is probably not running",
                               expected=f"within {_STALE_MIN}m", observed=f"{int(age)}m old"))
        elif age < -_FUTURE_MIN:
            out.append(Finding(ID, Severity.WARN, subject, "report is from the future: a clock is wrong"))

        if probe_pin and rep.get("probe_sha256") and rep.get("probe_sha256") != probe_pin:
            out.append(Finding(ID, Severity.DRIFT, subject, "the report was written by an unpinned probe program"))

        verdict = str(rep.get("verdict", "UNKNOWN"))
        if verdict in _FAIL:                         # consumers are broken (or the declaration is): a FAIL
            out.append(Finding(ID, Severity.FAIL, subject, f"{verdict}: {_FAIL[verdict]}",
                               expected="OK", observed=verdict))
            return out
        if verdict in _UNASSESSED or rep.get("probe_ok") is False:
            out.append(Finding(ID, Severity.WARN, subject,
                               f"the probe could not assess the credential ({verdict}); this says nothing "
                               "about whether it works"))
            return out
        if verdict != "OK":
            out.append(Finding(ID, Severity.WARN, subject, f"unknown verdict {verdict!r}"))
            return out

        extra = rep.get("extra_abilities") or []
        if extra:
            out.append(Finding(ID, Severity.DRIFT, subject,
                               "holds more than its consumers need (least privilege)",
                               expected="only the declared abilities", observed=", ".join(map(str, extra))[:80]))
        if rep.get("store_exit") not in (0, None) or rep.get("store_stdout_bytes") or rep.get("store_stderr_bytes"):
            out.append(Finding(ID, Severity.DRIFT, subject,
                               "the store exits non-zero or prints when sourced (store hygiene)"))
        if not any(f.severity >= Severity.DRIFT for f in out):
            out.append(Finding(ID, Severity.OK, subject,
                               "matches the service's record (not exercised over the network)"
                               + (f" (checked {int(age)}m ago)" if age is not None else "")))
        return out

    @staticmethod
    def _age_minutes(stamp) -> float | None:
        if not isinstance(stamp, str):
            return None
        try:
            when = datetime.strptime(stamp, _TS).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
        return (datetime.now(timezone.utc) - when).total_seconds() / 60.0
