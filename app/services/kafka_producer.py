from confluent_kafka import Producer
from app.core.config import settings
import json
import logging

logger = logging.getLogger(__name__)

producer = Producer({
    'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS
})


def delivery_callback(err, msg):
    if err:
        logger.error(f"Message delivery failed: {err}")
    else:
        logger.info(f"Message delivered to {msg.topic()} [{msg.partition()}]")


def publish_notification(
    notification_id: str,
    channel: str,
    template_id: str,
    recipient: str,
    variables: dict
) -> bool:
    try:
        message = {
            "notification_id": notification_id,
            "channel": channel,
            "template_id": template_id,
            "recipient": recipient,
            "variables": variables,
        }

        topic = f"notifications.{channel}"

        producer.produce(
            topic=topic,
            key=notification_id,
            value=json.dumps(message),
            callback=delivery_callback
        )
        producer.flush()

        return True

    except Exception as e:
        logger.error(f"Failed to publish notification {notification_id} to Kafka: {e}")
        return False