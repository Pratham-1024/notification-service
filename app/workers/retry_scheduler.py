import logging
import time
from datetime import datetime, timedelta

from app.core.database import SessionLocal
from app.models.models import Notification
from app.services.kafka_producer import publish_notification

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

POLL_INTERVAL_SECONDS = 2
BATCH_SIZE = 50
# Must be longer than the API's worst-case publish time (flush timeout is 10s).
# Otherwise we would "recover" notifications the API is still publishing.
STALE_PENDING_SECONDS = 60


def claim_due(db) -> list[dict]:
    """Phase 1: lock due rows, mark them QUEUED, COMMIT, return plain copies."""
    now = datetime.utcnow()
    stale_before = now - timedelta(seconds=STALE_PENDING_SECONDS)

    retrying = (
        db.query(Notification)
        .filter(Notification.status == "RETRYING", Notification.next_retry_at <= now)
        .order_by(Notification.next_retry_at)
        .with_for_update(skip_locked=True)   # safe with several scheduler instances
        .limit(BATCH_SIZE)
        .all()
    )
    stuck = (
        db.query(Notification)
        .filter(Notification.status == "PENDING", Notification.created_at <= stale_before)
        .order_by(Notification.created_at)
        .with_for_update(skip_locked=True)
        .limit(BATCH_SIZE)
        .all()
    )

    claimed = []
    for n in retrying + stuck:
        claimed.append({
            "id": n.id,
            "channel": n.channel,
            "template_id": str(n.template_id),
            "recipient": n.recipient,
            "variables": n.variables or {},
            "original_status": n.status,
            "next_attempt": n.attempt_count + 1,
        })
        n.status = "QUEUED"
        n.next_retry_at = None
    db.commit()   # row locks released; the new state is visible before any message exists
    return claimed


def revert(db, c: dict) -> None:
    """Put a claimed row back where it was so a later poll tries again."""
    values = {"status": c["original_status"]}
    if c["original_status"] == "RETRYING":
        values["next_retry_at"] = datetime.utcnow()
    db.query(Notification).filter(
        Notification.id == c["id"],
        Notification.status == "QUEUED",   # never overwrite a state someone else moved on to
    ).update(values)


def requeue_due_notifications() -> int:
    db = SessionLocal()
    requeued = 0
    try:
        claimed = claim_due(db)

        # Phase 2: publish
        for i, c in enumerate(claimed):
            published = publish_notification(
                notification_id=str(c["id"]),
                channel=c["channel"],
                template_id=c["template_id"],
                recipient=c["recipient"],
                variables=c["variables"],
            )
            if published:
                requeued += 1
                kind = "retry" if c["original_status"] == "RETRYING" else "recovered stuck PENDING"
                logger.info(f"Requeued {c['id']} for attempt {c['next_attempt']} ({kind})")
            else:
                # Kafka is probably down: stop hammering it and put the rest back
                logger.warning(f"Kafka unavailable; reverting {len(claimed) - i} notification(s)")
                for rest in claimed[i:]:
                    revert(db, rest)
                db.commit()
                break

        return requeued

    except Exception as e:
        logger.error(f"Retry scheduler error: {e}")
        db.rollback()
        return requeued
    finally:
        db.close()


def run():
    logger.info(f"Retry scheduler started, polling every {POLL_INTERVAL_SECONDS}s")
    try:
        while True:
            requeue_due_notifications()
            time.sleep(POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logger.info("Retry scheduler stopped")


if __name__ == "__main__":
    run()