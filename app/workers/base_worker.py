from sqlalchemy.orm import Session
from app.core.database import SessionLocal
from app.models.models import Notification, Template, DeliveryLog
from jinja2 import Template as JinjaTemplate
from datetime import datetime
from confluent_kafka import Consumer
from app.core.config import settings
import json
import logging

logger = logging.getLogger(__name__)

class BaseWorker:
    
    def __init__(self, topic: str, group_id: str):
        self.topic = topic
        self.consumer = Consumer({
            'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
            'group.id': group_id,
            'auto.offset.reset': 'earliest'
        })

    def send(self, data: dict, template: Template) -> bool:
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

            template = db.query(Template).filter(
                Template.id == data["template_id"]
            ).first()
            if not template:
                logger.error(f"Template {data['template_id']} not found")
                notification.status = "FAILED"
                db.commit()
                return

            success = self.send(data, template)

            notification.status = "SENT" if success else "FAILED"
            if success:
                notification.sent_at = datetime.utcnow()

            delivery_log = DeliveryLog(
                notification_id=notification.id,
                attempt_number=1,
                status=notification.status,
                attempted_at=datetime.utcnow(),
                error_message=None if success else f"{self.topic} delivery failed",
            )
            db.add(delivery_log)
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
            logger.info(f"Worker stopped")
        finally:
            self.consumer.close()