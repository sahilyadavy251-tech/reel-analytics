"""Comments aur DM automation.

Sab kuch official Instagram API par: comment padhna, reply karna, hide karna,
aur comment par private reply (DM). Koi scraping nahi, koi private API nahi.

Meta ki shartein jo yahan code me enforce hoti hain:
  * ek comment par sirf EK private reply, aur comment ke 7 din ke andar
  * public auto-reply sirf jab rule me diya ho (spam se bachne ke liye)
  * ek user ko ek rule se cooldown window me dobara DM nahi
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .ig_client import IGClient, IGError
from .logging_setup import get_logger
from .models import AutomationLog, AutomationRule, IGComment
from .timeutil import utcnow

log = get_logger(__name__)

COMMENT_FIELDS = "id,text,timestamp,username,from,like_count,hidden,parent_id,media"
PRIVATE_REPLY_WINDOW = timedelta(days=7)


# --------------------------------------------------------------- API calls
def fetch_comments(client: IGClient, media_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Ek media ke top-level comments."""
    payload = client._request(
        f"{media_id}/comments", {"fields": COMMENT_FIELDS, "limit": min(limit, 50)}
    )
    return payload.get("data") or []


def reply_to_comment(client: IGClient, comment_id: str, text: str) -> dict[str, Any]:
    """Public reply — comment ke neeche dikhta hai."""
    return client.post(f"{comment_id}/replies", {"message": text})


def set_hidden(client: IGClient, comment_id: str, hidden: bool = True) -> dict[str, Any]:
    """Spam comment chhupana (delete se safe: wapas unhide ho sakta hai)."""
    return client.post(f"{comment_id}", {"hide": "true" if hidden else "false"})


def private_reply(client: IGClient, comment_id: str, text: str) -> dict[str, Any]:
    """Comment par DM — Meta ka 'Private Replies' endpoint.

    Ek comment par ek hi reply allowed hai, aur comment ke 7 din ke andar.
    """
    return client.post("me/messages", {"recipient": f'{{"comment_id":"{comment_id}"}}',
                                       "message": f'{{"text":{_json_str(text)}}}'})


def send_dm(client: IGClient, igsid: str, text: str) -> dict[str, Any]:
    """Open conversation me message (user ne pehle message kiya ho)."""
    return client.post("me/messages", {"recipient": f'{{"id":"{igsid}"}}',
                                       "message": f'{{"text":{_json_str(text)}}}'})


def _json_str(value: str) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


# --------------------------------------------------------------- storage
def is_own_comment(payload: dict[str, Any], own_username: str | None) -> bool:
    """Apne hi account ka comment/reply — ise reply karna infinite loop ban jata hai."""
    sender = payload.get("from") or {}
    if sender.get("self_ig_scoped_id"):
        return True
    username = (payload.get("username") or sender.get("username") or "").lower()
    return bool(own_username and username and username == own_username.lower())


def upsert_comment(session: Session, payload: dict[str, Any], account_id: str | None = None) -> IGComment:
    """Webhook ya fetch ka comment database me. Duplicate id safe hai.

    Instagram Login `id` bhejta hai, Facebook/Unified Login `comment_id` -
    dono shapes padhte hain.
    """
    comment_id = str(payload.get("id") or payload.get("comment_id") or "")
    row = session.get(IGComment, comment_id) if comment_id else None
    if row is None:
        row = IGComment(id=comment_id, seen_at=utcnow())

    author = payload.get("username")
    if not author and isinstance(payload.get("from"), dict):
        author = payload["from"].get("username")
    media = payload.get("media") or {}
    media_id = payload.get("media_id") or (media.get("id") if isinstance(media, dict) else None)

    row.account_id = account_id or row.account_id
    row.media_id = str(media_id) if media_id else row.media_id
    row.author = author or row.author
    row.author_id = (payload.get("from") or {}).get("id") or row.author_id
    row.text = payload.get("text") if payload.get("text") is not None else row.text
    if payload.get("timestamp"):
        row.created_at = _parse_dt(payload["timestamp"]) or row.created_at
    if payload.get("hidden") is not None:
        row.hidden = bool(payload["hidden"])
    session.merge(row)
    session.commit()
    return row


def _parse_dt(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


# --------------------------------------------------------------- rules
def match_rule(rules: Iterable[AutomationRule], text: str | None) -> AutomationRule | None:
    """Pehla enabled rule jo comment se match kare."""
    haystack = (text or "").lower()
    if not haystack:
        return None
    for rule in rules:
        if not rule.enabled or not rule.keyword:
            continue
        needle = rule.keyword.lower().strip()
        if (rule.match_type or "contains") == "exact":
            if haystack.strip() == needle:
                return rule
        elif needle in haystack:
            return rule
    return None


def _cooldown_active(session: Session, comment: IGComment, rule: AutomationRule) -> bool:
    """Ek hi user ko thodi der me dobara DM na jaye (spam se bachne ke liye)."""
    if not settings.automation_cooldown_hours or not comment.author:
        return False
    since = utcnow() - timedelta(hours=settings.automation_cooldown_hours)
    recent = session.execute(
        select(IGComment.id).where(
            IGComment.author == comment.author,
            IGComment.dm_sent_at.is_not(None),
            IGComment.dm_sent_at >= since,
            IGComment.id != comment.id,
        ).limit(1)
    ).first()
    return recent is not None


def _log(session: Session, rule_id: int | None, comment_id: str, action: str,
         status: str, detail: str | None = None) -> None:
    session.add(
        AutomationLog(rule_id=rule_id, comment_id=comment_id, action=action,
                      status=status, detail=detail, created_at=utcnow())
    )
    session.commit()


def run_rules_for_comment(session: Session, comment: IGComment,
                          client: IGClient | None = None) -> dict[str, Any]:
    """Ek comment par saare enabled rules chalao.

    Har action alag try me hai: DM fail ho jaye to public reply phir bhi jaye.
    """
    result: dict[str, Any] = {"matched": None, "actions": [], "errors": []}
    if not settings.automation_enabled:
        return result

    rules = session.execute(
        select(AutomationRule).where(AutomationRule.enabled.is_(True))
    ).scalars().all()
    rule = match_rule(rules, comment.text)
    if rule is None:
        return result
    result["matched"] = rule.id
    comment.rule_id = rule.id

    try:
        client = client or _client(session)
    except IGError as exc:
        result["errors"].append(str(exc))
        _log(session, rule.id, comment.id, "skip", "error", str(exc))
        return result

    if rule.public_reply and not comment.replied_at:
        try:
            reply_to_comment(client, comment.id, rule.public_reply)
            comment.reply_text = rule.public_reply
            comment.replied_at = utcnow()
            result["actions"].append("reply")
            _log(session, rule.id, comment.id, "reply", "ok")
        except IGError as exc:
            result["errors"].append(f"reply: {exc}")
            _log(session, rule.id, comment.id, "reply", "error", str(exc))

    if rule.dm_text and not comment.dm_sent_at:
        if comment.created_at and utcnow() - comment.created_at > PRIVATE_REPLY_WINDOW:
            result["errors"].append("dm: comment 7 din se purana hai")
            _log(session, rule.id, comment.id, "dm", "error", "outside 7-day window")
        elif _cooldown_active(session, comment, rule):
            result["actions"].append("dm-skipped-cooldown")
            _log(session, rule.id, comment.id, "skip", "ok", "cooldown")
        else:
            try:
                private_reply(client, comment.id, rule.dm_text)
                comment.dm_text = rule.dm_text
                comment.dm_sent_at = utcnow()
                result["actions"].append("dm")
                _log(session, rule.id, comment.id, "dm", "ok")
            except IGError as exc:
                result["errors"].append(f"dm: {exc}")
                _log(session, rule.id, comment.id, "dm", "error", str(exc))

    if rule.hide_comment and not comment.hidden:
        try:
            set_hidden(client, comment.id, True)
            comment.hidden = True
            result["actions"].append("hide")
            _log(session, rule.id, comment.id, "hide", "ok")
        except IGError as exc:
            result["errors"].append(f"hide: {exc}")
            _log(session, rule.id, comment.id, "hide", "error", str(exc))

    rule.hits = (rule.hits or 0) + 1
    session.merge(rule)
    session.merge(comment)
    session.commit()
    return result


def _client(session: Session) -> IGClient:
    from .sync import get_client

    return get_client(session)


# --------------------------------------------------------------- webhook
def handle_webhook_event(session: Session, change: dict[str, Any]) -> dict[str, Any]:
    """Ek webhook change (field=comments) process karo."""
    value = change.get("value") or {}
    if change.get("field") not in ("comments", "live_comments"):
        return {"ignored": change.get("field")}

    from .models import Account

    own = session.execute(select(Account.username).limit(1)).scalar()
    if is_own_comment(value, own):
        return {"ignored": "own comment"}

    comment = upsert_comment(session, value)
    if not comment.text:
        return {"ignored": "empty comment"}
    if comment.replied_at or comment.dm_sent_at:
        # Meta retry: pehle hi reply/DM ja chuka hai, dobara mat bhejo
        return {"ignored": "already handled"}
    outcome = run_rules_for_comment(session, comment)
    log.info("Webhook comment %s -> matched=%s actions=%s", comment.id,
             outcome.get("matched"), outcome.get("actions"))
    return outcome
