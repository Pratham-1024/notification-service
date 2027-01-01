import json
from uuid import uuid4

import pytest

from app.models.models import Template
from app.services.cache import CachedTemplate, get_template


@pytest.fixture
def template_id(db):
    template = Template(name="welcome", channel="email",
                        subject="Hello {{name}}", body="Welcome {{name}}")
    db.add(template)
    db.commit()
    return str(template.id)


def test_first_lookup_reads_the_database_and_fills_the_cache(db, fake_redis, template_id):
    result = get_template(db, template_id)

    assert result == CachedTemplate(
        id=template_id, channel="email",
        subject="Hello {{name}}", body="Welcome {{name}}",
    )
    key = f"template:{template_id}"
    assert json.loads(fake_redis.get(key))["body"] == "Welcome {{name}}"
    assert 3500 < fake_redis.ttl(key) <= 3600


def test_second_lookup_is_served_from_the_cache(db, template_id):
    first = get_template(db, template_id)
    db.query(Template).delete()          # the row is gone from the database
    db.commit()

    second = get_template(db, template_id)

    assert second == first               # only the cache can have answered


def test_unknown_template_returns_none_and_is_not_cached(db, fake_redis):
    missing = str(uuid4())

    assert get_template(db, missing) is None
    assert fake_redis.get(f"template:{missing}") is None


def test_database_is_used_when_redis_is_down(db, broken_redis, template_id):
    result = get_template(db, template_id)

    assert result is not None
    assert result.body == "Welcome {{name}}"