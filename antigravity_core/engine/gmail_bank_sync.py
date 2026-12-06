"""
gmail_bank_sync.py — HDFC Bank Email → Finance Auto-Logger (Gmail OAuth2)
===========================================================================
Polls Gmail (read-only OAuth2 scope) for HDFC InstaAlerts / credit-card
emails, parses debit/credit transactions out of the email body, and logs
them straight into Antigravity Finance — debits as expenses (via
services.finance_service), credits into a lightweight income log.

Design notes:
  - No Google Cloud Pub/Sub / public webhook required — this runs as a
    background polling loop (same pattern as canvas_reminder.py /
    semester_enforcer.py), checking Gmail every POLL_INTERVAL_SECONDS.
  - Dedup is keyed on the Gmail message id (not the bank's own transaction
    reference), stored in finance_gmail_tx_log, so a message is NEVER
    processed twice even if HDFC's own ref numbers collide or are missing.
  - Payee -> category learning: once a payee is categorized (by keyword
    match, AI guess, or manual user review), the mapping is saved in
    finance_payee_categories and reused forever after — the AI/keyword
    classifier is never re-invoked for a payee you've already resolved.

One-time setup:
  1. Google Cloud Console -> new project -> enable "Gmail API".
  2. Credentials -> OAuth client ID -> Desktop app. Copy client id/secret
     into .env as GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET.
  3. Run:  python antigravity_core/engine/reauth_gmail.py
     (opens a browser consent screen, writes GMAIL_REFRESH_TOKEN to .env
     and gmail_token.json under antigravity_core/data/.)
"""

import os
import sys
import re
import base64
import asyncio
import datetime
import threading
import time
from typing import Dict, Any, List, Optional, Tuple

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
_CORE_DIR   = os.path.dirname(_ENGINE_DIR)
_ROOT_DIR   = os.path.dirname(_CORE_DIR)
for _p in [_ROOT_DIR, _CORE_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_ROOT_DIR, ".env"))
except Exception:
    pass

from engine.database import get_db_connection

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']
HDFC_SENDERS = ["alerts@hdfcbank.net", "alerts@hdfcbank.bank.in"]
POLL_INTERVAL_SECONDS = 300  # 5 minutes — plenty for a personal-finance alert feed
VALID_CATEGORIES = ["Needs", "House", "Loan", "Debt", "Food", "Transport",
                     "Health", "Lifestyle", "Education", "Savings"]


# ── OAuth2 / Gmail Service ───────────────────────────────────────────────────

def find_file(filename: str) -> Optional[str]:
    candidates = [
        os.path.join(os.getcwd(), filename),
        os.path.join(_ROOT_DIR, filename),
        os.path.join(_CORE_DIR, filename),
        os.path.join(_ENGINE_DIR, filename),
        os.path.join(_CORE_DIR, "data", filename),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def get_gmail_service():
    """Build and return (service, error_message). service is None if auth fails."""
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
    except ImportError as e:
        return None, f"Missing Google libraries: {e}. Run: pip install google-auth-oauthlib google-api-python-client"

    client_id     = os.getenv("GMAIL_CLIENT_ID", "").strip()
    client_secret = os.getenv("GMAIL_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("GMAIL_REFRESH_TOKEN", "").strip()

    token_path = find_file("gmail_token.json") or os.path.join(_CORE_DIR, "data", "gmail_token.json")
    creds = None

    if os.path.exists(token_path):
        try:
            creds = Credentials.from_authorized_user_file(token_path, SCOPES)
        except Exception as e:
            print(f"[GmailSync] Warning reading {token_path}: {e}")
            creds = None

    if not creds or not creds.valid:
        r_token = (creds.refresh_token if creds else None) or refresh_token
        c_id    = (creds.client_id if creds else None) or client_id
        c_sec   = (creds.client_secret if creds else None) or client_secret

        if not r_token:
            return None, "GMAIL_REFRESH_TOKEN is missing. Run antigravity_core/engine/reauth_gmail.py once to generate it."
        if not c_id or not c_sec:
            return None, "GMAIL_CLIENT_ID or GMAIL_CLIENT_SECRET is missing in .env."

        try:
            creds = Credentials(
                token=None,
                refresh_token=r_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=c_id,
                client_secret=c_sec,
                scopes=SCOPES,
            )
            creds.refresh(Request())
        except Exception as e:
            return None, f"Gmail OAuth token refresh failed: {e}"

    if not creds or not creds.valid:
        return None, "Gmail credentials invalid after all attempts. Please re-run reauth_gmail.py."

    try:
        service = build('gmail', 'v1', credentials=creds)
        return service, None
    except Exception as e:
        return None, f"Failed to build Gmail API client: {e}"


# ── Local bookkeeping tables (dedup, sync state, learned payee categories, income) ──

def _ensure_tables():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS finance_gmail_tx_log (
            gmail_message_id TEXT PRIMARY KEY,
            direction        TEXT,
            amount           REAL,
            payee            TEXT,
            category         TEXT,
            category_source  TEXT,
            needs_review     INTEGER DEFAULT 0,
            expense_id       INTEGER,
            income_id        INTEGER,
            txn_date         TEXT,
            raw_snippet      TEXT,
            processed_at     TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS finance_payee_categories (
            payee_key   TEXT PRIMARY KEY,
            payee_label TEXT,
            category    TEXT NOT NULL,
            updated_at  TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS finance_income (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            amount       REAL NOT NULL,
            source       TEXT,
            description  TEXT,
            income_date  TEXT,
            logged_at    TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS finance_gmail_sync_state (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    conn.commit()
    conn.close()


def _get_sync_state(key: str, default: str = "") -> str:
    conn = get_db_connection()
    row = conn.execute("SELECT value FROM finance_gmail_sync_state WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row else default


def _set_sync_state(key: str, value: str):
    conn = get_db_connection()
    conn.execute("""
        INSERT INTO finance_gmail_sync_state (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (key, value))
    conn.commit()
    conn.close()


# ── Payee -> Category resolution (learned map -> keyword -> free AI -> default) ──

def _normalize_payee(payee: str) -> str:
    return re.sub(r'\s+', ' ', (payee or "").strip()).upper()


def _lookup_learned_category(payee: str) -> Optional[str]:
    key = _normalize_payee(payee)
    if not key:
        return None
    conn = get_db_connection()
    row = conn.execute("SELECT category FROM finance_payee_categories WHERE payee_key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row else None


def _save_learned_category(payee: str, category: str):
    key = _normalize_payee(payee)
    if not key:
        return
    now_ts = datetime.datetime.now().isoformat()
    conn = get_db_connection()
    conn.execute("""
        INSERT INTO finance_payee_categories (payee_key, payee_label, category, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(payee_key) DO UPDATE SET category = excluded.category, updated_at = excluded.updated_at
    """, (key, payee.strip(), category, now_ts))
    conn.commit()
    conn.close()


def _keyword_guess_category(payee: str) -> Optional[str]:
    """Reuses the existing free keyword categorizer from bank_sync_service.
    Returns None when it falls through to that function's own 'Needs' default
    (i.e. no real keyword matched) so the caller knows to try the AI fallback."""
    try:
        from services.bank_sync_service import bank_sync_service
        category, _is_fixed = bank_sync_service._categorize_description(payee, 0.0)
        if category and category != "Needs":
            return category
    except Exception as e:
        print(f"[GmailSync] Keyword categorizer error: {e}")
    return None


def _ai_guess_category(payee: str) -> Optional[str]:
    """Free-tier Groq LLM guess — only called once per unseen payee, ever."""
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not groq_key or not payee:
        return None
    try:
        from services.ai_service import execute_groq_chat_with_fallback
        prompt = (
            f"Classify this UPI payment payee/merchant name into EXACTLY ONE of these "
            f"categories: {', '.join(VALID_CATEGORIES)}.\n"
            f"Payee: \"{payee}\"\n"
            f"Reply with ONLY the single category word, nothing else."
        )
        result = asyncio.run(execute_groq_chat_with_fallback(
            groq_key=groq_key,
            requested_model="llama-3.1-8b-instant",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=8,
        ))
        if result.get("status") == "success":
            guess = (result.get("content") or "").strip().strip(".").title()
            for cat in VALID_CATEGORIES:
                if cat.lower() == guess.lower():
                    return cat
    except Exception as e:
        print(f"[GmailSync] AI category guess error: {e}")
    return None


def resolve_category(payee: str) -> Tuple[str, str, bool]:
    """Returns (category, source, needs_review). Checks the learned map FIRST
    so a payee is never re-classified (by keyword or AI) once resolved."""
    if not payee:
        return "Needs", "default", True

    learned = _lookup_learned_category(payee)
    if learned:
        return learned, "learned", False

    kw = _keyword_guess_category(payee)
    if kw:
        _save_learned_category(payee, kw)
        return kw, "keyword", False

    ai = _ai_guess_category(payee)
    if ai:
        _save_learned_category(payee, ai)
        return ai, "ai", True  # still flagged so the user can confirm/correct the AI guess once

    return "Needs", "default", True


# ── Email parsing ────────────────────────────────────────────────────────────

_AMOUNT_RE    = re.compile(r'(?:Rs\.?|INR)\s*([\d,]+\.\d{2})', re.IGNORECASE)
_DATE_RE      = re.compile(r'on\s+(\d{2}[/-]\d{2}[/-]\d{2,4})', re.IGNORECASE)
_VPA_NAME_RE  = re.compile(r'towards\s+VPA\s+[^\(]*\(([^)]+)\)', re.IGNORECASE)
_CARD_NAME_RE = re.compile(r'on\s+your\s+(.+?)\s+credit\s+card', re.IGNORECASE)


def _parse_date(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    try:
        parts = re.split(r'[/-]', raw)
        day, month, year = parts[0], parts[1], parts[2]
        if len(year) == 2:
            year = "20" + year
        return f"{year}-{month.zfill(2)}-{day.zfill(2)}"
    except Exception:
        return None


def parse_hdfc_email(subject: str, body_text: str) -> Dict[str, Any]:
    """Classifies an HDFC alert email body into a structured transaction dict."""
    text = f"{subject}\n{body_text}"
    lower = text.lower()

    amount_match = _AMOUNT_RE.search(text)
    amount = float(amount_match.group(1).replace(",", "")) if amount_match else None
    date_match = _DATE_RE.search(text)
    txn_date = _parse_date(date_match.group(1)) if date_match else None

    direction = None
    payee = None

    if "credit card" in lower and ("received payment" in lower or "payment of" in lower):
        # Paying down your OWN credit card bill — cash leaves your bank account.
        direction = "debit"
        card_match = _CARD_NAME_RE.search(text)
        card_name = card_match.group(1).strip() if card_match else "Credit Card"
        payee = f"{card_name} Credit Card Bill"
    elif re.search(r'debited from\s+(?:your\s+)?account', lower):
        direction = "debit"
        vpa_match = _VPA_NAME_RE.search(text)
        payee = vpa_match.group(1).strip() if vpa_match else "Account Transfer"
    elif re.search(r'credited to\s+(?:your\s+)?account', lower) or "amount credited" in lower or re.search(r'credited with\s+(?:rs\.?|inr)', lower):
        direction = "credit"
        vpa_match = _VPA_NAME_RE.search(text)
        payee = vpa_match.group(1).strip() if vpa_match else "Account Credit"

    return {
        "direction": direction,
        "amount": amount,
        "payee": payee,
        "txn_date": txn_date or datetime.date.today().isoformat(),
        "raw_snippet": body_text[:400],
    }


# ── Gmail message fetch/decode ──────────────────────────────────────────────

def _b64url_decode(data: str) -> str:
    data = data.replace('-', '+').replace('_', '/')
    padding = len(data) % 4
    if padding:
        data += '=' * (4 - padding)
    try:
        return base64.b64decode(data).decode('utf-8', errors='ignore')
    except Exception:
        return ''


def _find_mime_part(payload: dict, mime_target: str) -> Optional[str]:
    if payload.get('mimeType') == mime_target and payload.get('body', {}).get('data'):
        return payload['body']['data']
    for part in payload.get('parts', []) or []:
        found = _find_mime_part(part, mime_target)
        if found:
            return found
    return None


def _extract_plain_text(payload: dict) -> str:
    data = _find_mime_part(payload, 'text/plain')
    if data:
        return _b64url_decode(data)
    data = _find_mime_part(payload, 'text/html')
    if data:
        return re.sub(r'<[^<]+?>', ' ', _b64url_decode(data))
    data = (payload.get('body') or {}).get('data')
    return _b64url_decode(data) if data else ''


def _get_header(headers: List[dict], name: str) -> str:
    for h in headers or []:
        if h.get('name', '').lower() == name.lower():
            return h.get('value', '')
    return ''


# ── Core sync routine ────────────────────────────────────────────────────────

def sync_hdfc_emails(max_results: int = 25) -> Dict[str, Any]:
    _ensure_tables()
    service, err = get_gmail_service()
    if err:
        return {"status": "error", "message": err}

    query = " OR ".join(f"from:{s}" for s in HDFC_SENDERS) + " newer_than:3d"
    summary = {"status": "success", "checked": 0, "new": 0, "logged_debit": 0,
               "logged_credit": 0, "needs_review": 0, "errors": []}

    try:
        resp = service.users().messages().list(userId='me', q=query, maxResults=max_results).execute()
        messages = resp.get('messages', []) or []
    except Exception as e:
        return {"status": "error", "message": f"Gmail search failed: {e}"}

    conn = get_db_connection()
    already_seen = {r[0] for r in conn.execute("SELECT gmail_message_id FROM finance_gmail_tx_log").fetchall()}
    conn.close()

    for m in messages:
        msg_id = m['id']
        summary["checked"] += 1
        if msg_id in already_seen:
            continue
        summary["new"] += 1

        try:
            full = service.users().messages().get(userId='me', id=msg_id, format='full').execute()
            headers = full.get('payload', {}).get('headers', [])
            subject = _get_header(headers, 'Subject')
            body_text = _extract_plain_text(full.get('payload', {}))

            parsed = parse_hdfc_email(subject, body_text)
            direction = parsed["direction"]
            amount = parsed["amount"]
            payee = parsed["payee"]
            needs_review = False
            category = None
            expense_id = None
            income_id = None

            if direction == "debit" and amount:
                category, _source, needs_review = resolve_category(payee)
                try:
                    from services.finance_service import finance_service
                    res = finance_service.log_expense(
                        amount=amount,
                        category=category,
                        description=f"[HDFC] {payee}",
                        person_tag=payee or "",
                        expense_date=parsed["txn_date"],
                    )
                    expense_id = res.get("expense_id")
                except Exception as log_err:
                    summary["errors"].append(f"{msg_id}: expense log failed: {log_err}")
                summary["logged_debit"] += 1
            elif direction == "credit" and amount:
                now_ts = datetime.datetime.now().isoformat()
                conn = get_db_connection()
                cur = conn.execute("""
                    INSERT INTO finance_income (amount, source, description, income_date, logged_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (amount, payee or "HDFC Credit", f"[HDFC] {payee or 'Credit'}", parsed["txn_date"], now_ts))
                income_id = cur.lastrowid
                conn.commit()
                conn.close()
                summary["logged_credit"] += 1
            else:
                needs_review = True  # Unparseable / ambiguous — surfaced for manual look

            if needs_review:
                summary["needs_review"] += 1

            conn = get_db_connection()
            conn.execute("""
                INSERT OR REPLACE INTO finance_gmail_tx_log
                (gmail_message_id, direction, amount, payee, category, category_source,
                 needs_review, expense_id, income_id, txn_date, raw_snippet, processed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (msg_id, direction or "unknown", amount, payee, category,
                  "learned" if category else None, 1 if needs_review else 0,
                  expense_id, income_id, parsed["txn_date"], parsed["raw_snippet"],
                  datetime.datetime.now().isoformat()))
            conn.commit()
            conn.close()
        except Exception as e:
            summary["errors"].append(f"{msg_id}: {e}")

    _set_sync_state("last_synced_at", datetime.datetime.now().isoformat())
    return summary


def get_sync_status() -> Dict[str, Any]:
    _ensure_tables()
    conn = get_db_connection()
    pending = conn.execute(
        "SELECT COUNT(*) FROM finance_gmail_tx_log WHERE needs_review = 1"
    ).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM finance_gmail_tx_log").fetchone()[0]
    recent = [dict(zip(
        ["gmail_message_id", "direction", "amount", "payee", "category", "needs_review", "txn_date", "processed_at"],
        r
    )) for r in conn.execute("""
        SELECT gmail_message_id, direction, amount, payee, category, needs_review, txn_date, processed_at
        FROM finance_gmail_tx_log ORDER BY processed_at DESC LIMIT 15
    """).fetchall()]
    conn.close()
    _, conn_err = get_gmail_service()
    return {
        "connected": conn_err is None,
        "connection_error": conn_err,
        "last_synced_at": _get_sync_state("last_synced_at", ""),
        "total_logged": total,
        "pending_review": pending,
        "recent": recent,
    }


def get_review_queue() -> List[Dict[str, Any]]:
    _ensure_tables()
    conn = get_db_connection()
    rows = conn.execute("""
        SELECT gmail_message_id, direction, amount, payee, category, txn_date, raw_snippet
        FROM finance_gmail_tx_log WHERE needs_review = 1 ORDER BY processed_at DESC
    """).fetchall()
    conn.close()
    return [dict(zip(
        ["gmail_message_id", "direction", "amount", "payee", "category", "txn_date", "raw_snippet"], r
    )) for r in rows]


def confirm_review(gmail_message_id: str, category: str) -> Dict[str, Any]:
    """User confirms/corrects a payee's category. Persists it to the learned
    map (so it's never asked again) and updates the already-logged expense."""
    category = category.strip().title()
    if category not in VALID_CATEGORIES:
        return {"status": "error", "message": f"'{category}' is not a valid category."}

    conn = get_db_connection()
    row = conn.execute(
        "SELECT payee, expense_id FROM finance_gmail_tx_log WHERE gmail_message_id = ?",
        (gmail_message_id,)
    ).fetchone()
    if not row:
        conn.close()
        return {"status": "error", "message": "Transaction not found."}
    payee, expense_id = row

    conn.execute(
        "UPDATE finance_gmail_tx_log SET category = ?, needs_review = 0 WHERE gmail_message_id = ?",
        (category, gmail_message_id)
    )
    if expense_id:
        conn.execute("UPDATE finance_expenses SET category = ? WHERE id = ?", (category, expense_id))
    conn.commit()
    conn.close()

    if payee:
        _save_learned_category(payee, category)

    return {"status": "success", "payee": payee, "category": category}


# ── Background polling daemon ───────────────────────────────────────────────

def run_gmail_bank_sync_loop(stop_event: threading.Event):
    """Checks Gmail for new HDFC alert emails every POLL_INTERVAL_SECONDS."""
    print("[GmailSync] HDFC email auto-sync daemon started.")
    _ensure_tables()
    while not stop_event.is_set():
        try:
            result = sync_hdfc_emails()
            if result.get("status") == "success" and result.get("new", 0) > 0:
                print(f"[GmailSync] Processed {result['new']} new email(s): "
                      f"{result['logged_debit']} debit, {result['logged_credit']} credit, "
                      f"{result['needs_review']} need review.")
            elif result.get("status") == "error":
                print(f"[GmailSync] {result.get('message')}")
        except Exception as e:
            print(f"[GmailSync] Unexpected error: {e}")

        for _ in range(POLL_INTERVAL_SECONDS):
            if stop_event.is_set():
                break
            time.sleep(1)
