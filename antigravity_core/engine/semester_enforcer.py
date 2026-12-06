"""
semester_enforcer.py — 12-Week Semester Daily Cadence Enforcer
===============================================================
Enforces a 5-day rotating subject schedule across 12 weeks.
Runs nightly at 23:30 IST to audit completion and apply
rewards (+150 XP) or penalties (-150 XP, -3 WIL, Energy cap).

DB Pattern: Follows canvas_sync.py / database.py exactly.
  - Local (IS_SERVERLESS=False): SQLite at DB_PATH
  - Serverless (Vercel):         Neon PostgreSQL via DATABASE_URL

Academic Rotation (Mon–Fri):
  Mon → NBHM Course Practice — Linear Algebra
  Tue → NBHM Course Practice — Real Analysis
  Wed → NBHM Course Practice — Abstract Algebra
  Thu → NBHM Course Practice — Topology
  Fri → NBHM Course Practice — Complex Analysis & ODE
  Sat → DSA & LeetCode Sprint  (Core Engine)
  Sun → System Audit & Buffer  (Mind OS)

  (3rd semester MSc courses OLMDS601/602/603/604/607 completed — retired from
   the active rotation. Their historical rows are kept, never deleted.)
"""

import os
import sys
import sqlite3
import datetime
import threading
import time

# ── Path Setup ──────────────────────────────────────────────────────────────────
_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
_CORE_DIR   = os.path.dirname(_ENGINE_DIR)
_ROOT_DIR   = os.path.dirname(_CORE_DIR)
for _p in [_ROOT_DIR, _CORE_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── Config import (same pattern as canvas_sync.py) ──────────────────────────────
try:
    from config import IS_SERVERLESS, DATABASE_URL
except ImportError:
    IS_SERVERLESS = False
    DATABASE_URL  = ""

try:
    from engine.database import get_state, save_state, add_xp, log_task_completion, DB_PATH
except ImportError:
    IS_SERVERLESS = IS_SERVERLESS  # keep
    _db_dir = os.path.join(_CORE_DIR, "data")
    if not os.access(_db_dir, os.W_OK):
        _db_dir = "/tmp/antigravity_data"
    os.makedirs(_db_dir, exist_ok=True)
    DB_PATH = os.path.join(_db_dir, "system_solo.db")
    def get_state(): return {}
    def save_state(s): pass
    def add_xp(x): pass
    def log_task_completion(task_key, completed=True, log_date=None): pass

# ── 12-Week Semester Configuration ─────────────────────────────────────────────
SEMESTER_START_DATE = datetime.date(2026, 8, 24)   # Monday — shifted +2 weeks (2026-09-21) so current week reads 5, not 7, to allow catching up on old weeks
SEMESTER_WEEKS      = 12

# 3rd semester (OLMDS601/602/603/604/607) is complete. Their historical rows
# stay in daily_academic_cadence / semester_course_stats / semester_weekly_progress
# forever (never deleted) — they're simply no longer part of the active
# rotation below, so they stop appearing anywhere in the UI.

# Daily focus-area rotation for NBHM (PhD scholarship test) practice, Mon-Fri.
NBHM_TOPICS = {
    0: "Linear Algebra",
    1: "Real Analysis",
    2: "Abstract Algebra (Groups & Rings)",
    3: "Topology",
    4: "Complex Analysis & ODE",
}

# 5-Day Rotating Course Schedule (weekday 0=Mon ... 4=Fri)
CADENCE_SCHEDULE = {
    0: {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "stat": "int"},
    1: {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "stat": "int"},
    2: {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "stat": "int"},
    3: {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "stat": "int"},
    4: {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "stat": "int"},
    5: {"code": "DSA_LEETCODE", "name": "DSA & LeetCode Sprint", "emoji": "⚡", "color": "#f59e0b", "stat": "agi"},
    6: {"code": "MIND_OS",  "name": "System Audit & Buffer",     "emoji": "🧘", "color": "#8b5cf6", "stat": "wil"},
}

ALL_COURSES = [
    {"code": "NBHM", "name": "NBHM Course Practice", "emoji": "🧮", "color": "#6d28d9", "total_weeks": 12},
]

# Codes still active in the rotation — used to hide retired courses (e.g. the
# finished 3rd-sem OLMDS* ones) from dashboard views without deleting their rows.
ACTIVE_COURSE_CODES = tuple(c["code"] for c in ALL_COURSES)

XP_ON_TIME_BONUS    = 150
XP_MISSED_PENALTY   = 150
WIL_PENALTY         = 3
WIL_BONUS           = 2
ENERGY_CAP_ON_MISS  = 50
STAT_BONUS_ON_CLEAR = 5


# ══════════════════════════════════════════════════════════════════════════════
#  DUAL-PATH DATABASE LAYER  (mirrors canvas_sync.py / database.py pattern)
# ══════════════════════════════════════════════════════════════════════════════

def _get_sqlite_conn() -> sqlite3.Connection:
    """Return a WAL-mode SQLite connection at DB_PATH."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.row_factory = sqlite3.Row
    return conn


def _get_neon_conn():
    """Return a Neon PostgreSQL connection (serverless only)."""
    import psycopg2
    import psycopg2.extras
    conn = psycopg2.connect(DATABASE_URL)
    return conn


def _ph(is_pg: bool) -> str:
    """Return the correct placeholder character for the active DB."""
    return "%s" if is_pg else "?"


def init_semester_tables():
    """
    Create all semester tracking tables.
    Uses SQLite locally, Neon PostgreSQL on serverless — same as canvas_sync.py.
    """
    if IS_SERVERLESS and DATABASE_URL:
        _init_neon_tables()
    else:
        _init_sqlite_tables()


def _init_sqlite_tables():
    conn   = _get_sqlite_conn()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_academic_cadence (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            log_date             TEXT UNIQUE,
            week_number          INTEGER,
            weekday_index        INTEGER,
            required_course_code TEXT,
            required_course_name TEXT,
            items_completed      INTEGER DEFAULT 0,
            quiz_submitted       INTEGER DEFAULT 0,
            assignment_submitted INTEGER DEFAULT 0,
            status               TEXT DEFAULT 'PENDING',
            xp_awarded           INTEGER DEFAULT 0,
            notes                TEXT,
            audited_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS semester_weekly_progress (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            course_code      TEXT NOT NULL,
            course_name      TEXT NOT NULL,
            week_number      INTEGER NOT NULL,
            videos_watched   INTEGER DEFAULT 0,
            quiz_done        INTEGER DEFAULT 0,
            assignment_done  INTEGER DEFAULT 0,
            concepts_notes   TEXT,
            status           TEXT DEFAULT 'NOT_STARTED',
            completed_at     TEXT,
            UNIQUE(course_code, week_number)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS semester_course_stats (
            course_code         TEXT PRIMARY KEY,
            course_name         TEXT,
            total_xp_earned     INTEGER DEFAULT 0,
            weeks_cleared       INTEGER DEFAULT 0,
            current_week        INTEGER DEFAULT 1,
            streak_weeks        INTEGER DEFAULT 0,
            last_activity_date  TEXT,
            canvas_course_id    INTEGER
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS nbhm_practice_log (
            log_date   TEXT PRIMARY KEY,
            item_1     INTEGER DEFAULT 0,
            item_2     INTEGER DEFAULT 0,
            item_3     INTEGER DEFAULT 0,
            updated_at TEXT
        )
    """)

    for c in ALL_COURSES:
        cursor.execute("""
            INSERT OR IGNORE INTO semester_course_stats
            (course_code, course_name, total_xp_earned, weeks_cleared, current_week, streak_weeks)
            VALUES (?, ?, 0, 0, 1, 0)
        """, (c["code"], c["name"]))

    for c in ALL_COURSES:
        for wk in range(1, SEMESTER_WEEKS + 1):
            cursor.execute("""
                INSERT OR IGNORE INTO semester_weekly_progress
                (course_code, course_name, week_number, status)
                VALUES (?, ?, ?, 'NOT_STARTED')
            """, (c["code"], c["name"], wk))

    conn.commit()
    conn.close()
    print("[Semester] All semester tables initialized (SQLite).")


def _init_neon_tables():
    """Create semester tables in Neon PostgreSQL (serverless path)."""
    try:
        conn   = _get_neon_conn()
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS daily_academic_cadence (
                id                   SERIAL PRIMARY KEY,
                log_date             TEXT UNIQUE,
                week_number          INTEGER,
                weekday_index        INTEGER,
                required_course_code TEXT,
                required_course_name TEXT,
                items_completed      INTEGER DEFAULT 0,
                quiz_submitted       INTEGER DEFAULT 0,
                assignment_submitted INTEGER DEFAULT 0,
                status               TEXT DEFAULT 'PENDING',
                xp_awarded           INTEGER DEFAULT 0,
                notes                TEXT,
                audited_at           TIMESTAMP DEFAULT NOW()
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS semester_weekly_progress (
                id               SERIAL PRIMARY KEY,
                course_code      TEXT NOT NULL,
                course_name      TEXT NOT NULL,
                week_number      INTEGER NOT NULL,
                videos_watched   INTEGER DEFAULT 0,
                quiz_done        INTEGER DEFAULT 0,
                assignment_done  INTEGER DEFAULT 0,
                concepts_notes   TEXT,
                status           TEXT DEFAULT 'NOT_STARTED',
                completed_at     TEXT,
                UNIQUE(course_code, week_number)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS semester_course_stats (
                course_code         TEXT PRIMARY KEY,
                course_name         TEXT,
                total_xp_earned     INTEGER DEFAULT 0,
                weeks_cleared       INTEGER DEFAULT 0,
                current_week        INTEGER DEFAULT 1,
                streak_weeks        INTEGER DEFAULT 0,
                last_activity_date  TEXT,
                canvas_course_id    INTEGER
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pg_nbhm_practice_log (
                log_date   TEXT PRIMARY KEY,
                item_1     INTEGER DEFAULT 0,
                item_2     INTEGER DEFAULT 0,
                item_3     INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """)

        # Ensure Canvas completed items table exists (needed for semester audit)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pg_canvas_completed_items (
                id              SERIAL PRIMARY KEY,
                course_id       INTEGER,
                course_name     TEXT,
                item_id         INTEGER,
                item_title      TEXT,
                item_type       TEXT,
                module_name     TEXT,
                completed_at    TIMESTAMP,
                xp_awarded      INTEGER DEFAULT 0,
                synced_at       TIMESTAMP DEFAULT NOW()
            )
        """)

        for c in ALL_COURSES:
            cursor.execute("""
                INSERT INTO semester_course_stats (course_code, course_name)
                VALUES (%s, %s)
                ON CONFLICT (course_code) DO NOTHING
            """, (c["code"], c["name"]))

        for c in ALL_COURSES:
            for wk in range(1, SEMESTER_WEEKS + 1):
                cursor.execute("""
                    INSERT INTO semester_weekly_progress (course_code, course_name, week_number, status)
                    VALUES (%s, %s, %s, 'NOT_STARTED')
                    ON CONFLICT (course_code, week_number) DO NOTHING
                """, (c["code"], c["name"], wk))

        conn.commit()
        cursor.close()
        conn.close()
        print("[Semester] All semester tables initialized (Neon PostgreSQL).")
    except Exception as e:
        print(f"[Semester] Neon table init error: {e}")


# ── Timezone Helper (IST UTC+05:30) ─────────────────────────────────────────
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

def _now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)

def _today_ist() -> datetime.date:
    return _now_ist().date()


# ── NBHM Practice Log (self-reported checklist, replaces Canvas tracking) ────────
# NBHM has no Canvas course, so its 3 daily subtasks are user-ticked instead of
# auto-synced. Stored per-day so the nightly audit has a real signal to check
# (mirrors how DSA_LEETCODE uses has_solved_leetcode_today() as its real signal).

def get_nbhm_log(log_date: str) -> dict:
    """Return {'item_1':bool,'item_2':bool,'item_3':bool} for the given date."""
    default = {"item_1": False, "item_2": False, "item_3": False}
    try:
        if IS_SERVERLESS and DATABASE_URL:
            conn = _get_neon_conn()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT item_1, item_2, item_3 FROM pg_nbhm_practice_log WHERE log_date = %s",
                (log_date,)
            )
            row = cursor.fetchone()
            cursor.close(); conn.close()
        else:
            conn = _get_sqlite_conn()
            row = conn.execute(
                "SELECT item_1, item_2, item_3 FROM nbhm_practice_log WHERE log_date = ?",
                (log_date,)
            ).fetchone()
            conn.close()
        if row:
            return {"item_1": bool(row[0]), "item_2": bool(row[1]), "item_3": bool(row[2])}
    except Exception as e:
        print(f"[NBHM Log] read error: {e}")
    return default


def toggle_nbhm_item(log_date: str, item_index: int) -> dict:
    """Flip item_<item_index> (1-3) for log_date and return the updated log."""
    if item_index not in (1, 2, 3):
        raise ValueError("item_index must be 1, 2 or 3")
    col = f"item_{item_index}"
    current = get_nbhm_log(log_date)
    new_val = 0 if current[col] else 1
    now_ts  = _now_ist().strftime("%Y-%m-%d %H:%M:%S")

    if IS_SERVERLESS and DATABASE_URL:
        conn = _get_neon_conn()
        cursor = conn.cursor()
        cursor.execute(f"""
            INSERT INTO pg_nbhm_practice_log (log_date, {col}, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (log_date) DO UPDATE SET {col} = %s, updated_at = NOW()
        """, (log_date, new_val, new_val))
        conn.commit(); cursor.close(); conn.close()
    else:
        conn = _get_sqlite_conn()
        conn.execute(f"""
            INSERT INTO nbhm_practice_log (log_date, {col}, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(log_date) DO UPDATE SET {col} = excluded.{col}, updated_at = excluded.updated_at
        """, (log_date, new_val, now_ts))
        conn.commit(); conn.close()

    return get_nbhm_log(log_date)


# ── Week Calculator ──────────────────────────────────────────────────────────────

def get_current_week_number(ref_date: datetime.date = None) -> int:
    today = ref_date or _today_ist()
    delta = (today - SEMESTER_START_DATE).days
    if delta < 0:
        return 1
    week = (delta // 7) + 1
    return min(week, SEMESTER_WEEKS)


def get_today_target() -> dict:
    now_ist     = _now_ist()
    today       = now_ist.date()
    weekday     = today.weekday()
    week_number = get_current_week_number(today)
    target      = CADENCE_SCHEDULE.get(weekday, CADENCE_SCHEDULE[6])

    deadline          = datetime.datetime.combine(today, datetime.time(23, 59, 0), tzinfo=IST)
    seconds_remaining = max(0, int((deadline - now_ist).total_seconds()))

    # Live today item counts for target course
    videos_done = 0
    quizzes_done = 0
    assignments_done = 0
    target_videos = 4  # Standard Wk 4 syllabus lectures count
    
    try:
        if IS_SERVERLESS and DATABASE_URL:
            conn = _get_neon_conn()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT
                    SUM(CASE WHEN item_type IN ('Page', 'Module', 'Video') OR (item_title NOT ILIKE '%%Quiz%%' AND item_title NOT ILIKE '%%Assignment%%') THEN 1 ELSE 0 END),
                    SUM(CASE WHEN item_type IN ('Quiz') OR item_title ILIKE '%%Quiz%%' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN item_type IN ('Assignment') OR item_title ILIKE '%%Assignment%%' THEN 1 ELSE 0 END)
                FROM pg_canvas_completed_items
                WHERE completed_at::date = %s::date
                  AND (course_name ILIKE %s OR course_name ILIKE %s)
            """, (today.isoformat(), f"%{target['name']}%", f"%{target['code']}%"))
            r = cursor.fetchone()
            if r:
                videos_done = int(r[0] or 0)
                quizzes_done = int(r[1] or 0)
                assignments_done = int(r[2] or 0)
            cursor.close(); conn.close()
        else:
            conn = _get_sqlite_conn()
            r = conn.execute("""
                SELECT
                    SUM(CASE WHEN item_type IN ('Page', 'Module', 'Video') OR (item_title NOT LIKE '%Quiz%' AND item_title NOT LIKE '%Assignment%') THEN 1 ELSE 0 END),
                    SUM(CASE WHEN item_type IN ('Quiz') OR item_title LIKE '%Quiz%' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN item_type IN ('Assignment') OR item_title LIKE '%Assignment%' THEN 1 ELSE 0 END)
                FROM canvas_completed_items
                WHERE date(completed_at) = ?
                  AND (course_name LIKE ? OR course_name LIKE ?)
            """, (today.isoformat(), f"%{target['name']}%", f"%{target['code']}%")).fetchone()
            if r:
                videos_done = int(r[0] or 0)
                quizzes_done = int(r[1] or 0)
                assignments_done = int(r[2] or 0)
            conn.close()
    except Exception as e:
        print(f"[Semester Target] Error querying today item counts: {e}")

    return {
        "date":              today.isoformat(),
        "weekday":           weekday,
        "weekday_name":      now_ist.strftime("%A"),
        "week_number":       week_number,
        "course_code":       target["code"],
        "course_name":       target["name"],
        "course_emoji":      target["emoji"],
        "course_color":      target["color"],
        "is_weekend":        weekday >= 5,
        "deadline_str":      deadline.strftime("%Y-%m-%d 23:59:00"),
        "hours_remaining":   seconds_remaining // 3600,
        "mins_remaining":    (seconds_remaining % 3600) // 60,
        "seconds_remaining": seconds_remaining,
        "semester_pct":      round((week_number - 1) / SEMESTER_WEEKS * 100, 1),
        "weeks_left":        SEMESTER_WEEKS - week_number + 1,
        "videos_done":       videos_done,
        "target_videos":     target_videos,
        "quizzes_done":      quizzes_done,
        "assignments_done":  assignments_done,
    }


# ── Task 10 Sub-Task Breakdown ──────────────────────────────────────────────
# "Semester Track" feels impossible as one giant blob — this splits it into
# the 4-8 concrete things it actually is: a handful of videos + one assessment.

def get_today_course_subtasks() -> dict:
    """
    Breaks today's required course into individual checkable items (live Canvas
    module videos + real quiz/assignment for THIS semester week). Falls back to
    a fixed generic checklist when Canvas is unreachable or today is a non-Canvas
    cadence day (DSA/buffer), so the UI always has a concrete list to show.
    """
    target      = get_today_target()
    course_code = target["course_code"]
    course_name = target["course_name"]
    week_number = target["week_number"]

    if course_code == "NBHM":
        topic = NBHM_TOPICS.get(target["weekday"], "Core Topics")
        log   = get_nbhm_log(target["date"])
        items = [
            {"title": f"Solve 5 NBHM-level problems — {topic}",          "type": "Practice", "completed": log["item_1"]},
            {"title": "Review yesterday's mistakes / redo 1 weak problem", "type": "Review",  "completed": log["item_2"]},
            {"title": f"Read/revise one theorem or proof — {topic}",     "type": "Study",     "completed": log["item_3"]},
        ]
        return {"course_name": course_name, "module_name": topic, "items": items, "source": "nbhm_log"}

    if course_code in ("DSA_LEETCODE", "MIND_OS"):
        if course_code == "DSA_LEETCODE":
            solved_today = False
            try:
                from engine.leetcode_sync import has_solved_leetcode_today
                solved_today = has_solved_leetcode_today()
            except Exception:
                pass
            items = [
                {"title": "Solve today's LeetCode problem",            "type": "Practice", "completed": solved_today},
                {"title": "Review yesterday's wrong/slow submissions", "type": "Review",   "completed": False},
                {"title": "Read 1 editorial or pattern note",          "type": "Study",    "completed": False},
            ]
        else:
            items = [
                {"title": "Weekly system audit — review missed days", "type": "Review",     "completed": False},
                {"title": "Mind OS journal / reality check",          "type": "Reflection", "completed": False},
                {"title": "Plan next week's cadence",                 "type": "Planning",   "completed": False},
            ]
        return {"course_name": course_name, "module_name": None, "items": items, "source": "template"}

    try:
        from engine.canvas_sync import CanvasLMSSync
        canvas = CanvasLMSSync()
        if not canvas.token:
            raise RuntimeError("Canvas token not configured")

        match = None
        for c in (canvas.get_active_courses() or []):
            name = (c.get("name") or "")
            code = (c.get("course_code") or "")
            if course_name.lower() in name.lower() or course_code.lower() in code.lower():
                match = c
                break
        if not match:
            raise RuntimeError(f"No active Canvas course matched '{course_name}'")

        modules = canvas.get_course_modules(match["id"]) or []
        if not modules:
            raise RuntimeError("No modules found for this course")

        # VIT's Canvas doesn't reliably report per-item completion for this
        # token, so module selection can't trust completion_requirement.
        # Instead match the module named for THIS semester week (e.g. "Week 6:
        # Unsupervised Learning"), preferring the one with the most requirement
        # items over its "Live Session Recordings" sibling of the same name.
        import re
        week_re = re.compile(rf"week\s*0*{week_number}\b", re.IGNORECASE)
        week_matches = [m for m in modules if week_re.search(m.get("name") or "")]
        if week_matches:
            chosen = max(week_matches, key=lambda m: len(m.get("items", [])))
        else:
            chosen = None
            for m in modules:
                reqs = [it for it in m.get("items", []) if it.get("completion_requirement")]
                if reqs and any(not it.get("completion_requirement", {}).get("completed") for it in reqs):
                    chosen = m
                    break
            chosen = chosen or modules[0]

        raw_items = chosen.get("items", [])
        videos = [it for it in raw_items if it.get("type") == "Page" and "video" in (it.get("title") or "").lower()]
        assessments = [
            it for it in raw_items
            if it.get("type") in ("Assignment", "Quiz")
            and "feedback survey" not in (it.get("title") or "").lower()
        ]
        if not videos and not assessments:
            raise RuntimeError(f"Module '{chosen.get('name')}' has no videos or assessments")

        items = [
            {
                "title": it.get("title", "Lecture"),
                "type": "Video",
                "completed": bool(it.get("completion_requirement", {}).get("completed")),
            }
            for it in videos[:6]
        ]
        items += [
            {
                "title": it.get("title", "Assessment"),
                "type": it.get("type", "Assignment"),
                "completed": bool(it.get("completion_requirement", {}).get("completed")),
            }
            for it in assessments[:2]
        ]

        return {
            "course_name": course_name,
            "module_name": chosen.get("name"),
            "items": items,
            "source": "canvas_live",
        }
    except Exception as e:
        # Honest fallback — never invent a specific named quiz/assignment that
        # may not actually exist this week; just point back to Canvas for it.
        target_videos = target.get("target_videos", 4)
        items = [
            {"title": f"Watch Lecture Video {i + 1}", "type": "Video", "completed": i < target.get("videos_done", 0)}
            for i in range(target_videos)
        ]
        items.append({
            "title": "Check Canvas for this week's quiz/assignment (if any)",
            "type": "Quiz",
            "completed": target.get("quizzes_done", 0) > 0 or target.get("assignments_done", 0) > 0,
        })
        return {
            "course_name": course_name,
            "module_name": None,
            "items": items,
            "source": "fallback",
            "note": str(e),
        }


def _check_live_canvas_subtasks_complete() -> bool:
    """
    Fallback check: query live Canvas subtask data to see if ALL items
    for today's course are marked completed.  This covers the case where
    canvas_completed_items DB table has no rows for today (sync timing
    issues, VIT Canvas quirks, etc.) but the student genuinely finished.
    """
    try:
        data = get_today_course_subtasks()
        items = data.get("items", [])
        if not items:
            return False
        return all(it.get("completed") for it in items)
    except Exception as e:
        print(f"[Semester Audit] Live subtask fallback check failed: {e}")
        return False


# ── Daily Audit Engine ───────────────────────────────────────────────────────────

def run_daily_audit(force: bool = False) -> dict:
    """
    Core nightly audit. Checks canvas_completed_items for today's course.
    Awards +150 XP or penalizes -150 XP / -3 WIL / energy cap.
    Dual-path: SQLite locally, Neon on serverless.
    """
    today       = _today_ist()
    today_str   = today.isoformat()
    weekday     = today.weekday()
    week_number = get_current_week_number(today)
    now_ts      = _now_ist().strftime("%Y-%m-%d %H:%M:%S")

    init_semester_tables()

    # Sanctuary Pass Immunity Check
    try:
        from engine.database import get_state
        state = get_state()
        if state and state.get("active_holiday_date") == today_str:
            return {
                "status": "SANCTUARY_EXEMPT",
                "date": today_str,
                "week_number": week_number,
                "course": CADENCE_SCHEDULE.get(weekday, {}).get("name", "Rest"),
                "message": "🛡️ Universal Sanctuary Day Active — All Audits Exempt! (+100 XP)",
                "xp_delta": 100,
                "items_completed": 1,
                "quizzes_done": 1,
                "assignments_done": 1
            }
    except Exception:
        pass

    if IS_SERVERLESS and DATABASE_URL:
        return _run_audit_neon(today_str, weekday, week_number, now_ts, force)
    else:
        return _run_audit_sqlite(today_str, weekday, week_number, now_ts, force)


def _run_audit_sqlite(today_str, weekday, week_number, now_ts, force):
    conn   = _get_sqlite_conn()
    cursor = conn.cursor()

    if not force:
        row = conn.execute(
            "SELECT status FROM daily_academic_cadence WHERE log_date = ?",
            (today_str,)
        ).fetchone()
        # Only skip re-audit for CLEARED/WEEKEND — a PENALIZED result should be
        # re-evaluable so that finishing subtasks later can flip it to CLEARED.
        if row and row[0] in ("CLEARED", "WEEKEND"):
            conn.close()
            return {"already_audited": True, "status": row[0], "date": today_str}

    if weekday >= 5:
        cursor.execute("""
            INSERT OR REPLACE INTO daily_academic_cadence
            (log_date, week_number, weekday_index, required_course_code,
             required_course_name, status, xp_awarded, notes, audited_at)
            VALUES (?, ?, ?, ?, ?, 'WEEKEND', 120, 'Weekend: DSA + Mind OS mode', ?)
        """, (today_str, week_number, weekday,
              CADENCE_SCHEDULE[weekday]["code"],
              CADENCE_SCHEDULE[weekday]["name"], now_ts))
        conn.commit()
        conn.close()
        return {"status": "WEEKEND", "date": today_str, "message": "Weekend mode"}

    target = CADENCE_SCHEDULE[weekday]
    print(f"[Semester Audit] {today_str} | Week {week_number} | Target: {target['name']}")

    if target["code"] == "NBHM":
        # No Canvas course backs NBHM — the self-reported checklist IS the signal.
        log = get_nbhm_log(today_str)
        items_completed  = sum(1 for v in log.values() if v)
        quizzes_done      = 0
        assignments_done  = 0
    else:
        row = conn.execute("""
            SELECT COUNT(*),
                   SUM(CASE WHEN item_type IN ('Quiz') OR item_title LIKE '%Quiz%' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN item_type IN ('Assignment') OR item_title LIKE '%Assignment%' THEN 1 ELSE 0 END)
            FROM canvas_completed_items
            WHERE date(completed_at) = ?
              AND (course_name LIKE ? OR course_name LIKE ?)
        """, (today_str, f"%{target['name']}%", f"%{target['code']}%")).fetchone()

        items_completed  = int(row[0] or 0)
        quizzes_done     = int(row[1] or 0)
        assignments_done = int(row[2] or 0)

        # Fallback: canvas_completed_items may have no rows for today (sync timing,
        # items tracked under a different date, etc.) but live Canvas shows all
        # subtasks completed — trust the live source in that case.
        if items_completed == 0 and _check_live_canvas_subtasks_complete():
            print(f"[Semester Audit] DB shows 0 items but live Canvas subtasks all done — crediting.")
            items_completed = 1  # minimum to pass the audit

    status, xp_awarded = _apply_audit_result(
        items_completed, quizzes_done, assignments_done,
        target, week_number, today_str, cursor, is_pg=False
    )

    cursor.execute("""
        INSERT OR REPLACE INTO daily_academic_cadence
        (log_date, week_number, weekday_index, required_course_code, required_course_name,
         items_completed, quiz_submitted, assignment_submitted, status, xp_awarded, audited_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (today_str, week_number, weekday, target["code"], target["name"],
          items_completed, quizzes_done, assignments_done, status, abs(xp_awarded), now_ts))

    conn.commit()
    conn.close()
    return {
        "status": status, "date": today_str, "week_number": week_number,
        "course": target["name"], "course_code": target["code"],
        "items_completed": items_completed, "quizzes_done": quizzes_done,
        "assignments_done": assignments_done, "xp_delta": xp_awarded,
    }


def _run_audit_neon(today_str, weekday, week_number, now_ts, force):
    """Audit using Neon PostgreSQL tables (serverless path)."""
    try:
        conn   = _get_neon_conn()
        cursor = conn.cursor()

        if not force:
            cursor.execute(
                "SELECT status FROM daily_academic_cadence WHERE log_date = %s",
                (today_str,)
            )
            row = cursor.fetchone()
            # Only skip re-audit for CLEARED/WEEKEND — allow re-evaluation of PENALIZED.
            if row and row[0] in ("CLEARED", "WEEKEND"):
                cursor.close(); conn.close()
                return {"already_audited": True, "status": row[0], "date": today_str}

        if weekday >= 5:
            cursor.execute("""
                INSERT INTO daily_academic_cadence
                (log_date, week_number, weekday_index, required_course_code,
                 required_course_name, status, xp_awarded, notes, audited_at)
                VALUES (%s, %s, %s, %s, %s, 'WEEKEND', 120, 'Weekend: DSA + Mind OS mode', NOW())
                ON CONFLICT (log_date) DO UPDATE SET status='WEEKEND', audited_at=NOW()
            """, (today_str, week_number, weekday,
                  CADENCE_SCHEDULE[weekday]["code"],
                  CADENCE_SCHEDULE[weekday]["name"]))
            conn.commit(); cursor.close(); conn.close()
            return {"status": "WEEKEND", "date": today_str, "message": "Weekend mode"}

        target = CADENCE_SCHEDULE[weekday]

        if target["code"] == "NBHM":
            # No Canvas course backs NBHM — the self-reported checklist IS the signal.
            log = get_nbhm_log(today_str)
            items_completed  = sum(1 for v in log.values() if v)
            quizzes_done     = 0
            assignments_done = 0
        else:
            # Check pg_canvas_completed_items (Neon Canvas table)
            try:
                cursor.execute("""
                    SELECT COUNT(*),
                           SUM(CASE WHEN item_type = 'Quiz' OR item_title ILIKE '%%Quiz%%' THEN 1 ELSE 0 END),
                           SUM(CASE WHEN item_type = 'Assignment' OR item_title ILIKE '%%Assignment%%' THEN 1 ELSE 0 END)
                    FROM pg_canvas_completed_items
                    WHERE completed_at::date = %s::date
                      AND (course_name ILIKE %s OR course_name ILIKE %s)
                """, (today_str, f"%{target['name']}%", f"%{target['code']}%"))
                row = cursor.fetchone()
                items_completed  = int(row[0] or 0)
                quizzes_done     = int(row[1] or 0)
                assignments_done = int(row[2] or 0)

                # Fallback: live Canvas subtask check when DB has no matching rows
                if items_completed == 0 and _check_live_canvas_subtasks_complete():
                    print(f"[Semester Audit Neon] DB shows 0 items but live Canvas subtasks all done — crediting.")
                    items_completed = 1
            except Exception as e:
                print(f"[Semester Audit Neon] Canvas items query failed (pg_canvas_completed_items may be empty or missing): {e}")
                items_completed = quizzes_done = assignments_done = 0

        status, xp_awarded = _apply_audit_result(
            items_completed, quizzes_done, assignments_done,
            target, week_number, today_str, cursor, is_pg=True
        )

        cursor.execute("""
            INSERT INTO daily_academic_cadence
            (log_date, week_number, weekday_index, required_course_code, required_course_name,
             items_completed, quiz_submitted, assignment_submitted, status, xp_awarded, audited_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (log_date) DO UPDATE SET
                items_completed=%s, quiz_submitted=%s, assignment_submitted=%s,
                status=%s, xp_awarded=%s, audited_at=NOW()
        """, (today_str, week_number, weekday, target["code"], target["name"],
              items_completed, quizzes_done, assignments_done, status, abs(xp_awarded),
              items_completed, quizzes_done, assignments_done, status, abs(xp_awarded)))

        conn.commit(); cursor.close(); conn.close()
        return {
            "status": status, "date": today_str, "week_number": week_number,
            "course": target["name"], "course_code": target["code"],
            "items_completed": items_completed, "quizzes_done": quizzes_done,
            "assignments_done": assignments_done, "xp_delta": xp_awarded,
        }
    except Exception as e:
        print(f"[Semester Audit Neon] Error: {e}")
        return {"status": "ERROR", "date": today_str, "error": str(e)}


def _apply_audit_result(items_completed, quizzes_done, assignments_done,
                        target, week_number, today_str, cursor, is_pg: bool):
    """Shared reward/penalty logic for both DB backends."""
    ph = "%s" if is_pg else "?"

    if items_completed > 0:
        status     = "CLEARED"
        xp_awarded = XP_ON_TIME_BONUS
        try:
            add_xp(xp_awarded)
            state = get_state()
            if state:
                state["wil"]          = state.get("wil", 10) + WIL_BONUS
                state[target["stat"]] = state.get(target["stat"], 10) + STAT_BONUS_ON_CLEAR
                state["streak_days"]  = state.get("streak_days", 0) + 1
                save_state(state)
        except Exception:
            pass
        try:
            # Without this, the dashboard's Task 10 checkbox never ticks even though XP was awarded.
            log_task_completion("canvas_semester", True, today_str)
        except Exception:
            pass

        if not is_pg:
            cursor.execute(f"""
                UPDATE semester_course_stats
                SET total_xp_earned = total_xp_earned + {ph},
                    weeks_cleared = weeks_cleared + 1,
                    current_week = {ph},
                    last_activity_date = {ph}
                WHERE course_code = {ph}
            """, (xp_awarded, week_number, today_str, target["code"]))

            cursor.execute(f"""
                INSERT OR REPLACE INTO semester_weekly_progress
                (course_code, course_name, week_number, videos_watched, quiz_done,
                 assignment_done, status, completed_at)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, 'COMPLETED', {ph})
            """, (target["code"], target["name"], week_number,
                  max(items_completed - quizzes_done - assignments_done, 0),
                  quizzes_done, assignments_done, today_str))
        else:
            cursor.execute("""
                UPDATE semester_course_stats
                SET total_xp_earned = total_xp_earned + %s,
                    weeks_cleared = weeks_cleared + 1,
                    current_week = %s, last_activity_date = %s
                WHERE course_code = %s
            """, (xp_awarded, week_number, today_str, target["code"]))

            cursor.execute("""
                INSERT INTO semester_weekly_progress
                (course_code, course_name, week_number, videos_watched, quiz_done,
                 assignment_done, status, completed_at)
                VALUES (%s, %s, %s, %s, %s, %s, 'COMPLETED', %s)
                ON CONFLICT (course_code, week_number) DO UPDATE SET
                    videos_watched=%s, quiz_done=%s, assignment_done=%s,
                    status='COMPLETED', completed_at=%s
            """, (target["code"], target["name"], week_number,
                  max(items_completed - quizzes_done - assignments_done, 0),
                  quizzes_done, assignments_done, today_str,
                  max(items_completed - quizzes_done - assignments_done, 0),
                  quizzes_done, assignments_done, today_str))
    else:
        status     = "PENALIZED"
        xp_awarded = -XP_MISSED_PENALTY
        try:
            state = get_state()
            if state:
                state["xp"]     = max(0, state.get("xp", 0) - XP_MISSED_PENALTY)
                state["wil"]    = max(0, state.get("wil", 10) - WIL_PENALTY)
                state["energy"] = min(state.get("energy", 100), ENERGY_CAP_ON_MISS)
                save_state(state)
        except Exception:
            pass

    return status, xp_awarded


# ── Manual Override ──────────────────────────────────────────────────────────────

def mark_day_cleared(date_str: str = None, notes: str = "") -> dict:
    """Manually mark a date as CLEARED (admin override). Works on both DBs."""
    target_date = datetime.date.fromisoformat(date_str) if date_str else datetime.date.today()
    weekday     = target_date.weekday()
    week_number = get_current_week_number(target_date)
    target      = CADENCE_SCHEDULE.get(weekday, CADENCE_SCHEDULE[0])
    init_semester_tables()

    note_txt = f"Manual override: {notes}"

    if IS_SERVERLESS and DATABASE_URL:
        try:
            conn   = _get_neon_conn()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO daily_academic_cadence
                (log_date, week_number, weekday_index, required_course_code, required_course_name,
                 items_completed, status, xp_awarded, notes, audited_at)
                VALUES (%s, %s, %s, %s, %s, 1, 'CLEARED', %s, %s, NOW())
                ON CONFLICT (log_date) DO UPDATE SET
                    status='CLEARED', xp_awarded=%s, notes=%s, audited_at=NOW()
            """, (target_date.isoformat(), week_number, weekday, target["code"], target["name"],
                  XP_ON_TIME_BONUS, note_txt, XP_ON_TIME_BONUS, note_txt))
            conn.commit(); cursor.close(); conn.close()
        except Exception as e:
            print(f"[Semester] mark_day_cleared Neon error: {e}")
    else:
        conn   = _get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT OR REPLACE INTO daily_academic_cadence
            (log_date, week_number, weekday_index, required_course_code, required_course_name,
             items_completed, status, xp_awarded, notes, audited_at)
            VALUES (?, ?, ?, ?, ?, 1, 'CLEARED', ?, ?, ?)
        """, (target_date.isoformat(), week_number, weekday, target["code"], target["name"],
              XP_ON_TIME_BONUS, note_txt, datetime.datetime.now().isoformat()))
        conn.commit(); conn.close()

    try:
        add_xp(XP_ON_TIME_BONUS)
    except Exception:
        pass
    try:
        log_task_completion("canvas_semester", True, target_date.isoformat())
    except Exception:
        pass

    return {"status": "CLEARED", "date": target_date.isoformat(),
            "course": target["name"], "xp_awarded": XP_ON_TIME_BONUS}


# ── Dashboard Data Provider ──────────────────────────────────────────────────────

def get_semester_dashboard_data() -> dict:
    """
    Full dashboard payload. Dual-path: SQLite locally, Neon on serverless.
    Gracefully returns safe defaults on any DB error.
    """
    today        = _today_ist()
    week_number  = get_current_week_number(today)
    today_target = get_today_target()

    try:
        init_semester_tables()
    except Exception:
        pass

    try:
        if IS_SERVERLESS and DATABASE_URL:
            return _dashboard_neon(today, week_number, today_target)
        else:
            return _dashboard_sqlite(today, week_number, today_target)
    except Exception as e:
        print(f"[Semester Dashboard] Error: {e}")
        # Safe fallback so the API returns 200 with empty data instead of 500
        return _safe_dashboard_fallback(today, week_number, today_target, str(e))


def _dashboard_sqlite(today, week_number, today_target):
    conn = _get_sqlite_conn()
    cursor = conn.cursor()

    _codes_ph = ",".join("?" * len(ACTIVE_COURSE_CODES))
    weekly_rows = conn.execute(f"""
        SELECT course_code, course_name, week_number, videos_watched,
               quiz_done, assignment_done, status, completed_at
        FROM semester_weekly_progress
        WHERE course_code IN ({_codes_ph})
        ORDER BY course_code, week_number
    """, ACTIVE_COURSE_CODES).fetchall()

    progress_grid = {}
    for row in weekly_rows:
        r  = dict(row)
        cc = r["course_code"]
        wk = r["week_number"]
        if cc not in progress_grid:
            progress_grid[cc] = {}
        progress_grid[cc][wk] = r

    audit_log = [dict(r) for r in conn.execute("""
        SELECT log_date, week_number, required_course_code, required_course_name,
               items_completed, quiz_submitted, assignment_submitted, status, xp_awarded, notes
        FROM daily_academic_cadence
        ORDER BY log_date DESC LIMIT 14
    """).fetchall()]

    today_row   = conn.execute(
        "SELECT status, items_completed, xp_awarded FROM daily_academic_cadence WHERE log_date = ?",
        (today.isoformat(),)
    ).fetchone()
    today_audit = dict(today_row) if today_row else {"status": "PENDING", "items_completed": 0, "xp_awarded": 0}

    state_row   = conn.execute(
        "SELECT xp, wil, int, agi, str, energy, streak_days, level FROM system_state WHERE id = 1"
    ).fetchone()
    player_state = dict(state_row) if state_row else {}

    canvas_xp_rows = [dict(r) for r in conn.execute(
        "SELECT course_name, COUNT(*) as items, SUM(xp_awarded) as total_xp FROM canvas_completed_items GROUP BY course_name"
    ).fetchall()]

    calendar_data = [dict(r) for r in conn.execute(
        "SELECT log_date, status, required_course_code FROM daily_academic_cadence WHERE log_date >= date('now', '-30 days') ORDER BY log_date ASC"
    ).fetchall()]

    course_stats = [dict(r) for r in conn.execute(f"""
        SELECT course_code, course_name, total_xp_earned, weeks_cleared, current_week, streak_weeks, last_activity_date
        FROM semester_course_stats WHERE course_code IN ({_codes_ph})
    """, ACTIVE_COURSE_CODES).fetchall()]

    summary_row = conn.execute("""
        SELECT
          COUNT(CASE WHEN status='CLEARED'   THEN 1 END) as days_cleared,
          COUNT(CASE WHEN status='PENALIZED' THEN 1 END) as days_missed,
          SUM(CASE WHEN status='CLEARED'   THEN xp_awarded ELSE 0 END) as total_bonus_xp,
          SUM(CASE WHEN status='PENALIZED' THEN xp_awarded ELSE 0 END) as total_penalty_xp
        FROM daily_academic_cadence
    """).fetchone()
    summary = dict(summary_row) if summary_row else {}

    conn.close()
    return _build_dashboard_payload(today, week_number, today_target, today_audit,
                                    player_state, progress_grid, audit_log,
                                    canvas_xp_rows, calendar_data, course_stats, summary)


def _dashboard_neon(today, week_number, today_target):
    """Neon PostgreSQL dashboard path (serverless)."""
    import psycopg2.extras
    conn   = _get_neon_conn()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cursor.execute("""
        SELECT course_code, course_name, week_number, videos_watched,
               quiz_done, assignment_done, status, completed_at
        FROM semester_weekly_progress WHERE course_code = ANY(%s) ORDER BY course_code, week_number
    """, (list(ACTIVE_COURSE_CODES),))
    weekly_rows = cursor.fetchall() or []
    progress_grid = {}
    for row in weekly_rows:
        r  = dict(row)
        cc = r["course_code"]
        wk = r["week_number"]
        if cc not in progress_grid:
            progress_grid[cc] = {}
        progress_grid[cc][wk] = r

    cursor.execute("""
        SELECT log_date, week_number, required_course_code, required_course_name,
               items_completed, quiz_submitted, assignment_submitted, status, xp_awarded, notes
        FROM daily_academic_cadence ORDER BY log_date DESC LIMIT 14
    """)
    audit_log = [dict(r) for r in (cursor.fetchall() or [])]

    cursor.execute(
        "SELECT status, items_completed, xp_awarded FROM daily_academic_cadence WHERE log_date = %s",
        (today.isoformat(),)
    )
    today_row   = cursor.fetchone()
    today_audit = dict(today_row) if today_row else {"status": "PENDING", "items_completed": 0, "xp_awarded": 0}

    # player_state from Neon system_state table
    player_state = {}
    try:
        cursor.execute("SELECT xp, wil, int, agi, str, energy, streak_days, level FROM system_state WHERE id = 1")
        sr = cursor.fetchone()
        player_state = dict(sr) if sr else {}
    except Exception:
        pass

    # canvas XP from Neon pg_canvas_completed_items
    canvas_xp_rows = []
    try:
        cursor.execute("""
            SELECT course_name, COUNT(*) as items, SUM(xp_awarded) as total_xp
            FROM pg_canvas_completed_items GROUP BY course_name
        """)
        canvas_xp_rows = [dict(r) for r in (cursor.fetchall() or [])]
    except Exception:
        pass

    cursor.execute("""
        SELECT log_date, status, required_course_code
        FROM daily_academic_cadence
        WHERE log_date >= (CURRENT_DATE - INTERVAL '30 days')::text
        ORDER BY log_date ASC
    """)
    calendar_data = [dict(r) for r in (cursor.fetchall() or [])]

    cursor.execute("""
        SELECT course_code, course_name, total_xp_earned, weeks_cleared,
               current_week, streak_weeks, last_activity_date
        FROM semester_course_stats WHERE course_code = ANY(%s)
    """, (list(ACTIVE_COURSE_CODES),))
    course_stats = [dict(r) for r in (cursor.fetchall() or [])]

    cursor.execute("""
        SELECT
          COUNT(CASE WHEN status='CLEARED'   THEN 1 END) as days_cleared,
          COUNT(CASE WHEN status='PENALIZED' THEN 1 END) as days_missed,
          SUM(CASE WHEN status='CLEARED'   THEN xp_awarded ELSE 0 END) as total_bonus_xp,
          SUM(CASE WHEN status='PENALIZED' THEN xp_awarded ELSE 0 END) as total_penalty_xp
        FROM daily_academic_cadence
    """)
    summary_row = cursor.fetchone()
    summary     = dict(summary_row) if summary_row else {}

    cursor.close(); conn.close()
    return _build_dashboard_payload(today, week_number, today_target, today_audit,
                                    player_state, progress_grid, audit_log,
                                    canvas_xp_rows, calendar_data, course_stats, summary)


def _build_dashboard_payload(today, week_number, today_target, today_audit,
                              player_state, progress_grid, audit_log,
                              canvas_xp_rows, calendar_data, course_stats, summary):
    weekly_schedule = []
    for i in range(7):
        d  = today + datetime.timedelta(days=i)
        wd = d.weekday()
        t  = CADENCE_SCHEDULE.get(wd, CADENCE_SCHEDULE[6])
        weekly_schedule.append({
            "date": d.isoformat(), "day_name": d.strftime("%a"),
            "is_today": d == today, "course_code": t["code"],
            "course_name": t["name"], "emoji": t["emoji"],
            "color": t["color"], "is_weekend": wd >= 5,
        })

    return {
        "today":           today.isoformat(),
        "week_number":     week_number,
        "semester_weeks":  SEMESTER_WEEKS,
        "semester_pct":    round((week_number - 1) / SEMESTER_WEEKS * 100, 1),
        "weeks_left":      SEMESTER_WEEKS - week_number + 1,
        "today_target":    today_target,
        "today_audit":     today_audit,
        "player_state":    player_state,
        "weekly_schedule": weekly_schedule,
        "progress_grid":   progress_grid,
        "audit_log":       audit_log,
        "canvas_xp":       canvas_xp_rows,
        "course_stats":    course_stats,
        "calendar_data":   calendar_data,
        "summary":         summary,
        "all_courses":     ALL_COURSES,
    }


def _safe_dashboard_fallback(today, week_number, today_target, error_msg=""):
    """Returns a valid dashboard payload with empty data — prevents 500."""
    print(f"[Semester] Using fallback dashboard due to: {error_msg}")
    return _build_dashboard_payload(
        today, week_number, today_target,
        {"status": "PENDING", "items_completed": 0, "xp_awarded": 0},
        {}, {}, [], [], [], [],
        {"days_cleared": 0, "days_missed": 0, "total_bonus_xp": 0, "total_penalty_xp": 0}
    )


# ── Background Daemon Loop ───────────────────────────────────────────────────────

def run_semester_enforcer_loop(stop_event: threading.Event):
    """Nightly 23:30 IST audit loop. Registered as daemon thread in main.py."""
    print("[Semester Enforcer] 12-Week Academic Cadence Daemon started.")
    init_semester_tables()
    while not stop_event.is_set():
        now = datetime.datetime.now()
        if now.hour == 23 and now.minute == 30:
            print(f"[Semester Enforcer] 23:30 nightly audit firing...")
            try:
                result = run_daily_audit()
                print(f"[Semester Enforcer] Result: {result.get('status')} | "
                      f"{result.get('course', '—')} | {result.get('xp_delta', 0):+d} XP")
            except Exception as e:
                print(f"[Semester Enforcer] Audit error: {e}")
            stop_event.wait(65)
        else:
            stop_event.wait(30)
    print("[Semester Enforcer] Daemon stopped.")


if __name__ == "__main__":
    import json
    print("=" * 60)
    print("  ANTIGRAVITY — 12-Week Semester Enforcer")
    print("=" * 60)
    init_semester_tables()
    target = get_today_target()
    print(f"\nToday: {target['weekday_name']} Week {target['week_number']}/12")
    print(f"Target: {target['course_emoji']} {target['course_name']}")
    print(f"Time left: {target['hours_remaining']}h {target['mins_remaining']}m")
    print("\nRunning audit (force=True)...")
    result = run_daily_audit(force=True)
    print(json.dumps(result, indent=2))
