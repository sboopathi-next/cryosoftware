from typing import Optional
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Depends

from engine.auth import verify_token

router = APIRouter(tags=["Gmail HDFC Bank Auto-Sync"])


class ReviewConfirmPayload(BaseModel):
    gmail_message_id: str
    category: str


@router.get("/api/finance/gmail/status")
def gmail_sync_status(authenticated: bool = Depends(verify_token)):
    try:
        from engine.gmail_bank_sync import get_sync_status
        return get_sync_status()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/finance/gmail/sync_now")
def gmail_sync_now(authenticated: bool = Depends(verify_token)):
    """Manually trigger an immediate Gmail check (acts as the manual 'webhook' trigger)."""
    try:
        from engine.gmail_bank_sync import sync_hdfc_emails
        return sync_hdfc_emails()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/finance/gmail/review_queue")
def gmail_review_queue(authenticated: bool = Depends(verify_token)):
    try:
        from engine.gmail_bank_sync import get_review_queue
        return {"items": get_review_queue()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/finance/gmail/review/confirm")
def gmail_review_confirm(payload: ReviewConfirmPayload, authenticated: bool = Depends(verify_token)):
    try:
        from engine.gmail_bank_sync import confirm_review
        return confirm_review(payload.gmail_message_id, payload.category)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
