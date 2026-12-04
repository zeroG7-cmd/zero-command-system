"""Simulation control - lets Zero Command's UI actually trigger the
same scripts you'd otherwise run by hand in a terminal. Genuinely the
same script either way, just triggered by a click instead of typing -
same principle discussed earlier tonight about UI buttons being a thin
layer over the real backend commands, not a separate system.
"""
from __future__ import annotations

import json
import os
import re
import math
import sqlite3
import statistics
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

bp = Blueprint("simulation_control", __name__, url_prefix="/simulation")

# Dec 3, 2026: the scripts moved into the shadow_drone repo (so they're in git);
# ~/shadow_ws/scripts is kept as a link to it. Use the repo copy when it's there.
_SCRIPTS_NEW = Path.home() / "shadow_ws" / "src" / "shadow_drone" / "scripts"
SCRIPTS_DIR = _SCRIPTS_NEW if (_SCRIPTS_NEW / "run_full_sim.sh").exists() else Path.home() / "shadow_ws" / "scripts"

# Oct 17 (later): the Mind's own decision log - one JSON object per line,
# written by run_mind.py (see that file's log_event()). Read-only from
# this side; Flask never writes to it, only tails it for the UI panel.
MIND_LOG_FILE = Path.home() / "shadow_sim_runtime" / "logs" / "mind.jsonl"

# Worlds the "Start Simulation" world picker is allowed to request.
# run_full_sim.sh takes the world name as its one positional arg -
# allowlisting it here (rather than passing whatever the request body
# says straight through to bash) is what makes that safe to expose as
# a dropdown value instead of a terminal arg.
#
# Oct 17: living_room/empty were PX4 Gazebo-Classic Makefile targets -
# stale since the ArduPilot/Gazebo Harmonic migration. shadow_runway is
# the only world that actually exists for the new stack (lives at
# ardu_ws/src/ardupilot_gazebo/worlds/shadow_runway.sdf) - living_room
# was never ported to the new SDF format (see the roadmap doc's "Repo
# changes to shadow_drone" table), so there's genuinely only one choice
# right now, not a picker with one option artificially removed.
ALLOWED_WORLDS = {"shadow_runway"}

# Missions the "Run Mission" dropdown in the Simulation Bay can trigger -
# Oct 24, 2026, added alongside shadow/skills/deliver_payload.py. Same
# allowlist-by-dict pattern as ALLOWED_WORLDS above: the dropdown's value
# picks a key here, it's never passed straight through to bash.
#
# Both scripts share run_mission.sh's own lock file (run_mission.lock),
# not independent locks each - what that lock actually protects is "only
# one process drives Shadow's flight controller at a time," which is true
# across both missions, not specific to run_mission.sh's own filename.
ALLOWED_MISSIONS = {
    "flight_smoke": "run_mission.sh",
    "deliver_payload": "run_deliver_payload.sh",
    # Nov 28, 2026: learned_flight removed (archived with the old PPO work).
}

# Human-readable names for the Training Log's merged Events timeline -
# deliberately distinct wording from the Skill Tests' "Learned Flight
# (trained policy)" / "Waypoint Circuit (trained policy)" rows, even
# where they fly the exact same underlying skill, so an Events entry
# reads as "this was the Mission button" rather than looking like a
# duplicate of a Skill Test run.
MISSION_NAMES = {
    "flight_smoke": "Flight-Skills Smoke Sequence",
    "deliver_payload": "Deliver Payload",
    "learned_flight": "Learned Flight (Mission, archived)",   # kept so old history rows still have a name
}

# Oct 26, 2026 (later still) - same zerogravity_rnd.db every other
# simulation-linked table lives in (skill_attempts, simulated_telemetry,
# simulation_runs - see telemetry_bridge.py/run_skill.py's own DB_PATH
# comments for why). Missions tag into that same DB rather than getting
# a separate store, per Zer0's own call: no separate mission-log system.
RND_DB_PATH = Path.home() / "zeroGravity-rnd" / "lab" / "database" / "zerogravity_rnd.db"


def _ensure_mission_events_table(conn: sqlite3.Connection) -> None:
    # Mirrors shadow.py's own _ensure_mission_events_table() exactly -
    # same "two separate Python environments, no shared module path"
    # reasoning _ensure_skill_attempts_table() duplication already
    # documents elsewhere in this codebase.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mission_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            simulation_run_id INTEGER NOT NULL,
            mission_key TEXT NOT NULL,
            mission_name TEXT NOT NULL,
            status TEXT NOT NULL,
            detail TEXT,
            started_at TEXT NOT NULL,
            completed_at TEXT
        )
        """
    )


def _record_mission_started(mission_key: str, mission_name: str) -> int | None:
    """Tags this mission launch to whichever simulation_runs row
    telemetry_bridge.py currently has marked 'running' - same linking
    nodes/run_skill.py's own _record_skill_attempt() already does for
    individual skills, so a mission run shows up in the same Training
    Log Reports/Events a skill test would, not a separate system.

    Returns the new mission_events row's id so the launching script can
    report its own outcome back into that same row via the new
    shadow_ws/scripts/record_mission_result.py helper (passed through as
    this process's one positional arg - see run_mission.sh/
    run_deliver_payload.sh/run_learned_flight.sh). Returns None if
    there's no live 'running' run to link to, or the DB write failed -
    deliberately best-effort and never blocks the mission launch itself,
    same reasoning _record_skill_attempt() documents for the same
    situation.
    """
    try:
        conn = sqlite3.connect(str(RND_DB_PATH))
        try:
            _ensure_mission_events_table(conn)
            row = conn.execute(
                "SELECT id FROM simulation_runs WHERE status = 'running' "
                "ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            cursor = conn.execute(
                """
                INSERT INTO mission_events (
                    simulation_run_id, mission_key, mission_name, status, started_at
                ) VALUES (?, ?, ?, 'started', ?)
                """,
                (row[0], mission_key, mission_name, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            return cursor.lastrowid
        finally:
            conn.close()
    except sqlite3.Error:
        return None


# Oct 26, 2026 (even later still) - Zer0 hit this blind twice in one
# session: clicking Run Mission (Deliver Payload) while a skill test's
# own flight was still in the air, and clicking Evaluate while Train
# was still running. Both are correctly refused deep inside the shell
# script - run_mission.sh/run_deliver_payload.sh/run_learned_flight.sh/
# run_skill_test.sh all share run_mission.lock ("only one process
# drives Shadow at a time"), and run_checkpoint_eval.sh shares
# run_training.lock with run_training.sh/run_agility_training.sh - but
# _run_detached() below used to just fire the script and return
# {"ok": True} immediately, with no way to know the script would
# self-refuse moments later. That's exactly what left Deliver Payload's
# mission_events row frozen at "started" forever (its EVENT_ID was
# created before the refusal, and the refusal branch in those three
# scripts never resolved it - see record_mission_result.py and the
# matching fix in each script's own lock block), and what made
# Evaluate look like it silently did nothing while Train was mid-run,
# rather than correctly refusing. This mirrors the same `kill -0`
# check those scripts already do on themselves, in Python, so the
# route can catch and report the same refusal BEFORE launching.
LOCK_DIR = Path.home() / "shadow_sim_runtime" / "logs"
LOCK_NAMES = {
    "mission": "run_mission.lock",
    "training": "run_training.lock",
    # Nov 6, 2026 - autotune flies Shadow too (ArduCopter-native rewrite,
    # see [[pid-autotune-dashboard]]), so it needs the same mutual-
    # exclusion every other flight route already has against each
    # other. Written by run_autotune.sh itself, same trap-based
    # pidfile pattern run_mission.sh already uses.
    "autotune": "run_autotune.lock",
}

# Nov 6, 2026 - human-readable phrase per lock, for the busy-error message
# in _run_detached(). Used to be a two-way ternary inline there; a third
# lock (autotune) made that not scale.
_LOCK_BUSY_DESCRIPTIONS = {
    "mission": "a mission or skill test",
    "training": "a training or evaluation run",
    "autotune": "a PID autotune run",
}


def _lock_holder_pid(lock: str) -> int | None:
    """Returns the PID currently holding a lock file, or None if it's
    free/stale (file missing, unreadable, or its PID is no longer
    alive - a crashed script's lock file can outlive the process that
    wrote it, same as the bash scripts' own `[ -f ... ] && kill -0 ...`
    check already tolerates)."""
    try:
        pid = int((LOCK_DIR / LOCK_NAMES[lock]).read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def _run_detached(
    script_name: str,
    args: list[str] | None = None,
    lock: str | list[str] | None = None,
) -> dict:
    # Nov 6, 2026 - lock now also accepts a list, so a route can refuse
    # to start while ANY of several flight locks is held (autotune vs.
    # mission vs. training all fly the same Shadow instance and can't
    # run concurrently) without every caller hand-rolling its own loop.
    # A single string still works exactly as before - checked against
    # just that one lock.
    lock_names = [lock] if isinstance(lock, str) else (lock or [])
    for lock_name in lock_names:
        holder = _lock_holder_pid(lock_name)
        if holder is not None:
            busy_with = _LOCK_BUSY_DESCRIPTIONS.get(lock_name, lock_name)
            return {"ok": False, "error": f"{busy_with} is already in progress (PID {holder}) - wait for it to finish, then try again."}

    script_path = SCRIPTS_DIR / script_name
    if not script_path.exists():
        return {"ok": False, "error": f"Script not found: {script_path}"}

    # start_new_session=True detaches this from Flask's own process -
    # it keeps running after the request finishes, which matters since
    # these scripts start long-running background processes.
    subprocess.Popen(
        ["bash", str(script_path), *(args or [])],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return {"ok": True}


@bp.route("/start", methods=["POST"])
def start_simulation():
    body = request.get_json(silent=True) or {}
    world = body.get("world", "shadow_runway")
    if world not in ALLOWED_WORLDS:
        return jsonify({"ok": False, "error": f"Unknown world: {world}"})
    return jsonify(_run_detached("run_full_sim.sh", [world]))


@bp.route("/stop", methods=["POST"])
def stop_simulation():
    return jsonify(_run_detached("stop_full_sim.sh"))


@bp.route("/run-mission", methods=["POST"])
def run_mission():
    body = request.get_json(silent=True) or {}
    mission = body.get("mission", "flight_smoke")
    script = ALLOWED_MISSIONS.get(mission)
    if script is None:
        return jsonify({"ok": False, "error": f"Unknown mission: {mission}"})
    # Oct 26, 2026 (even later still) - the lock check now runs FIRST,
    # before _record_mission_started() creates any row at all. Used to
    # be the other way round: a mission_events "started" row got
    # created unconditionally, then the script would self-refuse inside
    # its own lock check a moment later and exit without ever calling
    # record_mission_result.py (that refusal branch didn't report
    # anything back - now fixed in the scripts themselves too, as a
    # second line of defence), leaving the row frozen at "started"
    # forever with no explanation. Checking here means a refused click
    # no longer creates a dangling event at all - the UI gets an honest
    # {"ok": False, "error": ...} immediately instead.
    # Nov 6, 2026 - also refuse while autotune is flying (added
    # alongside the existing "mission" check, not instead of it, so a
    # mission blocked by a running autotune still gets refused before
    # _record_mission_started() below, same dangling-row reasoning as
    # the original Oct 26 fix this comment sits next to).
    for busy_lock in ("mission", "autotune"):
        holder = _lock_holder_pid(busy_lock)
        if holder is not None:
            busy_with = _LOCK_BUSY_DESCRIPTIONS[busy_lock]
            return jsonify({"ok": False, "error": f"{busy_with} is already in progress (PID {holder}) - wait for it to finish, then try again."})
    # Oct 26, 2026 (later still) - tag this launch into mission_events
    # BEFORE starting the detached script, so the event row (and its id,
    # which the script reports its own outcome back into) exists from
    # the first moment, not racing the script's own startup. event_id
    # defaults to "0" (a no-op for record_mission_result.py) when there's
    # no live 'running' simulation_runs row to link to - the mission
    # still launches either way, it just won't show up in the Training
    # Log, same as running it from a terminal with no sim started.
    mission_name = MISSION_NAMES.get(mission, mission)
    event_id = _record_mission_started(mission, mission_name)
    return jsonify(_run_detached(script, [str(event_id or 0)], lock=["mission", "autotune"]))


@bp.route("/run-autotune", methods=["POST"])
def run_autotune():
    # Nov 6, 2026 - fixed. autotune_hover.py (which this just shells out
    # to via run_autotune.sh, unchanged) was fully rewritten for
    # ArduCopter's own AUTOTUNE flight mode - the design call flagged
    # below as pending is made: a custom script, driving ArduCopter's
    # real mode switch instead of PX4's old MAV_CMD_DO_AUTOTUNE_ENABLE.
    # See that script's own module docstring for the full rewrite
    # rationale, what's confirmed from independent sources (entering
    # AUTOTUNE is a plain mode switch; gains only save if you land and
    # disarm while STILL in AUTOTUNE) vs. what's this script's own
    # best-effort design and still needs watching on a live run (RC
    # override hold/descent behaviour, the hover throttle guess).
    #
    # Old history, left for context: as of Oct 17 this route still
    # called the retired PX4-era autotune_hover.py against a world/stack
    # that no longer matched it - clicking the button did nothing
    # useful. That's what's fixed above.
    #
    # Nov 6, 2026 (same night, later) - the concurrency gap flagged just
    # above is now closed: checks (and, via run_autotune.sh's own new
    # pidfile, holds) the "autotune" lock, and also refuses to start
    # while a mission/skill-test ("mission") or training/eval
    # ("training") run is already flying Shadow - and those routes now
    # refuse right back while autotune is running. See LOCK_NAMES above
    # and run_autotune.sh's own lockfile block.
    return jsonify(_run_detached("run_autotune.sh", lock=["autotune", "mission", "training"]))


@bp.route("/restart-world-view", methods=["POST"])
def restart_world_view():
    # NOT fixed for the ArduPilot/Harmonic migration as of Oct 17 - still
    # targets gzclient/gzserver (Gazebo Classic's process split), which
    # doesn't match how `gz sim` is launched in run_full_sim.sh now.
    # Harmonic does support a server/GUI split (`gz sim -s` / `gz sim -g`,
    # used once already during this migration's own GUI debugging), but
    # wiring that up means launching them as two separate processes in
    # run_full_sim.sh instead of one combined `gz sim -r world.sdf` call -
    # a real restructuring, not done this round. Clicking this button
    # right now will fail its own "is gzserver running" check and do
    # nothing useful; use Stop + Start Simulation instead if the view
    # gets stuck.
    return jsonify(_run_detached("restart_world_view.sh"))


@bp.route("/run-mind", methods=["POST"])
def run_mind():
    """Launches run_mind.py (see shadow_ws/scripts/run_mind.py) - the
    Mind layer's real first implementation: a bounded LLM decision loop
    that picks among Shadow's already-proven skills and actually runs
    them via run_skill.py. Needs ANTHROPIC_API_KEY set wherever this
    script's shell actually runs (see run_mind.sh's own note on
    non-login shells not sourcing ~/.bashrc - the same gotcha
    run_full_sim.sh hit with GZ_IP). Requires a live SITL+Gazebo session
    (Start Simulation first) for anything beyond --dry-run to do
    anything meaningful.
    """
    body = request.get_json(silent=True) or {}
    args = []
    if body.get("dry_run"):
        args.append("--dry-run")
    max_steps = body.get("max_steps")
    if isinstance(max_steps, int) and 1 <= max_steps <= 8:
        args += ["--max-steps", str(max_steps)]
    return jsonify(_run_detached("run_mind.sh", args))


@bp.route("/mind-log", methods=["GET"])
def mind_log():
    """The learned Mind's last flight, for Sim Bay's MIND panel (Nov 28, 2026).

    Only mind_mission's own events (start, decision, outcome, warn, end) from
    the most recent 'start' onward; the old LLM loop's lines (the
    ANTHROPIC_API_KEY errors) are never shown. live = a skill run holds the
    mission lock and the Mind wrote something in the last 90 s. battery =
    battery_sim's current reading, so the panel's bar moves between moves.
    """
    events = []
    try:
        lines = MIND_LOG_FILE.read_text(errors="replace").splitlines()[-400:]
    except OSError:
        lines = []
    for line in lines:
        try:
            e = json.loads(line)
        except (ValueError, TypeError):
            continue
        if e.get("type") not in ("start", "decision", "outcome", "warn", "end"):
            continue
        if e.get("type") == "start":
            events = []
        events.append(e)
    battery = None
    try:
        b = json.loads((Path.home() / "shadow_sim_runtime" / "state" / "battery_sim.json").read_text())
        if datetime.now().timestamp() - float(b.get("t", 0)) < 5:
            battery = {"pct": b.get("percentage"), "amps": b.get("current"), "infinite": b.get("infinite")}
    except (OSError, ValueError, TypeError):
        pass
    last_t = events[-1].get("timestamp", 0) if events else 0
    ended = bool(events) and events[-1].get("type") == "end"
    live = (not ended) and _lock_holder_pid("mission") is not None and datetime.now().timestamp() - last_t < 90
    return jsonify({"ok": True, "events": events, "live": live, "ended": ended, "battery": battery})


# ---- Training task registry (Oct 25, 2026, later) --------------------------
#
# Zer0's own ask, after watching the training-button list grow to two
# flat, hand-written entries ("Start Training (go_to)", "Start Agility
# Training") with no shared structure: "maybe we could design a
# training panel and maybe the attribute behind the training... let's
# arrange it better and have better names, group it better too." This
# list is the fix - ONE definition per training task, read by BOTH the
# launch route and the status route below, and by the dashboard's
# training panel (GET /simulation/training-tasks). Adding a third task
# (a future vision+flight hybrid, say) means one new entry here, not a
# new route, a new button, and a new bit of bespoke JS each time.
#
# "name" is what a human reads in the panel - deliberately NOT the same
# as the internal task key or the script filename, so the panel can use
# plain language ("Point-to-Point Flight") while the code underneath
# keeps using its existing names (go_to). "feeds_attributes" is which
# Drone Attributes score(s) this task's crash-free rate currently
# contributes to - both tasks feed AGILITY today, by design: AGILITY is
# the attribute name (an ability score), not a synonym for any one
# task, precisely so a later task can feed it too, or feed a different
# attribute entirely (PRECISION, once deliver_payload has a real
# success-rate source - see drone-attributes-system.md's own "not yet
# wired" list) without this registry's shape needing to change.
# EVAL_TASKS (Oct 26, 2026, later) - decoupled from TRAINING_TASKS/
# SKILL_TESTS display lists on purpose. eval_checkpoint.py only knows
# two tasks, go_to and agility_circuit, each backed by one checkpoint
# file - but THREE different buttons now want to trigger/read that
# same evaluation: the Waypoint Circuit Training card (agility_circuit),
# and the Skill Tests' Sequences buttons for Learned Flight (flies
# go_to's checkpoint by default) and Waypoint Circuit - skill test
# (flies agility_circuit's). Point-to-Point Flight's own Training card
# was removed below (Zer0's call - Go To already exists as a Basic
# Skills test, so a separate training card felt redundant) but go_to's
# checkpoint/training script/eval task are all untouched - this registry
# is what keeps Learned Flight able to show and re-run that same eval
# even with no go_to card left anywhere on the page.
EVAL_TASKS = {
    "go_to": {
        "checkpoint_path": Path.home() / "shadow_ws" / "ml" / "models" / "go_to" / "go_to_ppo_final.zip",
        "eval_experiment": "shadow-go-to-eval",
        "eval_metric_key": "eval_success_rate",
        "eval_metric_label": "held-out success rate",
    },
    "agility_circuit": {
        "checkpoint_path": Path.home() / "shadow_ws" / "ml" / "models" / "agility_circuit" / "agility_circuit_ppo_final.zip",
        "eval_experiment": "shadow-agility-circuit-eval",
        "eval_metric_key": "eval_crash_free_rate",
        "eval_metric_label": "held-out crash-free rate",
    },
}

# Nov 28, 2026: the PPO training tasks (go_to, agility_circuit) are retired:
# neither learned its task (go_to eval 0/10). Their scripts and checkpoints
# are in shadow_ws/ml/_archive/. The new ML work lives in the ML Lab routes
# at the bottom of this file (/simulation/ml/...). The old entries are kept
# below, commented out, for reference only.
TRAINING_TASKS = []
_RETIRED_TRAINING_TASKS = [

    {
        "key": "go_to",
        # Oct 26, 2026 (even later still) - re-added so Learned Flight's
        # Skill Tests row can grow its own Train button, same generic
        # train_task_key mechanism waypoint_circuit already proved out
        # (see that entry's own comment below). This is the SAME
        # checkpoint/training script/mlflow experiment go_to's old
        # standalone Training card used before it was removed (Zer0's
        # call, at the time - "Go To already exists as a Basic Skills
        # test, so a separate training card felt redundant") - nothing
        # about the underlying task changed, only which row on the page
        # can kick off a real gradient-updating run of it. Zer0's own
        # ask tonight: "we do need a train button for the learn [flight],
        # because if that's the case, it only has run evaluation, it's
        # not really training then" - correct catch, since without this
        # Learned Flight's row could only ever replay whatever checkpoint
        # happened to already exist on disk.
        "name": "Learned Flight",
        "description": (
            "PPO learns go_to's core primitive - fly from wherever Shadow "
            "currently is to a freshly sampled random goal point, over and "
            "over - the exact same checkpoint Learned Flight's Skill Tests "
            "row flies (go_to_ppo_final.zip)."
        ),
        "script": "run_training.sh",
        "checkpoint_path": EVAL_TASKS["go_to"]["checkpoint_path"],
        "mlflow_experiment": "shadow-go-to",
        "feeds_attributes": ["agility", "stability"],
        "log_file": "training.log",
        "eval_experiment": "shadow-go-to-eval",
        "eval_metric_key": "eval_success_rate",
        "eval_metric_label": "held-out success rate",
    },
    {
        "key": "agility_circuit",
        # Oct 26, 2026 (even later still) - this was the Training panel's
        # last remaining card ("Train: Waypoint Circuit", briefly, after
        # an earlier rename from "Waypoint Circuit"). Zer0 flagged it as
        # a duplicate of the Skill Tests' "Waypoint Circuit (trained
        # policy)" row three times - this entry (and TRAINING_TASKS/the
        # standalone panel it backed) is unchanged, but the panel no
        # longer renders it as its own card: the dashboard's Skill Tests
        # row now reads this task's checkpoint/training stats directly
        # (see SKILL_TESTS' "train_task_key" and /skill-tests' merge of
        # _training_task_stats() above) and gained its own Train button
        # that still calls /run-training-task -> run_agility_training.sh
        # (the only thing that actually gradient-updates this policy;
        # the row's own Run/Run & Evaluate buttons only ever fly the
        # checkpoint that already exists). "name" below is now only used
        # by the still-reachable /training-tasks API, not the page.
        "name": "Waypoint Circuit",
        "description": (
            "PPO learns to race continuously through a fixed six-point "
            "circuit - the real payload/pad coordinates from "
            "shadow_runway.sdf - lap after lap. \"Agility-lite\": fast, "
            "precise flight between real points under time pressure, "
            "not literal gate-passing yet."
        ),
        "script": "run_agility_training.sh",
        "checkpoint_path": EVAL_TASKS["agility_circuit"]["checkpoint_path"],
        "mlflow_experiment": "shadow-agility-circuit",
        "feeds_attributes": ["agility", "stability"],
        "log_file": "agility_training.log",
        # Oct 25, 2026 (even later) - train_agility.py's own
        # --reset-from-go-to flag (go_to as this task's baseline - see
        # that script's docstring), now reachable from the dashboard
        # too, not just a terminal. go_to has no training card of its
        # own to click this from anymore, but the flag/script/checkpoint
        # underneath are all still there - this just means kicking off
        # a go_to retrain yourself (run_training.sh go_to) would now be
        # a terminal job rather than a dashboard button, same as before
        # any of these buttons existed.
        "supports_reset_from_go_to": True,
        # Oct 26, 2026 - agility_circuit has no single "arrived"
        # terminal state (see eval_checkpoint.py's own docstring for
        # why), so its held-out eval is scored as crash-free rate +
        # waypoint coverage instead of a forced pass/fail. The panel
        # shows eval_crash_free_rate as the headline number.
        "eval_experiment": "shadow-agility-circuit-eval",
        "eval_metric_key": "eval_crash_free_rate",
        "eval_metric_label": "held-out crash-free rate",
    },
]

_TRAINING_TASKS_BY_KEY = {t["key"]: t for t in TRAINING_TASKS}


@bp.route("/run-training-task", methods=["POST"])
def run_training_task():
    """Registry-driven replacement for the old separate /run-training
    and /run-agility-training routes (removed same night this was
    built - nothing else referenced those two URLs, only the dashboard
    JS this was deployed alongside). Looks `task` up in TRAINING_TASKS
    rather than branching on a hardcoded if/elif per task, so a new
    registry entry needs no new route. Same real SITL+Gazebo physics,
    same "no live progress panel here, use mlflow ui" reasoning as
    before either specific route had its own docstring.
    """
    body = request.get_json(silent=True) or {}
    task = _TRAINING_TASKS_BY_KEY.get(body.get("task"))
    if task is None:
        return jsonify({"ok": False, "error": f"Unknown training task: {body.get('task')!r}"})
    args = []
    total_timesteps = body.get("total_timesteps")
    if isinstance(total_timesteps, int) and 100 <= total_timesteps <= 2_000_000:
        args += ["--total-timesteps", str(total_timesteps)]
    # reset_from_go_to (Oct 25, 2026, even later) - only honoured for a
    # task whose own registry entry opts in (today, just agility_circuit
    # - see TRAINING_TASKS). A request for a task that doesn't support
    # it is silently ignored rather than passed through to a script
    # that has no matching flag and would just error on startup.
    if body.get("reset_from_go_to") and task.get("supports_reset_from_go_to"):
        args.append("--reset-from-go-to")
    # Nov 6, 2026 - also refuses while autotune is flying - same reason
    # as the mission/skill-test routes' own "autotune" checks.
    return jsonify(_run_detached(task["script"], args, lock=["training", "autotune"]))


# ---- Drone Attributes scoring sheet (Oct 25, 2026) -------------------------
#
# Zer0 asked for a gamified "attribute system" for each drone he builds -
# an ability-score sheet that shows where it's actually strong/weak, tied
# to something real so Start Training (go_to) stops feeling like it's
# "going to waste." Every number below is DERIVED from an existing real
# source on disk, never hand-set - if a source doesn't exist yet (no
# training run, no progress.json), the attribute reports score: None and
# says why, rather than inventing a placeholder number that would look
# like real progress.

# Same file digital_lab.html's dormant Skill Tree panel already reads via
# its own /shadow/progress route (see run_skill.py: it setdefaults an
# entry here per skill, increments streak on PASS, resets to 0 on FAIL,
# and flips unlocked=True once streak hits STREAK_TO_UNLOCK=3).
PROGRESS_FILE = Path.home() / "shadow_ws" / "src" / "shadow_drone" / "progress.json"
CORE_SKILLS = ("arm", "takeoff", "go_to", "land", "hover")

# train_go_to.py's own MLflow SQLite backend (sqlite:///mlruns/mlflow.db,
# set in that script) - read-only from here, same file `mlflow ui` itself
# reads.
MLFLOW_DB = Path.home() / "shadow_ws" / "ml" / "mlruns" / "mlflow.db"

# go_to_env.py caps an episode at 300 steps; agility_circuit_env.py caps
# it at 600 (a longer course, more waypoints to chase - see that file's
# own docstring). Checked against the real metrics on Oct 25: episodes
# that end well short of their own cap consistently logged a large,
# near-constant ~-10 reward (an immediate out-of-bounds/crash penalty),
# while episodes that ran the full cap logged a much smaller, gradually-
# varying penalty (distance-to-goal, accumulated over time) - i.e. short
# episode_length is a crash, not an early success. Oct 25 (later) - now
# that there are two training tasks with two different episode-length
# caps, a single hardcoded absolute threshold (the old 250.0, meant only
# for go_to's 300-step cap) would silently mis-score agility-circuit runs
# as "crashing" far more often than they actually are. Fixed by reading
# each run's own max_episode_steps param back out of mlflow and scaling
# the threshold proportionally instead of hardcoding it.
CRASH_LEN_FRACTION = 0.8  # same margin below 300's old 250 (250/300 ~= 0.83,
                          # rounded down slightly to be a bit more forgiving)
RECENT_EPISODE_WINDOW = 20


def _core_flight_score() -> dict:
    """How many of Shadow's hand-coded flight primitives have actually
    proven themselves - the same real, git-tracked streak-of-3 unlock
    gate run_skill.py already maintains, read straight from disk."""
    try:
        progress = json.loads(PROGRESS_FILE.read_text())
    except (OSError, ValueError):
        return {
            "score": None,
            "detail": f"{PROGRESS_FILE.name} not found - run a skill via run_skill.py first",
        }

    unlocked = [name for name in CORE_SKILLS if progress.get(name, {}).get("unlocked")]
    score = round(len(unlocked) / len(CORE_SKILLS) * 100)
    detail = (
        f"{len(unlocked)}/{len(CORE_SKILLS)} core skills proven: {', '.join(unlocked)}"
        if unlocked
        else f"0/{len(CORE_SKILLS)} core skills proven yet"
    )
    return {"score": score, "detail": detail}


def _agility_score() -> dict:
    """Either training task's PPO run (go_to's Start Training, or the
    newer waypoint-circuit Start Agility Training), scored as the
    crash-free rate over the most recently started run's last 20 logged
    episodes - whichever task that most recent run happens to be.
    Deliberately not a raw SB3 reward number (not something a non-ML
    reading of this panel should have to interpret) and not "best
    episode ever" (one lucky easy goal would make an otherwise untrained
    policy look mastered) - crash-free rate is the most honest single
    number available right now: did it survive the episode without
    immediately flying out of bounds, as a percentage over the most
    recent batch. See areas/search-and-deliver-mission.md for the real
    numbers this was checked against before picking this formula.

    Oct 25 (later): reads the run's own logged max_episode_steps param
    back out of mlflow and scales the crash-length threshold off THAT,
    rather than a hardcoded absolute step count - see CRASH_LEN_FRACTION's
    own comment for why a fixed number stopped being correct the moment
    a second training task (a different episode-length cap) existed."""
    if not MLFLOW_DB.exists():
        return {"score": None, "detail": "no training run recorded yet - click Start Training"}

    try:
        conn = sqlite3.connect(str(MLFLOW_DB), timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT run_uuid, name FROM runs ORDER BY start_time DESC LIMIT 1")
        latest = cur.fetchone()
        lengths: list[float] = []
        max_episode_steps = None
        if latest is not None:
            cur.execute(
                "SELECT value FROM metrics WHERE run_uuid=? AND key='episode_length' "
                "ORDER BY step ASC",
                (latest["run_uuid"],),
            )
            lengths = [row["value"] for row in cur.fetchall()]
            cur.execute(
                "SELECT value FROM params WHERE run_uuid=? AND key='max_episode_steps'",
                (latest["run_uuid"],),
            )
            param_row = cur.fetchone()
            if param_row is not None:
                try:
                    max_episode_steps = float(param_row["value"])
                except (TypeError, ValueError):
                    max_episode_steps = None
        conn.close()
    except sqlite3.Error as exc:
        return {"score": None, "detail": f"couldn't read mlflow.db: {exc}"}

    if latest is None:
        return {"score": None, "detail": "no training run recorded yet - click Start Training"}
    if not lengths:
        return {"score": None, "detail": f"run '{latest['name']}' has no completed episodes yet"}
    if max_episode_steps is None or max_episode_steps <= 0:
        # Shouldn't happen for any run logged by train_go_to.py/
        # train_agility.py (both always log this param) - but an old or
        # hand-run experiment might not have, so fail honestly rather
        # than guess a threshold for a cap we don't actually know.
        return {
            "score": None,
            "detail": f"run '{latest['name']}' didn't log max_episode_steps - can't score crash-free rate",
        }

    crash_len_threshold = max_episode_steps * CRASH_LEN_FRACTION
    window = lengths[-RECENT_EPISODE_WINDOW:]
    crash_free = sum(1 for length in window if length >= crash_len_threshold)
    score = round(crash_free / len(window) * 100)
    return {
        "score": score,
        "detail": (
            f"{crash_free}/{len(window)} of the last {len(window)} episodes "
            f"(run '{latest['name']}') completed without crashing"
        ),
    }


# deliver_payload's own real pass/fail streak - the same progress.json
# mechanism _core_flight_score() above already reads (run_skill.py
# writes an entry here for EVERY skill it runs, not just the 5
# CORE_SKILLS; deliver_payload just was never one of those 5 since it's
# a mission, not a flight primitive). An earlier pass at this doc
# flagged it as unconfirmed whether this entry even gets written for
# deliver_payload (a suspected working-directory mismatch) - checked
# directly against the real file on Oct 25 (even later) and it does:
# {'streak': 0, 'unlocked': False} after Runs 6-9's repeated
# `limits() failed` aborts. That suspicion is resolved, not just
# assumed away.
PRECISION_SKILL_KEY = "deliver_payload"
PRECISION_STREAK_TO_UNLOCK = 3  # matches run_skill.py's own STREAK_TO_UNLOCK


def _precision_score() -> dict:
    """How reliably the WHOLE search -> lock-on -> pickup -> transit ->
    drop-off -> land pipeline completes end to end without a single
    aborted/crashed phase - the most demanding number on this sheet,
    since any one phase failing fails the whole mission. Same streak-
    of-3 shape as _core_flight_score(), just scoped to one skill
    (deliver_payload) instead of five: score = how far into a clean
    streak the most recent runs have gotten, 0-100. Honest about the
    real state as of tonight: every real run so far has aborted via
    limits(), so this currently reports 0, not a fabricated number -
    see deliver_payload.log for why each one aborted."""
    try:
        progress = json.loads(PROGRESS_FILE.read_text())
    except (OSError, ValueError):
        return {
            "score": None,
            "detail": f"{PROGRESS_FILE.name} not found - run the Deliver Payload mission first",
        }

    entry = progress.get(PRECISION_SKILL_KEY)
    if entry is None:
        return {
            "score": None,
            "detail": "no Deliver Payload run recorded yet - run it from Mission Control first",
        }

    streak = entry.get("streak", 0)
    unlocked = entry.get("unlocked", False)
    score = round(min(streak, PRECISION_STREAK_TO_UNLOCK) / PRECISION_STREAK_TO_UNLOCK * 100)

    if unlocked:
        detail = f"proven reliable - hit a {PRECISION_STREAK_TO_UNLOCK}+ clean-delivery streak at some point"
        if streak == 0:
            detail += " (current streak is back to 0 after a more recent miss)"
    elif streak > 0:
        detail = f"streak {streak}/{PRECISION_STREAK_TO_UNLOCK} clean deliveries - not proven reliable yet"
    else:
        detail = f"0/{PRECISION_STREAK_TO_UNLOCK} - every run so far has aborted before finishing (see deliver_payload.log)"

    return {"score": score, "detail": detail}


def _stability_score() -> dict:
    """Consistency of flight, not raw performance - a deliberately
    different question from AGILITY's crash-free RATE above, computed
    from the exact same already-logged episode_length metrics (whichever
    training run was started most recently across any experiment - same
    run _agility_score() itself reads, so the panel's AGILITY/STABILITY
    pair are always talking about the same run). AGILITY asks "what
    fraction of recent episodes survived"; STABILITY asks "how
    consistent is that, episode to episode" - a policy whose episode
    lengths swing wildly (crashing almost instantly on some episodes,
    flying the full length on others) is genuinely less stable than one
    that's merely mediocre but consistent, even if the two could share
    the same crash-free percentage.

    Measured as 100 * (1 - coefficient of variation) over the run's
    last RECENT_EPISODE_WINDOW episode lengths (stdev / mean), with the
    CV clamped to [0, 1] first so a wildly erratic run floors at 0
    rather than going negative. Not PID-autotune-based - see
    run_autotune()'s own docstring for why that source is still dead
    for this ArduPilot/Harmonic stack; this uses a source that's real
    and already on disk instead of waiting on that migration fix.

    Checked Oct 25 (even later) against the real agility-circuit data on
    the machine: a run with lengths swinging 600/600/600/600/505/1/1/1/
    600/600/600 (three near-instant crashes mixed with full-length laps)
    scores 39; a hypothetical steady run varying only in the 590-610
    range scores 99 - the spread this is meant to catch is a real
    pattern seen in Shadow's own data, not a hypothetical worked out on
    paper."""
    if not MLFLOW_DB.exists():
        return {"score": None, "detail": "no training run recorded yet - click Start on a training task"}

    try:
        conn = sqlite3.connect(str(MLFLOW_DB), timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT run_uuid, name FROM runs ORDER BY start_time DESC LIMIT 1")
        latest = cur.fetchone()
        lengths: list[float] = []
        if latest is not None:
            cur.execute(
                "SELECT value FROM metrics WHERE run_uuid=? AND key='episode_length' "
                "ORDER BY step ASC",
                (latest["run_uuid"],),
            )
            lengths = [row["value"] for row in cur.fetchall()]
        conn.close()
    except sqlite3.Error as exc:
        return {"score": None, "detail": f"couldn't read mlflow.db: {exc}"}

    if latest is None:
        return {"score": None, "detail": "no training run recorded yet - click Start on a training task"}

    window = lengths[-RECENT_EPISODE_WINDOW:]
    if len(window) < 2:
        return {
            "score": None,
            "detail": f"run '{latest['name']}' doesn't have enough completed episodes yet to measure consistency",
        }

    mean_len = statistics.fmean(window)
    if mean_len <= 0:
        return {"score": None, "detail": f"run '{latest['name']}' has no usable episode-length data yet"}

    stdev_len = statistics.pstdev(window)
    coefficient_of_variation = min(stdev_len / mean_len, 1.0)
    score = round(100 * (1 - coefficient_of_variation))
    return {
        "score": score,
        "detail": (
            f"episode length varied ~{stdev_len:.0f} steps around a {mean_len:.0f}-step mean "
            f"over the last {len(window)} episodes (run '{latest['name']}') - "
            f"{'steady' if score >= 70 else 'erratic'} control"
        ),
    }


@bp.route("/attributes", methods=["GET"])
def attributes():
    """Real, derived scoring-sheet data for the Simulation Bay's Drone
    Attributes panel. All four attributes are wired to a real source as
    of Oct 25, 2026 (even later): AGILITY and CORE FLIGHT shipped first
    (see each one's own docstring above); PRECISION (deliver_payload's
    own progress.json streak) and STABILITY (training's own episode-
    length consistency, not PID autotune - see _stability_score()'s own
    docstring for why) were added the same night once a real source was
    confirmed on disk for each, rather than being guessed at. If a
    future attribute's source genuinely doesn't exist yet, it still
    belongs in not_yet_wired below rather than a fabricated number -
    this list staying empty right now reflects real state, not a
    relaxed rule."""
    return jsonify({
        "ok": True,
        "vehicle": "Shadow MK1",
        "attributes": {
            "agility": _agility_score(),
            "core_flight": _core_flight_score(),
            "precision": _precision_score(),
            "stability": _stability_score(),
        },
        "not_yet_wired": [],
    })


def _training_task_stats(experiment_name: str) -> dict:
    """Same crash-free-rate formula as _agility_score() above (see that
    function's own docstring for the full reasoning and the real
    numbers it was checked against), but scoped to ONE experiment's own
    most recent run rather than whichever run across ALL experiments
    started most recently. _agility_score() answers "how good is
    Shadow's agility right now" (one number, for the attribute sheet);
    this answers "how is THIS specific task's own checkpoint doing"
    (one number per task, for the training panel) - different
    questions, so this is a separate function rather than a refactor of
    the first, to avoid changing already-deployed, already-working
    scoring logic while building something new next to it."""
    if not MLFLOW_DB.exists():
        return {"has_run": False, "detail": "never run yet - click Start"}

    try:
        conn = sqlite3.connect(str(MLFLOW_DB), timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT experiment_id FROM experiments WHERE name=?", (experiment_name,))
        exp_row = cur.fetchone()
        if exp_row is None:
            conn.close()
            return {"has_run": False, "detail": "never run yet - click Start"}

        cur.execute(
            "SELECT run_uuid, name, status FROM runs WHERE experiment_id=? "
            "ORDER BY start_time DESC LIMIT 1",
            (exp_row["experiment_id"],),
        )
        latest = cur.fetchone()
        if latest is None:
            conn.close()
            return {"has_run": False, "detail": "never run yet - click Start"}

        cur.execute(
            "SELECT value FROM metrics WHERE run_uuid=? AND key='episode_length' ORDER BY step ASC",
            (latest["run_uuid"],),
        )
        lengths = [row["value"] for row in cur.fetchall()]

        cur.execute("SELECT key, value FROM params WHERE run_uuid=?", (latest["run_uuid"],))
        params = {row["key"]: row["value"] for row in cur.fetchall()}
        conn.close()
    except sqlite3.Error as exc:
        return {"has_run": False, "detail": f"couldn't read mlflow.db: {exc}"}

    result: dict = {
        "has_run": True,
        "run_name": latest["name"],
        "run_status": latest["status"],
        "episode_count": len(lengths),
        # None here means "predates the Oct 25 checkpoint-resume fix" -
        # that param simply didn't exist to log yet on an older run,
        # not a fault in this run specifically. The panel shows that
        # as "unknown", never as "no".
        "resumed_from_checkpoint": params.get("resumed_from_checkpoint"),
    }

    max_episode_steps = None
    try:
        max_episode_steps = float(params["max_episode_steps"])
    except (KeyError, TypeError, ValueError):
        pass

    if not lengths:
        result["crash_free_pct"] = None
        result["detail"] = f"run '{latest['name']}' has no completed episodes yet"
    elif max_episode_steps is None or max_episode_steps <= 0:
        result["crash_free_pct"] = None
        result["detail"] = f"run '{latest['name']}' didn't log max_episode_steps"
    else:
        crash_len_threshold = max_episode_steps * CRASH_LEN_FRACTION
        window = lengths[-RECENT_EPISODE_WINDOW:]
        crash_free = sum(1 for length in window if length >= crash_len_threshold)
        pct = round(crash_free / len(window) * 100)
        result["crash_free_pct"] = pct
        result["detail"] = (
            f"{crash_free}/{len(window)} of the last {len(window)} episodes "
            f"(run '{latest['name']}') completed without crashing"
        )

    return result


def _format_eval_detail(task: dict, metrics: dict) -> str:
    """Builds the human sentence for an eval result by reading whichever
    eval_* metrics that run actually logged, rather than only ever
    showing the one metric a task is configured with as its headline.
    Caught live (Oct 26, 2026, even later): a 70% crash-free rate told
    Zer0 nothing about whether that circuit run actually reached any of
    the real payload waypoints - eval_checkpoint.py's run_agility_eval()
    was already computing and logging eval_mean_waypoints_reached and
    eval_lap_completion_rate right alongside crash-free rate, this just
    never read them back out past the single configured metric."""
    parts = []
    headline_value = metrics.get(task["eval_metric_key"])
    if headline_value is not None:
        parts.append(f"{task['eval_metric_label']}: {headline_value}%")
    if "eval_mean_waypoints_reached" in metrics:
        parts.append(f"avg {metrics['eval_mean_waypoints_reached']} waypoints reached per episode")
    if "eval_lap_completion_rate" in metrics:
        parts.append(f"{metrics['eval_lap_completion_rate']}% of episodes completed a full lap")
    if "eval_success_rate" in metrics and task["eval_metric_key"] != "eval_success_rate":
        parts.append(f"{metrics['eval_success_rate']}% reached the goal")
    if "eval_crash_rate" in metrics and task["eval_metric_key"] != "eval_crash_rate":
        parts.append(f"{metrics['eval_crash_rate']}% crashed")
    episode_count = metrics.get("eval_episode_count")
    detail = ", ".join(parts) if parts else "evaluated, but no metrics were logged"
    if episode_count:
        detail += f" (over {int(episode_count)} held-out episodes)"
    return detail


def _evaluation_status(task: dict) -> dict:
    """Status for any 'Evaluate' button pointed at an EVAL_TASKS entry -
    the Training panel's Waypoint Circuit card, and the Skill Tests'
    Learned Flight / Waypoint Circuit (skill test) rows - all three call
    this the same way, passing in EVAL_TASKS[key] rather than their own
    shape, so this only ever needs checkpoint_path/eval_experiment/
    eval_metric_key/eval_metric_label, nothing display-specific. Reads
    the held-out, deterministic result eval_checkpoint.py logged to
    that eval_experiment, if any, with one honesty check on top of the
    usual "no run yet" handling: the checkpoint file's CURRENT mtime is
    compared against the mtime eval_checkpoint.py logged as a param at
    evaluation time. If they differ, the checkpoint has been retrained
    (or re-reset) since that evaluation ran, so the old pass rate no
    longer describes the checkpoint that exists now - stale=True, and
    the panel shows that instead of a number that looks current but
    isn't.
    """
    checkpoint_path = task["checkpoint_path"]
    if not checkpoint_path.exists():
        return {"has_eval": False, "eval_detail": "no checkpoint to evaluate yet - train this task first"}

    if not MLFLOW_DB.exists():
        return {"has_eval": False, "eval_detail": "never evaluated yet - click Evaluate"}

    try:
        conn = sqlite3.connect(str(MLFLOW_DB), timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT experiment_id FROM experiments WHERE name=?", (task["eval_experiment"],))
        exp_row = cur.fetchone()
        if exp_row is None:
            conn.close()
            return {"has_eval": False, "eval_detail": "never evaluated yet - click Evaluate"}

        cur.execute(
            "SELECT run_uuid, start_time FROM runs WHERE experiment_id=? "
            "ORDER BY start_time DESC LIMIT 1",
            (exp_row["experiment_id"],),
        )
        latest = cur.fetchone()
        if latest is None:
            conn.close()
            return {"has_eval": False, "eval_detail": "never evaluated yet - click Evaluate"}

        cur.execute("SELECT key, value FROM params WHERE run_uuid=?", (latest["run_uuid"],))
        params = {row["key"]: row["value"] for row in cur.fetchall()}
        cur.execute("SELECT key, value FROM metrics WHERE run_uuid=?", (latest["run_uuid"],))
        metrics = {row["key"]: row["value"] for row in cur.fetchall()}
        conn.close()
    except sqlite3.Error as exc:
        return {"has_eval": False, "eval_detail": f"couldn't read mlflow.db: {exc}"}

    evaluated_mtime = None
    try:
        evaluated_mtime = float(params.get("checkpoint_mtime"))
    except (TypeError, ValueError):
        pass

    current_mtime = checkpoint_path.stat().st_mtime
    stale = evaluated_mtime is None or abs(current_mtime - evaluated_mtime) > 1.0  # 1s float-precision margin

    metric_value = metrics.get(task["eval_metric_key"])

    return {
        "has_eval": True,
        "eval_stale": stale,
        "eval_metric_label": task["eval_metric_label"],
        "eval_metric_value": metric_value,
        "eval_episode_count": metrics.get("eval_episode_count"),
        # Every eval_* metric that run actually logged, not just the
        # one headline number - lets a future UI show all of it, not
        # only whatever _format_eval_detail() chose to put in the
        # sentence below.
        "eval_metrics": {k: v for k, v in metrics.items() if k.startswith("eval_")},
        "eval_detail": (
            "checkpoint retrained since this evaluation - re-run Evaluate"
            if stale else
            _format_eval_detail(task, metrics)
        ),
    }


#  ---- Skill tests (Oct 26, 2026) - Basic Skills / Sequences buttons ---------
#
# Zer0's ask: he was running these one at a time by hand in a terminal
# (ros2 run shadow_drone run_skill.py <skill>) and wanted a UI button
# for it in the Training panel instead, nested into two categories -
# Basic Skills (the five hand-coded flight primitives) and Sequences
# (the longer, multi-phase Skills). Same allowlist-by-dict pattern as
# ALLOWED_MISSIONS/TRAINING_TASKS above: a button's key picks a known,
# pre-approved arg list here, never passed straight through to bash
# from the request body. "args" mirrors run_mission.sh's own choice
# for takeoff (a fixed 2.0m altitude) rather than inventing new
# defaults.
#
# go_to's "args": [] is deliberate, not a placeholder - Nov 8, 2026,
# Zer0 asked for the Go To button to actually visit the payload props
# in the world (first click orange, next click blue, and so on) one
# at a time, which only happens when NO --x/--y/--z is passed; go_to.py's
# own module docstring explains the no-target cycling logic that then
# takes over. This button used to hardcode an explicit absolute target
# (--x 1.0 --y 0.0 --z 2.0) here, which silently overrode that cycling
# logic every single time the button was pressed - go_to.py's redesign
# never actually ran through this dashboard until this args list was
# emptied out to match.
SKILL_TESTS = [
    {"key": "arm", "name": "Arm", "category": "basic", "args": []},
    {"key": "takeoff", "name": "Takeoff", "category": "basic", "args": ["--altitude", "2.0"]},
    {"key": "hover", "name": "Hover", "category": "basic", "args": ["--duration", "5"]},
    {"key": "go_to", "name": "Go To", "category": "basic", "args": []},
    {"key": "land", "name": "Land", "category": "basic", "args": []},
    # Nov 8, 2026 - new Tier 2 skills. Frozen build: these buttons only
    # appear after `pyinstaller app.spec` is rerun.
    {"key": "rtl", "name": "Return Home (RTL)", "category": "basic", "args": []},
    {"key": "follow_path", "name": "Follow Path (zigzag)", "category": "basic", "args": ["--path", "zigzag"]},
    # Nov 9, 2026 - Mapping branch (needs slam_toolbox running).
    {"key": "map_area", "name": "Map Area (zigzag)", "category": "basic", "args": ["--path", "zigzag"]},
    # Nov 9, 2026 - vision skills + the first all-skills mission.
    {"key": "search", "name": "Search (zigzag, lock on)", "category": "basic", "args": ["--path", "zigzag"]},
    {"key": "approach_target", "name": "Approach Target", "category": "basic", "args": []},
    {"key": "follow_target", "name": "Follow Target (moving payload)", "category": "basic", "args": ["--move-target"]},
    # Nov 24, 2026 - MANIPULATION branch (shadow/skills/manipulation.py):
    # the arm always moves in the safe order and each joint is checked
    # against Gazebo's real joint angle before the next one moves.
    {"key": "deploy_arm", "name": "Deploy Arm", "category": "basic", "args": []},
    {"key": "claw_grab", "name": "Claw Grab", "category": "basic", "args": []},
    {"key": "release_payload", "name": "Release Payload", "category": "basic", "args": []},
    {"key": "orbit", "name": "Orbit (locked target)", "category": "basic", "args": []},
    {"key": "fold_arm", "name": "Fold Arm", "category": "basic", "args": []},
    {"key": "delivery_rehearsal", "name": "Delivery Rehearsal (mission)", "category": "sequences", "args": []},
    # Nov 24, 2026 - grab/release, orbit and the full pickup-and-deliver mission.
    {"key": "delivery_mission", "name": "Delivery Mission (pick up both, drop on pad)", "category": "sequences", "args": []},
    # Nov 9, 2026 - attribute engine trials.
    {"key": "trial_suite", "name": "Trial Suite (all trials)", "category": "trials", "args": []},
    {"key": "trial_hover_hold", "name": "Trial: Hover Hold", "category": "trials", "args": []},
    {"key": "trial_step_response", "name": "Trial: Step Response", "category": "trials", "args": []},
    {"key": "trial_turn", "name": "Trial: Turn", "category": "trials", "args": []},
    {"key": "trial_climb", "name": "Trial: Climb", "category": "trials", "args": []},
    {"key": "trial_speed", "name": "Trial: Speed", "category": "trials", "args": []},
    {"key": "trial_goto", "name": "Trial: Go To accuracy", "category": "trials", "args": []},
    {"key": "trial_lap", "name": "Trial: Lap", "category": "trials", "args": []},
    {"key": "trial_detection", "name": "Trial: Detection", "category": "trials", "args": []},
    {"key": "trial_disturbance", "name": "Trial: Disturbance", "category": "trials", "args": []},
    {"key": "trial_landing", "name": "Trial: Landing (ends flight)", "category": "trials", "args": []},
    # Sequences - the longer, multi-phase Skills. These are the SAME
    # run_skill.py entries Mission Control's "Run Mission" dropdown
    # already launches (via run_deliver_payload.sh/run_learned_flight.sh) -
    # this just gives them a second, more granular home under Training
    # too, since that's where Zer0 thinks about "testing a skill" from.
    # Nothing here replaces or changes Mission Control's own dropdown.
    {"key": "deliver_payload", "name": "Deliver Payload", "category": "sequences", "args": []},
    # learned_flight and waypoint_circuit are the two Skill Tests
    # actually flown by a trained policy's forward pass rather than
    # hand-coded control math (run_skill.py's SKILLS dict points both
    # at the same LearnedFlightSkill class - see that file's own
    # comment - just handed a different checkpoint each). Those are
    # the only two with "eval_task_key" set below: a hand-coded skill
    # either satisfies its own requirements()/limits() or it doesn't,
    # already fully captured by pass/fail, so arm/takeoff/hover/go_to/
    # land/deliver_payload get no Evaluate button - only a skill whose
    # behaviour comes from a trained checkpoint needs a held-out check
    # of whether that checkpoint is actually any good.
    # Nov 28, 2026: learned_flight / waypoint_circuit retired (archived). The
    # ML Lab's two flying skills replace them:
    {"key": "dataset_tour", "name": "Dataset Tour (YOLO photo tour)", "category": "sequences", "args": []},
    {"key": "mind_mission", "name": "Mind Mission (learned Mind decides)", "category": "sequences", "args": []},
    {"key": "arm_joint_test", "name": "Arm Joint Test (hover, arm/claw one step at a time)", "category": "sequences", "args": []},
    # Nov 29, 2026: multi-purpose jobs. job_inspect = the Inspect job's Mind
    # flies; inspect = circle whatever search last found (needs to be airborne).
    {"key": "job_inspect", "name": "Inspect Mission (Inspect Mind decides)", "category": "sequences", "args": []},
    {"key": "inspect", "name": "Inspect Mission (hand-coded: search, circle, home)", "category": "sequences", "args": []},
    {"key": "inspect_here", "name": "Inspect Here (circle what search just found)", "category": "sequences", "args": []},
    # Oct 26, 2026 (even later still) - "train_task_key" added when the
    # Training panel's "Train: Waypoint Circuit" card was removed outright
    # (Zer0's third, unambiguous ask - he'd rather this one surface live
    # here than as a second card that just repeats this row's own name).
    # Points at TRAINING_TASKS["agility_circuit"], whose Start button is
    # still the only thing that actually gradient-updates this policy -
    # see /skill-tests below, which now folds that task's checkpoint/
    # training stats into this one row instead of a separate card.

]
_SKILL_TESTS_BY_KEY = {t["key"]: t for t in SKILL_TESTS}


@bp.route("/run-skill-test", methods=["POST"])
def run_skill_test():
    """Launches run_skill_test.sh for ONE entry in SKILL_TESTS - the
    Training panel's new Basic Skills / Sequences buttons. Shares
    run_mission.sh's own lock file (run_mission.lock) - see
    run_skill_test.sh's own header for why - so this correctly refuses
    to start while a mission sequence (or another skill test) is
    already flying Shadow, and vice versa.
    """
    body = request.get_json(silent=True) or {}
    test = _SKILL_TESTS_BY_KEY.get(body.get("skill"))
    if test is None:
        return jsonify({"ok": False, "error": f"Unknown skill test: {body.get('skill')!r}"})
    # Nov 6, 2026 - also refuses while autotune is flying, same reason
    # as /run-mission's own "autotune" check above.
    return jsonify(_run_detached("run_skill_test.sh", [test["key"], "--", *test["args"]], lock=["mission", "autotune"]))


@bp.route("/skill-tests", methods=["GET"])
def skill_tests():
    """Status feed for the Training panel's Basic Skills / Sequences
    buttons - each test's category plus its live streak/unlocked state
    read straight from progress.json, same file _core_flight_score()
    above already reads, so these numbers always agree with the Drone
    Attributes panel's CORE FLIGHT score. Never 500s if progress.json
    doesn't exist yet - same "no data yet is normal" handling as every
    other read in this file."""
    try:
        progress = json.loads(PROGRESS_FILE.read_text())
    except (OSError, ValueError):
        progress = {}

    tests = []
    for test in SKILL_TESTS:
        entry = progress.get(test["key"], {})
        row = {
            "key": test["key"],
            "name": test["name"],
            "category": test["category"],
            "streak": entry.get("streak", 0),
            "unlocked": entry.get("unlocked", False),
        }
        eval_task_key = test.get("eval_task_key")
        if eval_task_key:
            row["eval_task_key"] = eval_task_key
            row.update(_evaluation_status(EVAL_TASKS[eval_task_key]))
        # Oct 26, 2026 (even later still) - folds the former standalone
        # Training panel card's own info into this row (see
        # "train_task_key" on SKILL_TESTS above): checkpoint existence,
        # whether the last training run resumed from a prior checkpoint,
        # and that run's crash-free stats. _training_task_stats()'s own
        # keys (has_run/run_name/run_status/episode_count/
        # resumed_from_checkpoint/crash_free_pct/detail) don't collide
        # with _evaluation_status()'s (has_eval/eval_stale/
        # eval_metric_value/eval_metric_label/eval_detail) above, so
        # both merge into the same row safely.
        train_task_key = test.get("train_task_key")
        if train_task_key:
            train_task = _TRAINING_TASKS_BY_KEY[train_task_key]
            row["train_task_key"] = train_task_key
            row["checkpoint_exists"] = train_task["checkpoint_path"].exists()
            row["supports_reset_from_go_to"] = train_task.get("supports_reset_from_go_to", False)
            row.update(_training_task_stats(train_task["mlflow_experiment"]))
        tests.append(row)
    return jsonify({"ok": True, "tests": tests})


@bp.route("/training-tasks", methods=["GET"])
def training_tasks():
    """Status feed for the Simulation Bay's new Training panel (Oct 25,
    2026, later) - one row per TRAINING_TASKS entry, each with whether
    a checkpoint already exists on disk and that task's own most
    recent run's crash-free stats (see _training_task_stats() above).
    Read-only, tolerates every missing-file/no-run-yet case the same
    way attributes() already does - never 500s the page just because a
    task hasn't been trained yet."""
    tasks = []
    for task in TRAINING_TASKS:
        stats = _training_task_stats(task["mlflow_experiment"])
        tasks.append({
            "key": task["key"],
            "name": task["name"],
            "description": task["description"],
            "feeds_attributes": task["feeds_attributes"],
            "checkpoint_exists": task["checkpoint_path"].exists(),
            "log_file": task["log_file"],
            "supports_reset_from_go_to": task.get("supports_reset_from_go_to", False),
            **stats,
            **_evaluation_status(task),
        })
    return jsonify({"ok": True, "tasks": tasks})


@bp.route("/run-checkpoint-eval", methods=["POST"])
def run_checkpoint_eval():
    """Launches run_checkpoint_eval.sh for ONE EVAL_TASKS entry - the
    Training panel's Waypoint Circuit 'Evaluate' button AND the Skill
    Tests' Learned Flight / Waypoint Circuit (skill test) 'Evaluate'
    buttons, all three pointed at this same registry now (Oct 26, 2026,
    even later) rather than TRAINING_TASKS specifically, since go_to's
    own training card was removed but its checkpoint can still be
    evaluated from Learned Flight's button. Same allowlist-by-dict
    pattern as every other launch route here: the button's task key
    picks a known entry, never passed straight through to bash from the
    request body."""
    body = request.get_json(silent=True) or {}
    task_key = body.get("task")
    if task_key not in EVAL_TASKS:
        return jsonify({"ok": False, "error": f"Unknown eval task: {task_key!r}"})
    # Nov 6, 2026 - also refuses while autotune is flying.
    return jsonify(_run_detached("run_checkpoint_eval.sh", [task_key], lock=["training", "autotune"]))


@bp.route("/run-skill-test-and-eval", methods=["POST"])
def run_skill_test_and_eval():
    """Launches run_skill_test_and_eval.sh for ONE SKILL_TESTS entry
    that has an eval_task_key - the Sequences section's combined 'Run &
    Evaluate' button for Learned Flight / Waypoint Circuit (skill test)
    (Oct 26, 2026, even later - Zer0's own ask: "it's both doing the
    same thing... I just want to click one button"). Chains the exact
    same skill-test flight and held-out eval batch that already existed
    as two separate buttons - see that script's own header for why
    sequencing them in one script is safe (different lock files,
    strictly one after the other, never concurrent). Same allowlist-by-
    dict pattern as every other launch route here.
    """
    body = request.get_json(silent=True) or {}
    test = _SKILL_TESTS_BY_KEY.get(body.get("skill"))
    if test is None or not test.get("eval_task_key"):
        return jsonify({"ok": False, "error": f"Unknown or non-evaluable skill test: {body.get('skill')!r}"})
    # Nov 6, 2026 - also refuses while autotune is flying.
    return jsonify(_run_detached(
        "run_skill_test_and_eval.sh",
        [test["key"], test["eval_task_key"], "--", *test["args"]],
        lock=["mission", "autotune"],
    ))


# checkpoint_eval.log is shared by EVERY Evaluate click ever made (any
# task, any button) - run_checkpoint_eval.sh always appends to the same
# file, never its own per-run file. /eval-log below scopes itself to
# whatever's after the LAST "starting eval_checkpoint.py" line so a
# live feed never shows a previous run's stale episodes.
EVAL_LOG_FILE = Path.home() / "shadow_sim_runtime" / "logs" / "checkpoint_eval.log"

# Matches eval_checkpoint.py's own per-episode print lines exactly -
# see that file's run_go_to_eval()/run_agility_eval(). go_to's line has
# no waypoints_reached=... segment; agility_circuit's does - the whole
# group is optional so one pattern reads both.
_EVAL_EPISODE_RE = re.compile(
    r"\[eval_checkpoint\] \S+ seed=(?P<seed>\d+): reason=(?P<reason>\S+)"
    r"(?: waypoints_reached=(?P<waypoints_reached>\d+))? reward=(?P<reward>-?[\d.]+) length=(?P<length>\d+)"
)

# Oct 26, 2026 (even later still again) - same "live progress feed off
# the log, not a new mechanism" idea as /eval-log below, this time for
# Train: Zer0's own ask - "maybe I could see a progress bar... when
# it's nearly complete" - train_go_to.py/train_agility.py's own
# MLflowEpisodeLogger now prints timesteps=self.num_timesteps on every
# episode line (SB3's own cumulative step counter), and the "Starting
# PPO for N timesteps" line already printed before model.learn() is
# both this run's own start marker (same "only the current run, not a
# stale one" scoping /eval-log already uses) AND where total_timesteps
# comes from - no separate param needed, the frontend doesn't have to
# already know what a given Train click asked for.
_TRAIN_START_RE = re.compile(r"Starting PPO for (?P<total>\d+) timesteps")
# Oct 26, 2026 (even later still again, caught live #2) - real bug, caught
# from Zer0's own screenshot: /train-log used to anchor start_at on the
# LAST "Starting PPO for N timesteps" line in the whole file, but that
# line is printed by train_go_to.py/train_agility.py itself, only after
# rclpy/ROS2 import + connecting to the live SITL/Gazebo session + loading
# the existing checkpoint - which can easily take 10-60+ real seconds.
# Click Train again during that window and the feed was still anchored on
# the PREVIOUS run's own "Starting PPO"/"Done. Final model saved" pair,
# so it showed "Training complete" with the old run's episodes while a
# brand new one was already flying Shadow in the sim view. Fixed by
# anchoring instead on run_training.sh/run_agility_training.sh's own
# "starting train_*.py" line - printed the INSTANT the lock file is
# grabbed, before any of that slow setup - same "wrapper's own immediate
# marker, not the script's first real print" idea /eval-log's own
# "starting eval_checkpoint.py" anchor already uses.
_TRAIN_WRAPPER_START_RE = re.compile(r"\[run_\S+\.sh\] .*: starting (?P<py_script>train_\S+\.py)")
_TRAIN_EPISODE_RE = re.compile(
    r"episode (?P<episode>\d+): reward=(?P<reward>-?[\d.]+) length=(?P<length>\d+)"
    r"(?: reason=(?P<reason>\S+))?(?: waypoints=(?P<waypoints>\d+))? timesteps=(?P<timesteps>\d+)"
)


@bp.route("/eval-log", methods=["GET"])
def eval_log():
    """Tails checkpoint_eval.log for the Skill Tests' live 'Run &
    Evaluate' progress feed - same read-only tail-a-log pattern as
    /mind-log above, but parsing eval_checkpoint.py's own per-episode
    print lines into structured events (seed/reason/reward/length,
    plus waypoints_reached for agility_circuit) instead of raw JSON
    lines, so the UI can show a progress count and a scrolling feed
    without its own regex. Never errors the page if evaluation hasn't
    started yet or the log doesn't exist."""
    if not EVAL_LOG_FILE.exists():
        return jsonify({"ok": True, "started": False, "done": False, "error": None, "episodes": []})

    try:
        lines = EVAL_LOG_FILE.read_text().splitlines()
    except OSError as exc:
        return jsonify({"ok": False, "error": str(exc), "started": False, "done": False, "episodes": []})

    start_at = 0
    for i, line in enumerate(lines):
        if "starting eval_checkpoint.py" in line:
            start_at = i
    recent = lines[start_at:]

    episodes, done, error = [], False, None
    for line in recent:
        match = _EVAL_EPISODE_RE.search(line)
        if match:
            episodes.append({
                "seed": match.group("seed"),
                "reason": match.group("reason"),
                "reward": float(match.group("reward")),
                "length": int(match.group("length")),
                "waypoints_reached": (
                    int(match.group("waypoints_reached"))
                    if match.group("waypoints_reached") is not None else None
                ),
            })
        elif "eval_checkpoint.py exited 0" in line:
            done = True
        elif "aborting" in line or "Never got" in line or "No checkpoint found" in line:
            error = line.rsplit("] ", 1)[-1] if "] " in line else line

    return jsonify({
        "ok": True,
        "started": len(recent) > 1,
        "done": done,
        "error": error,
        "episodes": episodes,
    })


@bp.route("/train-log", methods=["GET"])
def train_log():
    """Tails whichever TRAINING_TASKS entry's own log file for the Train
    button's new live progress feed - same read-a-log-while-it-runs idea
    as /eval-log above, just scoped to a training run instead of an
    eval batch. Progress is real: total_timesteps comes straight out of
    this run's own "Starting PPO for N timesteps" line (so the frontend
    never has to already know what total_timesteps a given click used),
    and the "current" position is the latest episode's own
    timesteps=self.num_timesteps - SB3's own cumulative counter, not an
    estimate. Never errors the page if training hasn't started yet or
    the log doesn't exist, same tolerance every other read in this file
    already has."""
    task_key = request.args.get("task")
    if task_key not in _TRAINING_TASKS_BY_KEY:
        return jsonify({"ok": False, "error": f"Unknown training task: {task_key!r}", "episodes": []})

    log_path = Path.home() / "shadow_sim_runtime" / "logs" / _TRAINING_TASKS_BY_KEY[task_key]["log_file"]
    if not log_path.exists():
        return jsonify({
            "ok": True, "started": False, "done": False, "error": None,
            "total_timesteps": None, "episodes": [],
        })

    try:
        lines = log_path.read_text(errors="replace").splitlines()
    except OSError as exc:
        return jsonify({"ok": False, "error": str(exc), "started": False, "done": False, "episodes": []})

    # Anchor on the WRAPPER's own immediate "starting train_*.py" line,
    # not train_go_to.py/train_agility.py's own later "Starting PPO for
    # N timesteps" print - see _TRAIN_WRAPPER_START_RE's own comment for
    # why (the latter can lag the actual process start by a minute or
    # more, during which this used to keep reporting the PREVIOUS run's
    # own "done" state).
    start_at = 0
    for i, line in enumerate(lines):
        if _TRAIN_WRAPPER_START_RE.search(line):
            start_at = i
    recent = lines[start_at:]

    # total_timesteps only comes from a "Starting PPO" line AFTER that
    # anchor - if the new run hasn't reached it yet, this correctly stays
    # None (frontend shows "Training started..." rather than a stale
    # total from whatever run happened to log one last).
    total_timesteps = None
    for line in recent:
        match = _TRAIN_START_RE.search(line)
        if match:
            total_timesteps = int(match.group("total"))

    episodes, done, error = [], False, None
    for line in recent:
        match = _TRAIN_EPISODE_RE.search(line)
        if match:
            episodes.append({
                "episode": int(match.group("episode")),
                "reward": float(match.group("reward")),
                "length": int(match.group("length")),
                "reason": match.group("reason"),
                "waypoints": int(match.group("waypoints")) if match.group("waypoints") is not None else None,
                "timesteps": int(match.group("timesteps")),
            })
        elif "Done. Final model saved" in line:
            done = True
        elif "already in progress" in line:
            error = line.rsplit("] ", 1)[-1] if "] " in line else line
        elif "aborting before starting training" in line or "Never got" in line:
            error = line.rsplit("] ", 1)[-1] if "] " in line else line

    return jsonify({
        "ok": True,
        "started": len(recent) > 1,
        "done": done,
        "error": error,
        "total_timesteps": total_timesteps,
        "episodes": episodes,
    })


def _eval_run_episode_breakdown(log_lines, starts, run_start_ms, window_sec=180):
    """Oct 26, 2026 (even later still again, research pass) - Zer0's own
    ask after seeing a bare "0%" with no way to tell WHY: tallies one
    past Evaluate run's own episodes by termination reason (arrived /
    limits_violation / timeout / lost_position_estimate), instead of
    just the single aggregate percentage _evaluation_status()/
    eval_history() already return. Reuses checkpoint_eval.log exactly
    the way _event_log_context() already reuses the skill/mission logs
    for the in-depth report feature: nearest-timestamp matching, not an
    exact guess, since nothing in mlflow records which log segment a
    given run's own episodes landed in.

    starts is a pre-scanned list of (line_index, parsed_timestamp) for
    every "starting eval_checkpoint.py --task <this task>" line in
    log_lines - computed once per request by the caller rather than
    re-scanning the whole file per run, since a request can ask for up
    to 20 runs at once.
    """
    if not starts:
        return {}
    try:
        target = datetime.fromtimestamp(run_start_ms / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return {}

    best_idx, best_delta = None, None
    for idx, ts in starts:
        delta = abs((ts - target).total_seconds())
        if delta > window_sec:
            continue
        if best_delta is None or delta < best_delta:
            best_idx, best_delta = idx, delta
    if best_idx is None:
        return {}

    end_idx = len(log_lines)
    for idx, _ in starts:
        if idx > best_idx:
            end_idx = idx
            break

    counts = {}
    for line in log_lines[best_idx:end_idx]:
        match = _EVAL_EPISODE_RE.search(line)
        if match:
            reason = match.group("reason")
            counts[reason] = counts.get(reason, 0) + 1
    return counts


@bp.route("/eval-history", methods=["GET"])
def eval_history():
    """Every past Evaluate run for ONE EVAL_TASKS entry, oldest first -
    not just the latest one _evaluation_status() reads. This is what
    answers "is it actually getting better": the Training Log's
    Evaluations tab plots this task's headline metric across however
    many times Evaluate has been clicked, not only the most recent
    number (Oct 26, 2026, even later - Zer0's own ask). Each run also
    carries an "episode_breakdown" (see _eval_run_episode_breakdown
    above) - Zer0's own follow-up ask once he actually saw a bare "0%"
    on screen and had no way to tell whether that meant every episode
    crashed, every episode timed out lost, or something else entirely."""
    task_key = request.args.get("task")
    if task_key not in EVAL_TASKS:
        return jsonify({"ok": False, "error": f"Unknown eval task: {task_key!r}", "runs": []})
    task = EVAL_TASKS[task_key]

    if not MLFLOW_DB.exists():
        return jsonify({"ok": True, "task_key": task_key, "eval_metric_label": task["eval_metric_label"], "runs": []})

    try:
        conn = sqlite3.connect(str(MLFLOW_DB), timeout=2.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT experiment_id FROM experiments WHERE name=?", (task["eval_experiment"],))
        exp_row = cur.fetchone()
        if exp_row is None:
            conn.close()
            return jsonify({"ok": True, "task_key": task_key, "eval_metric_label": task["eval_metric_label"], "runs": []})

        cur.execute(
            "SELECT run_uuid, start_time FROM runs WHERE experiment_id=? "
            "ORDER BY start_time DESC LIMIT 20",
            (exp_row["experiment_id"],),
        )
        run_rows = cur.fetchall()

        runs = []
        for run_row in run_rows:
            cur.execute("SELECT key, value FROM metrics WHERE run_uuid=?", (run_row["run_uuid"],))
            metrics = {row["key"]: row["value"] for row in cur.fetchall()}
            runs.append({
                "run_uuid": run_row["run_uuid"],
                "start_time": run_row["start_time"],
                "metric_value": metrics.get(task["eval_metric_key"]),
                "metrics": {k: v for k, v in metrics.items() if k.startswith("eval_")},
            })
        conn.close()
    except sqlite3.Error as exc:
        return jsonify({"ok": False, "error": f"couldn't read mlflow.db: {exc}", "runs": []})

    # One read of checkpoint_eval.log for every run this request is
    # about to return, rather than one read per run - this file is
    # shared by every Evaluate click ever made (any task, any button),
    # so it's scanned once for every "starting eval_checkpoint.py
    # --task <task_key>" line, and each run below just finds its own
    # nearest match in that pre-scanned list.
    try:
        log_lines = EVAL_LOG_FILE.read_text(errors="replace").splitlines() if EVAL_LOG_FILE.exists() else []
    except OSError:
        log_lines = []
    start_marker = f"starting eval_checkpoint.py --task {task_key}"
    starts = []
    for i, line in enumerate(log_lines):
        if start_marker not in line:
            continue
        date_match = _BASH_DATE_RE.search(line)
        if date_match is None:
            continue
        parsed = _parse_bash_date(date_match.group(1))
        if parsed is not None:
            starts.append((i, parsed))
    for run in runs:
        run["episode_breakdown"] = _eval_run_episode_breakdown(log_lines, starts, run["start_time"])

    runs.reverse()  # oldest first - a trend reads left-to-right chronologically
    return jsonify({"ok": True, "task_key": task_key, "eval_metric_label": task["eval_metric_label"], "runs": runs})


# ---- In-depth event report (Oct 26, 2026, even later still) ----------------
#
# Zer0's own ask: the Events timeline already shows a one-line reason
# ("waypoint_circuit - limits() failed - aborted for safety") - this
# answers "show me more" for one specific event, by pulling the real
# raw log lines surrounding it from whichever log file that event's
# script actually wrote to, rather than inventing a second summarised
# layer on top of the first. Genuinely generated from the logs on
# disk, not a canned explanation per failure reason string.
#
# Deliberately coarse about WHICH file: a skill name can appear in more
# than one log depending on how it was launched (Mission Control's
# flight-skills smoke test runs arm/takeoff/go_to/land through
# run_mission.sh into mission.log; the exact same skill names clicked
# individually from Skill Tests go through run_skill_test.sh into
# skill_test.log) and skill_attempts/mission_events don't record which
# script launched them - so rather than guess wrong, this searches
# every plausible file for the given key and keeps whichever match's
# own nearby timestamp lands closest to the event's real timestamp.
EVENT_LOG_DIR = Path.home() / "shadow_sim_runtime" / "logs"
MISSION_LOG_FILES = {
    "flight_smoke": ["mission.log"],
    "deliver_payload": ["deliver_payload.log"],
    "learned_flight": ["learned_flight.log"],
}
SKILL_LOG_FILES = ["skill_test.log", "mission.log", "skill_test_and_eval.log"]

# Matches the $(date)-produced timestamp every run_*.sh script prefixes
# its own log lines with, e.g. "Mon 26 Oct 04:13:21 GMT 2026" - the
# machine's own locale only ever produces GMT or BST (it's a UK clock,
# British Summer Time ended partway through this very session), so
# those are the only two abbreviations handled.
_BASH_DATE_RE = re.compile(
    r"\b((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
    r"\d{2}:\d{2}:\d{2} (?:GMT|BST) \d{4})\b"
)
_TZ_OFFSET_HOURS = {"GMT": 0, "BST": 1}


def _parse_bash_date(raw: str) -> datetime | None:
    parts = raw.split()  # ['Mon','26','Oct','04:13:21','GMT','2026']
    if len(parts) != 6:
        return None
    tz_abbr = parts[4]
    try:
        naive = datetime.strptime(f"{parts[0]} {parts[1]} {parts[2]} {parts[3]} {parts[5]}", "%a %d %b %H:%M:%S %Y")
    except ValueError:
        return None
    return naive.replace(tzinfo=timezone.utc) - timedelta(hours=_TZ_OFFSET_HOURS.get(tz_abbr, 0))


def _event_log_context(kind: str, key: str, timestamp_iso: str | None, window: int = 15) -> dict:
    try:
        target = datetime.fromisoformat(timestamp_iso) if timestamp_iso else None
    except ValueError:
        target = None
    if target is not None and target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)

    candidates = MISSION_LOG_FILES.get(key, []) if kind == "mission" else SKILL_LOG_FILES
    word_re = re.compile(r"(?<!\w)" + re.escape(key) + r"(?!\w)")

    best = None  # (abs_delta_seconds, filename, line_index, lines)
    for filename in candidates:
        path = EVENT_LOG_DIR / filename
        if not path.exists():
            continue
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue

        current_ts = None
        for i, line in enumerate(lines):
            date_match = _BASH_DATE_RE.search(line)
            if date_match:
                parsed = _parse_bash_date(date_match.group(1))
                if parsed is not None:
                    current_ts = parsed
            if not word_re.search(line):
                continue
            if target is None or current_ts is None:
                continue  # can't score how close this match is in time - skip it rather than guess
            delta = abs((current_ts - target).total_seconds())
            if best is None or delta < best[0]:
                best = (delta, filename, i, lines)

    if best is None:
        return {
            "ok": True,
            "found": False,
            "message": (
                f"No surrounding log context found for \"{key}\" near this event's own timestamp - "
                "either the matching log line has since rotated/been overwritten, or this ran before "
                "it could be matched to a timestamped line nearby."
            ),
        }

    delta, filename, idx, lines = best
    start, end = max(0, idx - window), min(len(lines), idx + window + 1)
    return {
        "ok": True,
        "found": True,
        "source_file": filename,
        "matched_line_index": idx,
        "seconds_from_event": round(delta, 1),
        "lines": lines[start:end],
        "highlight_index": idx - start,
    }


@bp.route("/event-log-context", methods=["GET"])
def event_log_context():
    """Backs the Training Log's in-depth report sub-page: given one
    Events-timeline entry's kind/key/timestamp (exactly as
    shadow.py's get_simulation_run_report() now returns them), finds
    and returns the real raw log lines around it. Read-only, never
    guesses an explanation beyond what the logs actually say."""
    kind = request.args.get("kind")
    key = request.args.get("key")
    timestamp = request.args.get("timestamp")
    if kind not in ("skill", "mission") or not key:
        return jsonify({"ok": False, "error": "kind (skill|mission) and key are required", "found": False})
    return jsonify(_event_log_context(kind, key, timestamp))


# Nov 8, 2026 - per-skill attempt history for the 3D Skill Tree room's
# "LAST ATTEMPTS" strip. Read from skill_test.log rather than the
# skill_attempts table on purpose: run_skill.py only writes that table
# when telemetry_bridge.py has a 'running' simulation_runs row open, so
# the DB misses attempts, while skill_test.log records every dashboard
# skill test with its pass/fail reason. Read-only, never 500s: a missing
# log just means empty history.
_SKILL_RUN_LINE_RE = re.compile(r"^\[run_skill_test\.sh\] (.+?): running '(\w+)'")
_SKILL_RESULT_LINE_RE = re.compile(r"^\[run_skill\] (\w+): (PASS|FAIL) \((.*)\) - streak")


@bp.route("/skill-history", methods=["GET"])
def skill_history():
    """{ok, skills: {skill: [{result: "P"|"F", reason, at}, ...]}} - each
    skill's last 10 results, oldest first, from skill_test.log."""
    history: dict[str, list[dict]] = {}
    try:
        lines = (EVENT_LOG_DIR / "skill_test.log").read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    when = None
    for line in lines:
        m = _SKILL_RUN_LINE_RE.match(line)
        if m:
            when = " ".join(m.group(1).split())
            continue
        m = _SKILL_RESULT_LINE_RE.match(line)
        if m:
            history.setdefault(m.group(1), []).append({
                "result": "P" if m.group(2) == "PASS" else "F",
                "reason": m.group(3),
                "at": when,
            })
    return jsonify({"ok": True, "source": "skill_test.log",
                    "skills": {k: v[-10:] for k, v in history.items()}})


# Nov 9, 2026 - LiDAR radar. lidar_bridge.py writes this summary at ~4 Hz
# (360 one-degree bins clockwise from the nose, nearest hit, 8 sectors).
LIDAR_SCAN_FILE = Path.home() / "shadow_sim_runtime" / "telemetry" / "scan.json"
LIDAR_STALE_S = 2.0


@bp.route("/lidar-scan", methods=["GET"])
def lidar_scan():
    """{ok, live, age_s, scan} - live is False when the file is missing
    or older than 2 s (bridge not running, or Gazebo has no lidar)."""
    try:
        scan = json.loads(LIDAR_SCAN_FILE.read_text())
    except (OSError, ValueError):
        return jsonify({"ok": True, "live": False, "age_s": None, "scan": None})
    age = max(0.0, datetime.now().timestamp() - float(scan.get("t", 0)))
    return jsonify({"ok": True, "live": age < LIDAR_STALE_S,
                    "age_s": round(age, 2), "scan": scan})


# Nov 9, 2026 - live SLAM map for the Missions room. map_exporter.py writes
# both files whenever slam_toolbox publishes /map (every ~2 s).
MAP_JSON_FILE = Path.home() / "shadow_sim_runtime" / "telemetry" / "map.json"
MAP_PNG_FILE = Path.home() / "shadow_sim_runtime" / "telemetry" / "map.png"


@bp.route("/map", methods=["GET"])
def slam_map():
    """{ok, live, age_s, map} - map is map.json (size, resolution, origin,
    mapped area, drone pose, trail); live is False past 5 s old."""
    try:
        data = json.loads(MAP_JSON_FILE.read_text())
    except (OSError, ValueError):
        return jsonify({"ok": True, "live": False, "age_s": None, "map": None})
    age = max(0.0, datetime.now().timestamp() - float(data.get("t", 0)))
    return jsonify({"ok": True, "live": age < 5.0, "age_s": round(age, 1), "map": data})


@bp.route("/map.png", methods=["GET"])
def slam_map_png():
    if not MAP_PNG_FILE.exists():
        return jsonify({"ok": False, "error": "no map yet"}), 404
    resp = send_file(str(MAP_PNG_FILE), mimetype="image/png")
    resp.headers["Cache-Control"] = "no-store"
    return resp


# Nov 9, 2026 - Sim Bay telemetry upgrade.
RUN_STATUS_FILE = Path.home() / "shadow_sim_runtime" / "state" / "run_status.json"


@bp.route("/run-status", methods=["GET"])
def run_status():
    """{ok, run} - run_skill.py's live status: skill, kind (skill/sequence),
    stages + stage_index for sequences, the skill's own sub-phase, state
    (checking/running/passed/failed) and reason. A 'running' status that
    stopped updating (run killed) comes back as state 'stopped'."""
    try:
        run = json.loads(RUN_STATUS_FILE.read_text())
    except (OSError, ValueError):
        return jsonify({"ok": True, "run": None})
    age = datetime.now().timestamp() - float(run.get("t", 0))
    run["age_s"] = round(age, 1)
    if run.get("state") in ("checking", "running") and age > 5.0:
        run["state"] = "stopped"
    return jsonify({"ok": True, "run": run})


WORLDS_DIR = Path.home() / "ardu_ws" / "src" / "ardupilot_gazebo" / "worlds"
WORLD_LIVE_FILE = Path.home() / "shadow_sim_runtime" / "telemetry" / "world_live.json"
SHADOW_PKG = Path.home() / "shadow_ws" / "src" / "shadow_drone"


def _grep_float(path, pattern):
    try:
        m = re.findall(pattern, path.read_text())
    except OSError:
        return None
    return float(m[-1]) if m else None


def _world_static(world):
    """Everything about the world that comes from files, not the live sim:
    physics from the SDF, safety limits, the altitudes the skills fly at,
    and ArduPilot speed/avoidance settings from shadow_sitl.parm."""
    import xml.etree.ElementTree as ET
    out = {"world": world}
    try:
        w = ET.parse(WORLDS_DIR / f"{world}.sdf").getroot().find("world")
    except (OSError, ET.ParseError):
        w = None
    if w is not None:
        g = (w.findtext("gravity") or "0 0 -9.8").split()
        out["gravity"] = round(abs(float(g[2])), 2)
        ph = w.find("physics")
        out["step_ms"] = round(float(ph.findtext("max_step_size", "0.001")) * 1000, 2) if ph is not None else None
        out["target_rtf"] = float(ph.findtext("real_time_factor", "1")) if ph is not None else 1.0
        wind = w.find("wind")
        if wind is not None and wind.findtext("linear_velocity"):
            vx, vy, vz = (float(v) for v in wind.findtext("linear_velocity").split())
            out["wind_sdf"] = {"x": vx, "y": vy, "z": vz}
        else:
            out["wind_sdf"] = None
        names = [m.get("name", "") for m in w.findall("model")]
        out["payloads"] = sum(1 for n in names if n.startswith("payload_"))
        out["obstacles"] = sum(1 for n in names if n.startswith("lidar_"))
    limits = SHADOW_PKG / "shadow" / "limits.py"
    out["geofence_m"] = _grep_float(limits, r"'geofence_m':\s*([\d.]+)")
    out["max_alt_m"] = _grep_float(limits, r"'max_altitude_m':\s*([\d.]+)")
    sk = SHADOW_PKG / "shadow" / "skills"
    out["path_alt_m"] = _grep_float(sk / "follow_path.py", r"(?m)^PATH_ALTITUDE_M\s*=\s*([\d.]+)")
    out["payload_alt_m"] = _grep_float(sk / "go_to.py", r"(?m)^PAYLOAD_HOVER_ALTITUDE_M\s*=\s*([\d.]+)")
    out["approach_alt_m"] = _grep_float(sk / "approach_target.py", r"(?m)^HOVER_ALT_M\s*=\s*([\d.]+)")
    out["follow_alt_m"] = _grep_float(sk / "follow_target.py", r"(?m)^FOLLOW_ALT_M\s*=\s*([\d.]+)")
    parm = SHADOW_PKG / "config" / "shadow_sitl.parm"
    out["wp_spd"] = _grep_float(parm, r"(?m)^WP_SPD\s+([\d.]+)")
    out["rtl_alt_m"] = _grep_float(parm, r"(?m)^RTL_ALT_M\s+([\d.]+)")
    oa = _grep_float(parm, r"(?m)^OA_TYPE\s+([\d.]+)")
    av = _grep_float(parm, r"(?m)^AVOID_ENABLE\s+([\d.]+)")
    out["avoidance"] = "BendyRuler" if oa else ("proximity brake" if av and int(av) & 2 else "off")
    return out


@bp.route("/world", methods=["GET"])
def world_info():
    """{ok, live, world} - static world/config facts, merged with the live
    Gazebo state (real-time factor, sim time, wind) from world_monitor.py
    when the sim is running. path_alt_m fixes the old hard-coded 1.1 m."""
    world = request.args.get("world", "shadow_runway")
    data = _world_static(world)
    live = False
    try:
        lv = json.loads(WORLD_LIVE_FILE.read_text())
        if datetime.now().timestamp() - float(lv.get("t", 0)) < 3.0:
            live = True
            data.update({k: lv.get(k) for k in ("real_time_factor", "sim_time", "paused")})
            if lv.get("wind") is not None:
                data["wind_live"] = lv["wind"]
    except (OSError, ValueError):
        pass
    return jsonify({"ok": True, "live": live, "world": data})


@bp.route("/abort-skill", methods=["POST"])
def abort_skill():
    """Command Dock ABORT. Stops the running skill test / mission sequence:
    SIGTERM to run_skill_test.sh / run_mission.sh and run_skill.py (and
    move_target.py, which puts its payload back on SIGTERM). The run lock
    frees itself because _lock_holder_pid() ignores dead PIDs. ArduPilot is
    left in whatever mode it was in: in GUIDED Shadow holds the last
    position target, so it hovers where it was. Land or RTL from the dock."""
    killed = []
    for pattern in ("run_skill_test.sh", "run_mission.sh", "run_skill.py", "move_target.py"):
        r = subprocess.run(["pkill", "-15", "-f", pattern], capture_output=True)
        if r.returncode == 0:
            killed.append(pattern)
    return jsonify({"ok": True, "killed": killed})


# Nov 24, 2026 - DISARM and RESET (Sim Bay system rail). The work is done
# by shadow_ws/scripts/reset_drone.sh -> reset_drone.py (see its header).
# DISARM: stop the running skill, force-disarm (works mid-air: it is the
# emergency stop). RESET: DISARM, fold the arm, put Shadow back on the
# spawn point, reboot ArduPilot inside SITL so its position estimate
# starts fresh, wait for MAVROS. About 20 s instead of a full sim restart.
RESET_STATUS_FILE = Path.home() / "shadow_sim_runtime" / "state" / "reset_status.json"


@bp.route("/disarm", methods=["POST"])
def disarm_drone():
    """Never refused: an emergency stop has to work even while a mission,
    a trial or an autotune is flying."""
    return jsonify(_run_detached("reset_drone.sh", ["--disarm-only"]))


@bp.route("/reset", methods=["POST"])
def reset_drone():
    """Refused while RL training or autotune runs: both drive Shadow
    themselves and would fight a respawn. Skill tests and missions are
    stopped by the reset itself, like ABORT."""
    result = _run_detached("reset_drone.sh", [], lock=["training", "autotune"])
    # Nov 24, 2026: record every press, so "nothing happened" can be told apart
    # from "the button never reached the server".
    try:
        with open(Path.home() / "shadow_sim_runtime" / "logs" / "reset_drone.log", "a") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] RESET button pressed -> {result}\n")
    except OSError:
        pass
    return jsonify(result)


@bp.route("/reset-status", methods=["GET"])
def reset_status():
    """{ok, status} - the last DISARM/RESET's progress (mode, state:
    running|ready|failed, step, detail, started, t). status is null if
    neither has run yet."""
    try:
        data = json.loads(RESET_STATUS_FILE.read_text())
    except (OSError, ValueError):
        data = None
    return jsonify({"ok": True, "status": data})


# Nov 9, 2026 - attribute engine. Trials (shadow/skills/trials.py) write
# measurements + scores + a tuning snapshot to the R&D database's
# attribute_trials table (linked to simulation_runs); scoring rules live in
# shadow_drone/config/attributes.json.
ATTR_CONFIG_FILE = SHADOW_PKG / "config" / "attributes.json"


@bp.route("/attribute-scores", methods=["GET"])
def attribute_scores():
    """{ok, config, latest, history} - latest: {metric_key: {value, score,
    attribute, label, trial, t}} (newest measurement of each metric);
    history: the last 30 trial runs (t, trial, scores, params, loadout)
    so the Attributes room can show what changed between runs."""
    try:
        config = json.loads(ATTR_CONFIG_FILE.read_text())
    except (OSError, ValueError):
        config = {"attributes": {}}
    latest, history = {}, []
    try:
        conn = sqlite3.connect(f"file:{RND_DB_PATH}?mode=ro", uri=True, timeout=2.0)
        rows = conn.execute(
            "SELECT t, trial, metrics, scores, params, loadout, simulation_run_id FROM attribute_trials "
            "ORDER BY id DESC LIMIT 200").fetchall()
        conn.close()
    except sqlite3.Error:
        rows = []
    for t, trial, metrics, scores, params, loadout, run_id in rows:
        try:
            scored = json.loads(scores)
        except ValueError:
            continue
        for key, v in scored.items():
            if key not in latest:
                latest[key] = dict(v, trial=trial, t=t)
        if len(history) < 30:
            history.append({"t": t, "trial": trial, "simulation_run_id": run_id,
                            "metrics": json.loads(metrics), "scores": scored,
                            "params": json.loads(params), "loadout": json.loads(loadout)})
    return jsonify({"ok": True, "config": config, "latest": latest, "history": history,
                    "snapshots": _attribute_snapshots()})


# Nov 24, 2026 - progress tracking (FIFA-career-style +N / -N). Trials that
# run within SNAPSHOT_GAP_S of each other count as one session (a Trial
# Suite is 12 trials a few seconds apart). After each session we keep the
# newest raw measurement of every metric as it stood then. The dashboard
# scores each snapshot with the CURRENT attributes.json, so a +3 means the
# drone flew better, never that the scoring bands were edited.
SNAPSHOT_GAP_S = 180
SNAPSHOT_KEEP = 12


def _attribute_snapshots():
    try:
        conn = sqlite3.connect(f"file:{RND_DB_PATH}?mode=ro", uri=True, timeout=2.0)
        rows = conn.execute("SELECT t, trial, metrics FROM attribute_trials ORDER BY t ASC").fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    snaps, state, trials, last_t = [], {}, [], None
    for t, trial, metrics in rows:
        if last_t is not None and t - last_t > SNAPSHOT_GAP_S and trials:
            snaps.append({"t": last_t, "trials": trials, "values": dict(state)})
            trials = []
        try:
            for key, value in json.loads(metrics).items():
                if value is not None:
                    state[key] = value
        except (ValueError, AttributeError):
            continue
        trials.append(trial)
        last_t = t
    if trials:
        snaps.append({"t": last_t, "trials": trials, "values": dict(state)})
    return snaps[-SNAPSHOT_KEEP:]


# ---- ML Lab (Nov 28, 2026) --------------------------------------------------
#
# Two learning tracks, each a fixed list of jobs run by
# shadow_ws/scripts/run_ml_job.sh (never a command from the request):
#   PERCEPTION  record frames (auto-labelled) -> train YOLO -> evaluate vs
#               the colour threshold -> switch the live detector HSV/YOLO
#   MIND        build stats from the flight logs -> train the Mind
#               (Q-learning in the abstract mission sim) -> evaluate vs the
#               scripted mission -> fly mind_mission (a skill test)
# /ml/status returns only what the jobs actually wrote; anything not
# measured yet is null, never a placeholder.
ML_ROOT = Path.home() / "shadow_ws" / "ml"
ML_JOBS = ("record", "train_yolo", "eval_yolo", "build_stats", "train_mind", "eval_mind", "train_inspect", "bench")
DETECTOR_MODE_FILE = Path.home() / "shadow_sim_runtime" / "state" / "detector_mode"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _ml_job_running(job: str) -> bool:
    try:
        pid = int((LOCK_DIR / f"ml_{job}.lock").read_text().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


_MIND_PHASES = ("FIND", "LOCATED", "OVER", "HOLDING")
_MIND_ACTIONS = ("SEARCH", "APPROACH", "PICKUP", "DELIVER", "HOME")
_MIND_VALID = {"FIND": (0, 4), "LOCATED": (1, 0, 4), "OVER": (2, 1, 4), "HOLDING": (3, 4)}


def _mind_rules(q_path: Path):
    """What the trained Mind does at each tenth of battery, in three situations
    (same state encoding as shadow/mind/policy.py: phase x 10 battery x 3
    delivered x 3 fails)."""
    try:
        q = json.loads(q_path.read_text())["q"]
    except (OSError, ValueError, KeyError):
        return None
    if len(q) != 360:
        return None

    def act(phase, b, d, f=0):
        row = q[((_MIND_PHASES.index(phase) * 10 + b) * 3 + d) * 3 + f]
        return _MIND_ACTIONS[max(_MIND_VALID[phase], key=lambda i: row[i])]
    return {"start_first": [act("FIND", b, 0) for b in range(10)],
            "start_another": [act("FIND", b, 1) for b in range(10)],
            "holding": [act("HOLDING", b, 0) for b in range(10)],
            "grab_failed_twice": [act("OVER", b, 0, 2) for b in range(10)]}


def _job_rules(job, q_path):
    """What a trained job Mind does at each tenth of battery, for each number
    of targets done so far (same encoding as shadow/mind/jobs.py: phase x 10
    battery x 4 done x 3 fails)."""
    try:
        d = json.loads(q_path.read_text())
        q = d["q"]
    except (OSError, ValueError, KeyError):
        return None
    acts, phases = list((job.get("actions") or {}).keys()), job.get("phases") or []
    if d.get("actions") != acts or d.get("phases") != phases or len(q) != len(phases) * 120:
        return None
    n = max(1, int(d.get("n_targets") or 1))

    def best(phase, b, done, f=0):
        row = q[((phases.index(phase) * 10 + b) * 4 + min(3, done)) * 3 + f]
        va = [i for i, a in enumerate(acts) if phase in job["actions"][a].get("from", [])]
        return acts[max(va, key=lambda i: row[i])]
    rows = [{"label": f"looking, {k} of {n} done", "acts": [best(phases[0], b, k) for b in range(10)]}
            for k in range(0, min(n, 3) + 1)]
    if len(phases) > 1:
        rows.append({"label": f"found one, {0} done", "acts": [best(phases[1], b, 0) for b in range(10)]})
        rows.append({"label": "found one, failed twice", "acts": [best(phases[1], b, 0, 2) for b in range(10)]})
    return rows


def _jobs_status():
    """Nov 29, 2026: every job file (~/shadow_ws/ml/jobs/*.json) and how far
    its Mind has got: trained? tested? flown? Delivery keeps its old files
    in ml/mind/; other jobs live in ml/mind/jobs/<name>/."""
    out = []
    cfg = _read_json(WORLD_CONFIG_FILE) or _DEFAULT_WORLD
    for f in sorted((ML_ROOT / "jobs").glob("*.json")):
        j = _read_json(f) or {}
        name = j.get("name") or f.stem
        d = ML_ROOT / "mind" if name == "delivery" else ML_ROOT / "mind" / "jobs" / name
        exp = []
        try:
            exp = [json.loads(ln) for ln in (d / "experience.jsonl").read_text().splitlines() if ln.strip()]
        except (OSError, ValueError):
            pass
        role = j.get("target_role")
        tg = [{"type": p["type"], "count": p.get("count", 0)} for p in cfg.get("payloads", [])
              if role and p.get("role") == role and p.get("count", 0) > 0]
        tr = _read_json(d / "train.json") or {}
        # Nov 29 (later): per-move summary of this job's real moves, before any training
        moves = {}
        for e in exp:
            a = moves.setdefault(e.get("action"), {"n": 0, "ok": 0, "secs": [], "script": 0, "nothing_left": 0})
            # same rule as train_job.py: a search that covered everything and
            # found nothing left is the all-done case, not a search failure
            if e.get("action") == "SEARCH" and not e.get("ok") and "searched the whole area" in (e.get("reason") or ""):
                a["nothing_left"] += 1
                continue
            a["n"] += 1
            a["ok"] += bool(e.get("ok"))
            a["script"] += bool(e.get("scripted"))
            if e.get("duration_s"):
                a["secs"].append(e["duration_s"])
        for a in moves.values():
            a["mean_s"] = round(sum(a["secs"]) / len(a["secs"]), 1) if a["secs"] else None
            del a["secs"]
        flights = len({e.get("flight") for e in exp if e.get("flight")}) + \
            sum(1 for e in exp if not e.get("flight") and e.get("action") == "HOME")
        out.append({"name": name, "title": j.get("title", name.title()), "summary": j.get("summary"),
                    "skill": j.get("skill"), "script": j.get("script"), "trainer": j.get("trainer"),
                    "target_role": role, "moves": moves, "flights": flights,
                    "phases": j.get("phases"), "rules": _job_rules(j, d / "q_table.json") if name != "delivery" else None,
                    "curve": (tr.get("curve") or [])[-40:], "episodes": tr.get("episodes"),
                    "targets": tg, "actions": list(j.get("actions") or []),   # dict (trainable job) or list (delivery)
                    "policy_ready": (d / "q_table.json").exists(),
                    "trained": tr.get("trained"), "trained_for": tr.get("n_targets"),
                    "eval": (_read_json(d / "eval.json") or {}).get("results"),
                    "stats": (_read_json(d / "stats.json") or {}).get("actions") if name != "delivery" else None,
                    "experience_samples": len(exp),
                    "real_done": sum(1 for e in exp if e.get("ok") and e.get("action") in ("INSPECT", "DELIVER"))})
    return out


@bp.route("/ml/status", methods=["GET"])
def ml_status():
    p, m = ML_ROOT / "perception", ML_ROOT / "mind"
    train = _read_json(m / "train.json")
    if train and train.get("curve"):
        train["curve"] = train["curve"][-40:]
    exp_n = 0
    try:
        exp_n = sum(1 for ln in (m / "experience.jsonl").read_text().splitlines() if ln.strip())
    except OSError:
        pass
    try:
        mode = DETECTOR_MODE_FILE.read_text().strip() or "hsv"
    except OSError:
        mode = "hsv"
    # Nov 28 (redesign): YOLO retrain history and the Mind's learned battery rules.
    yolo_hist = []
    try:
        for ln in (p / "metrics_history.jsonl").read_text().splitlines()[-8:]:
            yolo_hist.append(json.loads(ln))
    except (OSError, ValueError):
        pass
    return jsonify({
        "ok": True,
        "yolo_history": yolo_hist,
        "mind_rules": _mind_rules(m / "q_table.json"),
        "running": {j: _ml_job_running(j) for j in ML_JOBS},
        "perception": {
            "dataset": _read_json(p / "dataset" / "stats.json"),
            "metrics": _read_json(p / "metrics.json"),
            "eval": _read_json(p / "eval.json"),
            "model_ready": (p / "models" / "shadow_yolo.onnx").exists(),
            "detector_mode": mode if mode in ("hsv", "yolo") else "hsv",
        },
        "mind": {
            "stats": _read_json(m / "stats.json"),
            "train": train,
            "eval": _read_json(m / "eval.json"),
            "policy_ready": (m / "q_table.json").exists(),
            "experience_samples": exp_n,
        },
        "jobs": _jobs_status(),
        "roles": {p["type"]: p.get("role") for p in (_read_json(WORLD_CONFIG_FILE) or _DEFAULT_WORLD).get("payloads", [])},
        "long_term": {c: len(v.get("objects") or []) for c, v in ((_read_json(LONG_TERM_FILE) or {}).get("classes") or {}).items()},
        "battery_infinite": (Path.home() / "shadow_sim_runtime" / "state" / "battery_infinite").exists(),
    })


@bp.route("/ml/run", methods=["POST"])
def ml_run():
    job = (request.get_json(silent=True) or {}).get("job")
    if job not in ML_JOBS:
        return jsonify({"ok": False, "error": f"unknown ML job {job!r}"})
    if _ml_job_running(job):
        return jsonify({"ok": False, "error": f"{job} is already running"})
    return jsonify(_run_detached("run_ml_job.sh", [job]))


@bp.route("/ml/stop-record", methods=["POST"])
def ml_stop_record():
    subprocess.run(["pkill", "-f", "dataset_recorder.py"], check=False)
    return jsonify({"ok": True})


BENCH_FILE = Path.home() / "shadow_sim_runtime" / "state" / "bench.json"


@bp.route("/bench/config", methods=["GET"])
def bench_config():
    """Nov 29: the Pi camera bench (Experiments > LIVE BENCH)."""
    cfg = _read_json(BENCH_FILE) or {}
    return jsonify({"ok": True, "pi_url": cfg.get("pi_url"), "running": _ml_job_running("bench")})


@bp.route("/bench/start", methods=["POST"])
def bench_start():
    """Save the Pi's address and start scripts/bench_vision.py (serves :5003).
    A new address restarts it, since the reader only connects once."""
    url = str((request.get_json(silent=True) or {}).get("pi_url") or "").strip().rstrip("/")
    if url and not url.startswith("http"):
        url = "http://" + url
    if url and not re.fullmatch(r"http://[A-Za-z0-9.\-]+(:\d{2,5})?", url):
        return jsonify({"ok": False, "error": "address should look like 192.168.1.50:8090"})
    if url and ":" not in url[7:]:
        url += ":8090"
    old = (_read_json(BENCH_FILE) or {}).get("pi_url")
    if url:
        BENCH_FILE.parent.mkdir(parents=True, exist_ok=True)
        BENCH_FILE.write_text(json.dumps({"pi_url": url}))
    if _ml_job_running("bench"):
        if url and url != old:
            subprocess.run(["pkill", "-f", "bench_vision.py"], check=False)
            _time.sleep(1.0)
        else:
            return jsonify({"ok": True, "pi_url": url or old, "already": True})
    r = _run_detached("run_ml_job.sh", ["bench"])
    r["pi_url"] = url or old
    return jsonify(r)


@bp.route("/bench/stop", methods=["POST"])
def bench_stop():
    subprocess.run(["pkill", "-f", "bench_vision.py"], check=False)
    return jsonify({"ok": True})


@bp.route("/ml/detector", methods=["POST"])
def ml_detector():
    mode = (request.get_json(silent=True) or {}).get("mode")
    if mode not in ("hsv", "yolo"):
        return jsonify({"ok": False, "error": "mode must be hsv or yolo"})
    if mode == "yolo" and not (ML_ROOT / "perception" / "models" / "shadow_yolo.onnx").exists():
        return jsonify({"ok": False, "error": "no trained YOLO model yet - TRAIN YOLO first"})
    DETECTOR_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    DETECTOR_MODE_FILE.write_text(mode)
    return jsonify({"ok": True, "mode": mode})


@bp.route("/ml/log", methods=["GET"])
def ml_log():
    job = request.args.get("job", "")
    if job not in ML_JOBS:
        return jsonify({"ok": False, "error": "unknown job", "lines": []})
    path = LOCK_DIR / f"ml_{job}.log"
    try:
        lines = path.read_text(errors="replace").splitlines()[-60:]
    except OSError:
        lines = []
    # strip progress-bar noise from ultralytics
    lines = [ln for ln in lines if ln.strip() and "\r" not in ln and "━" not in ln][-30:]
    return jsonify({"ok": True, "lines": lines, "running": _ml_job_running(job)})


# ---- Flight Log + Mission replay (Nov 28, 2026) ------------------------------
#
# Every skill run in skill_test.log becomes a "simulated flight": when it
# started and ended, PASS/FAIL and why, its stages (or, for mind_mission, the
# Mind's moves), battery points (experience.jsonl, mind runs only), and its
# messages. ArduPilot telemetry (altitude, attitude, yaw rate, vibration,
# motors, the x/y track for the replay) comes from the matching .BIN log,
# turned into JSON by scripts/bin_extract.py with the system python (the
# frozen app has no pymavlink). The first look at a run starts that
# extraction and answers "processing"; the page asks again a few seconds later.
# Real flights: .BIN files dropped in ~/zeroGravity-rnd/flights/real/.
import threading
import time as _time

SIM_BIN_DIR = Path.home() / "ardu_ws" / "src" / "ardupilot" / "logs"
REAL_BIN_DIR = Path.home() / "zeroGravity-rnd" / "flights" / "real"
TELEM_CACHE = Path.home() / "shadow_sim_runtime" / "telemetry" / "bin_cache"
EXPERIENCE_FILE = Path.home() / "shadow_ws" / "ml" / "mind" / "experience.jsonl"
_RUN_START_RE = re.compile(r"^\[run_skill_test\.sh\] (.+?): running '(\w+)' \((.*)\)")
_RUN_END_RE = re.compile(r"^\[run_skill_test\.sh\] (.+?): '(\w+)' (passed|FAILED)")
_ROS_RE = re.compile(r"^\[(INFO|WARN|ERROR)\] \[(\d{9,}\.\d+)\] \[[^\]]+\]: (.*)$")
_STAGE_RE = re.compile(r"^(\w+): stage \d+/\d+ (.+?)\s*$")
_DONE_RE = re.compile(r"^(\w+): (.+?) done \(([\d.]+) s\)$")
_CHAIN_RE = re.compile(r"^mind_mission: -> (.+)$")
_runs_cache = {"key": None, "runs": []}
_extracting = set()
_extract_lock = threading.Lock()


def _parse_wall(s: str):
    parts = s.split()
    try:
        if len(parts) == 6:      # Sat 28 Nov 21:27:58 GMT 2026 (zone is the local one)
            return _time.mktime(_time.strptime(" ".join(parts[:4] + parts[5:]), "%a %d %b %H:%M:%S %Y"))
    except ValueError:
        pass
    return None


def _stage_kind(label: str) -> str:
    l = label.lower()
    for key, kind in (("search", "SEARCH"), ("approach", "APPROACH"), ("deploy", "PICKUP"), ("claw", "PICKUP"),
                      ("grab", "PICKUP"), ("fly to pad", "DELIVER"), ("release", "DELIVER"), ("drop", "DELIVER"),
                      ("fold", "DELIVER"), ("rtl", "HOME"), ("home", "HOME"), ("takeoff", "TAKEOFF"),
                      ("arm", "ARM"), ("tour", "TOUR")):
        if key in l:
            return kind
    return "OTHER"


def _parse_runs():
    path = EVENT_LOG_DIR / "skill_test.log"
    try:
        st = path.stat()
    except OSError:
        return []
    key = (st.st_mtime, st.st_size)
    if _runs_cache["key"] == key:
        return _runs_cache["runs"]
    runs, cur = [], None
    for line in path.read_text(errors="replace").splitlines():
        m = _RUN_START_RE.match(line)
        if m:
            if cur:
                runs.append(cur)
            t0 = _parse_wall(m.group(1))
            cur = {"skill": m.group(2), "args": m.group(3), "start": t0, "end": t0, "result": None,
                   "reason": None, "stages": [], "msgs": [], "last_ros": None}
            continue
        if cur is None:
            continue
        m = _ROS_RE.match(line)
        if m:
            lvl, ts, text = m.group(1), float(m.group(2)), m.group(3)
            cur["last_ros"] = ts
            if len(cur["msgs"]) < 600:
                cur["msgs"].append([ts, lvl, text[:240]])
            sm = _STAGE_RE.match(text)
            if sm and sm.group(1) == cur["skill"]:
                cur["stages"].append({"label": sm.group(2), "t0": ts, "t1": None, "ok": None})
            cm = _CHAIN_RE.match(text)
            if cm:
                cur["stages"].append({"label": cm.group(1), "t0": ts, "t1": None, "ok": None})
            dm = _DONE_RE.match(text)
            if dm and dm.group(1) == cur["skill"] and cur["stages"]:
                for stg in reversed(cur["stages"]):
                    if stg["label"] == dm.group(2) and stg["t1"] is None:
                        stg["t1"], stg["ok"] = ts, True
                        break
            continue
        m = _SKILL_RESULT_LINE_RE.match(line)
        if m and m.group(1) == cur["skill"]:
            cur["result"] = m.group(2)
            cur["reason"] = m.group(3)
            continue
        m = _RUN_END_RE.match(line)
        if m and m.group(2) == cur["skill"]:
            t1 = _parse_wall(m.group(1))
            cur["end"] = t1 or cur["last_ros"] or cur["start"]
            if cur["result"] is None:
                cur["result"] = "PASS" if m.group(3) == "passed" else "FAIL"
            runs.append(cur)
            cur = None
    if cur:
        cur["end"] = cur["last_ros"] or cur["start"]
        cur["result"] = cur["result"] or "RUNNING"
        runs.append(cur)
    for r in runs:
        r["id"] = f"sim-{int(r['start'] or 0)}-{r['skill']}"
        if r["stages"] and r["stages"][-1]["t1"] is None:
            r["stages"][-1]["t1"] = r["last_ros"] or r["end"]
            r["stages"][-1]["ok"] = r["result"] == "PASS"
        r["duration"] = round((r["end"] or 0) - (r["start"] or 0), 1)
        txt = " ".join(x[2] for x in r["msgs"])
        dm = re.search(r"Delivered (\d+) payload", txt)
        r["delivered"] = int(dm.group(1)) if dm else txt.count("release_payload: DROP")
        r["retries"] = len(re.findall(r"ALIGN - MISS", txt))
    _runs_cache.update(key=key, runs=runs)
    return runs


def _bin_index(directory: Path, name: str):
    """Cached index of a log folder; refreshed in the background when stale."""
    out = TELEM_CACHE / f"{name}_index.json"
    try:
        idx = json.loads(out.read_text())
    except (OSError, ValueError):
        idx = {}
    try:
        newest = max((p.stat().st_mtime for p in directory.glob("*.BIN")), default=0)
    except OSError:
        newest = 0
    stale = (not out.exists()) or newest > out.stat().st_mtime \
        or any(("segments" not in e or "marks" not in e) and "error" not in e for e in idx.values())
    if stale:
        _spawn_extract(["index", str(directory), str(out)], f"index-{name}")
    return idx


def _spawn_extract(args, tag):
    with _extract_lock:
        if tag in _extracting:
            return
        _extracting.add(tag)

    def run():
        try:
            subprocess.run(["bash", str(SCRIPTS_DIR / "run_bin_extract.sh"), *args],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        except Exception:
            pass
        finally:
            with _extract_lock:
                _extracting.discard(tag)
    threading.Thread(target=run, daemon=True).start()


def _log_for(idx: dict, t0: float, t1: float):
    best, overlap = None, 0.0
    for name, e in idx.items():
        if not e.get("start"):
            continue
        ov = min(t1, e["end"]) - max(t0, e["start"])
        if ov > overlap:
            best, overlap = name, ov
    return best


def _arm_window(run):
    """(real arm time, real end time) of a run, or None if it never armed."""
    arm = next((st for st in run["stages"] if st["label"] == "arm" and st.get("ok")), None)
    if arm is None and run["skill"] != "mind_mission":
        return None
    a = (arm or {}).get("t1") or run["start"]
    e = max(run["end"] or 0, run["last_ros"] or 0)
    return (a, e) if e - a > 10 else None


_match_cache = {"key": None, "map": {}}


def _match_runs(runs, idx):
    """Pair each run with one arm..disarm segment of one BIN log.

    The log's GPS clock is SITL's simulated clock: up to minutes off the PC
    clock and running ~20% slow on this PC (logs 150-159, Nov 28). So pairing
    uses things that are reliable instead:
      - order: runs and logs both only move forward in time (an alignment,
        like lining up two lists, so one bad clock can't pull a run into the
        wrong log),
      - duration: sim seconds / real seconds must be 0.65-1.05,
      - the log file's own modified time (PC clock): a run can't end after
        the log was last written.
    A run inside a longer armed segment (manual flying before/after) is left
    unmatched rather than guessed."""
    key = (len(runs), runs[-1]["id"] if runs else None,
           tuple(sorted((n, e.get("mtime")) for n, e in idx.items())))
    if _match_cache["key"] == key:
        return _match_cache["map"]
    segs = []
    for n, e in sorted(idx.items()):
        if e.get("offset") is None:
            continue
        for a_s, d_s in e.get("segments") or []:
            segs.append((n, a_s, d_s, e["offset"] + a_s, e.get("mtime") or 0))
    rs = []
    for r in sorted(runs, key=lambda r: r["start"] or 0):
        w = _arm_window(r)
        if w:
            rs.append((r, w))

    def score(i, j):
        (r, (a, e)), (n, a_s, d_s, est, mt) = rs[i], segs[j]
        ratio = (d_s - a_s) / (e - a)
        if not (0.65 <= ratio <= 1.05) or e > mt + 90 or abs(est - a) > 1800:
            return None
        return 1.0 + 0.5 * (1 - abs(ratio - 0.82) / 0.25) - abs(est - a) / 7200
    R, S = len(rs), len(segs)
    best = [[0.0] * (S + 1) for _ in range(R + 1)]
    for i in range(R - 1, -1, -1):
        for j in range(S - 1, -1, -1):
            v = max(best[i + 1][j], best[i][j + 1])
            sc = score(i, j)
            if sc is not None:
                v = max(v, sc + best[i + 1][j + 1])
            best[i][j] = v
    out, i, j = {}, 0, 0
    anchors = {}    # segment index -> (real arm time, real s per log s)
    while i < R and j < S:
        sc = score(i, j)
        if sc is not None and abs(best[i][j] - (sc + best[i + 1][j + 1])) < 1e-9:
            (r, (a, e)), (n, a_s, d_s, _, _) = rs[i], segs[j]
            out[r["id"]] = {"log": n, "arm_s": a_s, "disarm_s": d_s, "arm_real": a,
                            "end_real": e, "speed": round((d_s - a_s) / (e - a), 3)}
            anchors[j] = (a, (e - a) / (d_s - a_s))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    _match_contained(runs, segs, anchors, out)
    _match_marks(runs, idx, out)
    _match_cache.update(key=key, map=out)
    return out


def _match_marks(runs, idx, out):
    """Nov 29: exact matching from run_skill.py's clock marks (PC time written
    into the ArduPilot log every 5 s). Overrides every guess above for runs
    flown since then. Log time is mapped to PC time piece by piece between
    marks, so a Gazebo pause or a slow patch can't throw it off."""
    logs = [(n, sorted(e["marks"])) for n, e in idx.items() if e.get("marks")]
    if not logs:
        return
    for r in runs:
        if not r.get("start"):
            continue
        t0, t1 = r["start"], max(r.get("end") or 0, r.get("last_ros") or 0, r["start"])
        for n, mk in logs:
            inside = [m for m in mk if t0 - 10 <= m[1] <= t1 + 10]
            if inside:
                out[r["id"]] = {"log": n, "marks": mk, "window": [t0 - 3, t1 + 3], "exact": True,
                                "n_marks": len(inside)}
                break


def _mark_conv(mk, s_):
    """Log time -> PC time by straight lines between neighbouring marks
    (extended 15 s past the first/last mark at the nearest slope)."""
    if len(mk) == 1:
        return mk[0][1] + (s_ - mk[0][0]) * 1.25 if abs(s_ - mk[0][0]) <= 15 else None
    if s_ < mk[0][0] - 15 or s_ > mk[-1][0] + 15:
        return None
    for i in range(1, len(mk)):
        if s_ <= mk[i][0] or i == len(mk) - 1:
            (s0, w0), (s1, w1) = mk[i - 1], mk[i]
            k = (w1 - w0) / (s1 - s0) if s1 > s0 else 1.25
            return w0 + (s_ - s0) * k
    return None


def _match_contained(runs, segs, anchors, out):
    """Nov 29: give EVERY run its flight data, not only the ones that arm and
    land by themselves. A single skill (go_to, search, hover...) usually runs
    inside an armed stretch started by another run, so it has no arm..disarm
    of its own. Here each remaining log segment is pinned to a real arming
    moment (an 'arm' skill that passed, or a run's own arm stage, lined up in
    order like the runs above), stretched at the sim speed measured on the
    matched runs, and any run that sits inside a segment's real time span
    reads that part of it."""
    events = []
    for r in runs:
        if r["skill"] == "arm" and r.get("result") == "PASS" and r.get("end"):
            events.append(r["end"])
        for st in r["stages"]:
            if st["label"] == "arm" and st.get("ok") and st.get("t1"):
                events.append(st["t1"])
    events = sorted(set(round(t, 1) for t in events))
    used = [a for a, _ in anchors.values()]
    events = [t for t in events if all(abs(t - u) > 5 for u in used)]
    free = [j for j in range(len(segs)) if j not in anchors]
    E, F = len(events), len(free)

    def score(i, j):
        n, a_s, d_s, est, mt = segs[free[j]]
        t = events[i]
        if abs(est - t) > 3600 or t > mt + 90:    # log 154's GPS clock was 32 min out
            return None
        return 1.0 - abs(est - t) / 7200
    best = [[0.0] * (F + 1) for _ in range(E + 1)]
    for i in range(E - 1, -1, -1):
        for j in range(F - 1, -1, -1):
            v = max(best[i + 1][j], best[i][j + 1])
            sc = score(i, j)
            if sc is not None:
                v = max(v, sc + best[i + 1][j + 1])
            best[i][j] = v
    ks = sorted(k for _, k in anchors.values())
    k_default = ks[len(ks) // 2] if ks else 1.25
    # the sim speed differs per session (0.78 to 0.99 seen), so prefer the
    # speed measured on a matched run in the same log
    k_log = {}
    for jj, (_, k) in anchors.items():
        k_log.setdefault(segs[jj][0], []).append(k)
    i = j = 0
    while i < E and j < F:
        sc = score(i, j)
        if sc is not None and abs(best[i][j] - (sc + best[i + 1][j + 1])) < 1e-9:
            lk = k_log.get(segs[free[j]][0])
            anchors[free[j]] = (events[i], sorted(lk)[len(lk) // 2] if lk else k_default)
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    spans = []
    for jj, (a, k) in anchors.items():
        n, a_s, d_s, _, _ = segs[jj]
        spans.append((a, a + (d_s - a_s) * k, n, a_s, d_s, k))
    for r in runs:
        if r["id"] in out or not r.get("start"):
            continue
        t0, t1 = r["start"], max(r.get("end") or 0, r.get("last_ros") or 0, r["start"])
        if t1 - t0 < 2:
            continue
        bestm, bov = None, 0.0
        for a, b2, n, a_s, d_s, k in spans:
            ov = min(t1, b2) - max(t0, a)
            if ov > bov:
                bestm, bov = (a, b2, n, a_s, d_s, k), ov
        if bestm and bov >= 0.5 * (t1 - t0):
            a, b2, n, a_s, d_s, k = bestm
            out[r["id"]] = {"log": n, "arm_s": a_s, "disarm_s": d_s, "arm_real": a, "end_real": b2,
                            "speed": round(1 / k, 3), "window": [t0 - 3, t1 + 3], "contained": True}


def _load_extract(idx_entry: dict, name: str):
    cache = TELEM_CACHE / f"{name}.{idx_entry['mtime']}.json"
    if not cache.exists():
        _spawn_extract(["extract", idx_entry["path"], str(cache)], f"extract-{name}")
        return None, {"status": "processing", "log": name}
    try:
        return json.loads(cache.read_text()), None
    except (OSError, ValueError):
        return None, {"status": "error", "log": name}


def _telemetry(idx_entry: dict, name: str, t0: float, t1: float):
    d, err = _load_extract(idx_entry, name)
    if err:
        return err
    rows = [r for r in d["rows"] if t0 - 5 <= r["t"] <= t1 + 5]
    step = max(1, len(rows) // 1500)
    return {"status": "ready", "log": name, "clock": d.get("clock"), "rows": rows[::step],
            "msgs": [m for m in d["msgs"] if t0 - 5 <= m[0] <= t1 + 5][:300],
            "arms": [a for a in d["arms"] if t0 - 5 <= a[0] <= t1 + 5]}


def _telemetry_matched(idx_entry: dict, m: dict):
    """Telemetry for one matched segment, log time stretched onto real time."""
    name = m["log"]
    d, err = _load_extract(idx_entry, name)
    if err:
        return err
    off = d.get("offset", idx_entry.get("offset")) or 0.0
    if m.get("exact"):
        mk = m["marks"]

        def conv(t_wall):
            w = _mark_conv(mk, t_wall - off)
            return None if w is None else round(w, 2)
        a_s = d_s = 0
    else:
        a_s, d_s = m["arm_s"], m["disarm_s"]
        k = (m["end_real"] - m["arm_real"]) / max(1e-6, d_s - a_s)

        def conv(t_wall):
            s_ = t_wall - off
            if a_s - 3 <= s_ <= d_s + 3:
                return round(m["arm_real"] + (s_ - a_s) * k, 2)
            return None
    win = m.get("window")
    rows = []
    for r in d["rows"]:
        t = conv(r["t"])
        if t is not None and (not win or win[0] <= t <= win[1]):
            rows.append(dict(r, t=t))
    step = max(1, len(rows) // 1500)
    pick = lambda lst: [[conv(x[0]), x[1]] for x in lst if conv(x[0]) is not None
                        and (not win or win[0] <= conv(x[0]) <= win[1])]
    if m.get("exact"):
        return {"status": "ready", "log": name, "rows": rows[::step], "msgs": pick(d["msgs"])[:300],
                "arms": pick(d["arms"]), "exact": True,
                "clock": f"{name}, exact: lined up by {m['n_marks']} clock marks Shadow wrote into the log during this run"}
    return {"status": "ready", "log": name, "rows": rows[::step], "msgs": pick(d["msgs"])[:300],
            "arms": pick(d["arms"]), "speed": m["speed"],
            "clock": (f"{name}, part of the armed stretch {a_s:.0f}-{d_s:.0f} s (this run did not arm by itself); "
                      f"timing pinned to the arm and stretched at the usual sim speed, so it can be a few seconds out"
                      if m.get("contained") else
                      f"{name} arm {a_s:.0f}-{d_s:.0f} s, matched by flight order; "
                      f"sim ran at {m['speed'] * 100:.0f}% of real time, so log time is stretched to the PC clock")}


def _mind_events(t0, t1):
    out = []
    try:
        for ln in MIND_LOG_FILE.read_text(errors="replace").splitlines():
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if e.get("type") in ("start", "decision", "outcome", "end", "warn") and t0 - 2 <= e.get("timestamp", 0) <= t1 + 5:
                out.append(e)
    except OSError:
        pass
    return out


def _battery_points(t0, t1):
    pts = []
    try:
        for ln in EXPERIENCE_FILE.read_text().splitlines():
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            t = e.get("t", 0)
            if t0 <= t <= t1 + 5 and e.get("battery_after") is not None:
                if not pts and e.get("battery_before") is not None:
                    pts.append([round(t - e.get("duration_s", 0), 1), e["battery_before"]])
                pts.append([t, e["battery_after"]])
    except OSError:
        pass
    return pts


def _run_summary(r):
    return {k: r[k] for k in ("id", "skill", "args", "start", "end", "duration", "result", "reason",
                              "delivered", "retries")} | {"stages": len(r["stages"])}


@bp.route("/runs", methods=["GET"])
def runs_list():
    runs = _parse_runs()
    kind = request.args.get("kind", "sim")
    if kind == "real":
        REAL_BIN_DIR.mkdir(parents=True, exist_ok=True)
        idx = _bin_index(REAL_BIN_DIR, "real")
        out = [{"id": f"real-{n}", "skill": "real flight", "start": e.get("start"), "end": e.get("end"),
                "duration": round((e.get("end") or 0) - (e.get("start") or 0), 1), "result": "LOG",
                "reason": n, "delivered": None, "retries": None, "stages": 0}
               for n, e in sorted(idx.items(), key=lambda kv: -(kv[1].get("start") or 0)) if e.get("start")]
        return jsonify({"ok": True, "kind": "real", "runs": out, "folder": str(REAL_BIN_DIR)})
    skip = {"arm"} if request.args.get("all") != "1" else set()
    out = [_run_summary(r) for r in reversed(runs) if r["skill"] not in skip][:200]
    return jsonify({"ok": True, "kind": "sim", "runs": out, "total": len(runs)})


@bp.route("/run", methods=["GET"])
def run_detail():
    rid = request.args.get("id", "")
    if rid.startswith("real-"):
        name = rid[5:]
        idx = _bin_index(REAL_BIN_DIR, "real")
        e = idx.get(name)
        if not e or not e.get("start"):
            return jsonify({"ok": False, "error": "no such real flight log"})
        return jsonify({"ok": True, "run": {"id": rid, "skill": "real flight", "start": e["start"], "end": e["end"],
                                             "result": "LOG", "stages": [], "msgs": [], "decisions": [], "battery": []},
                        "telemetry": _telemetry(e, name, e["start"], e["end"])})
    run = next((r for r in _parse_runs() if r["id"] == rid), None)
    if run is None:
        return jsonify({"ok": False, "error": "run not found"})
    t0, t1 = run["start"], max(run["end"], run["last_ros"] or 0)
    idx = _bin_index(SIM_BIN_DIR, "sim")
    m = _match_runs(_parse_runs(), idx).get(run["id"]) if idx else None
    if not idx:     # first visit: the index is being built in the background
        telem = {"status": "processing", "log": "the ArduPilot log index"}
    elif m and m["log"] in idx:
        telem = _telemetry_matched(idx[m["log"]], m)
    elif any("segments" in e for e in idx.values()):
        telem = {"status": "none", "why": "no ArduPilot log segment matches this run (it may not have armed, or the log is missing)"}
    else:   # old index without segments: refreshing in the background, fall back to clock overlap
        name = _log_for(idx, t0, t1)
        telem = _telemetry(idx[name], name, t0, t1) if name else {"status": "none"}
    stages = [dict(s, kind=_stage_kind(s["label"])) for s in run["stages"]]
    detail = _run_summary(run) | {"stages": stages, "msgs": run["msgs"],
                                  "decisions": _mind_events(t0, t1) if run["skill"] == "mind_mission" else [],
                                  "battery": _battery_points(t0, t1)}
    return jsonify({"ok": True, "run": detail, "telemetry": telem})


# ---- Hardware experiments (Nov 28, 2026) --------------------------------------
# A small registry kept in one JSON file (~/zeroGravity-rnd/lab/experiments/
# experiments.json): question, category, hypothesis, why it matters, setup,
# what is measured, status, result. Data capture from the bench (Pi camera,
# servos) comes later with the bench agent; until then results are typed in.
EXPERIMENTS_FILE = Path.home() / "zeroGravity-rnd" / "lab" / "experiments" / "experiments.json"
_EXP_FIELDS = ("title", "category", "hypothesis", "why", "setup", "measure", "status", "result",
               "sessions")   # Nov 29: comma-separated bench sessions captured for this trial
REAL_DATASETS = Path.home() / "zeroGravity-rnd" / "datasets" / "real"   # bench_vision.py recordings
_EXP_STATUS = ("PLANNED", "RUNNING", "DONE", "PARKED")
_EXP_SEED = [
    {"id": "EXP-001", "category": "Camera", "title": "Does sim-trained YOLO see a real orange box?",
     "hypothesis": "The sim model finds a real orange box at 1-4 m, but recall drops under real lighting compared with sim.",
     "why": "If it doesn't transfer, real frames go into the training set before Shadow flies on YOLO outdoors.",
     "setup": "Shadow's camera on the bench, a 15 cm orange box at 1, 2 and 4 m, indoor and outdoor light.",
     "measure": "Recall and precision on hand-checked frames, YOLO vs the colour detector.", "status": "PLANNED", "result": ""},
    {"id": "EXP-002", "category": "Power", "title": "Real hover current vs the battery model's 20 A",
     "hypothesis": "", "why": "Every endurance number in the sim and the Mind's battery judgement rest on the battery model.",
     "setup": "", "measure": "Current at hover (A), flight time to 20 % reserve.", "status": "PLANNED", "result": ""},
    {"id": "EXP-003", "category": "Camera", "title": "Camera-to-detection delay on the Pi",
     "hypothesis": "", "why": "Search and tracking were tuned with the sim camera's delay; the real one decides how fast Shadow can react.",
     "setup": "", "measure": "Milliseconds from an event in view to a detection, frames per second.", "status": "PLANNED", "result": ""},
    {"id": "EXP-004", "category": "Claw", "title": "Servo torque: can the arm hold a payload level?",
     "hypothesis": "", "why": "The sim arm's joint strength is a guess; the real servos set what the claw can carry.",
     "setup": "", "measure": "Sag angle with and without a payload, servo current.", "status": "PLANNED", "result": ""},
]


def _load_experiments():
    try:
        return json.loads(EXPERIMENTS_FILE.read_text())
    except (OSError, ValueError):
        EXPERIMENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now().timestamp()
        seed = [dict(e, created=now, updated=now) for e in _EXP_SEED]
        EXPERIMENTS_FILE.write_text(json.dumps(seed, indent=1))
        return seed


def _session_summary(d):
    """One bench recording session: frames, draft labels per class, mean
    detector confidence (from the .json sidecars, when present)."""
    jpgs = sorted(d.glob("*.jpg"))
    try:
        classes = (d / "classes.txt").read_text().split()
    except OSError:
        classes = []
    per, labelled, confs = {}, 0, {}
    for j in jpgs:
        try:
            lines = [ln.split() for ln in j.with_suffix(".txt").read_text().splitlines() if ln.strip()]
        except OSError:
            lines = []
        labelled += bool(lines)
        for ln in lines:
            try:
                c = classes[int(ln[0])]
            except (ValueError, IndexError):
                continue
            per[c] = per.get(c, 0) + 1
        sj = _read_json(j.with_suffix(".json")) or {}
        for x in sj.get("dets") or []:
            confs.setdefault(x.get("cls"), []).append(x.get("conf") or 0)
    times = [j.stat().st_mtime for j in jpgs]
    return {"session": d.name, "frames": len(jpgs), "labelled": labelled,
            "boxes": per, "mean_conf": {c: round(sum(v) / len(v), 3) for c, v in confs.items() if v},
            "first": min(times) if times else None, "last": max(times) if times else None,
            "mb": round(sum(j.stat().st_size for j in jpgs) / 1e6, 1),
            "cover": jpgs[len(jpgs) // 2].name if jpgs else None}


@bp.route("/bench/sessions", methods=["GET"])
def bench_sessions():
    """Experiments > DATASETS: every real-world recording session."""
    out = []
    if REAL_DATASETS.exists():
        for d in sorted(REAL_DATASETS.iterdir(), reverse=True):
            if d.is_dir() and d.name.startswith("session_"):
                out.append(_session_summary(d))
    tot = {"sessions": len(out), "frames": sum(s["frames"] for s in out),
           "labelled": sum(s["labelled"] for s in out), "boxes": {}}
    for s in out:
        for c, n in s["boxes"].items():
            tot["boxes"][c] = tot["boxes"].get(c, 0) + n
    return jsonify({"ok": True, "sessions": out, "total": tot, "dir": str(REAL_DATASETS)})


@bp.route("/bench/frame", methods=["GET"])
def bench_frame():
    """A recorded frame, for thumbnails (names checked: no paths)."""
    ses, name = request.args.get("session", ""), request.args.get("name", "")
    if not re.fullmatch(r"session_[0-9_]+", ses) or not re.fullmatch(r"[0-9_a-z]+\.jpg", name):
        return jsonify({"ok": False, "error": "bad name"}), 400
    p = REAL_DATASETS / ses / name
    if not p.exists():
        return jsonify({"ok": False, "error": "not found"}), 404
    return send_file(str(p), mimetype="image/jpeg", max_age=3600)


@bp.route("/experiments", methods=["GET"])
def experiments_list():
    return jsonify({"ok": True, "experiments": _load_experiments(), "file": str(EXPERIMENTS_FILE)})


@bp.route("/experiments", methods=["POST"])
def experiments_save():
    body = request.get_json(silent=True) or {}
    exps = _load_experiments()
    now = datetime.now().timestamp()
    clean = {k: str(body.get(k, ""))[:2000] for k in _EXP_FIELDS if k in body}
    if "status" in clean and clean["status"] not in _EXP_STATUS:
        return jsonify({"ok": False, "error": "status must be one of " + ", ".join(_EXP_STATUS)})
    eid = body.get("id")
    if eid:
        exp = next((e for e in exps if e["id"] == eid), None)
        if exp is None:
            return jsonify({"ok": False, "error": "no such experiment"})
        exp.update(clean, updated=now)
    else:
        if not clean.get("title"):
            return jsonify({"ok": False, "error": "a question/title is required"})
        # Dec 3: one EXP-NNN series shared with the sim experiments (lab/tools/exp.py
        # writes EXP-xxx.yaml next to this file), so count those too or two
        # experiments would get the same number.
        ids = [e.get("id", "") for e in exps] + [q.stem for q in EXPERIMENTS_FILE.parent.glob("EXP-*.yaml")]
        n = max([int(i.split("-")[1]) for i in ids if re.fullmatch(r"EXP-\d+", i)] or [0]) + 1
        exp = dict({k: "" for k in _EXP_FIELDS}, **clean, id=f"EXP-{n:03d}", created=now, updated=now)
        exp["status"] = exp["status"] or "PLANNED"
        exps.append(exp)
    EXPERIMENTS_FILE.write_text(json.dumps(exps, indent=1))
    return jsonify({"ok": True, "experiment": exp})


# ---- Nov 29, 2026: Mind panel (decisions + eye), Mind profile, world editor ----

STATE_DIR = Path.home() / "shadow_sim_runtime" / "state"
OBJECT_MAP_FILE = STATE_DIR / "object_map.json"
LONG_TERM_FILE = Path.home() / "shadow_sim_runtime" / "memory" / "world_memory.json"   # Nov 29: survives RESET
DETECTIONS_FILE = STATE_DIR / "detections.json"
TELEM_LATEST_FILE = Path.home() / "shadow_sim_runtime" / "telemetry" / "latest.json"
WORLD_CONFIG_FILE = Path.home() / "zeroGravity-rnd" / "lab" / "world" / "world_config.json"
INFINITE_FILE = STATE_DIR / "battery_infinite"


@bp.route("/mind-eye", methods=["GET"])
def mind_eye():
    """What the Mind knows and sees right now: the object memory search keeps
    (state/object_map.json), what the nose camera's detector sees this second
    (state/detections.json, written by object_detector.py), and Shadow's pose."""
    now = datetime.now().timestamp()
    mem = _read_json(OBJECT_MAP_FILE) or {}
    seen = _read_json(DETECTIONS_FILE) or {}
    seen_fresh = bool(seen) and now - float(seen.get("t", 0)) < 2.0
    pose = None
    tl = _read_json(TELEM_LATEST_FILE) or {}
    od = tl.get("odometry") or {}
    try:
        tl_age = now - TELEM_LATEST_FILE.stat().st_mtime
    except OSError:
        tl_age = 1e9
    if od.get("position") and tl_age < 5.0:
        q = od.get("orientation") or {}
        yaw = None
        if q:
            yaw = math.atan2(2 * (q.get("w", 1) * q.get("z", 0) + q.get("x", 0) * q.get("y", 0)),
                             1 - 2 * (q.get("y", 0) ** 2 + q.get("z", 0) ** 2))
        pose = {"x": od["position"].get("x"), "y": od["position"].get("y"), "z": od["position"].get("z"), "yaw": yaw}
    return jsonify({"ok": True, "objects": mem.get("objects") or [], "target_id": mem.get("target_id"),
                    "memory_age_s": round(now - float(mem.get("t", 0)), 1) if mem else None,
                    "seen": (seen.get("seen") or []) if seen_fresh else [], "seen_mode": seen.get("mode"),
                    "seen_live": seen_fresh, "pose": pose,
                    "world": {"pad": [0.0, -4.0], "pillars": [[10, 4.5], [-10, 4.5], [9, -6], [-9, -6]],
                              "wall_y": -8.0, "bounds": [-10, 10, -8, 10]}})


def _memory_maps():
    """Nov 29: every object memory search keeps, one file per class
    (state/object_map.json = orange payload, object_map_<class>.json = others)."""
    out = []
    for f in sorted(STATE_DIR.glob("object_map*.json")):
        d = _read_json(f) or {}
        cls = d.get("cls") or ("orange_payload" if f.name == "object_map.json" else f.stem[len("object_map_"):])
        objs = [{"id": o.get("id"), "x": o.get("x"), "y": o.get("y"), "z": o.get("z"), "n": o.get("n"),
                 "scatter_m": o.get("scatter_m"), "status": o.get("status", "new")} for o in d.get("objects") or []]
        out.append({"cls": cls, "file": f.name, "objects": objs, "target_id": d.get("target_id"),
                    "saved": d.get("t")})
    return out


@bp.route("/ml/memory", methods=["GET"])
def ml_memory():
    """ML Lab Memory room: this flight's working maps, plus long-term memory
    (every object ever found, kept across RESETs; shadow/senses/world_memory.py)."""
    lt = _read_json(LONG_TERM_FILE) or {}
    classes = []
    for c, v in (lt.get("classes") or {}).items():
        classes.append({"cls": c, "first_seen": v.get("first_seen"), "last_seen": v.get("last_seen"),
                        "flights": v.get("flights"), "objects": v.get("objects") or []})
    classes.sort(key=lambda c: -(c["last_seen"] or 0))
    return jsonify({"ok": True, "maps": _memory_maps(), "now": datetime.now().timestamp(),
                    "long_term": {"classes": classes, "updated": lt.get("updated"), "commits": lt.get("commits"),
                                  "file": str(LONG_TERM_FILE)}})


def _tier(value, cuts, higher_better=True):
    """How many thresholds a value passes (0..len(cuts))."""
    if value is None:
        return 0
    return sum(1 for c in cuts if (value >= c if higher_better else value <= c))


_LOCK_RE = re.compile(r"LOCKED ON object #\d+ at .*?; ([\d.]+) m from (\w+)")


@bp.route("/ml/mind-profile", methods=["GET"])
def ml_mind_profile():
    """The Mind's six attributes, each computed from a real file. Thresholds
    are fixed below (Nov 29 proposal, Zer0 can change them); nothing is
    estimated. A missing source gives tier 0 and says why."""
    m = ML_ROOT / "mind"
    attrs = []
    # JUDGEMENT: the Mind vs the fixed script in its own evaluation
    ev = (_read_json(m / "eval.json") or {}).get("cases") or {}
    fb, rb = ev.get("full_battery") or {}, ev.get("random_battery") or {}
    j = None
    if fb.get("learned") and fb.get("scripted") and rb.get("learned") and rb.get("scripted"):
        L, S, RL, RS = fb["learned"], fb["scripted"], rb["learned"], rb["scripted"]
        checks = [L["mean_delivered"] >= S["mean_delivered"], RL["crash_pct"] <= RS["crash_pct"],
                  RL["crash_pct"] < 5.0, L["mean_delivered"] >= 1.2 * S["mean_delivered"],
                  L["pct_two_or_more"] >= 50.0]
        j = {"tier": sum(checks), "rows": [["delivered, full battery", L["mean_delivered"], S["mean_delivered"]],
                                            ["crashes, random battery %", RL["crash_pct"], RS["crash_pct"]],
                                            ["2+ delivered %", L["pct_two_or_more"], S["pct_two_or_more"]]],
             "rule": "1 tier each: delivers at least as many as the script; crashes no more often; under 5% crashes; "
                     "20% more deliveries than the script; 2+ deliveries in half the flights",
             "source": "eval.json", "when": (_read_json(m / "eval.json") or {}).get("evaluated")}
    attrs.append(dict(key="judgement", name="Judgement", **(j or {"tier": 0, "missing": "no eval.json yet (ML Lab: EVALUATE)"})))
    # EFFICIENCY + CAUTION: real flights
    runs = _parse_runs()
    def per_del(r):
        return (r["end"] - r["start"]) / r["delivered"] if r.get("delivered") and r.get("end") else None
    mind_pd = [per_del(r) for r in runs if r["skill"] == "mind_mission" and r["result"] == "PASS" and per_del(r)]
    hand_pd = [per_del(r) for r in runs if r["skill"] in ("delivery_mission", "delivery_rehearsal")
               and r["result"] == "PASS" and per_del(r)]
    best_m = min(mind_pd) if mind_pd else None
    attrs.append({"key": "efficiency", "name": "Efficiency",
                  "tier": _tier(best_m, [240, 180, 120, 90, 60], higher_better=False),
                  "value_s": best_m, "hand_s": min(hand_pd) if hand_pd else None,
                  "rule": "best real Mind flight, run time per payload: 240 / 180 / 120 / 90 / 60 s",
                  "source": "skill_test.log", **({} if best_m else {"missing": "no Mind flight has delivered yet"})})
    flights, breaches, early_homes = 0, 0, []
    try:
        cur = None
        for ln in MIND_LOG_FILE.read_text(errors="replace").splitlines():
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            t = e.get("type")
            if t == "start":
                cur = {"decided": False}
            elif t == "decision" and cur is not None:
                if not cur["decided"]:
                    flights += 1
                    cur["decided"] = True
                b, act = e.get("battery"), e.get("action")
                if act is None:
                    mm = re.search(r"-> (\w+)", e.get("summary", ""))
                    act = mm.group(1) if mm else None
                if b is not None and b < 0.10 and act != "HOME":
                    breaches += 1
                if act == "HOME" and (e.get("forced") or (e.get("fails") or 0) >= 2 or (b is not None and b < 0.35)):
                    early_homes.append(e.get("summary", "")[:120])
    except OSError:
        pass
    ct = 0
    if flights >= 1 and breaches == 0:
        ct = 2 + (flights >= 5) + bool(early_homes) + (flights >= 20)
    attrs.append({"key": "caution", "name": "Caution", "tier": min(5, ct), "flights": flights, "breaches": breaches,
                  "early_homes": early_homes[-3:],
                  "rule": "0 floor breaches: tier 2; plus 5+ flights; plus a correct early return home; plus 20+ flights",
                  "source": "mind.jsonl"})
    # PERCEPTION
    hist = []
    try:
        hist = [json.loads(ln) for ln in (ML_ROOT / "perception" / "metrics_history.jsonl").read_text().splitlines() if ln.strip()]
    except (OSError, ValueError):
        pass
    names = (_read_json(ML_ROOT / "perception" / "models" / "shadow_yolo.json") or {}).get("names") or []
    last = hist[-1] if hist else {}
    attrs.append({"key": "perception", "name": "Perception", "tier": _tier(last.get("map50"), [0.5, 0.7, 0.85, 0.95, 0.98]),
                  "map50": last.get("map50"), "payload_ap50": last.get("payload_ap50"), "frames": last.get("frames"),
                  "classes": len(names) if names else None, "classes_used": 1,
                  "rule": "YOLO overall mAP50: 0.50 / 0.70 / 0.85 / 0.95 / 0.98", "source": "metrics_history.jsonl",
                  **({} if last else {"missing": "YOLO not trained yet"})})
    # MEMORY: search lock-on accuracy against sim truth
    errs = []
    try:
        for ln in (EVENT_LOG_DIR / "skill_test.log").read_text(errors="replace").splitlines()[-20000:]:
            mm = _LOCK_RE.search(ln)
            if mm:
                errs.append(float(mm.group(1)))
    except OSError:
        pass
    errs = errs[-20:]
    mean_err = sum(errs) / len(errs) if errs else None
    mt = _tier(mean_err, [0.30, 0.15, 0.05], higher_better=False)   # 4: remembers non-payloads, 5: across flights
    # Nov 29: tier 4 once a non-payload class has really been stored by search
    stored = sorted({m["cls"] for m in _memory_maps() if m["objects"]} |
                    {c for c, v in ((_read_json(LONG_TERM_FILE) or {}).get("classes") or {}).items() if v.get("objects")})
    if mt >= 3 and any(c != "orange_payload" for c in stored):
        mt = 4
    attrs.append({"key": "memory", "name": "Memory", "tier": mt, "lock_err_m": mean_err, "locks": len(errs),
                  "classes_stored": stored,
                  "rule": "mean lock-on error, last 20: 0.30 / 0.15 / 0.05 m; tier 4 needs non-payload objects "
                          "remembered, tier 5 memory kept between flights", "source": "skill_test.log",
                  **({} if errs else {"missing": "no search lock-ons logged yet"})})
    # VERSATILITY
    # Nov 29: a job counts once its Mind is trained AND has done the job for
    # real at least once (Delivery already has, so it counts from the start).
    jobs = ["delivery"] + [j["name"] for j in _jobs_status()
                           if j["name"] != "delivery" and j["policy_ready"] and j["real_done"] > 0]
    attrs.append({"key": "versatility", "name": "Versatility", "tier": min(5, len(jobs)), "jobs": jobs,
                  "planned": [p for p in ["inspect", "patrol", "follow me", "gestures"] if p not in jobs],
                  "rule": "one tier per job: trained, and done for real at least once",
                  "source": "ml/jobs/*.json, ml/mind/jobs/<job>/experience.jsonl"})
    return jsonify({"ok": True, "attributes": attrs, "level": sum(a["tier"] for a in attrs), "level_max": 30,
                    "real_flights": flights,
                    "trained_episodes": (_read_json(m / "train.json") or {}).get("episodes")})


_DEFAULT_WORLD = {
    "payloads": [
        {"type": "orange_payload", "color": "#ffa860", "role": "deliver", "weight_class": None, "count": 2},
        {"type": "blue_box", "color": "#67a8ff", "role": "ignore", "weight_class": None, "count": 1},
        {"type": "green_box", "color": "#5fd38a", "role": "ignore", "weight_class": None, "count": 1},
        {"type": "purple_box", "color": "#c48cff", "role": "ignore", "weight_class": None, "count": 1},
    ],
    "layout": {"shuffle": False},
}


def _world_layout():
    """Spawn spots read from the world SDF itself (models named payload_*)."""
    import xml.etree.ElementTree as ET
    out = []
    try:
        w = ET.parse(WORLDS_DIR / "shadow_runway.sdf").getroot().find("world")
        for mdl in w.findall("model"):
            n = mdl.get("name", "")
            if n.startswith("payload_") or n.startswith("delivery_pad") or n == "pad":
                p = (mdl.findtext("pose") or "0 0 0").split()
                out.append({"name": n, "x": float(p[0]), "y": float(p[1]), "z": float(p[2])})
    except (OSError, ET.ParseError, AttributeError):
        pass
    return out


@bp.route("/world-config", methods=["GET", "POST"])
def world_config():
    """World editor (Sim Bay > Sensors & World > EDIT WORLD). Payload types,
    roles, weight classes and counts are SAVED here; the conditions toggle
    (battery infinite) takes effect at once. See 'applies' for what the sim
    uses today."""
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        if "battery_infinite" in body:
            try:
                if body["battery_infinite"]:
                    INFINITE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    INFINITE_FILE.write_text("1")
                elif INFINITE_FILE.exists():
                    INFINITE_FILE.unlink()
            except OSError as e:
                return jsonify({"ok": False, "error": str(e)})
        if "payloads" in body or "layout" in body:
            cur = _read_json(WORLD_CONFIG_FILE) or json.loads(json.dumps(_DEFAULT_WORLD))
            if isinstance(body.get("payloads"), list):
                clean = []
                for p in body["payloads"][:12]:
                    t = re.sub(r"[^a-z0-9_]", "", str(p.get("type", "")).lower())[:32]
                    if not t:
                        continue
                    clean.append({"type": t, "color": str(p.get("color") or "#8eaa9b")[:9],
                                  "role": p.get("role") if p.get("role") in ("deliver", "inspect", "ignore", "avoid") else "ignore",
                                  "weight_class": p.get("weight_class") if p.get("weight_class") in ("light", "medium", "heavy") else None,
                                  "count": max(0, min(6, int(p.get("count") or 0)))})
                cur["payloads"] = clean
            if isinstance(body.get("layout"), dict):
                cur["layout"] = {"shuffle": bool(body["layout"].get("shuffle"))}
            cur["saved"] = datetime.now().timestamp()
            try:
                WORLD_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = WORLD_CONFIG_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(cur, indent=1))
                tmp.replace(WORLD_CONFIG_FILE)
            except OSError as e:
                return jsonify({"ok": False, "error": str(e)})
    cfg = _read_json(WORLD_CONFIG_FILE) or json.loads(json.dumps(_DEFAULT_WORLD))
    names = (_read_json(ML_ROOT / "perception" / "models" / "shadow_yolo.json") or {}).get("names") or []
    for p in cfg.get("payloads", []):
        p["yolo"] = "trained" if p["type"] in names else ("needs training" if names else "no model yet")
    ws = _world_static("shadow_runway")
    return jsonify({"ok": True, "config": cfg, "file": str(WORLD_CONFIG_FILE),
                    "layout_now": _world_layout(), "wind": ws.get("wind_sdf"),
                    "battery_infinite": INFINITE_FILE.exists(),
                    "applies": {"battery_infinite": "now",
                                "payloads": "role 'inspect' is used now: the Inspect Mind trains for and flies to "
                                            "those objects. Spawning, counts on the field, 'avoid' and weight "
                                            "classes are saved only (the world file still decides what is there)",
                                "layout": "saved only"}})
