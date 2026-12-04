"""
lab_reports.py - Digital Lab > Reports & Evidence (report pipeline, Dec 3, 2026).

The room's backend. It never re-implements the experiment logic: anything
that changes state (new / start / stop / tag / spec sync) runs the same
lab/tools/exp.py you'd type in a terminal, so the app and the terminal can't
drift apart. Reading is done directly from the files and the database.

  GET  /lab/state                      everything the room shows in one call
  GET  /lab/experiments/<id>/spec      the spec YAML as text
  POST /lab/experiments/<id>/spec      save it (checked as YAML first)
  GET  /lab/experiments/<id>/runs      episodes tagged with this experiment
  POST /lab/experiments/new            {title, domain, debug}
  POST /lab/experiments/start          {id}
  POST /lab/experiments/stop
  POST /lab/episodes/tag               {id | "none", episodes: [ids]}
  GET  /lab/reports/file/<TR folder>/<file>   a built report (index.html, figures...)
  POST /lab/reports/build              {id: EXP-xxx} or {folder: TR-...} (rebuild) -> runs report.py
  GET  /lab/reports/<folder>/writeup   your sections (writeup.md); POST to save
  POST /lab/reports/<folder>/status    {status: draft|final}
  GET  /lab/daily?date=YYYY-MM-DD      the daily log (runs daily_log.py)
  GET  /lab/media                      videos and clips + recording status
  GET  /lab/media/file/<name>          one video or still
  GET  /lab/health                     is every part of the pipeline in place?

Sources:
  ~/zeroGravity-rnd/lab/experiments/   EXP-xxx.yaml specs, active.json, experiments.json (Field Lab)
  ~/zeroGravity-rnd/lab/reports/       TR-xxx_<slug>_<date>/index.html (built by `report build`)
  zerogravity_rnd.db                   memory_episodes (+experiment_id), memory_steps, experiments
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from flask import Blueprint, jsonify, request, send_from_directory

bp = Blueprint("lab_reports", __name__, url_prefix="/lab")

LAB = Path.home() / "zeroGravity-rnd" / "lab"
EXP_DIR = LAB / "experiments"
ACTIVE = EXP_DIR / "active.json"
FIELD_LAB = EXP_DIR / "experiments.json"
REPORTS = LAB / "reports"
DB = LAB / "database" / "zerogravity_rnd.db"
EXP_TOOL = LAB / "tools" / "exp.py"
REPORT_TOOL = LAB / "tools" / "report.py"
DAILY_TOOL = LAB / "tools" / "daily_log.py"
MEDIA_DIR = Path.home() / "shadow_media"
REC_CONFIG = Path.home() / "shadow_sim_runtime" / "config" / "recording.json"
REC_STATUS = Path.home() / "shadow_sim_runtime" / "state" / "recording_status.json"
REC_STATE = Path.home() / "shadow_sim_runtime" / "state" / "recording"
MEDIA_NAME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}_[A-Za-z0-9-]+_[A-Za-z0-9_.-]+\.(mp4|webm|mkv|mov|jpg|jpeg|png)$")

ID_RE = re.compile(r"^(EXP|DBG)-\d{3,}$")
TR_RE = re.compile(r"^TR-\d{3}[A-Za-z0-9_.-]*$")


# ------------------------------------------------------------------ helpers
def _python():
    """The system Python (has PyYAML from ROS). Never sys.executable: in the
    frozen app that is the Zero Command backend itself, not a Python."""
    return shutil.which("python3") or "/usr/bin/python3"


def _exp(*args, stdin=None):
    """Run lab/tools/exp.py and hand back its own words as the message."""
    if not EXP_TOOL.exists():
        return False, f"exp.py not found at {EXP_TOOL}"
    try:
        r = subprocess.run([_python(), str(EXP_TOOL), *args], capture_output=True, text=True,
                           timeout=20, input=stdin, cwd=str(LAB))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"exp.py did not run: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def _tool(path, *args, timeout=60):
    if not path.exists():
        return False, f"{path.name} not found at {path}"
    try:
        r = subprocess.run([_python(), str(path), *args], capture_output=True, text=True, timeout=timeout, cwd=str(LAB))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"{path.name} did not finish: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def _media_for(c, ids):
    out = {}
    if not ids:
        return out
    try:
        q = ",".join("?" * len(ids))
        for eid, p, st in c.execute(f"SELECT episode_id, path, status FROM media WHERE episode_id IN ({q}) ORDER BY started", list(ids)):
            if st != "failed":
                out.setdefault(eid, []).append(Path(p).name)
    except sqlite3.Error:
        pass
    return out


def _ro():
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2.0)


def _cols(c, table):
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def _read_json(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def _yaml_title(p):
    """Title from a spec without needing PyYAML in the frozen app."""
    try:
        for line in p.read_text().splitlines():
            m = re.match(r"^title:\s*(.*)$", line)
            if m:
                return m.group(1).split(" #")[0].strip().strip("\"'")
    except OSError:
        pass
    return ""


def _sort_key(i):
    return (i[:3], int(i.split("-")[1]))


def _report_list():
    out = []
    if REPORTS.exists():
        for d in sorted(REPORTS.iterdir(), reverse=True):
            idx = d / "index.html"
            if d.is_dir() and TR_RE.match(d.name) and idx.exists():
                title = ""
                try:
                    m = re.search(r"<title>(.*?)</title>", idx.read_text(errors="ignore")[:4000], re.S)
                    title = m.group(1).strip() if m else ""
                except OSError:
                    pass
                spec = _read_json(d / "build.json") or {}
                wu = d / "writeup.md"
                filled = []
                if wu.exists():
                    cur = None
                    for line in re.sub(r"<!--.*?-->", "", wu.read_text(), flags=re.S).splitlines():
                        m2 = re.match(r"^#\s+(.*)$", line)
                        if m2:
                            cur = m2.group(1).strip().lower()
                        elif cur and line.strip() and cur not in filled:
                            filled.append(cur)
                out.append({"folder": d.name, "id": d.name.split("_")[0], "title": spec.get("title") or title,
                            "experiments": spec.get("experiments") or [], "episodes": spec.get("episodes") or [],
                            "status": spec.get("status") or "draft", "runs": spec.get("runs"), "success": spec.get("success"),
                            "rule": spec.get("rule"), "notes": spec.get("notes") or [], "builds": spec.get("builds"),
                            "built": spec.get("built") or idx.stat().st_mtime, "pdf": (d / "report.pdf").exists(),
                            "sections_written": filled, "goal": spec.get("goal") or "", "hypothesis": spec.get("hypothesis") or "",
                            "command": spec.get("command") or "", "causes": spec.get("causes") or [],
                            "failed_steps": spec.get("failed_steps"), "date_range": spec.get("date_range") or ""})
    return out


# ------------------------------------------------------------------ read
@bp.route("/state", methods=["GET"])
def state():
    act = _read_json(ACTIVE)
    exps, recent, totals = {}, [], {"episodes": 0, "tagged": 0}
    counts, warn = {}, None
    try:
        with _ro() as c:
            ecols = _cols(c, "memory_episodes")
            tagged = "experiment_id" in ecols
            if not tagged:
                warn = "memory_episodes has no experiment_id column yet: it appears after the first run or exp command."
            totals["episodes"] = c.execute("SELECT COUNT(*) FROM memory_episodes").fetchone()[0]
            if tagged:
                counts = dict(c.execute("SELECT experiment_id, COUNT(*) FROM memory_episodes "
                                        "WHERE experiment_id IS NOT NULL GROUP BY experiment_id").fetchall())
                totals["tagged"] = sum(counts.values())
            q = ("SELECT e.id, e.command, e.mode, e.outcome, e.started, e.ended, "
                 + ("e.experiment_id, " if tagged else "NULL, ")
                 + "(SELECT COUNT(*) FROM memory_steps s WHERE s.episode_id = e.id) "
                 "FROM memory_episodes e ORDER BY e.id DESC LIMIT 50")
            for r in c.execute(q):
                recent.append({"id": r[0], "command": r[1], "mode": r[2], "outcome": r[3], "started": r[4],
                               "ended": r[5], "experiment_id": r[6], "steps": r[7]})
            vids = _media_for(c, [r["id"] for r in recent])
            for r in recent:
                r["videos"] = vids.get(r["id"], [])
            if "code" in _cols(c, "experiments"):
                for r in c.execute("SELECT code, title, domain, kind, status, started, ended FROM experiments "
                                   "WHERE code IS NOT NULL"):
                    exps[r[0]] = {"id": r[0], "title": r[1], "domain": r[2], "kind": r[3] or "experiment",
                                  "status": r[4], "started": r[5], "ended": r[6]}
            if act and tagged:
                act["runs"] = c.execute("SELECT COUNT(*) FROM memory_episodes WHERE experiment_id = ? AND started >= ?",
                                        (act.get("id"), act.get("started") or 0)).fetchone()[0]
    except sqlite3.Error as e:
        warn = f"database not readable: {e}"
    # specs and Field Lab trials not yet mirrored into the registry
    for p in EXP_DIR.glob("*.yaml"):
        if ID_RE.match(p.stem) and p.stem not in exps:
            exps[p.stem] = {"id": p.stem, "title": _yaml_title(p), "domain": None,
                            "kind": "debug" if p.stem.startswith("DBG") else "experiment", "status": "planned"}
    for x in _read_json(FIELD_LAB) or []:
        i = x.get("id", "")
        if ID_RE.match(i):
            e = exps.setdefault(i, {"id": i, "title": x.get("title"), "domain": None, "kind": "experiment",
                                    "status": str(x.get("status") or "").lower()})
            e["field_lab"] = True
    for i, e in exps.items():
        e["runs"] = counts.get(i, 0)
        sp = EXP_DIR / f"{i}.yaml"
        e["has_spec"] = sp.exists()
        if e["has_spec"]:
            try:
                f = _spec_fields(sp.read_text())
                e["missing"] = [k for k in ("goal", "hypothesis", "success_rule") if not str(f.get(k) or "").strip()]
                e["planned_runs"] = int(f["runs"]) if str(f.get("runs") or "").isdigit() else None
            except OSError:
                e["missing"] = []
    return jsonify({"ok": True, "active": act, "experiments": [exps[k] for k in sorted(exps, key=_sort_key)],
                    "recent": recent, "totals": totals, "reports": _report_list(), "warning": warn,
                    "tool": EXP_TOOL.exists(), "now": time.time()})


@bp.route("/experiments/<eid>/spec", methods=["GET"])
def spec_get(eid):
    if not ID_RE.match(eid):
        return jsonify({"ok": False, "error": "bad id"}), 400
    p = EXP_DIR / f"{eid}.yaml"
    if not p.exists():
        return jsonify({"ok": False, "error": "no spec file"})
    return jsonify({"ok": True, "text": p.read_text(), "path": str(p)})


SPEC_FIELDS = ("title", "goal", "hypothesis", "command", "runs", "conditions", "success", "success_rule", "example_episode", "domain")


def _spec_value(raw):
    """One YAML value as written by exp.py / this file: "quoted", 'quoted', a number, or bare text."""
    raw = raw.strip()
    if not raw or raw.startswith("#"):      # empty value, maybe with a hint comment
        return "", raw
    if raw.startswith('"'):
        try:
            v, end = json.JSONDecoder().raw_decode(raw)
            return v, raw[end:].strip()
        except ValueError:
            pass
    if raw.startswith("'"):
        end = raw.find("'", 1)
        if end > 0:
            return raw[1:end], raw[end + 1:].strip()
    m = re.match(r"^(.*?)(\s+#.*)?$", raw)
    return (m.group(1) or "").strip(), (m.group(2) or "").strip()


def _spec_fields(text):
    out = {}
    for k in SPEC_FIELDS:
        m = re.search(rf"^{k}:[ \t]*(.*)$", text, re.M)
        out[k] = _spec_value(m.group(1))[0] if m else ""
    return out


@bp.route("/experiments/<eid>/fields", methods=["GET"])
def fields_get(eid):
    if not ID_RE.match(eid):
        return jsonify({"ok": False, "error": "bad id"}), 400
    p = EXP_DIR / f"{eid}.yaml"
    if not p.exists():
        return jsonify({"ok": False, "error": "no spec file"})
    return jsonify({"ok": True, "fields": _spec_fields(p.read_text())})


@bp.route("/experiments/<eid>/fields", methods=["POST"])
def fields_save(eid):
    """Save the form: each field replaces its own line in the YAML, keeping
    the hint comments, so the file still reads well by hand."""
    if not ID_RE.match(eid):
        return jsonify({"ok": False, "error": "bad id"}), 400
    p = EXP_DIR / f"{eid}.yaml"
    if not p.exists():
        return _reply(False, "No spec file to save into.")
    got = (request.get_json(silent=True) or {}).get("fields") or {}
    text = p.read_text()
    for k in SPEC_FIELDS:
        if k not in got:
            continue
        v = str(got[k] if got[k] is not None else "").strip()[:2000]
        if k == "domain" and v not in ("sim", "bench", "real"):
            continue
        if k in ("runs", "example_episode"):
            if v and not v.isdigit():
                return _reply(False, f"{k.replace('_', ' ')} must be a whole number")
            val = v
        elif k == "domain":
            val = v
        else:
            val = json.dumps(v)
        m = re.search(rf"^{k}:[ \t]*(.*)$", text, re.M)
        if m:
            comment = _spec_value(m.group(1))[1]
            line = f"{k}: {val}" + (f"   {comment}" if comment else "")
            text = text[:m.start()] + line + text[m.end():]
        else:
            text = text.rstrip("\n") + f"\n{k}: {val}\n"
    if got.get("success_rule"):
        names = {"deliver_ok", "home_ok", "steps", "failed_steps", "pickup_fails", "pickup_retries", "grab_timeouts",
                 "duration_s", "battery_used", "and", "or", "not"}
        bad = [w for w in re.findall(r"[A-Za-z_]+", got["success_rule"]) if w not in names]
        if bad:
            return _reply(False, f"Success rule: unknown word {bad[0]!r}. Use: deliver_ok, home_ok, steps, failed_steps, "
                                 "pickup_fails, pickup_retries, grab_timeouts, duration_s, battery_used")
    p.write_text(text)
    ok, msg = _exp("sync", eid)
    return _reply(True, "Saved." + ("" if ok else " (registry not updated: " + msg + ")"))


@bp.route("/experiments/<eid>/runs", methods=["GET"])
def runs(eid):
    if not ID_RE.match(eid):
        return jsonify({"ok": False, "error": "bad id"}), 400
    out = []
    try:
        with _ro() as c:
            if "experiment_id" not in _cols(c, "memory_episodes"):
                return jsonify({"ok": True, "runs": []})
            for r in c.execute(
                    "SELECT e.id, e.command, e.mode, e.outcome, e.reason, e.started, e.ended, e.battery_start, e.battery_end,"
                    " (SELECT COUNT(*) FROM memory_steps s WHERE s.episode_id = e.id),"
                    " (SELECT COUNT(*) FROM memory_steps s WHERE s.episode_id = e.id AND s.skill = 'DELIVER' AND s.ok = 1),"
                    " (SELECT COUNT(*) FROM memory_steps s WHERE s.episode_id = e.id AND s.skill = 'HOME' AND s.ok = 1),"
                    " (SELECT COUNT(*) FROM memory_steps s WHERE s.episode_id = e.id AND s.ok = 0)"
                    " FROM memory_episodes e WHERE e.experiment_id = ? ORDER BY e.id", (eid,)):
                out.append({"id": r[0], "command": r[1], "mode": r[2], "outcome": r[3], "reason": r[4],
                            "started": r[5], "ended": r[6], "battery_start": r[7], "battery_end": r[8],
                            "steps": r[9], "deliver_ok": r[10], "home_ok": r[11], "failed_steps": r[12]})
            vids = _media_for(c, [r["id"] for r in out])
            for r in out:
                r["videos"] = vids.get(r["id"], [])
    except sqlite3.Error as e:
        return jsonify({"ok": False, "error": str(e)})
    return jsonify({"ok": True, "runs": out})


@bp.route("/reports/file/<folder>/<path:name>", methods=["GET"])
def report_file(folder, name):
    if not TR_RE.match(folder) or ".." in name:
        return jsonify({"ok": False, "error": "bad path"}), 400
    return send_from_directory(str(REPORTS / folder), name)


# ------------------------------------------------------------------ change (all through exp.py)
def _reply(ok, msg):
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg})


@bp.route("/experiments/new", methods=["POST"])
def exp_new():
    b = request.get_json(silent=True) or {}
    title = str(b.get("title") or "").strip()[:200]
    if not title:
        return _reply(False, "A title is required.")
    args = ["new", title, "--domain", b.get("domain") if b.get("domain") in ("sim", "bench", "real") else "sim"]
    if b.get("debug"):
        args.append("--debug")
    ok, msg = _exp(*args)
    m = re.search(r"\b((?:EXP|DBG)-\d{3,})\b", msg)
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg, "id": m.group(1) if m else None})


@bp.route("/experiments/start", methods=["POST"])
def exp_start():
    eid = str((request.get_json(silent=True) or {}).get("id") or "").upper()
    if not ID_RE.match(eid):
        return _reply(False, "Pick an experiment first.")
    return _reply(*_exp("start", eid))


@bp.route("/experiments/stop", methods=["POST"])
def exp_stop():
    return _reply(*_exp("stop"))


@bp.route("/episodes/tag", methods=["POST"])
def tag():
    b = request.get_json(silent=True) or {}
    eid = str(b.get("id") or "")
    eps = [str(int(x)) for x in (b.get("episodes") or []) if str(x).isdigit()]
    if not eps or not (eid.lower() == "none" or ID_RE.match(eid.upper())):
        return _reply(False, "Need an experiment and at least one episode.")
    args = ["tag", eid if eid.lower() == "none" else eid.upper(), "--episodes", ",".join(eps)]
    if b.get("force"):
        args.append("--force")
    return _reply(*_exp(*args))


@bp.route("/experiments/<eid>/spec", methods=["POST"])
def spec_save(eid):
    if not ID_RE.match(eid):
        return jsonify({"ok": False, "error": "bad id"}), 400
    p = EXP_DIR / f"{eid}.yaml"
    if not p.exists():
        return _reply(False, "No spec file to save into.")
    text = str((request.get_json(silent=True) or {}).get("text") or "")
    if len(text) > 20000:
        return _reply(False, "Spec too long.")
    # check it parses (with the system Python's PyYAML) before overwriting
    try:
        r = subprocess.run([_python(), "-c", "import sys,yaml;d=yaml.safe_load(sys.stdin);"
                            "print(d.get('id') if isinstance(d,dict) else '')"],
                           input=text, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return _reply(False, f"Could not check the YAML: {e}")
    if r.returncode != 0:
        last = (r.stderr.strip().splitlines() or ["unknown error"])[-1]
        return _reply(False, "Not saved, the YAML has a mistake: " + last)
    if r.stdout.strip() != eid:
        return _reply(False, f"Not saved: the id line must stay `id: {eid}`.")
    p.write_text(text if text.endswith("\n") else text + "\n")
    ok, msg = _exp("sync", eid)
    return _reply(True, "Spec saved." + ("" if ok else " (registry not updated: " + msg + ")"))


# ------------------------------------------------------------------ reports (build, writeup, status)
def _folder(name):
    if not TR_RE.match(name or "") or "/" in name or ".." in name:
        return None
    d = REPORTS / name
    return d if d.is_dir() else None


@bp.route("/reports/build", methods=["POST"])
def report_build():
    b = request.get_json(silent=True) or {}
    if b.get("folder"):
        d = _folder(b["folder"])
        if d is None:
            return _reply(False, "No such report.")
        bj = _read_json(d / "build.json") or {}
        tr = d.name.split("_")[0]
        if bj.get("experiments"):
            args = ["build", bj["experiments"][0], "--tr", tr]
        else:
            args = ["build", "--episodes", ",".join(str(i) for i in bj.get("episodes") or []), "--tr", tr]
            if bj.get("title"):
                args += ["--title", bj["title"]]
            if bj.get("rule"):
                args += ["--success-rule", bj["rule"]]
    elif b.get("episodes"):
        eps = str(b["episodes"]).replace(" ", "")
        if not re.fullmatch(r"[0-9,-]+", eps):
            return _reply(False, "Runs must look like 1-9,11,17,18")
        title = str(b.get("title") or "").strip()[:200]
        if not title:
            return _reply(False, "A retro report needs a title.")
        args = ["build", "--episodes", eps, "--title", title]
        rule = str(b.get("rule") or "").strip()[:300]
        if rule:
            args += ["--success-rule", rule]
    else:
        eid = str(b.get("id") or "").upper()
        if not ID_RE.match(eid):
            return _reply(False, "Pick an experiment first.")
        args = ["build", eid]
    ok, msg = _tool(REPORT_TOOL, *args, timeout=240)
    m = re.search(r"(TR-\d{3,}_[^\s/]+)\s*$", msg.splitlines()[0] if msg else "")
    folder = None
    for line in msg.splitlines():
        mm = re.search(r"/reports/(TR-\d{3,}[^/\s]*)", line)
        if mm:
            folder = mm.group(1)
            break
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg, "folder": folder})


@bp.route("/reports/<folder>/writeup", methods=["GET"])
def writeup_get(folder):
    d = _folder(folder)
    if d is None:
        return jsonify({"ok": False, "error": "no such report"}), 404
    p = d / "writeup.md"
    return jsonify({"ok": True, "text": p.read_text() if p.exists() else "", "path": str(p)})


@bp.route("/reports/<folder>/writeup", methods=["POST"])
def writeup_save(folder):
    d = _folder(folder)
    if d is None:
        return jsonify({"ok": False, "error": "no such report"}), 404
    text = str((request.get_json(silent=True) or {}).get("text") or "")
    if len(text) > 200000:
        return _reply(False, "Too long.")
    p = d / "writeup.md"
    if p.exists():   # keep the previous version, in case
        (d / "writeup.prev.md").write_text(p.read_text())
    p.write_text(text if text.endswith("\n") else text + "\n")
    return _reply(True, "Saved.")


@bp.route("/reports/<folder>/status", methods=["POST"])
def report_status(folder):
    d = _folder(folder)
    body = request.get_json(silent=True) or {}
    st = str(body.get("status") or "")
    if d is None or st not in ("draft", "final"):
        return _reply(False, "Need a report and draft or final.")
    args = ["status", d.name.split("_")[0], st] + (["--force"] if body.get("force") else [])
    ok, msg = _tool(REPORT_TOOL, *args, timeout=60)
    # the pre-final check lists each problem on a line starting "- "
    checks = [l[2:].strip() for l in msg.splitlines() if l.startswith("- ")]
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg, "checks": checks})


# ------------------------------------------------------------------ daily log
@bp.route("/daily", methods=["GET"])
def daily():
    day = request.args.get("date") or "today"
    if day not in ("today", "yesterday") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return jsonify({"ok": False, "error": "bad date"}), 400
    args = [day, "--json"] + (["--force"] if request.args.get("force") else [])
    ok, msg = _tool(DAILY_TOOL, *args, timeout=90)
    if not ok:
        return jsonify({"ok": False, "error": msg})
    try:
        return jsonify({"ok": True, "log": json.loads(msg.splitlines()[-1])})
    except (ValueError, IndexError):
        return jsonify({"ok": False, "error": msg[-400:]})


# ------------------------------------------------------------------ media
def _rec_active():
    out = []
    if REC_STATE.exists():
        for sf in REC_STATE.glob("ep*.json"):
            st = _read_json(sf) or {}
            pid = st.get("pid")
            try:
                import os
                os.kill(int(pid), 0)
                with open(f"/proc/{pid}/stat") as f:
                    if f.read().split(")")[-1].split()[0] == "Z":
                        continue
                out.append({"episode_id": st.get("episode_id"), "file": Path(st.get("path", "")).name, "started": st.get("started")})
            except (OSError, TypeError, ValueError, IndexError):
                continue
    return out


@bp.route("/media", methods=["GET"])
def media_list():
    rows = []
    try:
        with _ro() as c:
            if "path" in _cols(c, "media"):
                for r in c.execute("SELECT path, kind, episode_id, experiment_id, started, ended, bytes, status, note FROM media "
                                   "ORDER BY started DESC LIMIT ?", (min(int(request.args.get("limit", 60)), 500),)):
                    p = Path(r[0])
                    rows.append({"file": p.name, "kind": r[1], "episode_id": r[2], "experiment_id": r[3], "started": r[4],
                                 "ended": r[5], "bytes": r[6] if r[6] else (p.stat().st_size if p.exists() else None),
                                 "status": r[7], "note": r[8], "exists": p.exists()})
    except sqlite3.Error as e:
        return jsonify({"ok": False, "error": str(e)})
    cfg = _read_json(REC_CONFIG) or {}
    return jsonify({"ok": True, "media": rows, "recording": _rec_active(), "status": _read_json(REC_STATUS) or {},
                    "config": cfg, "library": str(MEDIA_DIR)})


@bp.route("/media/file/<name>", methods=["GET"])
def media_file(name):
    if not MEDIA_NAME_RE.match(name):
        return jsonify({"ok": False, "error": "bad name"}), 400
    for k in ("sim", "bench", "real", "stills"):
        if (MEDIA_DIR / k / name).exists():
            return send_from_directory(str(MEDIA_DIR / k), name, conditional=True)
    return jsonify({"ok": False, "error": "not found"}), 404


# ------------------------------------------------------------------ health
@bp.route("/health", methods=["GET"])
def health():
    py = _python()
    checks = []

    def add(name, ok, detail, fix="", later=False):
        # later=True: not a problem, it just hasn't happened yet (first run, sim not up)
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "fix": fix, "later": bool(later) and not ok})
    add("System python3", Path(py).exists(), py, "")
    try:
        r = subprocess.run([py, "-c", "import yaml, matplotlib; print(matplotlib.__version__)"], capture_output=True, text=True, timeout=20)
        mods_ok = r.returncode == 0
        add("PyYAML + matplotlib", mods_ok, ("matplotlib " + r.stdout.strip()) if mods_ok else (r.stderr.strip().splitlines() or ["missing"])[-1],
            "sudo apt install python3-yaml python3-matplotlib")
    except (OSError, subprocess.TimeoutExpired) as e:
        add("PyYAML + matplotlib", False, str(e), "sudo apt install python3-yaml python3-matplotlib")
    for name, path in (("exp.py", EXP_TOOL), ("report.py", REPORT_TOOL), ("daily_log.py", DAILY_TOOL)):
        add(f"lab/tools/{name}", path.exists(), str(path), "copy it into lab/tools/")
    sysd = REPORTS / "_system"
    n_sys = len(list(sysd.glob("[0-9]*.md"))) if sysd.exists() else 0
    ver = (sysd / "VERSION").read_text().strip() if (sysd / "VERSION").exists() else ""
    add("System description", n_sys > 0, f"{n_sys} sections, version {ver or 'none'}", "write lab/reports/_system/")
    try:
        with _ro() as c:
            col = "experiment_id" in _cols(c, "memory_episodes")
            med = "path" in _cols(c, "media")
        add("Experiment tagging column", col, "memory_episodes.experiment_id" if col else "appears after the first run or exp command",
            "run any skill, or exp list", later=True)
        add("Media table", med, "media" if med else "created by the first recording or `media.py init`", "python3 lab/tools/media.py init", later=True)
    except sqlite3.Error as e:
        add("Database", False, str(e), "")
    ff = shutil.which("ffmpeg")
    add("ffmpeg (video)", ff, ff or "not installed", "sudo apt install ffmpeg")
    cfg = _read_json(REC_CONFIG) or {}
    add("Recording enabled", cfg.get("enabled", True), str(REC_CONFIG) + ("" if REC_CONFIG.exists() else " (defaults; written on first run)"),
        f'set "enabled": true in {REC_CONFIG}')
    disp = cfg.get("display", ":99")
    m = re.match(r"^:(\d+)", disp)
    up = bool(m) and Path(f"/tmp/.X11-unix/X{m.group(1)}").exists()
    add(f"Sim display {disp}", up, "running" if up else "not running now (only needed while the sim is up)", "start the sim", later=True)
    rec_mod = (Path.home() / "shadow_ws" / "src" / "shadow_drone" / "shadow" / "media_recorder.py").exists()
    add("Recorder module", rec_mod, "shadow/media_recorder.py", "copy media_recorder.py into shadow_drone/shadow/")
    chrome = next((shutil.which(n) for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if shutil.which(n)), None)
    add("Chrome/Chromium (PDF)", chrome, chrome or "not found: reports still build, without a PDF", "install Chromium for PDFs")
    add("git", shutil.which("git"), shutil.which("git") or "not found", "sudo apt install git")
    st = _read_json(REC_STATUS) or {}
    return jsonify({"ok": True, "checks": checks, "recording_status": st,
                    "media_dir": str(MEDIA_DIR), "media_dir_exists": MEDIA_DIR.exists()})
