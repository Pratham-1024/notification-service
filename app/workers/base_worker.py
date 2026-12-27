from sqlalchemy.orm import Session
from app.core.database import SessionLocal
from app.models.models import Notification, DeliveryLog
from app.services.cache import get_template, CachedTemplate
from datetime import datetime, timedelta
from dataclasses import dataclass
from typing import Optional
from confluent_kafka import Consumer
from app.core.config import settings
import json
import logging

logger = logging.getLogger(__name__)


@dataclass
class SendResult:
    success: bool
    retryable: bool = False
    error: Optional[str] = None


def is_retryable_status(status: Optional[int]) -> bool:
    """Transient failures are worth retrying; permanent ones are not."""
    if status is None:        # no HTTP response at all: network error or timeout
        return True
    return status == 429 or status >= 500


class BaseWorker:
    RETRY_DELAYS = [1, 10, 60]  # seconds; 3 retries = 4 attempts in total

    def __init__(self, topic: str, group_id: str):
        self.topic = topic
        self.consumer = Consumer({
            'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
            'group.id': group_id,
            'auto.offset.reset': 'earliest'
        })

    def send(self, data: dict, template: CachedTemplate) -> SendResult:
        raise NotImplementedError("Subclasses must implement send()")

    def process_message(self, data: dict):
        db: Session = SessionLocal()
        try:
            notification = db.query(Notification).filter(
                Notification.id == data["notification_id"]
            ).first()
            if not notification:
                logger.error(f"Notification {data['notification_id']} not found")
                return

            # Safety net for at-least-once delivery: never send twice
            if notification.status == "SENT":
                logger.info(f"Notification {notification.id} already SENT, skipping")
                return

            template = get_template(db, data["template_id"])
            if not template:
                logger.error(f"Template {data['template_id']} not found")
                notification.status = "FAILED"
                notification.next_retry_at = None
                db.commit()
                return

            attempt = notification.attempt_count + 1
            data["attempt"] = attempt

            result = self.send(data, template)

            notification.attempt_count = attempt

            db.add(DeliveryLog(
                notification_id=notification.id,
                attempt_number=attempt,
                status="SENT" if result.success else "FAILED",
                attempted_at=datetime.utcnow(),
                error_message=None if result.success else result.error,
            ))

            if result.success:
                notification.status = "SENT"
                notification.sent_at = datetime.utcnow()
                notification.next_retry_at = None
            elif result.retryable and attempt <= len(self.RETRY_DELAYS):
                delay = self.RETRY_DELAYS[attempt - 1]
                notification.status = "RETRYING"
                notification.next_retry_at = datetime.utcnow() + timedelta(seconds=delay)
                logger.warning(
                    f"Notification {notification.id} attempt {attempt} failed "
                    f"({result.error}); retrying in {delay}s"
                )
            else:
                notification.status = "FAILED"
                notification.next_retry_at = None
                logger.error(
                    f"Notification {notification.id} failed permanently "
                    f"after {attempt} attempt(s): {result.error}"
                )

            db.commit()
            logger.info(f"Notification {notification.id} → {notification.status}")

        except Exception as e:
            logger.error(f"Failed to process {data.get('notification_id')}: {e}")
            db.rollback()
        finally:
            db.close()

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
                data = json.loads(msg.value().decode('utf-8'))
                logger.info(f"Processing notification: {data['notification_id']}")
                self.process_message(data)
        except KeyboardInterrupt:
            logger.info("Worker stopped")
        finally:
            self.consumer.close()