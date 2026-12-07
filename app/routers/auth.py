from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from app.database import get_db
from app.schemas.auth import (
    LoginRequest, RegisterRequest, TokenResponse, TwoFAVerifyRequest,
    TwoFASetupResponse, TwoFAConfirmRequest, TwoFADisableRequest,
    ForgotPasswordRequest, ResetPasswordRequest, UserMeResponse,
)
from app.services import auth_service
from app.routers.deps import get_current_user
from app.models.user import User
from app.models.audit import AuditLog, AuditAction

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", status_code=201)
def register(data: RegisterRequest, db: Session = Depends(get_db)):
    user = auth_service.register_user(db, data)
    return {"message": "Account created successfully", "user_id": str(user.id)}


@router.post("/login", response_model=TokenResponse)
def login(data: LoginRequest, request: Request, db: Session = Depends(get_db)):
    result = auth_service.login(db, data.email, data.password)
    # Log the login event for TC-RPT-04/06
    from app.models.user import User
    user = db.query(User).filter(User.email == data.email).first()
    if user:
        db.add(AuditLog(
            tenant_id=user.tenant_id,
            user_id=user.id,
            action=AuditAction.login,
            ip_address=request.client.host if request.client else None,
        ))
        db.commit()
    return result


@router.post("/2fa/verify", response_model=TokenResponse)
def verify_2fa(data: TwoFAVerifyRequest, db: Session = Depends(get_db)):
    result = auth_service.verify_2fa(db, data.temp_token, data.code)
    return result


@router.post("/2fa/setup", response_model=TwoFASetupResponse)
def setup_2fa(current_user: User = Depends(get_current_user)):
    return auth_service.setup_2fa(current_user)


@router.post("/2fa/confirm")
def confirm_2fa(
    data: TwoFAConfirmRequest,
    pending_secret: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_service.confirm_2fa(db, current_user, data.code, pending_secret)
    return {"message": "2FA enabled successfully"}


@router.post("/2fa/disable")
def disable_2fa(
    data: TwoFADisableRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    auth_service.disable_2fa(db, current_user, data.code)
    return {"message": "2FA disabled"}


@router.post("/forgot-password")
def forgot_password(data: ForgotPasswordRequest, db: Session = Depends(get_db)):
    import secrets, httpx
    from datetime import datetime, timedelta
    from app.config import settings

    user = auth_service.get_user_by_email(db, data.email)
    if user:
        token = secrets.token_urlsafe(32)
        user.password_reset_token = token
        user.password_reset_expires = datetime.utcnow() + timedelta(hours=1)
        db.commit()

        frontend_url = "https://frontend-production-d475.up.railway.app"
        reset_link = f"{frontend_url}/reset-password?token={token}"
        name = user.full_name or user.email

        html = f"""
<div style="font-family:Arial,sans-serif;max-width:560px;margin:0 auto">
  <div style="background:#203864;padding:24px 32px">
    <h1 style="color:#fff;margin:0;font-size:22px">COMPLAYE INSTANT SCREENING</h1>
  </div>
  <div style="padding:32px;background:#f8fafc;border:1px solid #e2e8f0">
    <h2 style="color:#203864;margin-top:0">Reset your password</h2>
    <p style="color:#475569">Hi {name},</p>
    <p style="color:#475569">Click the button below to reset your password.
       This link expires in <strong>1 hour</strong>.</p>
    <a href="{reset_link}"
       style="display:inline-block;background:#F75835;color:#fff;padding:14px 28px;
              border-radius:6px;text-decoration:none;font-weight:bold;margin:16px 0">
      Reset Password
    </a>
    <p style="color:#94a3b8;font-size:12px;margin-top:24px">
      If you didn't request this, ignore this email — your password won't change.<br>
      Or copy this link: {reset_link}
    </p>
  </div>
</div>"""
        text_body = f"Reset your Complaye CIS password:\n{reset_link}\n\nLink expires in 1 hour."
        subject = "Reset your Complaye CIS password"

        if settings.RESEND_API_KEY:
            try:
                httpx.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}",
                             "Content-Type": "application/json"},
                    json={
                        "from": f"Complaye CIS <{settings.EMAIL_FROM}>",
                        "to": [user.email],
                        "subject": subject,
                        "html": html,
                        "text": text_body,
                    },
                    timeout=10,
                )
            except Exception:
                pass
        elif settings.SMTP_HOST and settings.SMTP_USER:
            try:
                import smtplib
                from email.mime.multipart import MIMEMultipart
                from email.mime.text import MIMEText
                msg = MIMEMultipart("alternative")
                msg["Subject"] = subject
                msg["From"] = f"Complaye CIS <{settings.EMAIL_FROM or settings.SMTP_USER}>"
                msg["To"] = user.email
                msg.attach(MIMEText(text_body, "plain"))
                msg.attach(MIMEText(html, "html"))
                smtp_cls = smtplib.SMTP_SSL if not settings.SMTP_USE_TLS else smtplib.SMTP
                with smtp_cls(settings.SMTP_HOST, settings.SMTP_PORT) as s:
                    if settings.SMTP_USE_TLS:
                        s.starttls()
                    s.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                    s.sendmail(settings.EMAIL_FROM or settings.SMTP_USER, [user.email], msg.as_string())
            except Exception:
                pass

    return {"message": "If that email exists, a reset link has been sent"}


@router.post("/reset-password")
def reset_password(data: ResetPasswordRequest, db: Session = Depends(get_db)):
    from datetime import datetime
    from passlib.context import CryptContext

    user = db.query(User).filter(User.password_reset_token == data.token).first()
    if not user or not user.password_reset_expires or user.password_reset_expires < datetime.utcnow():
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")

    pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
    user.hashed_password = pwd_ctx.hash(data.password)
    user.password_reset_token = None
    user.password_reset_expires = None
    db.commit()
    return {"message": "Password reset successfully"}


@router.get("/me", response_model=UserMeResponse)
def me(current_user: User = Depends(get_current_user)):
    return UserMeResponse(
        id=str(current_user.id),
        email=current_user.email,
        full_name=current_user.full_name,
        role=current_user.role,
        tenant_id=str(current_user.tenant_id),
        tenant_name=current_user.tenant.name,
        is_active=current_user.is_active,
        two_factor_enabled=current_user.two_factor_enabled,
        created_at=current_user.created_at.isoformat(),
        last_login=current_user.last_login.isoformat() if current_user.last_login else None,
    )
