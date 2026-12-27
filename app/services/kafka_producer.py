from confluent_kafka import Producer
from app.core.config import settings
import json
import logging

logger = logging.getLogger(__name__)

# message.timeout.ms must be SHORTER than the flush timeout below. Otherwise a
# message we reported as failed could still be delivered later, as a duplicate.
producer = Producer({
    'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
    'message.timeout.ms': 5000,
})

FLUSH_TIMEOUT_SECONDS = 10


def publish_notification(
    notification_id: str,
    channel: str,
    template_id: str,
    recipient: str,
    variables: dict,
) -> bool:
    outcome = {"delivered": False}

    def on_delivery(err, msg):
        if err is not None:
            logger.error(f"Kafka delivery failed for {notification_id}: {err}")
        else:
            outcome["delivered"] = True
            logger.info(f"Message delivered to {msg.topic()} [{msg.partition()}]")

    try:
        message = {
            "notification_id": notification_id,
            "channel": channel,
            "template_id": template_id,
            "recipient": recipient,
            "variables": variables,
        }
        producer.produce(
            topic=f"notifications.{channel}",
            key=notification_id,
            value=json.dumps(message),
            callback=on_delivery,
        )
        remaining = producer.flush(FLUSH_TIMEOUT_SECONDS)
        if remaining > 0:
            logger.error(f"Kafka flush timed out for {notification_id}")
            return False
        return outcome["delivered"]
    except Exception as e:
        logger.error(f"Failed to publish notification {notification_id} to Kafka: {e}")
        return False