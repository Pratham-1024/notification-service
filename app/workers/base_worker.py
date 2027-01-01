from sqlalchemy.orm import Session
from app.core.database import SessionLocal
from app.models.models import Notification, DeliveryLog
from app.services.cache import get_template, CachedTemplate
from app.services.kafka_producer import publish_to_dlq, publish_poison_to_dlq
from datetime import datetime, timedelta
from dataclasses import dataclass
from typing import Optional
from confluent_kafka import Consumer, KafkaException
from app.core.config import settings
import json
import logging

logger = logging.getLogger(__name__)


@dataclass
class SendResult:
    success: bool
    retryable: bool = False
    error: Optional[str] = None


@dataclass
class Outcome:
    status: str                          # "SENT", "RETRYING" or "DEAD"
    retry_delay: Optional[int] = None    # seconds, only for RETRYING
    dead_reason: Optional[str] = None    # "permanent" or "retries_exhausted", only for DEAD


def decide_outcome(result: SendResult, attempt: int, retry_delays: list[int]) -> Outcome:
    if result.success:
        return Outcome(status="SENT")

    if result.retryable and attempt <= len(retry_delays):
        return Outcome(status="RETRYING", retry_delay=retry_delays[attempt - 1])

    reason = "retries_exhausted" if result.retryable else "permanent"
    return Outcome(status="DEAD", dead_reason=reason)




def is_retryable_status(status: Optional[int]) -> bool:
    """Transient failures are worth retrying; permanent ones are not."""
    if status is None:        # no HTTP response at all: network error or timeout
        return True
    return status == 429 or status >= 500


class BaseWorker:
    RETRY_DELAYS = [1, 10, 60]  # seconds; 3 retries = 4 attempts in total
    REQUIRED_FIELDS = ("notification_id", "template_id", "recipient")

    def __init__(self, topic: str, group_id: str):
        self.topic = topic
        self.consumer = Consumer({
            'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
            'group.id': group_id,
            'auto.offset.reset': 'earliest',
            # Offsets are stored only when we say so (after processing).
            # Auto-commit stays on, but it only commits stored offsets.
            'enable.auto.offset.store': False,
        })

    def send(self, data: dict, template: CachedTemplate) -> SendResult:
        raise NotImplementedError("Subclasses must implement send()")



    def _announce_dead(self, notification_id, channel, template_id,
                       attempts, reason, error):
        # Called only AFTER the DEAD status is committed, so a failed publish
        # loses nothing: the database already records what happened.
        ok = publish_to_dlq(
            notification_id=str(notification_id),
            channel=channel,
            template_id=template_id,
            attempts=attempts,
            reason=reason,
            error=error or "unknown error",
        )
        if not ok:
            logger.error(f"Failed to publish {notification_id} to DLQ (status is DEAD in DB)")



    def process_message(self, data: dict):
        db: Session = SessionLocal()
        try:
            # 1. fetch notification
            notification = db.query(Notification).filter(
                Notification.id == data["notification_id"]
            ).first()
            if not notification:
                logger.error(f"Notification {data['notification_id']} not found")
                return

            # 2. a message is only valid while the notification is waiting to be sent
            if notification.status not in ("PENDING", "QUEUED"):
                logger.info(
                    f"Notification {notification.id} is {notification.status}, skipping"
                )
                return

            # Plain copies: after commit() the ORM object expires and touching
            # it triggers a silent re-query.
            notification_id = notification.id
            channel = getattr(notification.channel, "value", notification.channel)
            template_id = str(notification.template_id)

            # 3. template via cache; missing is a permanent error
            template = get_template(db, data["template_id"])
            if not template:
                logger.error(f"Template {data['template_id']} not found")
                attempts = notification.attempt_count
                notification.status = "DEAD"
                notification.next_retry_at = None
                db.commit()
                self._announce_dead(
                    notification_id, channel, template_id,
                    attempts, "permanent", "template not found",
                )
                return

            # 4. attempt number
            attempt = notification.attempt_count + 1
            data["attempt"] = attempt

            # 5. send
            result = self.send(data, template)

            # 6. record the attempt
            notification.attempt_count = attempt

            # 7. delivery log: describes the attempt, so FAILED stays FAILED
            db.add(DeliveryLog(
                notification_id=notification_id,
                attempt_number=attempt,
                status="SENT" if result.success else "FAILED",
                attempted_at=datetime.utcnow(),
                error_message=result.error,
            ))

            # 8. decide the outcome (pure logic), then apply it to the row
            outcome = decide_outcome(result, attempt, self.RETRY_DELAYS)

            dead_reason = None     # set only when the notification becomes DEAD
            dead_error = None

            if outcome.status == "SENT":
                notification.status = "SENT"
                notification.sent_at = datetime.utcnow()
                notification.next_retry_at = None
            elif outcome.status == "RETRYING":
                notification.status = "RETRYING"
                notification.next_retry_at = datetime.utcnow() + timedelta(
                    seconds=outcome.retry_delay
                )
            else:
                notification.status = "DEAD"
                notification.next_retry_at = None
                dead_reason = outcome.dead_reason
                dead_error = result.error

            final_status = notification.status


            # 9. commit first
            db.commit()

            # 10. then publish; DEAD is already saved
            if dead_reason:
                self._announce_dead(
                    notification_id, channel, template_id,
                    attempt, dead_reason, dead_error,
                )

            logger.info(
                f"Notification {notification_id} attempt {attempt} → {final_status}"
            )

        except Exception as e:
            logger.error(f"Failed to process {data.get('notification_id')}: {e}")
            db.rollback()
        finally:
            db.close()

    def _parse(self, msg) -> dict:
        # UnicodeDecodeError and json.JSONDecodeError are both ValueErrors
        raw = msg.value()
        if raw is None:
            raise ValueError("message has no value")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("message is not a JSON object")
        missing = [f for f in self.REQUIRED_FIELDS if f not in data]
        if missing:
            raise ValueError(f"missing required fields: {missing}")
        return data

    def _announce_poison(self, msg, error):
        key = msg.key()
        if isinstance(key, bytes):
            key = key.decode("utf-8", errors="replace")
        ok = publish_poison_to_dlq(
            source_topic=msg.topic(),
            partition=msg.partition(),
            offset=msg.offset(),
            key=key,
            size=len(msg.value() or b""),
            error=str(error),
        )
        if not ok:
            # The pointer must survive in the logs even if the DLQ publish fails
            logger.error(
                f"Poison message not published to DLQ: "
                f"{msg.topic()}[{msg.partition()}]@{msg.offset()}: {error}"
            )

    def _store_offset(self, msg):
        try:
            self.consumer.store_offsets(msg)
        except KafkaException as e:
            # e.g. a rebalance took the partition away; the new owner redelivers
            logger.warning(
                f"Could not store offset for "
                f"{msg.topic()}[{msg.partition()}]@{msg.offset()}: {e}"
            )

    def run(self):
        self.consumer.subscribe([self.topic])
        logger.info(f"Worker started — listening on {self.topic}")
        try:
            while True:
                msg = self.consumer.poll(1.0)
                if msg is None:
                    continue
                if msg.error():
                    logger.error(f"Consumer error: {msg.error()}")
                    continue

                try:
                    data = self._parse(msg)
                except ValueError as e:
                    logger.error(
                        f"Poison message at {msg.topic()}[{msg.partition()}]@{msg.offset()}: {e}"
                    )
                    self._announce_poison(msg, e)
                    self._store_offset(msg)
                    continue

                logger.info(f"Processing notification: {data['notification_id']}")
                self.process_message(data)
                self._store_offset(msg)
        except KeyboardInterrupt:
            logger.info("Worker stopped")
        finally:
            self.consumer.close()