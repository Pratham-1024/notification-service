# Refactored
from app.workers.base_worker import BaseWorker
from app.models.models import Template
from jinja2 import Template as JinjaTemplate
from app.services.cache import CachedTemplate
import logging

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class PushWorker(BaseWorker):
    def __init__(self):
        super().__init__(
            topic='notifications.push',
            group_id='push-workers'
        )

    def send(self, data: dict, template: CachedTemplate) -> bool:
        try:
            variables = data.get("variables", {})
            rendered_title = JinjaTemplate(template.subject).render(**variables)
            rendered_body = JinjaTemplate(template.body).render(**variables)

            logger.info(f"[MOCK] Push sent to device: {data['recipient'][:20]}...")
            logger.info(f"[MOCK] Title: {rendered_title}, Body: {rendered_body[:50]}")
            return True
        except Exception as e:
            logger.error(f"FCM error: {e}")
            return False


if __name__ == "__main__":
    PushWorker().run()





# from confluent_kafka import Consumer, KafkaError
# from sqlalchemy.orm import Session
# from app.core.database import SessionLocal
# from app.core.config import settings
# from app.models.models import Notification, Template, DeliveryLog
# from jinja2 import Template as JinjaTemplate
# from datetime import datetime
# from uuid import uuid4
# import json
# import logging

# logger = logging.getLogger(__name__)
# logging.basicConfig(level=logging.INFO)


# consumer = Consumer({
#     'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
#     'group.id': 'push-workers',
#     'auto.offset.reset': 'earliest'
# })


# def send_push(device_token: str, title: str, body: str) -> bool:
#     try:
#         # FCM implementation would go here
#         # Requires firebase-admin SDK and a real device token
#         # For now we log and return True to simulate success
#         logger.info(f"[MOCK] Push notification sent to device: {device_token[:20]}...")
#         logger.info(f"[MOCK] Title: {title}, Body: {body[:50]}")
#         return True
#     except Exception as e:
#         logger.error(f"FCM error: {e}")
#         return False


# def process_message(data: dict):
#     db: Session = SessionLocal()

#     try:
#         # Step 1 — fetch notification
#         notification = db.query(Notification).filter(
#             Notification.id == data["notification_id"]
#         ).first()

#         if not notification:
#             logger.error(f"Notification {data['notification_id']} not found in DB — skipping")
#             return

#         # Step 2 — fetch template
#         template = db.query(Template).filter(
#             Template.id == data["template_id"]
#         ).first()

#         if not template:
#             logger.error(f"Template {data['template_id']} not found in DB — skipping")
#             notification.status = "FAILED"
#             db.commit()
#             return

#         # Step 3 — render title (subject) and body
#         variables = data.get("variables", {})
#         rendered_title = JinjaTemplate(template.subject).render(**variables)
#         rendered_body = JinjaTemplate(template.body).render(**variables)

#         # Step 4 — send push notification
#         success = send_push(
#             device_token=data["recipient"],
#             title=rendered_title,
#             body=rendered_body
#         )

#         # Step 5 — update notification status
#         notification.status = "SENT" if success else "FAILED"
#         if success:
#             notification.sent_at = datetime.utcnow()

#         # Step 6 — create DeliveryLog entry
#         delivery_log = DeliveryLog(
#             notification_id=notification.id,
#             attempt_number=1,
#             status=notification.status,
#             attempted_at=datetime.utcnow(),
#             error_message=None if success else "FCM delivery failed",
#         )

#         db.add(delivery_log)
#         db.commit()

#         logger.info(f"Notification {notification.id} → {notification.status}")

#     except Exception as e:
#         logger.error(f"Failed to process message {data.get('notification_id')}: {e}")
#         db.rollback()

#     finally:
#         db.close()


# def run():
#     consumer.subscribe(['notifications.push'])
#     logger.info("Push worker started — listening on notifications.push")

#     try:
#         while True:
#             msg = consumer.poll(1.0)
#             if msg is None:
#                 continue
#             if msg.error():
#                 logger.error(f"Consumer error: {msg.error()}")
#                 continue

#             data = json.loads(msg.value().decode('utf-8'))
#             logger.info(f"Processing notification: {data['notification_id']}")
#             process_message(data)

#     except KeyboardInterrupt:
#         logger.info("Push worker stopped")
#     finally:
#         consumer.close()


# if __name__ == "__main__":
#     run()


