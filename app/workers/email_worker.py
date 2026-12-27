# Refactored

from app.workers.base_worker import BaseWorker, SendResult, is_retryable_status
from app.services.cache import CachedTemplate
from app.core.config import settings
from jinja2 import Template as JinjaTemplate
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail
import logging

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


class EmailWorker(BaseWorker):
    def __init__(self):
        super().__init__(
            topic='notifications.email',
            group_id='email-workers'
        )

    def send(self, data: dict, template: CachedTemplate) -> SendResult:
        variables = data.get("variables", {})

        # A rendering problem is our bug, so retrying can never fix it
        try:
            rendered_subject = JinjaTemplate(template.subject).render(**variables)
            rendered_body = JinjaTemplate(template.body).render(**variables)
        except Exception as e:
            return SendResult(False, retryable=False, error=f"Template render error: {e}")

        try:
            sg = SendGridAPIClient(settings.SENDGRID_API_KEY)
            message = Mail(
                from_email=settings.SENDGRID_FROM_EMAIL,
                to_emails=data["recipient"],
                subject=rendered_subject,
                plain_text_content=rendered_body
            )
            response = sg.send(message)
            if response.status_code in [200, 201, 202]:
                return SendResult(success=True)
            return SendResult(
                False,
                retryable=is_retryable_status(response.status_code),
                error=f"SendGrid returned {response.status_code}",
            )
        except Exception as e:
            code = getattr(e, "status_code", None)   # None for plain network errors
            logger.error(f"SendGrid error: {e}")
            return SendResult(False, retryable=is_retryable_status(code), error=f"SendGrid error: {e}")


if __name__ == "__main__":
    EmailWorker().run()

















# from confluent_kafka import Consumer, KafkaError
# from sqlalchemy.orm import Session
# from app.core.database import SessionLocal
# from app.core.config import settings
# from app.models.models import Notification, Template, DeliveryLog
# from jinja2 import Template as JinjaTemplate
# from sendgrid import SendGridAPIClient
# from sendgrid.helpers.mail import Mail
# from datetime import datetime
# from uuid import uuid4
# import json
# import logging

# logger = logging.getLogger(__name__)
# logging.basicConfig(level=logging.INFO)


# consumer = Consumer({
#     'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
#     'group.id': 'email-workers',
#     'auto.offset.reset': 'earliest'
# })


# def send_email(to: str, subject: str, body: str) -> bool:
#     try:
#         sg = SendGridAPIClient(settings.SENDGRID_API_KEY)
#         message = Mail(
#             from_email=settings.SENDGRID_FROM_EMAIL,
#             to_emails=to,
#             subject=subject,
#             plain_text_content=body
#         )
#         response = sg.send(message)
#         return response.status_code in [200, 201, 202]
#     except Exception as e:
#         logger.error(f"SendGrid error: {e}")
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

#         # Step 3 — render subject and body with Jinja2
#         variables = data.get("variables", {})
#         rendered_subject = JinjaTemplate(template.subject).render(**variables)
#         rendered_body = JinjaTemplate(template.body).render(**variables)

#         # Step 4 — send email
#         success = send_email(
#             to=data["recipient"],
#             subject=rendered_subject,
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
#             error_message=None if success else "SendGrid delivery failed",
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
#     consumer.subscribe(['notifications.email'])
#     logger.info("Email worker started — listening on notifications.email")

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
#         logger.info("Email worker stopped")
#     finally:
#         consumer.close()


# if __name__ == "__main__":
#     run()