# Refactored
from app.workers.base_worker import BaseWorker, SendResult, is_retryable_status
from app.services.cache import CachedTemplate
from app.core.config import settings
from jinja2 import Template as JinjaTemplate
from twilio.rest import Client
import logging

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class SmsWorker(BaseWorker):
    def __init__(self):
        super().__init__(
            topic='notifications.sms',
            group_id='sms-workers'
        )

    def send(self, data: dict, template: CachedTemplate) -> SendResult:
        variables = data.get("variables", {})

        try:
            rendered_body = JinjaTemplate(template.body).render(**variables)
        except Exception as e:
            return SendResult(False, retryable=False, error=f"Template render error: {e}")

        try:
            client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
            message = client.messages.create(
                body=rendered_body,
                from_=settings.TWILIO_FROM_NUMBER,
                to=data["recipient"]
            )
            if message.sid:
                return SendResult(success=True)
            return SendResult(False, retryable=False, error="Twilio returned no message SID")
        except Exception as e:
            code = getattr(e, "status", None)    # TwilioRestException stores HTTP status here
            logger.error(f"Twilio error: {e}")
            return SendResult(False, retryable=is_retryable_status(code), error=f"Twilio error: {e}")


if __name__ == "__main__":
    SmsWorker().run()






# from confluent_kafka import Consumer, KafkaError
# from sqlalchemy.orm import Session
# from app.core.database import SessionLocal
# from app.core.config import settings
# from app.models.models import Notification, Template, DeliveryLog
# from jinja2 import Template as JinjaTemplate
# from twilio.rest import Client
# from datetime import datetime
# from uuid import uuid4
# import json
# import logging

# logger = logging.getLogger(__name__)
# logging.basicConfig(level=logging.INFO)


# consumer = Consumer({
#     'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
#     'group.id': 'sms-workers',
#     'auto.offset.reset': 'earliest'
# })


# def send_sms(to: str, body: str) -> bool:
#     try:
#         client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
#         message = client.messages.create(
#             body=body,
#             from_=settings.TWILIO_FROM_NUMBER,
#             to=to
#         )
#         return message.sid is not None
#     except Exception as e:
#         logger.error(f"Twilio error: {e}")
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

#         # Step 3 — render body only (SMS has no subject)
#         variables = data.get("variables", {})
#         rendered_body = JinjaTemplate(template.body).render(**variables)

#         # Step 4 — send SMS
#         success = send_sms(
#             to=data["recipient"],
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
#             error_message=None if success else "Twilio delivery failed",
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
#     consumer.subscribe(['notifications.sms'])
#     logger.info("SMS worker started — listening on notifications.sms")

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
#         logger.info("SMS worker stopped")
#     finally:
#         consumer.close()


# if __name__ == "__main__":
#     run()