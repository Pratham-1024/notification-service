import json
import logging
import redis
from sqlalchemy.orm import Session
from app.core.config import settings
from app.models.models import Template
from dataclasses import asdict, dataclass
from typing import Optional

logger = logging.getLogger(__name__)

TEMPLATE_TTL_SECONDS = 3600

redis_client = redis.Redis.from_url(
    settings.REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=1,
    socket_timeout=1,
)


@dataclass
class CachedTemplate:
    id: str
    channel: str
    subject: Optional[str]
    body: str


def get_template(db: Session, template_id: str) -> Optional[CachedTemplate]:
    key = f"template:{template_id}"

    # 1. Try the cache first
    try:
        cached_json = redis_client.get(key)
    except redis.RedisError as e:
        logger.warning(f"Redis read failed, falling back to database: {e}")
        cached_json = None

    if cached_json:
        logger.info(f"Template cache HIT: {template_id}")
        return CachedTemplate(**json.loads(cached_json))

    # 2. Cache miss (or Redis down): load from PostgreSQL
    template = db.query(Template).filter(Template.id == template_id).first()
    if not template:
        return None

    cached_template = CachedTemplate(
        id=str(template.id),
        channel=template.channel,
        subject=template.subject,
        body=template.body,
    )
    logger.info(f"Template cache MISS: {template_id} (loaded from DB)")

    # 3. Store it for next time; a failure here just means no caching
    try:
        redis_client.setex(key, TEMPLATE_TTL_SECONDS, json.dumps(asdict(cached_template)))
    except redis.RedisError as e:
        logger.warning(f"Redis write failed for template {template_id}: {e}")

    return cached_template