from datetime import datetime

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

DLQ_TOPIC = "notifications.dlq"


def _publish(topic: str, key: str, message: dict) -> bool:
    outcome = {"delivered": False}

    def on_delivery(err, msg):
        if err is not None:
            logger.error(f"Kafka delivery failed for {key} on {topic}: {err}")
        else:
            outcome["delivered"] = True
            logger.info(f"Message delivered to {msg.topic()} [{msg.partition()}]")

    try:
        producer.produce(
            topic=topic,
            key=key,
            value=json.dumps(message),
            callback=on_delivery,
        )
        # message.timeout.ms (5s) is shorter than this flush timeout (10s), so by the
        # time flush gives up, librdkafka has already abandoned the message. A False
        # return means delivery was not confirmed. In the rare lost-ack case the broker
        # may still have the message, so consumers must tolerate duplicates.
        remaining = producer.flush(FLUSH_TIMEOUT_SECONDS)
        if remaining > 0:
            logger.error(f"Kafka flush timed out for {key} on {topic}")
            return False
        return outcome["delivered"]
    except Exception as e:
        logger.error(f"Failed to publish {key} to {topic}: {e}")
        return False


def publish_notification(
    notification_id: str,
    channel: str,
    template_id: str,
    recipient: str,
    variables: dict,
) -> bool:
    message = {
        "notification_id": notification_id,
        "channel": channel,
        "template_id": template_id,
        "recipient": recipient,
        "variables": variables,
    }
    return _publish(f"notifications.{channel}", notification_id, message)


def publish_to_dlq(
    notification_id: str,
    channel: str,
    template_id: str,
    attempts: int,
    reason: str,   # "permanent" or "retries_exhausted"
    error: str,    # last error message, so operators needn't open the DB
) -> bool:
    message = {
        "notification_id": notification_id,
        "channel": channel,
        "template_id": template_id,
        "attempts": attempts,
        "reason": reason,
        "error": error,
        "failed_at": datetime.utcnow().isoformat(),
    }
    return _publish(DLQ_TOPIC, notification_id, message)


def publish_poison_to_dlq(
    source_topic: str,
    partition: int,
    offset: int,
    key: str | None,
    size: int,
    error: str,
) -> bool:
    # A pointer, not a copy: the raw bytes may hold personal data, so an
    # operator fetches the original from the source topic by partition/offset.
    message = {
        "reason": "poison_message",
        "source_topic": source_topic,
        "partition": partition,
        "offset": offset,
        "key": key,
        "size": size,
        "error": error,
        "failed_at": datetime.utcnow().isoformat(),
    }
    return _publish(DLQ_TOPIC, f"{source_topic}:{partition}:{offset}", message)