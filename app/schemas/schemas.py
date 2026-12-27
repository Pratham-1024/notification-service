from pydantic import BaseModel
from uuid import UUID
from datetime import datetime
from typing import Optional
from enum import Enum

class ChannelEnum(str, Enum):
    email = "email"
    sms = "sms"
    push = "push"


class UserCreate(BaseModel):
    email : str
    password : str 


class UserResponse(BaseModel):
    id : UUID
    email : str
    is_active : bool
    created_at : datetime

    # For response schemas that come from DB objects, add:
    class Config:
        from_attributes = True  # allows reading from SQLAlchemy objects


class Token(BaseModel):
    access_token : str
    token_type : str

class TokenData(BaseModel):
    user_id : Optional[str] = None





class NotificationCreate(BaseModel):
    template_id : UUID
    channel : ChannelEnum
    recipient : str
    variables : Optional[dict] = None


class NotificationResponse(BaseModel):
    id : UUID
    template_id : UUID
    channel : ChannelEnum
    recipient : str
    status : str
    variables : Optional[dict] = None
    attempt_count: int = 0
    next_retry_at: Optional[datetime] = None
    created_at : datetime
    sent_at : Optional[datetime] = None

    class Config:
        from_attributes = True


class TemplateCreate(BaseModel):
    name : str
    channel : ChannelEnum
    subject : Optional[str] = None
    body : str


class TemplateResponse(BaseModel):
    id : UUID
    name : str
    channel : ChannelEnum
    subject : Optional[str] = None
    body : str
    created_at : datetime

    class Config:
        from_attributes = True


