from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from uuid import uuid4, UUID
from app.api.dependencies import get_db, get_current_user
from app.models.models import Notification, Template, User
from app.schemas.schemas import NotificationCreate, NotificationResponse
from app.services.kafka_producer import publish_notification
from app.services.rate_limiter import check_rate_limit
from datetime import datetime
from typing import List

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.post("", response_model=NotificationResponse, status_code=202)
def create_notification(
    notification: NotificationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):

    # Rate limit first: a cheap Redis check before any DB work
    allowed, retry_after = check_rate_limit(
        str(current_user.id),
        notification.channel.value
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    
    # Step 1 — verify template exists
    template = db.query(Template).filter(Template.id == notification.template_id).first()
    if not template:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Template not found"
        )

    # Step 2 — verify channel matches
    if template.channel != notification.channel:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Template channel '{template.channel}' does not match requested channel '{notification.channel}'"
        )

    # Step 3 — generate idempotency key
    idempotency_key = str(uuid4())

    # Step 4 — build Notification object
    new_notification = Notification(
        user_id=current_user.id,
        template_id=notification.template_id,
        channel=notification.channel.value,
        recipient=notification.recipient,
        status="PENDING",
        idempotency_key=idempotency_key,
        variables=notification.variables,
    )

    # Step 5 — save to DB
    db.add(new_notification)
    db.commit()
    db.refresh(new_notification)

    # Step 7 — publish to Kafka
    published = publish_notification(
        notification_id=str(new_notification.id),
        channel=new_notification.channel,
        template_id=str(new_notification.template_id),
        recipient=new_notification.recipient,
        variables=new_notification.variables or {}
    )

    # Step 8 — update status based on publish result
    if published:
        db.query(Notification).filter(
            Notification.id == new_notification.id,
            Notification.status == "PENDING",
        ).update({"status": "QUEUED"})
        db.commit()

    db.refresh(new_notification)

    # Step 6 — return 202
    return new_notification


@router.get("/{notification_id}", response_model=NotificationResponse)
def get_notification(
    notification_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    notification = db.query(Notification).filter(Notification.id == notification_id).first()

    if not notification or notification.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification not found"
        )

    return notification


@router.get("", response_model=List[NotificationResponse])
def list_notifications(
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    notifications = (
        db.query(Notification)
        .filter(Notification.user_id == current_user.id)
        .order_by(Notification.created_at.desc(), Notification.id)
        .offset(skip)
        .limit(limit)
        .all()
    )

    return notifications

@router.post("/{notification_id}/replay", response_model=NotificationResponse, status_code=202)
def replay_notification(
    notification_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # 1. load it, scoped to the current user: missing and not-yours look identical
    notification = (
        db.query(Notification)
        .filter(
            Notification.id == str(notification_id),
            Notification.user_id == current_user.id,
        )
        .first()
    )
    if not notification:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification not found",
        )

    # 2. only DEAD notifications can be replayed
    if notification.status != "DEAD":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only DEAD notifications can be replayed (current status: {notification.status})",
        )

    # 3. conditional UPDATE: only one concurrent caller can match status == "DEAD"
    updated = (
        db.query(Notification)
        .filter(
            Notification.id == str(notification_id),
            Notification.status == "DEAD",
        )
        .update(
            {
                "status": "RETRYING",
                "next_retry_at": datetime.utcnow(),
                "attempt_count": 0,
            },
            synchronize_session=False,
        )
    )
    if updated == 0:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Notification was already replayed",
        )

    # 4. commit, refresh, return
    db.commit()
    db.refresh(notification)
    return notification 