from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.auth import (
    APIError, SESSION_COOKIE_NAME, SESSION_TTL_SECONDS, create_browser_session, create_session_token,
    ensure_default_admin, get_current_user, revoke_browser_session, verify_browser_origin, verify_password,
)
from apps.api.config import get_settings
from apps.api.db import get_db
from apps.api.models import AuditEvent, User
from apps.api.schemas import AuthMeResponse, LoginRequest, LoginResponse

router = APIRouter(prefix="/api/auth", tags=["Auth"])


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, Any]:
    verify_browser_origin(request)
    ensure_default_admin(db)
    user = db.scalar(select(User).where(User.email == payload.email.strip().lower()))
    if not user or not verify_password(user.password_hash, payload.password):
        raise APIError(401, "AUTH_INVALID_CREDENTIALS", "電子郵件或密碼錯誤")

    revoke_browser_session(db, request.cookies.get(SESSION_COOKIE_NAME))
    token = create_browser_session(db, user)
    s = get_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=(s.app_env == "production"),
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    db.add(
        AuditEvent(
            actor_id=user.id,
            object_type="user",
            object_id=user.id,
            action="login_success",
            metadata_json={"email": user.email},
        )
    )
    db.commit()
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "username": user.username,
            "role": user.role,
        },
        "access_token": create_session_token(user),
    }


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    verify_browser_origin(request)
    revoke_browser_session(db, request.cookies.get(SESSION_COOKIE_NAME))
    db.commit()
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", secure=get_settings().app_env == "production", httponly=True)
    return {"status": "logged_out"}


@router.get("/me", response_model=AuthMeResponse)
def get_me(current_user: User = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "user": {
            "id": current_user.id,
            "email": current_user.email,
            "username": current_user.username,
            "role": current_user.role,
        "can_import_local_reference": current_user.role == "admin" and get_settings().app_env != "production",
        "can_review_golden": get_settings().golden_audit_enabled and current_user.role in {"admin", "reviewer"},
        }
    }
