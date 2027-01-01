from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from uuid import uuid4, UUID
from app.api.dependencies import get_db, get_current_user
from app.models.models import Template, User
from app.schemas.schemas import TemplateCreate, TemplateResponse
from typing import List

router = APIRouter(prefix="/templates", tags=["templates"])


@router.post("", response_model=TemplateResponse, status_code=201)
def create_template(
    template: TemplateCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    existing = db.query(Template).filter(Template.name == template.name).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Template with name '{template.name}' already exists"
        )

    new_template = Template(
        name=template.name,
        channel=template.channel.value,  
        subject=template.subject,
        body=template.body,
    )

    db.add(new_template)
    db.commit()
    db.refresh(new_template)

    return new_template


@router.get("", response_model=List[TemplateResponse])
def list_templates(
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    templates = (
        db.query(Template)
        .order_by(Template.created_at, Template.id) 
        .offset(skip)
        .limit(limit) 
        .all()
    )

    return templates


@router.get("/{template_id}", response_model=TemplateResponse)
def get_template(
    template_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    template = db.query(Template).filter(Template.id == template_id).first()

    if not template:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Template not found"
        )

    return template

