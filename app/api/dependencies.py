from app.core.database import SessionLocal
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError
from sqlalchemy.orm import Session
from app.core.security import decode_access_token
from app.models.models import User
from uuid import UUID

def get_db():
    db = SessionLocal()    # open session
    try:
        yield db           # give it to the endpoint
    finally:
        db.close()         # always close, even if endpoint crashes


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")
        


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    user_id: str = payload.get("sub")
    if user_id is None:
        raise credentials_exception

    try:
        user_uuid = UUID(user_id)      # ← convert string to UUID
    except ValueError:
        raise credentials_exception

    user = db.query(User).filter(User.id == user_uuid).first()  # ← use UUID
    if user is None:
        raise credentials_exception

    return user

