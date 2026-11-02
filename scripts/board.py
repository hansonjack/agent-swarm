"""Shared context board: short typed gists, unread cursors, boolean grep, unfold.

Port of Agensh's board-service gist layer to the plain-standard-library file model
of agent-swarm (.research/notes/agensh-board.md section 10.3). Storage layout::

    <home>/projects/<P>/board/notes/N-000001.json        immutable gist (one file each)
    <home>/projects/<P>/board/notes/detail/N-000001.txt  optional side-channel text
    <home>/projects/<P>/board/cursors/<agent_id>.json     per-agent unread cursor

Commands (run from the skill root)::

    python scripts/board.py note     --type FACT --content "..." [--delegation-id L]
                                     [--ttl 3600] [--detail-file PATH | --detail-text TEXT]
    python scripts/board.py read     [--all]
    python scripts/board.py snapshot [--peek]
    python scripts/board.py ack      --cursor N
    python scripts/board.py grep     [--words '(...)'] [--types FAIL|FACT] [--limit 500]
                                     [--since YYYY-MM-DD]
    python scripts/board.py unfold   --labels N-000123,N-000124

Every command accepts ``--json`` and prints exactly one envelope::

    {"ok": true,  "command": "board.read", "project_id": "P-...", "data": {...}}
    {"ok": false, "command": "board.read", "error": {"code": ..., "message": ..., "details": {...}}}

Exit codes are the contract ones (0/2/3/4/5/6 via ``swarmlib.EXIT_*``). The board
is a *read-mostly* shared gist layer: it never replaces the task board, the claim
lease (``claim_task.py``) or the event log. Notes are immutable; read views are
replayed from files on every call.
"""

from __future__ import annotations

import copy
import datetime
import os
import pathlib
import re
import sys

_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import swarmlib as lib  # noqa: E402  (path shim above)


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

NOTE_TYPES = ("FACT", "OBSERVED", "FAIL", "CLAIM", "PATCH_SUMMARY")
MAX_CONTENT_CHARS = 100
MAX_PATCH_SUMMARY_CHARS = 300
MAX_BOARD_ENTRIES = 2000
DEFAULT_CLAIM_TTL_SECONDS = 3600
MAX_DELEGATION_CHARS = 128
MAX_DETAIL_EXCERPT_CHARS = 90

GREP_MAX_TERMS = 50
GREP_MAX_LIMIT = 500
GREP_DEFAULT_LIMIT = 500

UNFOLD_MAX_LABELS = 100

# Admission filter copied from Agensh shared_lessons.py:25 (returns status=ignored).
NONE_TOKENS = ("(none)", "none", "-", "\u2014")

# verifier.py:15-28 - hard write gate for PATCH_SUMMARY evidence.
INVALID_EVIDENCE_PHRASES = (
    "tbd",
    "pending",
    "not verified",
    "unverified",
    "should work",
    "should pass",
    "looks right",
    "looks correct",
    "seems to work",
    "to be verified",
    "will verify",
    "n/a",
)

# shared_lessons.py:26-29 - soft checkpoint gate (substring match).
PATCH_SUMMARY_WEAK_EVIDENCE = (
    "pending", "not verified", "unverified", "should", "will verify",
    "to be verified", "tbd", "looks", "seems",
)
PATCH_SUMMARY_SOLID_EVIDENCE_RE = re.compile(
    r"\b(pass(?:ed|es)?|verified|confirmed|no longer|now returns|now produces)\b",
    re.IGNORECASE,
)

NOTE_ID_RE = re.compile(r"^N-([0-9]{3,})$")
NOTE_FILE_RE = re.compile(r"^N-([0-9]{3,})\.json$")
SINCE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

UNFOLD_HEADER = (
    "==== UNFOLDED DETAIL ====\n"
    "\u4ec5\u672c step \u5c55\u5f00\uff0c\u4e0d\u56de\u6d41\u5230\u5171\u4eab\u677f\uff1b"
    "\u540c\u4f34\u4ecd\u53ea\u770b\u5230 gist \u5c42\u2014\u2014\u82e5\u5176\u4e2d\u5185\u5bb9"
    "\u5bf9\u540c\u4f34\u91cd\u8981\uff0c\u8bf7\u81ea\u5df1\u53d1\u5e03\u4e00\u6761 note\u3002"
)


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #

def notes_dir(pdir):
    return lib.board_dir(pdir) / "notes"


def note_detail_dir(pdir):
    return notes_dir(pdir) / "detail"


def note_path(pdir, note_id):
    return notes_dir(pdir) / (note_id + ".json")


def note_detail_path(pdir, note_id):
    return note_detail_dir(pdir) / (note_id + ".txt")


def cursors_dir(pdir):
    return lib.board_dir(pdir) / "cursors"


def cursor_path(pdir, agent_id):
    return cursors_dir(pdir) / (agent_id + ".json")


def _project_rel(pdir, path):
    try:
        return pathlib.Path(path).relative_to(pathlib.Path(pdir)).as_posix()
    except ValueError:  # pragma: no cover - all callers pass project paths
        return pathlib.Path(path).as_posix()


def _unlink_quiet(path):
    try:
        pathlib.Path(path).unlink()
    except OSError:
        pass


def _read_text_file(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")


def _create_bytes_exclusive(path, data):
    """O_CREAT|O_EXCL write of raw bytes (same primitive as create_json_exclusive)."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o644)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        _unlink_quiet(path)
        raise
    else:
        os.close(fd)


# --------------------------------------------------------------------------- #
# Lock helpers (reuse swarmlib's directory mutex; per-agent lock for cursors)
# --------------------------------------------------------------------------- #

def _project_lock(ctx, pdir):
    return lib.lock(pdir, "project", timeout=lib.lock_timeout_of(ctx.config),
                    stale_seconds=lib.stale_lock_of(ctx.config))


def _cursor_lock(ctx, pdir, agent_id):
    return lib.lock(pdir, "cursor-" + str(agent_id),
                    timeout=lib.lock_timeout_of(ctx.config),
                    stale_seconds=lib.stale_lock_of(ctx.config))


# --------------------------------------------------------------------------- #
# Time / rendering helpers
# --------------------------------------------------------------------------- #

def project_t0(project):
    """Rendering origin: PROJECT.json.created_at (stable across processes)."""
    value = (project or {}).get("created_at")
    if isinstance(value, str):
        try:
            return lib.parse_ts(value)
        except ValueError:
            pass
    return lib.now_utc()


def rel_minutes(ts_value, t0):
    try:
        moment = lib.parse_ts(ts_value)
    except (ValueError, TypeError):
        return 0.0
    return max(0.0, (moment - t0).total_seconds() / 60.0)


# --------------------------------------------------------------------------- #
# Admission: type / content cap / evidence gate
# --------------------------------------------------------------------------- #

def normalize_note_type(raw):
    value = str(raw or "").strip().upper()
    if value not in NOTE_TYPES:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "unknown note type %r; allowed: %s" % (raw, ", ".join(NOTE_TYPES)),
            lib.EXIT_USAGE, {"type": raw})
    return value


def parse_patch_field(content, field_name):
    """Port of shared_lessons.parse_patch_summary_field: '|' segments, 'field=' prefix."""
    prefix = field_name.lower() + "="
    for part in str(content or "").split("|"):
        segment = part.strip()
        if segment.lower().startswith(prefix):
            return segment[len(prefix):].strip()
    return None


def invalid_evidence_phrase(value):
    """Return the matched placeholder phrase (or a marker) for an evidence value."""
    if value is None:
        return "(missing evidence=)"
    norm = value.strip().lower()
    if not norm:
        return "(empty evidence=)"
    for phrase in INVALID_EVIDENCE_PHRASES:
        if norm == phrase:
            return phrase
        if norm.startswith(phrase):
            tail = norm[len(phrase):]
            if not tail or not tail[0].isalpha():
                return phrase
    return None


def check_patch_summary(content, truncated=False):
    """Hard gate: files= / idea= / evidence= present and evidence non-placeholder."""
    fields = {name: parse_patch_field(content, name)
              for name in ("files", "idea", "evidence")}
    missing = [name for name in ("files", "idea", "evidence")
               if not (fields[name] or "").strip()]
    if missing:
        message = ("PATCH_SUMMARY must carry non-empty files=, idea= and evidence= "
                   "fields (missing/empty: %s)" % ", ".join(missing))
        if truncated:
            message += ("; the content was truncated to %d chars, so the missing "
                        "field must fit inside the cap" % MAX_PATCH_SUMMARY_CHARS)
        raise lib.SwarmError(
            "EVIDENCE_PLACEHOLDER", message, lib.EXIT_USAGE,
            {"field": missing[0], "missing": missing,
             "content_excerpt": content[:120], "truncated": bool(truncated)})
    matched = invalid_evidence_phrase(fields["evidence"])
    if matched is not None:
        message = ("PATCH_SUMMARY evidence %r is a placeholder; run the check and "
                   "cite its real output (e.g. evidence=... 12 passed)"
                   % fields["evidence"][:80])
        if truncated:
            message += ("; the content was truncated to %d chars before the check"
                        % MAX_PATCH_SUMMARY_CHARS)
        raise lib.SwarmError(
            "EVIDENCE_PLACEHOLDER", message, lib.EXIT_USAGE,
            {"field": "evidence", "value_excerpt": fields["evidence"][:80],
             "matched": matched, "truncated": bool(truncated)})


def is_verified_checkpoint(content):
    """Soft checkpoint: strong evidence word, no weak-evidence substring."""
    evidence = parse_patch_field(content, "evidence")
    if not evidence:
        return False
    low = evidence.strip().lower()
    if not low:
        return False
    if any(word in low for word in PATCH_SUMMARY_WEAK_EVIDENCE):
        return False
    return bool(PATCH_SUMMARY_SOLID_EVIDENCE_RE.search(evidence))


def prepare_content(kind, raw):
    """Strip, admission-filter, truncate. Returns ``(content|None, truncated, length)``."""
    stripped = str(raw or "").strip()
    if not stripped:
        raise lib.SwarmError(
            "SCHEMA_INVALID", "content must not be empty (after strip())",
            lib.EXIT_USAGE, {"type": kind})
    if stripped.lower() in NONE_TOKENS:
        return None, False, len(stripped)
    cap = MAX_PATCH_SUMMARY_CHARS if kind == "PATCH_SUMMARY" else MAX_CONTENT_CHARS
    original_length = len(stripped)
    content = stripped[:cap]
    truncated = original_length > cap
    if kind == "PATCH_SUMMARY":
        check_patch_summary(content, truncated=truncated)
    return content, truncated, original_length


def normalize_delegation(raw):
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if len(value) > MAX_DELEGATION_CHARS:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "delegation_id is %d chars; the maximum is %d"
            % (len(value), MAX_DELEGATION_CHARS),
            lib.EXIT_USAGE, {"length": len(value), "max": MAX_DELEGATION_CHARS})
    return value


def claim_expiry(kind, raw_ttl, ts):
    if kind != "CLAIM":
        return None
    ttl = DEFAULT_CLAIM_TTL_SECONDS
    if raw_ttl is not None:
        try:
            ttl = float(raw_ttl)
        except (TypeError, ValueError):
            raise lib.SwarmError(
                "USAGE", "--ttl must be a number of seconds, got %r" % (raw_ttl,),
                lib.EXIT_USAGE, {"ttl": raw_ttl})
        if ttl < 0:
            raise lib.SwarmError("USAGE", "--ttl must be >= 0 seconds",
                                 lib.EXIT_USAGE, {"ttl": raw_ttl})
    return lib.ts_add(ts, int(ttl))


def _ensure_registered_agent(pdir, agent_id):
    if not agent_id:
        raise lib.SwarmError(
            "USAGE", "--agent is required for this command (or set AGENT_SWARM_AGENT)",
            lib.EXIT_USAGE)
    if lib.read_agent(pdir, agent_id) is None:
        raise lib.SwarmError(
            "AGENT_NOT_FOUND",
            "agent %r is not registered in this project; join first: "
            "python scripts/discover_project.py join --agent %s --client <client>"
            % (agent_id, agent_id),
            lib.EXIT_NOT_FOUND, {"agent_id": agent_id})
    return agent_id


# --------------------------------------------------------------------------- #
# Note files: scan / load / allocate
# --------------------------------------------------------------------------- #

def _scan_note_files(pdir, window):
    """Return ``([(number, path)], total, degraded)``; window=None means full history."""
    directory = notes_dir(pdir)
    try:
        if not directory.is_dir():
            return [], 0, False
        collected = []
        with os.scandir(str(directory)) as entries:
            for entry in entries:
                match = NOTE_FILE_RE.match(entry.name)
                if match is None:
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                collected.append((int(match.group(1)), entry.name))
    except OSError:
        return [], 0, True
    collected.sort(key=lambda item: item[0])
    total = len(collected)
    if window is not None and total > window:
        collected = collected[-window:]
    return [(number, directory / name) for number, name in collected], total, False


def _max_note_number(pdir):
    directory = notes_dir(pdir)
    best = 0
    try:
        with os.scandir(str(directory)) as entries:
            for entry in entries:
                match = NOTE_FILE_RE.match(entry.name)
                if match is None:
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                best = max(best, int(match.group(1)))
    except FileNotFoundError:
        return 0
    except OSError as exc:
        raise lib.SwarmError(
            "INTERNAL", "cannot scan the notes directory %s: %s" % (directory, exc),
            lib.EXIT_INTERNAL, {"path": str(directory)})
    return best


def _entry_from_doc(doc, number):
    if not isinstance(doc, dict):
        return None
    kind = str(doc.get("type") or "").strip().upper()
    if kind not in NOTE_TYPES:
        return None
    content = doc.get("content")
    if not isinstance(content, str):
        return None
    note_id = doc.get("note_id")
    if not isinstance(note_id, str) or NOTE_ID_RE.match(note_id) is None:
        note_id = "N-%06d" % number
    agent_id = doc.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        agent_id = "A-unknown-agent"
    detail = doc.get("detail")
    if not (isinstance(detail, dict) and isinstance(detail.get("path"), str)):
        detail = None
    ts = doc.get("ts")
    if not isinstance(ts, str):
        ts = ""
    delegation = doc.get("delegation_id")
    if not isinstance(delegation, str):
        delegation = None
    expires_at = doc.get("expires_at")
    if not isinstance(expires_at, str):
        expires_at = None
    original_length = doc.get("original_length")
    if isinstance(original_length, bool) or not isinstance(original_length, int):
        original_length = len(content)
    return {
        "note_id": note_id,
        "agent_id": agent_id,
        "client": doc.get("client") if isinstance(doc.get("client"), str) else "other",
        "session_id": doc.get("session_id") if isinstance(doc.get("session_id"), str) else "",
        "type": kind,
        "content": content,
        "ts": ts,
        "delegation_id": delegation,
        "expires_at": expires_at,
        "detail": detail,
        "has_detail": bool(detail),
        "truncated": bool(doc.get("truncated")),
        "original_length": original_length,
        "_n": number,
        "_dup": 1,
        "_first_ts": ts,
        "_last_ts": ts,
        "_agent_ids": [agent_id],
        "_delegation_ids": [delegation],
    }


def load_notes(pdir, window=MAX_BOARD_ENTRIES):
    """Load note entries ordered by numeric id; returns (entries, total, degraded, skipped)."""
    pairs, total, degraded = _scan_note_files(pdir, window)
    entries = []
    skipped = 0
    for number, path in pairs:
        try:
            doc = lib.read_json(path)
        except lib.SwarmError:
            skipped += 1
            continue
        entry = _entry_from_doc(doc, number)
        if entry is None:
            skipped += 1
            continue
        entries.append(entry)
    return entries, total, degraded, skipped


def _load_detail_payload(args):
    detail_file = getattr(args, "detail_file", None)
    detail_text = getattr(args, "detail_text", None)
    if detail_file and detail_text is not None:
        raise lib.SwarmError(
            "USAGE", "use only one of --detail-file / --detail-text", lib.EXIT_USAGE)
    if detail_file:
        path = pathlib.Path(detail_file)
        if not path.is_file():
            raise lib.SwarmError(
                "NOT_FOUND", "detail file not found: %s" % path,
                lib.EXIT_NOT_FOUND, {"path": str(path)})
        try:
            return path.read_bytes()
        except OSError as exc:
            raise lib.SwarmError(
                "INTERNAL", "cannot read detail file %s: %s" % (path, exc),
                lib.EXIT_INTERNAL, {"path": str(path)})
    if detail_text is not None:
        if not str(detail_text).strip():
            raise lib.SwarmError(
                "USAGE", "--detail-text must not be empty", lib.EXIT_USAGE)
        return str(detail_text).encode("utf-8")
    return None


def _cleanup_orphan_detail(path):
    """Remove a detail file whose note JSON was never published (review BD-1)."""
    _unlink_quiet(path)
    return not pathlib.Path(path).exists()


def _allocate_note(pdir, make_doc, detail_bytes):
    directory = notes_dir(pdir)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise lib.SwarmError(
            "INTERNAL", "cannot create notes directory %s: %s" % (directory, exc),
            lib.EXIT_INTERNAL, {"path": str(directory)})
    floor = 0
    for _attempt in range(32):
        number = max(_max_note_number(pdir), floor) + 1
        note_id = "N-%06d" % number
        detail_written = None
        detail_meta = None
        if detail_bytes is not None:
            target = note_detail_path(pdir, note_id)
            try:
                _create_bytes_exclusive(target, detail_bytes)
            except FileExistsError:
                # Review BD-1: a crash between "detail file written" and "note
                # file published" used to leave an orphan detail file that made
                # every later detail-bearing note retry the same id 32 times and
                # fail with a permanent INTERNAL. Allocation runs under the
                # project lock and note_id is one past every existing note, so a
                # detail file at this id belongs to nobody: remove it and reuse
                # the id. If it cannot be removed, skip the id (never loop on the
                # same number) so the board stays writable.
                if note_path(pdir, note_id).exists() or not _cleanup_orphan_detail(
                        target):
                    floor = number
                continue
            except OSError as exc:
                raise lib.SwarmError(
                    "INTERNAL", "cannot write detail file %s: %s" % (target, exc),
                    lib.EXIT_INTERNAL, {"path": str(target)})
            detail_written = target
            detail_meta = {
                "path": _project_rel(pdir, target),
                "bytes": len(detail_bytes),
                "sha256": lib.sha256_bytes(detail_bytes),
            }
        doc = make_doc(note_id, detail_meta)
        errors = lib.validate_doc("note", doc)
        if errors:
            if detail_written is not None:
                _unlink_quiet(detail_written)
            raise lib.SwarmError(
                "INTERNAL",
                "internal note document failed schema validation: %s"
                % "; ".join(errors[:5]),
                lib.EXIT_INTERNAL, {"errors": errors})
        try:
            lib.create_json_exclusive(note_path(pdir, note_id), doc)
        except FileExistsError:
            if detail_written is not None:
                _unlink_quiet(detail_written)
            continue
        except OSError as exc:
            if detail_written is not None:
                _unlink_quiet(detail_written)
            raise lib.SwarmError(
                "INTERNAL", "cannot write note %s: %s" % (note_id, exc),
                lib.EXIT_INTERNAL, {"note_id": note_id})
        return doc
    raise lib.SwarmError("INTERNAL", "could not allocate a note id after 32 attempts",
                         lib.EXIT_INTERNAL)


# --------------------------------------------------------------------------- #
# Replay: patch replacement / FAIL invalidation / dedupe / expiry
# --------------------------------------------------------------------------- #

def _delegation_fail_count(entries, agent_id, delegation_id):
    return sum(
        1 for entry in entries
        if entry.get("type") == "FAIL"
        and entry.get("agent_id") == agent_id
        and entry.get("delegation_id") == delegation_id)


def _admit(entries, entry):
    """Port of SharedLessons._admit (patch replacement + FAIL invalidation)."""
    kind = entry["type"]
    agent_id = entry["agent_id"]
    delegation = entry["delegation_id"]

    if kind == "PATCH_SUMMARY":
        if is_verified_checkpoint(entry["content"]):
            entry["_verified_checkpoint"] = True
        fail_count = _delegation_fail_count(entries, agent_id, delegation)
        if fail_count:
            entry["_local_fail_count"] = fail_count
        for index in range(len(entries) - 1, -1, -1):
            prior = entries[index]
            if (prior.get("type") == "PATCH_SUMMARY"
                    and prior.get("agent_id") == agent_id
                    and prior.get("delegation_id") == delegation):
                entry["_first_ts"] = prior.get("_first_ts") or prior.get("ts")
                entry["_last_ts"] = entry.get("ts")
                entry["_replaced_ids"] = list(prior.get("_replaced_ids") or []) + [
                    prior.get("note_id")]
                entries[index] = entry
                return

    if kind == "FAIL":
        fail_count = _delegation_fail_count(entries, agent_id, delegation) + 1
        for prior in reversed(entries):
            if (prior.get("type") == "PATCH_SUMMARY"
                    and prior.get("agent_id") == agent_id
                    and prior.get("delegation_id") == delegation):
                prior.pop("_verified_checkpoint", None)
                prior["_invalidated_by_fail"] = entry["content"][:MAX_CONTENT_CHARS]
                prior["_local_fail_count"] = fail_count
                break

    entries.append(entry)
    if len(entries) > MAX_BOARD_ENTRIES:
        del entries[:len(entries) - MAX_BOARD_ENTRIES]


def replay_entries(entries, now=None):
    admitted = []
    for entry in entries:
        _admit(admitted, copy.deepcopy(entry))
    return admitted


def _dedupe(entries):
    """Exact (type, whitespace-collapsed content) dedupe; CLAIM/PATCH stay separate."""
    non_claims = [e for e in entries if e.get("type") not in ("CLAIM", "PATCH_SUMMARY")]
    claims = [e for e in entries if e.get("type") == "CLAIM"]
    patches = [e for e in entries if e.get("type") == "PATCH_SUMMARY"]
    index = {}
    deduped = []
    for entry in non_claims:
        key = (entry.get("type"), " ".join(str(entry.get("content", "")).split()))
        if key in index:
            prior = index[key]
            prior["_dup"] = int(prior.get("_dup", 1)) + 1
            last = entry.get("_last_ts") or entry.get("ts") or ""
            if last > str(prior.get("_last_ts") or ""):
                prior["_last_ts"] = last
            if entry.get("agent_id") not in prior["_agent_ids"]:
                prior["_agent_ids"].append(entry.get("agent_id"))
            if entry.get("delegation_id") not in prior["_delegation_ids"]:
                prior["_delegation_ids"].append(entry.get("delegation_id"))
            continue
        item = copy.deepcopy(entry)
        item["_dup"] = 1
        item["_agent_ids"] = [entry.get("agent_id")]
        item["_delegation_ids"] = [entry.get("delegation_id")]
        index[key] = item
        deduped.append(item)
    for entry in claims + patches:
        item = copy.deepcopy(entry)
        item.setdefault("_dup", 1)
        item.setdefault("_agent_ids", [entry.get("agent_id")])
        item.setdefault("_delegation_ids", [entry.get("delegation_id")])
        deduped.append(item)
    return deduped


def _sort_key(entry):
    return (str(entry.get("_first_ts") or entry.get("ts") or ""),
            int(entry.get("_n") or 0))


def _claim_expired(entry, now):
    if entry.get("type") != "CLAIM":
        return False
    expires_at = entry.get("expires_at")
    if not expires_at:
        return False
    try:
        return lib.parse_ts(expires_at) <= now
    except ValueError:
        return True


def select_entries(admitted, now, filter_expired=True):
    """Return (entries, expired_filtered, deduped_away)."""
    deduped = _dedupe(admitted)
    kept = []
    expired_filtered = 0
    for entry in deduped:
        if filter_expired and _claim_expired(entry, now):
            expired_filtered += 1
            continue
        kept.append(entry)
    deduped_away = sum(max(0, int(e.get("_dup", 1)) - 1) for e in kept)
    kept.sort(key=_sort_key)
    return kept, expired_filtered, deduped_away


def _type_counts(entries):
    counts = {kind: 0 for kind in NOTE_TYPES}
    for entry in entries:
        kind = entry.get("type")
        if kind in counts:
            counts[kind] += 1
    return counts


# --------------------------------------------------------------------------- #
# Public entry views and rendering
# --------------------------------------------------------------------------- #

def public_entry(entry, all_view=False):
    out = {
        "note_id": entry.get("note_id"),
        "label": entry.get("note_id"),
        "agent_id": entry.get("agent_id"),
        "client": entry.get("client"),
        "session_id": entry.get("session_id"),
        "type": entry.get("type"),
        "content": entry.get("content"),
        "ts": entry.get("ts"),
        "first_ts": entry.get("_first_ts") or entry.get("ts"),
        "delegation_id": entry.get("delegation_id"),
        "expires_at": entry.get("expires_at"),
        "truncated": bool(entry.get("truncated")),
        "original_length": entry.get("original_length"),
        "dup": int(entry.get("_dup", 1) or 1),
        "agent_ids": list(entry.get("_agent_ids") or [entry.get("agent_id")]),
        "delegation_ids": list(entry.get("_delegation_ids") or [entry.get("delegation_id")]),
        "has_detail": bool(entry.get("has_detail")),
        "detail": entry.get("detail"),
        "verified": bool(entry.get("_verified_checkpoint")),
        "invalidated_by_fail": bool(entry.get("_invalidated_by_fail")),
        "invalidated_reason": entry.get("_invalidated_by_fail") or "",
        "local_failures": int(entry.get("_local_fail_count") or 0),
        "replaced_ids": list(entry.get("_replaced_ids") or []),
    }
    if all_view:
        out["_label"] = entry.get("note_id")
        out["_expires_at"] = entry.get("expires_at")
        out["_has_detail"] = bool(entry.get("has_detail"))
        out["_first_ts"] = entry.get("_first_ts")
        out["_last_ts"] = entry.get("_last_ts")
        out["_dup"] = int(entry.get("_dup", 1) or 1)
    return out


def _patch_status_suffix(entry):
    status = []
    if entry.get("_verified_checkpoint"):
        status.append("verified")
    if entry.get("_invalidated_by_fail"):
        status.append("invalidated")
    fail_count = int(entry.get("_local_fail_count") or 0)
    if fail_count:
        status.append("local_failures=%d" % fail_count)
    return (" [status=%s]" % ",".join(status)) if status else ""


def format_entry_line(entry, t0, now):
    kind = entry.get("type")
    agent_id = entry.get("agent_id")
    stamp = entry.get("_first_ts") or entry.get("ts")
    rel = rel_minutes(stamp, t0)
    if kind == "PATCH_SUMMARY":
        return "[t%s/PATCH_SUMMARY +%.1fm] %s%s" % (
            agent_id, rel, entry.get("content"), _patch_status_suffix(entry))
    if kind == "CLAIM":
        left = ""
        expires_at = entry.get("expires_at")
        if expires_at:
            try:
                seconds = (lib.parse_ts(expires_at) - now).total_seconds()
            except ValueError:
                seconds = 0.0
            left = ", +%.1fm left" % max(0.0, seconds / 60.0)
        return "[t%s/CLAIM +%.1fm%s] %s" % (agent_id, rel, left, entry.get("content"))
    dup = int(entry.get("_dup", 1) or 1)
    suffix = " (x%d)" % dup if dup > 1 else ""
    return "[t%s/%s +%.1fm] %s%s" % (
        agent_id, kind, rel, entry.get("content"), suffix)


def unfold_index(entries):
    lines = []
    for entry in entries:
        if not entry.get("has_detail"):
            continue
        excerpt = " ".join(str(entry.get("content") or "").split())
        if len(excerpt) > MAX_DETAIL_EXCERPT_CHARS:
            excerpt = excerpt[:MAX_DETAIL_EXCERPT_CHARS].rstrip() + " ..."
        lines.append("[Unfoldable: %s %s %s]"
                     % (entry.get("note_id"), entry.get("type"), excerpt))
    return lines


def format_view(entries, t0, now):
    """Patch summaries -> Active claims -> Shared lessons (+ Unfoldable index)."""
    if not entries:
        return "(no shared notes yet)"
    patches = [e for e in entries if e.get("type") == "PATCH_SUMMARY"]
    claims = [e for e in entries if e.get("type") == "CLAIM"]
    durable = [e for e in entries if e.get("type") not in ("PATCH_SUMMARY", "CLAIM")]
    parts = []
    if patches:
        parts.append("[Patch summaries \u2014 candidate fixes proposed by peer "
                     "agents; review BEFORE deciding to submit or to propose your own]")
        parts.extend(format_entry_line(e, t0, now) for e in patches)
    if claims:
        if parts:
            parts.append("")
        parts.append("[Active claims \u2014 peer agents' current targets; pick a "
                     "different angle if your plan duplicates theirs]")
        parts.extend(format_entry_line(e, t0, now) for e in claims)
    if durable:
        if patches or claims:
            parts.append("")
            parts.append("[Shared lessons]")
        parts.extend(format_entry_line(e, t0, now) for e in durable)
    index = unfold_index(entries)
    if index:
        parts.append("")
        parts.extend(index)
    return "\n".join(parts)


def _degraded_text(skipped):
    return ("[board_degraded] the shared board could not be read completely "
            "(%d unreadable/unparseable note file(s)); this view is UNKNOWN, not "
            "empty \u2014 do not report \"no unread\" from this output." % skipped)


# --------------------------------------------------------------------------- #
# Cursors
# --------------------------------------------------------------------------- #

def read_cursor(pdir, agent_id):
    """Return ``(cursor, doc, degraded)``; degraded means unreadable/corrupt."""
    path = cursor_path(pdir, agent_id)
    try:
        if not path.is_file():
            return 0, None, False
        doc = lib.read_json(path)
    except (lib.SwarmError, OSError):
        return 0, None, True
    if not isinstance(doc, dict):
        return 0, None, True
    value = doc.get("cursor")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0, None, True
    owner = doc.get("agent_id")
    if owner is not None and owner != agent_id:
        return 0, None, True
    return value, doc, False


def write_cursor(pdir, project_id, agent_id, value, previous):
    path = cursor_path(pdir, agent_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "agent_id": agent_id,
            "project_id": project_id,
            "cursor": int(value),
            "updated_at": lib.ts_str(),
            "version": 1,
        }
        if isinstance(previous, dict):
            try:
                doc["version"] = max(1, int(previous.get("version") or 1) + 1)
            except (TypeError, ValueError):
                doc["version"] = 1
        lib.write_json(path, doc)
    except OSError as exc:
        raise lib.SwarmError(
            "INTERNAL", "cannot write cursor %s: %s" % (path, exc),
            lib.EXIT_INTERNAL, {"path": str(path)})
    return doc


# --------------------------------------------------------------------------- #
# Boolean grep: tokenizer + recursive-descent parser (port of Agensh gquery.py)
# --------------------------------------------------------------------------- #

_SPECIAL = "|&()"


class QueryError(ValueError):
    pass


def _tokenize(source):
    out = []
    buffer = []

    def flush():
        word = "".join(buffer).strip()
        buffer.clear()
        if word:
            out.append(("WORD", word))

    for char in source or "":
        if char in _SPECIAL:
            flush()
            out.append((char, char))
        else:
            buffer.append(char)
    flush()
    return out


def parse_query(expr):
    tokens = _tokenize(expr)
    if not tokens:
        raise QueryError("empty expression")
    pos = 0
    depth = 0

    def peek():
        return tokens[pos][0] if pos < len(tokens) else ""

    def parse_or():
        nonlocal pos
        parts = [parse_and()]
        while peek() == "|":
            pos += 1
            parts.append(parse_and())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def parse_and():
        nonlocal pos
        parts = [parse_factor()]
        while peek() == "&":
            pos += 1
            parts.append(parse_factor())
        return parts[0] if len(parts) == 1 else ("and", parts)

    def parse_factor():
        nonlocal pos, depth
        token = peek()
        if token == "(":
            pos += 1
            depth += 1
            if peek() == ")":
                raise QueryError("empty group '()' \u2014 put at least one term inside")
            inner = parse_or()
            if peek() != ")":
                raise QueryError("unbalanced '(' \u2014 missing a closing ')'")
            pos += 1
            depth -= 1
            return inner
        if token == "WORD":
            word = tokens[pos][1]
            pos += 1
            return ("term", word)
        if token == ")":
            if depth > 0:
                raise QueryError("expected a term before ')'")
            raise QueryError("unexpected ')' \u2014 no matching '('")
        if token in ("&", "|"):
            raise QueryError("'%s' needs a term on both sides" % token)
        raise QueryError("expected a search term")

    node = parse_or()
    if pos != len(tokens):
        token = peek()
        if token == ")":
            raise QueryError("unexpected ')' \u2014 no matching '('")
        raise QueryError(
            "missing an operator ('&' or '|') before "
            + ("'('" if token == "(" else repr(tokens[pos][1])))
    return node


def count_terms(node):
    if node[0] == "term":
        return 1
    return sum(count_terms(child) for child in node[1])


def compile_predicate(node):
    """Compile the AST into ``predicate(content_lower) -> bool`` (literal substring)."""
    if node[0] == "term":
        term = node[1].lower()

        def is_match(text, needle=term):
            return needle in text

        return is_match
    children = [compile_predicate(child) for child in node[1]]
    if node[0] == "and":
        def all_match(text, checks=children):
            return all(check(text) for check in checks)

        return all_match

    def any_match(text, checks=children):
        return any(check(text) for check in checks)

    return any_match


def parse_type_list(raw, valid):
    if "(" in raw or ")" in raw:
        raise QueryError("brackets are not valid in --types; it is a flat list, "
                         "e.g. FAIL|FACT")
    parts = []
    current = []
    for char in raw:
        if char in "|&,":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    out = []
    seen = set()
    for part in parts:
        kind = part.strip().upper()
        if not kind:
            continue
        if kind not in valid:
            raise QueryError("unknown type %r; valid types are %s"
                             % (kind, ", ".join(sorted(valid))))
        if kind not in seen:
            seen.add(kind)
            out.append(kind)
    return out


def _grep_limit(raw):
    if raw is None:
        return GREP_DEFAULT_LIMIT, False
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--limit must be an integer, got %r" % (raw,),
                             lib.EXIT_USAGE, {"limit": raw})
    clamped = False
    if value < 1:
        value = 1
        clamped = True
    elif value > GREP_MAX_LIMIT:
        value = GREP_MAX_LIMIT
        clamped = True
    return value, clamped


# --------------------------------------------------------------------------- #
# Command handlers
# --------------------------------------------------------------------------- #

def cmd_note(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    project = ctx.load_project_doc()
    lib.ensure_project_active(project, pdir)
    agent_id = ctx.require_agent()
    _ensure_registered_agent(pdir, agent_id)

    kind = normalize_note_type(args.type)
    content, truncated, original_length = prepare_content(kind, args.content)
    if content is None:
        return lib.Result(
            "board.note", project_id,
            {"status": "ignored", "note_id": None, "label": None, "type": kind,
             "content": str(args.content).strip(), "truncated": False,
             "original_length": original_length, "delegation_id": None,
             "expires_at": None, "detail": None, "dedup_key": None},
            ["board.note: ignored (admission filter \u2014 %r); no note written"
             % str(args.content).strip()])

    delegation_id = normalize_delegation(args.delegation_id)
    ts = lib.ts_str()
    expires_at = claim_expiry(kind, args.ttl, ts)
    detail_bytes = _load_detail_payload(args)
    dedup_key = lib.sha256_text(
        kind + "\x00" + " ".join(content.split()) + "\x00" + (delegation_id or ""))
    client = ctx.client
    session_id = ctx.session_id
    verified_checkpoint = kind == "PATCH_SUMMARY" and is_verified_checkpoint(content)

    def make_doc(note_id, detail_meta):
        return {
            "note_id": note_id,
            "project_id": project_id,
            "agent_id": agent_id,
            "client": client,
            "session_id": session_id,
            "ts": ts,
            "type": kind,
            "content": content,
            "delegation_id": delegation_id,
            "expires_at": expires_at,
            "detail": detail_meta,
            "dedup_key": dedup_key,
            "truncated": truncated,
            "original_length": original_length,
            "schema_version": 1,
            "version": 1,
        }

    with _project_lock(ctx, pdir):
        doc = _allocate_note(pdir, make_doc, detail_bytes)

    data = {
        "note_id": doc["note_id"],
        "label": doc["note_id"],
        "project_id": project_id,
        "type": kind,
        "content": doc["content"],
        "truncated": truncated,
        "original_length": original_length,
        "delegation_id": delegation_id,
        "expires_at": expires_at,
        "status": "admitted",
        "dedup_key": dedup_key,
        "detail": doc["detail"],
        "client": client,
        "session_id": session_id,
        "verified_checkpoint": verified_checkpoint,
    }
    lines = ["%s %s admitted: %s%s" % (
        doc["note_id"], kind, doc["content"],
        " (truncated from %d chars)" % original_length if truncated else "")]
    if doc["detail"]:
        lines.append("detail: %s (%d bytes, sha256 %s)"
                     % (doc["detail"]["path"], doc["detail"]["bytes"],
                        doc["detail"]["sha256"][:12]))
    return lib.Result("board.note", project_id, data, lines)


def cmd_read(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    project = ctx.load_project_doc()
    now = lib.now_utc()
    t0 = project_t0(project)
    entries, total, dir_bad, skipped = load_notes(pdir, MAX_BOARD_ENTRIES)
    admitted = replay_entries(entries, now)
    board_degraded = bool(dir_bad or skipped)
    all_view = bool(getattr(args, "all", False))
    if all_view:
        view = admitted
        expired_filtered = 0
        deduped_away = 0
    else:
        view, expired_filtered, deduped_away = select_entries(admitted, now, True)
    rendered = format_view(view, t0, now)
    if board_degraded:
        warning = _degraded_text(skipped)
        rendered = (rendered + "\n\n" + warning) if view else warning
    data = {
        "all": all_view,
        "rendered": rendered,
        "entries": [public_entry(entry, all_view=all_view) for entry in view],
        "counts": _type_counts(view),
        "expired_filtered": expired_filtered,
        "deduped": deduped_away,
        "window_entries": MAX_BOARD_ENTRIES,
        "total_notes": total,
        "truncated_window": total > MAX_BOARD_ENTRIES,
        "skipped_files": skipped,
        "board_degraded": board_degraded,
    }
    return lib.Result("board.read", project_id, data, [rendered])


def _board_hint(entries, agent_id):
    if any(entry.get("agent_id") == agent_id for entry in entries):
        return None
    return ("\u672c\u8f6e\u5c1a\u672a\u53d1\u5e03 note\uff1b\u5982\u679c\u4f60\u6709"
            "\u53ef\u590d\u7528\u7684\u53d1\u73b0\uff08\u5c24\u5176\u662f\u5931\u8d25"
            "\u8def\u5f84\u4e0e\u9a8c\u8bc1\u8fc7\u7684\u4fee\u590d\uff09\uff0c"
            "\u8003\u8651: python scripts/board.py note --type FAIL|FACT ...")


def cmd_snapshot(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    project = ctx.load_project_doc()
    agent_id = ctx.require_agent()
    _ensure_registered_agent(pdir, agent_id)
    now = lib.now_utc()
    t0 = project_t0(project)
    peek = bool(getattr(args, "peek", False))

    with _cursor_lock(ctx, pdir, agent_id):
        cursor_before, cursor_doc, cursor_bad = read_cursor(pdir, agent_id)
        entries, total, dir_bad, skipped = load_notes(pdir, MAX_BOARD_ENTRIES)
        board_degraded = bool(cursor_bad or dir_bad or skipped)
        max_seen = max((entry["_n"] for entry in entries), default=0)
        next_cursor = max(cursor_before, max_seen)
        # Review BD-2: replay the whole window exactly like ``read`` does, then
        # keep the unread slice. Replaying only the unread subset lost
        # cross-cursor state - a PATCH_SUMMARY replacing an already-read note was
        # presented as brand new (replaced_ids/first_ts wrong) and FAIL
        # invalidation of a read note was not reflected - so ``snapshot`` and
        # ``read`` disagreed about the same note. Counters remain scoped to the
        # unread rows, so the wire format does not change.
        admitted = replay_entries(entries, now)
        unread_admitted = [entry for entry in admitted
                           if entry["_n"] > cursor_before]
        view, expired_filtered, deduped_away = select_entries(
            unread_admitted, now, True)
        if view:
            rendered = format_view(view, t0, now)
        else:
            rendered = "(no unread notes)"
        if board_degraded:
            warning = _degraded_text(skipped)
            rendered = (rendered + "\n\n" + warning) if view else warning
        cursor_after = cursor_before
        advanced = False
        # Never advance past files we could not read: unread stays at-least-once.
        if not peek and not dir_bad and skipped == 0:
            if next_cursor != cursor_before or cursor_bad:
                write_cursor(pdir, project_id, agent_id, next_cursor, cursor_doc)
                cursor_after = next_cursor
                advanced = next_cursor > cursor_before
    data = {
        "rendered": rendered,
        "rendered_text": rendered,
        "unread": [public_entry(entry) for entry in view],
        "cursor_before": cursor_before,
        "cursor_after": cursor_after,
        "advanced": advanced,
        "peek": peek,
        "filtered_expired": expired_filtered,
        "deduped": deduped_away,
        "window_entries": MAX_BOARD_ENTRIES,
        "total_notes": total,
        "truncated_window": total > MAX_BOARD_ENTRIES,
        "skipped_files": skipped,
        "board_degraded": board_degraded,
        "board_hint": _board_hint(entries, agent_id),
    }
    lines = [rendered]
    if not peek:
        lines.append("cursor: %d -> %d%s" % (
            cursor_before, cursor_after,
            " (advanced)" if advanced else " (unchanged)"))
    else:
        lines.append("cursor: %d (peek, not advanced)" % cursor_before)
    return lib.Result("board.snapshot", project_id, data, lines)


def cmd_ack(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    ctx.load_project_doc()
    agent_id = ctx.require_agent()
    _ensure_registered_agent(pdir, agent_id)
    raw = str(args.cursor).strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--cursor must be a non-negative integer",
                             lib.EXIT_USAGE, {"cursor": args.cursor})
    if value < 0:
        raise lib.SwarmError("USAGE", "--cursor must be >= 0", lib.EXIT_USAGE,
                             {"cursor": args.cursor})
    with _cursor_lock(ctx, pdir, agent_id):
        cursor_before, cursor_doc, cursor_bad = read_cursor(pdir, agent_id)
        cursor_after = max(cursor_before, value)
        advanced = cursor_after > cursor_before
        if advanced or cursor_bad:
            write_cursor(pdir, project_id, agent_id, cursor_after, cursor_doc)
    data = {
        "agent_id": agent_id,
        "cursor_before": cursor_before,
        "cursor_after": cursor_after,
        "advanced": advanced,
        "board_degraded": bool(cursor_bad),
    }
    lines = ["cursor: %d -> %d%s" % (
        cursor_before, cursor_after, " (advanced)" if advanced else " (unchanged)")]
    if cursor_bad:
        lines.append("[board_degraded] previous cursor was unreadable; restarted at 0")
    return lib.Result("board.ack", project_id, data, lines)


def cmd_grep(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    project = ctx.load_project_doc()
    now = lib.now_utc()
    t0 = project_t0(project)

    words = getattr(args, "words", None)
    types_raw = getattr(args, "types", None)
    has_words = bool(words and words.strip())
    has_types = bool(types_raw and types_raw.strip())
    if not has_words and not has_types:
        raise lib.SwarmError(
            "QUERY_INVALID",
            "both --words and --types are empty; that would return the whole board",
            lib.EXIT_USAGE, {})

    predicate = None
    if has_words:
        try:
            node = parse_query(words)
        except QueryError as exc:
            raise lib.SwarmError(
                "QUERY_INVALID", "invalid --words expression: %s" % exc,
                lib.EXIT_USAGE, {"words": words})
        term_count = count_terms(node)
        if term_count > GREP_MAX_TERMS:
            raise lib.SwarmError(
                "QUERY_INVALID",
                "--words has %d terms; the maximum is %d"
                % (term_count, GREP_MAX_TERMS),
                lib.EXIT_USAGE, {"terms": term_count, "max_terms": GREP_MAX_TERMS})
        predicate = compile_predicate(node)

    types = []
    if has_types:
        try:
            types = parse_type_list(types_raw, NOTE_TYPES)
        except QueryError as exc:
            raise lib.SwarmError(
                "QUERY_INVALID", "invalid --types: %s" % exc, lib.EXIT_USAGE,
                {"types": types_raw})
    if predicate is None and not types:
        raise lib.SwarmError(
            "QUERY_INVALID",
            "--words and --types are empty after parsing; that would return the "
            "whole board", lib.EXIT_USAGE, {"types": types_raw})

    since = getattr(args, "since", None)
    if since:
        since = str(since).strip()
        if SINCE_RE.match(since) is None:
            raise lib.SwarmError("USAGE", "--since must be YYYY-MM-DD",
                                 lib.EXIT_USAGE, {"since": args.since})
        try:
            datetime.date.fromisoformat(since)
        except ValueError:
            raise lib.SwarmError("USAGE", "--since is not a real date: %r" % since,
                                 lib.EXIT_USAGE, {"since": since})
    limit, limit_clamped = _grep_limit(getattr(args, "limit", None))

    entries, total_notes, dir_bad, skipped = load_notes(pdir, None)
    if dir_bad:
        raise lib.SwarmError(
            "INTERNAL", "cannot read the notes directory %s" % notes_dir(pdir),
            lib.EXIT_INTERNAL, {"path": str(notes_dir(pdir))})
    matches = []
    for entry in entries:
        if types and entry.get("type") not in types:
            continue
        if since:
            ts = entry.get("ts") or ""
            if len(ts) < 10 or ts[:10] < since:
                continue
        if predicate is not None and not predicate(str(entry.get("content") or "").lower()):
            continue
        matches.append(entry)
    total = len(matches)
    returned_entries = matches[-limit:] if total > limit else matches
    rendered_lines = [format_entry_line(entry, t0, now) for entry in returned_entries]
    rendered = "\n".join(rendered_lines) if rendered_lines else "(no matching notes)"
    data = {
        "words": words or "",
        "types": types,
        "since": since,
        "total": total,
        "returned": len(returned_entries),
        "truncated": total > len(returned_entries),
        "limit": limit,
        "limit_clamped": limit_clamped,
        "entries": [public_entry(entry) for entry in returned_entries],
        "rendered": rendered,
        "scanned_notes": total_notes,
        "skipped_files": skipped,
    }
    lines = [rendered,
             "total=%d returned=%d truncated=%s" % (
                 total, len(returned_entries), total > len(returned_entries))]
    return lib.Result("board.grep", project_id, data, lines)


def _unfold_detail_text(pdir, label, doc):
    detail_text = None
    if isinstance(doc, dict):
        meta = doc.get("detail")
        rel = meta.get("path") if isinstance(meta, dict) else None
        if isinstance(rel, str) and rel:
            try:
                target = lib.resolve_artifact_path(pdir, rel)
                detail_text = _read_text_file(target)
            except (lib.SwarmError, OSError):
                detail_text = None
    if detail_text is None and NOTE_ID_RE.match(label):
        fallback = note_detail_path(pdir, label)
        try:
            if fallback.is_file():
                detail_text = _read_text_file(fallback)
        except OSError:
            detail_text = None
    return detail_text


def cmd_unfold(args, ctx):
    project_id = ctx.require_project_id()
    pdir = ctx.pdir()
    ctx.load_project_doc()
    raw = str(getattr(args, "labels", "") or "")
    requested = [part.strip() for part in raw.split(",") if part.strip()]
    if not requested:
        raise lib.SwarmError(
            "USAGE", "--labels must list at least one note id (e.g. N-000123,N-000124)",
            lib.EXIT_USAGE, {"labels": raw})
    kept = requested[:UNFOLD_MAX_LABELS]
    dropped = requested[UNFOLD_MAX_LABELS:]
    blocks = []
    resolved = []
    unknown = []
    for label in kept:
        doc = None
        if NOTE_ID_RE.match(label):
            path = note_path(pdir, label)
            if path.is_file():
                try:
                    doc = lib.read_json(path)
                except lib.SwarmError:
                    doc = None
        detail_text = _unfold_detail_text(pdir, label, doc)
        if detail_text is None:
            unknown.append(label)
            continue
        resolved.append(label)
        blocks.append("[%s] full detail:\n%s" % (label, detail_text))
    if blocks:
        rendered = UNFOLD_HEADER + "\n\n" + "\n\n".join(blocks)
    else:
        rendered = "(nothing unfolded: no requested label resolved to stored detail)"
    data = {
        "labels": kept,
        "requested": requested,
        "rendered": rendered,
        "resolved": resolved,
        "unknown": unknown,
        "dropped_over_cap": dropped,
    }
    return lib.Result("board.unfold", project_id, data, [rendered])


# --------------------------------------------------------------------------- #
# CLI wiring
# --------------------------------------------------------------------------- #

def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: note | read | snapshot | ack | grep | unfold",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def add_subcommands(subparsers, parser):
    note = lib.add_subcommand(
        subparsers, "note",
        "publish one short typed note (FACT/OBSERVED/FAIL/CLAIM/PATCH_SUMMARY)")
    note.add_argument("--type", required=True, metavar="TYPE",
                      help="FACT | OBSERVED | FAIL | CLAIM | PATCH_SUMMARY")
    note.add_argument("--content", required=True, metavar="TEXT",
                      help="short gist body (100 chars; PATCH_SUMMARY 300)")
    note.add_argument("--delegation-id", default=None, metavar="LABEL",
                      help="work-unit label (<=128 chars) for PATCH replacement/FAIL")
    note.add_argument("--ttl", default=None, metavar="SECONDS",
                      help="CLAIM time-to-live in seconds (default 3600)")
    note.add_argument("--detail-file", default=None, metavar="PATH",
                      help="copy this file as the side-channel full text")
    note.add_argument("--detail-text", default=None, metavar="TEXT",
                      help="store this text as the side-channel full text")
    note.set_defaults(handler=cmd_note)

    read = lib.add_subcommand(
        subparsers, "read",
        "render the current shared view (does NOT advance the unread cursor)")
    read.add_argument("--all", action="store_true", dest="all",
                      help="raw admit view: includes expired claims, no dedupe")
    read.set_defaults(handler=cmd_read)

    snapshot = lib.add_subcommand(
        subparsers, "snapshot",
        "render unread notes and advance the per-agent cursor (get-time advance)")
    snapshot.add_argument("--peek", action="store_true",
                          help="render unread notes but do NOT advance the cursor")
    snapshot.set_defaults(handler=cmd_snapshot)

    ack = lib.add_subcommand(subparsers, "ack",
                             "monotonically advance this agent's cursor")
    ack.add_argument("--cursor", required=True, metavar="N",
                     help="absolute cursor value (never moves backwards)")
    ack.set_defaults(handler=cmd_ack)

    grep = lib.add_subcommand(
        subparsers, "grep",
        "boolean full-history search over notes (& binds tighter than |)")
    grep.add_argument("--words", default=None, metavar="EXPR",
                      help="e.g. '(parser|lexer)&crash'")
    grep.add_argument("--types", default=None, metavar="LIST",
                      help="flat type filter: FAIL|FACT or FAIL,FACT")
    grep.add_argument("--limit", default=None, metavar="N",
                      help="1..500 (default 500; out-of-range is clamped)")
    grep.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                      help="only notes on/after this UTC date")
    grep.set_defaults(handler=cmd_grep)

    unfold = lib.add_subcommand(
        subparsers, "unfold",
        "expand stored detail for up to 100 note labels (this step only)")
    unfold.add_argument("--labels", required=True, metavar="N-000123,...",
                        help="comma-separated note ids; at most 100 are expanded")
    unfold.set_defaults(handler=cmd_unfold)


def main(argv=None):
    return lib.run(
        "board",
        "Shared context board: short typed gists with unread cursor, boolean grep "
        "and unfold (port of Agensh board-service to plain files).",
        add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
