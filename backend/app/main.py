from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4
import json
import html
import urllib.request
import urllib.error
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session
from .config import settings
from .database import Base, engine, get_db, SessionLocal
from .models import Tenant, User, Partner, BusinessRecord, AuditLog, AdminAccessLog, UserSecurity, PartnerBackupDelivery, ActivityEvent, Partnership, PartnershipMember, PartnershipExpense, PartnershipSettlement
from .partner_backup import start_backup_scheduler, stop_backup_scheduler
from .schemas import RegisterIn, LoginIn, PartnerCreateIn, PartnerUpdateIn, PasswordResetIn, PasswordChangeIn, RecordIn, RecordBatchIn
from .security import hash_password, verify_password, create_access_token, decode_access_token

Base.metadata.create_all(bind=engine)
app = FastAPI(title="Digitechified Business Manager API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[x.strip() for x in settings.cors_origins.split(",")],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@dataclass
class Principal:
    """Authenticated actor plus the tenant whose data this request may access."""
    id: UUID
    tenant_id: UUID
    role: str
    email: str
    impersonating: bool = False


def _partner_for_tenant(db: Session, tenant_id: UUID):
    return db.scalar(select(Partner).where(Partner.tenant_id == tenant_id))


def _write_admin_log(db: Session, admin_id: UUID, tenant_id: UUID, action: str, details: str = ""):
    db.add(AdminAccessLog(admin_user_id=admin_id, tenant_id=tenant_id, action=action, details=details[:2000]))


def _activity_email_allowed(user: Principal, action: str, record_id: str, module: str = "") -> bool:
    # Daily Orders remain in the activity log, but do not send an email per order.
    if module.strip().lower() == "daily orders":
        print(
            "Activity email skipped: Daily Orders notifications are disabled; "
            f"actor={user.email}; action={action}; record_id={record_id}"
        )
        return False
    # Notify for other partner and Super Admin changes alike, including Admin Mode edits.
    allowed = True
    print(
        "Activity email decision: "
        f"actor={user.email}; role={user.role}; impersonating={user.impersonating}; "
        f"action={action}; record_id={record_id}; send_allowed={allowed}"
    )
    return allowed



def _send_activity_emails_background(event_ids: list[str]):
    """Send committed activity notifications after the API response, using a fresh DB session."""
    db = SessionLocal()
    try:
        for event_id in event_ids:
            try:
                event = db.get(ActivityEvent, UUID(event_id))
                if event is None:
                    print(f"Background activity email skipped: event not found; event_id={event_id}")
                    continue
                _send_activity_email(db, event)
            except Exception as exc:
                print(f"Background activity email failed: event_id={event_id}; error={exc}")
    finally:
        db.close()


def _send_activity_email(db: Session, event: ActivityEvent):
    if not settings.brevo_api_key or not settings.brevo_from_email:
        print("Activity email skipped: Brevo API configuration is missing")
        return False
    recipients = {event.actor_email.strip().lower()}
    recipients.update(
        x.strip().lower()
        for x in db.scalars(select(User.email).where(User.role == "super_admin")).all()
        if x and x.strip()
    )
    recipients.discard("")
    if not recipients:
        return False
    tenant = db.get(Tenant, event.tenant_id)
    stamp = event.created_at.isoformat() if event.created_at else datetime.now(timezone.utc).isoformat()
    action_labels = {"create": "New Entry", "update": "Entry Updated", "delete": "Entry Deleted"}
    action_title = action_labels.get(event.action, "Entry Activity")
    business_name = tenant.name if tenant else str(event.tenant_id)

    def flatten_values(value, prefix=""):
        flattened = {}
        if isinstance(value, dict):
            for key, child in value.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                flattened.update(flatten_values(child, path))
        elif isinstance(value, list):
            flattened[prefix] = json.dumps(value, ensure_ascii=False, default=str)
        else:
            flattened[prefix or "Value"] = value
        return flattened

    before_values = flatten_values(event.before_data or {})
    after_values = flatten_values(event.after_data or {})
    change_rows = []
    if event.action == "create":
        change_rows = [(key, None, value) for key, value in after_values.items()]
    elif event.action == "update":
        for key in sorted(set(before_values) | set(after_values)):
            old_value, new_value = before_values.get(key), after_values.get(key)
            if old_value != new_value:
                change_rows.append((key, old_value, new_value))
    elif event.action == "delete":
        change_rows = [(key, value, None) for key, value in before_values.items()]

    def display_value(value):
        if value is None or value == "":
            return "—"
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)
        return str(value)

    text_lines = [
        f"{action_title}: {event.module}",
        "",
        f"Module: {event.module}",
        f"Record ID: {event.record_id}",
        f"Business: {business_name}",
        f"Changed by: {event.actor_email}",
        f"Date/time (UTC): {stamp}",
        "",
        "What changed:",
    ]
    if change_rows:
        for key, old_value, new_value in change_rows:
            if event.action == "create":
                text_lines.append(f"+ {key}: {display_value(new_value)}")
            elif event.action == "delete":
                text_lines.append(f"- {key}: {display_value(old_value)}")
            else:
                text_lines.append(f"{key}: {display_value(old_value)}  ->  {display_value(new_value)}")
    else:
        text_lines.append("No field-level differences were detected.")
    body = "\n".join(text_lines)

    table_rows = []
    if change_rows:
        for key, old_value, new_value in change_rows:
            if event.action == "create":
                cells = ("", display_value(new_value))
            elif event.action == "delete":
                cells = (display_value(old_value), "")
            else:
                cells = (display_value(old_value), display_value(new_value))
            table_rows.append(
                "<tr>"
                f'<td style="padding:10px 12px;border-bottom:1px solid #edf0f4;font-weight:600">{html.escape(str(key))}</td>'
                f'<td style="padding:10px 12px;border-bottom:1px solid #edf0f4;color:#9b3c3c">{html.escape(cells[0]) or "—"}</td>'
                f'<td style="padding:10px 12px;border-bottom:1px solid #edf0f4;color:#237a50">{html.escape(cells[1]) or "—"}</td>'
                "</tr>"
            )
    else:
        table_rows.append('<tr><td colspan="3" style="padding:12px">No field-level differences were detected.</td></tr>')

    action_color = {"create": "#16845b", "update": "#3157c8", "delete": "#c24141"}.get(event.action, "#475569")
    action_label = {"create": "CREATED", "update": "UPDATED", "delete": "DELETED"}.get(event.action, "ACTIVITY")
    safe_module = html.escape(str(event.module))
    safe_record_id = html.escape(str(event.record_id))
    safe_business = html.escape(str(business_name))
    safe_actor = html.escape(str(event.actor_email))
    safe_stamp = html.escape(str(stamp))
    html_body = f"""
    <div style="margin:0;padding:32px 12px;background:#f3f5f9;font-family:Arial,Helvetica,sans-serif;color:#172033">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width:680px;margin:0 auto;border-collapse:separate">
        <tr>
          <td style="padding:0 0 18px">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td style="font-size:13px;letter-spacing:2px;font-weight:800;color:#18243b">DIGITECHIFIED<span style="color:#d5a63b">.</span></td>
                <td align="right" style="font-size:11px;color:#7b8495">BUSINESS MANAGER</td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td style="background:#ffffff;border:1px solid #e5e9f1;border-radius:16px;overflow:hidden">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td style="padding:30px 32px 26px;background:#17243b">
                  <div style="display:inline-block;padding:6px 10px;border-radius:20px;background:{action_color};color:#ffffff;font-size:10px;font-weight:700;letter-spacing:1px">{action_label}</div>
                  <div style="margin-top:15px;font-size:25px;line-height:32px;font-weight:700;color:#ffffff">{html.escape(action_title)}</div>
                  <div style="margin-top:7px;font-size:14px;color:#c7d0df">A record in your workspace has been {event.action if event.action in ("created", "updated", "deleted") else action_label.lower()}.</div>
                </td>
              </tr>
              <tr>
                <td style="padding:28px 32px 8px">
                  <div style="font-size:12px;font-weight:700;letter-spacing:1px;color:#8791a3;text-transform:uppercase">Activity overview</div>
                  <div style="margin-top:8px;font-size:19px;font-weight:700;color:#172033">{safe_module}</div>
                  <div style="margin-top:5px;font-size:13px;color:#7b8495">Here are the details of this activity.</div>
                </td>
              </tr>
              <tr>
                <td style="padding:14px 32px 8px">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #e8ecf2;border-radius:10px;border-collapse:separate">
                    <tr>
                      <td width="50%" style="padding:15px 16px;border-bottom:1px solid #e8ecf2;border-right:1px solid #e8ecf2">
                        <div style="font-size:11px;color:#8992a2">BUSINESS</div><div style="margin-top:5px;font-size:14px;font-weight:700;color:#202b40">{safe_business}</div>
                      </td>
                      <td width="50%" style="padding:15px 16px;border-bottom:1px solid #e8ecf2">
                        <div style="font-size:11px;color:#8992a2">RECORD ID</div><div style="margin-top:5px;font-size:13px;font-weight:700;color:#202b40;word-break:break-word">{safe_record_id}</div>
                      </td>
                    </tr>
                    <tr>
                      <td width="50%" style="padding:15px 16px;border-right:1px solid #e8ecf2">
                        <div style="font-size:11px;color:#8992a2">CHANGED BY</div><div style="margin-top:5px;font-size:13px;font-weight:600;color:#202b40;word-break:break-word">{safe_actor}</div>
                      </td>
                      <td width="50%" style="padding:15px 16px">
                        <div style="font-size:11px;color:#8992a2">DATE &amp; TIME (UTC)</div><div style="margin-top:5px;font-size:13px;font-weight:600;color:#202b40">{safe_stamp}</div>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>
              <tr>
                <td style="padding:24px 32px 10px">
                  <div style="font-size:16px;font-weight:700;color:#172033">Change details</div>
                  <div style="margin-top:5px;font-size:12px;color:#8992a2">A clear breakdown of the fields affected by this activity.</div>
                </td>
              </tr>
              <tr>
                <td style="padding:8px 32px 30px">
                  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #e8ecf2;border-collapse:collapse;font-size:12px">
                    <tr style="background:#f4f6fa">
                      <th align="left" style="padding:12px 10px;color:#667085;border-bottom:1px solid #e8ecf2">FIELD</th>
                      <th align="left" style="padding:12px 10px;color:#667085;border-bottom:1px solid #e8ecf2">PREVIOUS VALUE</th>
                      <th align="left" style="padding:12px 10px;color:#667085;border-bottom:1px solid #e8ecf2">NEW VALUE</th>
                    </tr>
                    {''.join(table_rows)}
                  </table>
                </td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td style="padding:20px 12px 0;text-align:center;font-size:11px;line-height:18px;color:#929aaa">
            This is an automated activity alert from <strong style="color:#657086">Digitechified Business Manager</strong>.<br/>
            Please do not reply to this email.
          </td>
        </tr>
      </table>
    </div>
    """
    subject = f"[Digitechified] {action_title}: {event.module} - {event.record_id}"
    payload = {
        "sender": {
            "name": settings.brevo_from_name or "Digitechified Business Manager",
            "email": settings.brevo_from_email,
        },
        "to": [{"email": address} for address in sorted(recipients)],
        "subject": subject,
        "textContent": body,
        "htmlContent": html_body,
    }
    request = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "accept": "application/json",
            "api-key": settings.brevo_api_key,
            "content-type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response_body = response.read(2000).decode("utf-8", errors="replace")
            accepted = 200 <= response.status < 300
            if accepted:
                print(f"Activity email accepted by Brevo: HTTP {response.status}; response={response_body}")
            else:
                print(f"Activity email not accepted by Brevo: HTTP {response.status}; response={response_body}")
            return accepted
    except urllib.error.HTTPError as exc:
        error_body = exc.read(1000).decode("utf-8", errors="replace")
        print(f"Activity email delivery failed: Brevo HTTP {exc.code}: {error_body}")
        return False
    except Exception as exc:
        print("Activity email delivery failed: " + str(exc))
        return False


@app.on_event("startup")
def start_monthly_backup_scheduler():
    start_backup_scheduler()


@app.on_event("shutdown")
def stop_monthly_backup_scheduler():
    stop_backup_scheduler()


@app.on_event("startup")
def initialize_partner_workspace():
    """Provision metadata for legacy tenants and optionally bootstrap the owner admin."""
    db = next(get_db())
    try:
        tenants = db.scalars(select(Tenant)).all()
        admin_tenant_ids = set(db.scalars(select(User.tenant_id).where(User.role == "super_admin")).all())
        for tenant in tenants:
            if tenant.id in admin_tenant_ids or _partner_for_tenant(db, tenant.id):
                continue
            db.add(Partner(
                tenant_id=tenant.id,
                code=f"P-{tenant.id.hex[:10].upper()}",
                status="active",
            ))
        if settings.superadmin_email and settings.superadmin_password:
            email = settings.superadmin_email.strip().lower()
            admin = db.scalar(select(User).where(User.email == email))
            if admin is None:
                master = Tenant(name="Digitechified Admin")
                db.add(master)
                db.flush()
                admin = User(
                    tenant_id=master.id,
                    email=email,
                    password_hash=hash_password(settings.superadmin_password),
                    role="super_admin",
                )
                db.add(admin)
            elif settings.superadmin_force_password_reset and admin.role == "super_admin":
                # Explicit, temporary recovery switch. Disable it in Render after login is restored.
                admin.password_hash = hash_password(settings.superadmin_password)
                reset_at = datetime.now(timezone.utc)
                security_state = db.get(UserSecurity, admin.id)
                if security_state:
                    security_state.tokens_valid_after = reset_at
                else:
                    db.add(UserSecurity(user_id=admin.id, tokens_valid_after=reset_at))
                db.add(AdminAccessLog(
                    admin_user_id=admin.id,
                    tenant_id=admin.tenant_id,
                    action="admin_password_recovered",
                    details="Super Admin password synchronized from Render environment",
                ))
        db.commit()
    finally:
        db.close()


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> Principal:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")
    claims = decode_access_token(authorization[7:])
    if not claims:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    try:
        user_id, requested_tenant_id = UUID(claims["sub"]), UUID(claims["tid"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid token")

    actor = db.get(User, user_id)
    if not actor:
        raise HTTPException(status_code=401, detail="User not found")
    security_state = db.get(UserSecurity, user_id)
    if security_state:
        issued_at = claims.get("iat")
        if issued_at is None or float(issued_at) < security_state.tokens_valid_after.timestamp():
            raise HTTPException(status_code=401, detail="Session expired after a password change. Please log in again.")

    is_admin = actor.role == "super_admin"
    impersonating = bool(claims.get("imp"))
    if is_admin:
        if requested_tenant_id != actor.tenant_id:
            if not impersonating:
                raise HTTPException(status_code=403, detail="Invalid admin workspace token")
            partner = _partner_for_tenant(db, requested_tenant_id)
            if not partner or partner.status != "active":
                raise HTTPException(status_code=403, detail="Partner workspace is unavailable")
        effective_tenant_id = requested_tenant_id
    else:
        if requested_tenant_id != actor.tenant_id:
            raise HTTPException(status_code=403, detail="Partner data access denied")
        partner = _partner_for_tenant(db, actor.tenant_id)
        if not partner:
            raise HTTPException(status_code=403, detail="Partner workspace is not provisioned")
        if partner.status != "active":
            raise HTTPException(status_code=403, detail="Partner account is disabled")
        effective_tenant_id = actor.tenant_id

    return Principal(
        id=actor.id,
        tenant_id=effective_tenant_id,
        role=actor.role,
        email=actor.email,
        impersonating=impersonating,
    )


def require_admin(user: Principal = Depends(current_user)) -> Principal:
    if user.role != "super_admin" or user.impersonating:
        raise HTTPException(status_code=403, detail="Digitechified admin access required")
    return user


@app.get("/health")
def health():
    return {"status": "ok", "service": "digitechified-business-manager-api"}


@app.post("/api/auth/register")
def register_test_partner(data: RegisterIn, db: Session = Depends(get_db)):
    # Synthetic-only self-registration is retained for the isolated CI test service.
    if settings.app_env.lower() != "test":
        raise HTTPException(status_code=403, detail="Public registration is disabled. Contact Digitechified Admin.")
    if db.scalar(select(User).where(User.email == data.email.lower())):
        raise HTTPException(status_code=409, detail="Email already registered")
    tenant = Tenant(name=data.business_name.strip())
    db.add(tenant)
    db.flush()
    user = User(tenant_id=tenant.id, email=data.email.lower(), password_hash=hash_password(data.password), role="partner")
    partner = Partner(tenant_id=tenant.id, code=f"P-{uuid4().hex[:10].upper()}", status="active")
    db.add_all([user, partner])
    db.commit()
    return {"access_token": create_access_token(str(user.id), str(tenant.id)), "token_type": "bearer", "business_name": tenant.name, "role": user.role, "tenant_id": str(tenant.id)}

@app.post("/api/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Login ID or password is incorrect")
    tenant = db.get(Tenant, user.tenant_id)
    if user.role != "super_admin":
        partner = _partner_for_tenant(db, user.tenant_id)
        if not partner or partner.status != "active":
            raise HTTPException(status_code=403, detail="Partner account is disabled or not provisioned. Contact Digitechified Admin.")
    if user.role != "super_admin":
        db.add(AuditLog(
            tenant_id=user.tenant_id, user_id=user.id,
            action="login", module="Authentication", record_id="partner-login",
        ))
        db.commit()
    return {
        "access_token": create_access_token(str(user.id), str(user.tenant_id)),
        "token_type": "bearer",
        "business_name": tenant.name if tenant else "",
        "role": user.role,
        "login_id": user.email,
        "tenant_id": str(user.tenant_id),
    }


@app.post("/api/auth/change-password")
def change_own_password(
    data: PasswordChangeIn,
    admin: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Allow the authenticated Super Admin to rotate their own password."""
    user = db.get(User, admin.id)
    if not user or not verify_password(data.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if data.current_password == data.new_password:
        raise HTTPException(status_code=400, detail="New password must be different")
    user.password_hash = hash_password(data.new_password)
    security_state = db.get(UserSecurity, user.id)
    reset_at = datetime.now(timezone.utc)
    if security_state:
        security_state.tokens_valid_after = reset_at
    else:
        db.add(UserSecurity(user_id=user.id, tokens_valid_after=reset_at))
    _write_admin_log(db, admin.id, admin.tenant_id, "admin_password_changed", "Super Admin changed own password")
    db.commit()
    return {"ok": True, "message": "Password updated. Please log in again."}


@app.get("/api/auth/me")
def me(user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    tenant = db.get(Tenant, user.tenant_id)
    return {
        "login_id": user.email,
        "email": user.email,
        "role": user.role,
        "business_name": tenant.name if tenant else "",
        "impersonating": user.impersonating,
        "tenant_id": str(user.tenant_id),
    }


@app.get("/api/admin/partners")
def list_partners(admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Partner, Tenant, User)
        .join(Tenant, Tenant.id == Partner.tenant_id)
        .join(User, User.tenant_id == Tenant.id)
        .where(User.role != "super_admin")
        .order_by(Partner.created_at.desc())
    ).all()
    return {"partners": [{
        "partner_id": str(partner.id),
        "tenant_id": str(tenant.id),
        "partner_code": partner.code,
        "name": tenant.name,
        "login_id": user.email,
        "status": partner.status,
        "created_at": partner.created_at.isoformat(),
    } for partner, tenant, user in rows]}


@app.post("/api/admin/partners", status_code=201)
def create_partner(data: PartnerCreateIn, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    login_id = data.login_id.lower()
    if db.scalar(select(User).where(User.email == login_id)):
        raise HTTPException(status_code=409, detail="This login ID is already in use")
    tenant = Tenant(name=data.name.strip())
    db.add(tenant)
    db.flush()
    user = User(
        tenant_id=tenant.id,
        email=login_id,
        password_hash=hash_password(data.password),
        role="partner",
    )
    partner = Partner(
        tenant_id=tenant.id,
        code=f"P-{uuid4().hex[:10].upper()}",
        status="active",
        created_by=admin.id,
    )
    db.add_all([user, partner])
    _write_admin_log(db, admin.id, tenant.id, "partner_created", f"Created {login_id}")
    db.commit()
    return {
        "partner_id": str(partner.id),
        "tenant_id": str(tenant.id),
        "partner_code": partner.code,
        "name": tenant.name,
        "login_id": user.email,
        "status": partner.status,
    }


@app.patch("/api/admin/partners/{tenant_id}")
def update_partner(tenant_id: UUID, data: PartnerUpdateIn, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    tenant = db.get(Tenant, tenant_id)
    partner = _partner_for_tenant(db, tenant_id)
    user = db.scalar(select(User).where(User.tenant_id == tenant_id, User.role != "super_admin"))
    if not tenant or not partner or not user:
        raise HTTPException(status_code=404, detail="Partner not found")
    changes = []
    if data.name is not None:
        tenant.name = data.name.strip()
        changes.append("name")
    if data.login_id is not None:
        login_id = data.login_id.lower()
        duplicate = db.scalar(select(User).where(User.email == login_id, User.id != user.id))
        if duplicate:
            raise HTTPException(status_code=409, detail="This login ID is already in use")
        user.email = login_id
        changes.append("login_id")
    if data.status is not None:
        partner.status = data.status
        changes.append("status")
    if changes:
        _write_admin_log(db, admin.id, tenant_id, "partner_updated", ",".join(changes))
        db.commit()
    return {"ok": True, "tenant_id": str(tenant_id), "name": tenant.name, "login_id": user.email, "status": partner.status}


@app.post("/api/admin/partners/{tenant_id}/reset-password")
def reset_partner_password(tenant_id: UUID, data: PasswordResetIn, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    partner = _partner_for_tenant(db, tenant_id)
    user = db.scalar(select(User).where(User.tenant_id == tenant_id, User.role != "super_admin"))
    if not partner or not user:
        raise HTTPException(status_code=404, detail="Partner not found")
    user.password_hash = hash_password(data.new_password)
    security_state = db.get(UserSecurity, user.id)
    reset_at = datetime.now(timezone.utc)
    if security_state:
        security_state.tokens_valid_after = reset_at
    else:
        db.add(UserSecurity(user_id=user.id, tokens_valid_after=reset_at))
    _write_admin_log(db, admin.id, tenant_id, "password_reset", f"Password reset for {user.email}")
    db.commit()
    return {"ok": True, "message": "Partner password updated"}


@app.post("/api/admin/partners/{tenant_id}/access")
def access_partner(tenant_id: UUID, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    partner = _partner_for_tenant(db, tenant_id)
    tenant = db.get(Tenant, tenant_id)
    if not partner or not tenant or partner.status != "active":
        raise HTTPException(status_code=404, detail="Active partner not found")
    _write_admin_log(db, admin.id, tenant_id, "admin_access_started", f"Admin opened partner workspace: {tenant.name}")
    db.commit()
    # The token retains the admin as its subject; only the effective tenant changes.
    token = create_access_token(str(admin.id), str(tenant_id), expires_minutes=30, impersonating=True)
    return {"access_token": token, "token_type": "bearer", "tenant_id": str(tenant_id), "partner_name": tenant.name, "role": "super_admin", "expires_in": 1800}


@app.get("/api/admin/partner-activity")
def admin_partner_activity(
    limit: int = 200,
    tenant_id: UUID | None = None,
    admin: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Return partner workspace audit events to Super Admin only."""
    safe_limit = max(1, min(limit, 1000))
    query = (
        select(AuditLog, Tenant, User, Partner)
        .join(Tenant, Tenant.id == AuditLog.tenant_id)
        .outerjoin(User, User.id == AuditLog.user_id)
        .outerjoin(Partner, Partner.tenant_id == AuditLog.tenant_id)
        .where(Partner.tenant_id.is_not(None))
    )
    if tenant_id:
        query = query.where(AuditLog.tenant_id == tenant_id)
    rows = db.execute(query.order_by(AuditLog.created_at.desc()).limit(safe_limit)).all()
    return {"activities": [{
        "tenant_id": str(log.tenant_id),
        "partner_name": tenant.name,
        "partner_code": partner.code if partner else "",
        "login_id": user.email if user else "",
        "action": log.action,
        "module": log.module,
        "record_id": log.record_id,
        "created_at": log.created_at.isoformat(),
    } for log, tenant, user, partner in rows]}


@app.get("/api/admin/audit-logs")
def admin_audit_logs(limit: int = 100, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    safe_limit = max(1, min(limit, 500))
    rows = db.scalars(select(AdminAccessLog).order_by(AdminAccessLog.created_at.desc()).limit(safe_limit)).all()
    return {"logs": [{
        "admin_user_id": str(row.admin_user_id),
        "tenant_id": str(row.tenant_id),
        "action": row.action,
        "details": row.details,
        "created_at": row.created_at.isoformat(),
    } for row in rows]}


@app.get("/api/records/deleted-ids")
def list_deleted_record_ids(user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    # Delete ActivityEvents are durable tombstones. Never resurrect these IDs from stale devices.
    rows = db.scalars(
        select(ActivityEvent.record_id).where(
            ActivityEvent.tenant_id == user.tenant_id,
            ActivityEvent.action == "delete",
        ).distinct()
    ).all()
    return {"record_ids": rows}


@app.get("/api/records")
def list_records(module: str | None = None, limit: int = 1000, offset: int = 0, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    safe_limit = max(1, min(limit, 5000))
    safe_offset = max(0, offset)
    query = select(BusinessRecord).where(BusinessRecord.tenant_id == user.tenant_id)
    if module:
        query = query.where(BusinessRecord.module == module)
    items = db.scalars(query.order_by(BusinessRecord.updated_at.desc()).offset(safe_offset).limit(safe_limit)).all()
    records = [{"record_id": x.record_id, "module": x.module, "payload": x.payload, "updated_at": x.updated_at.isoformat()} for x in items]

    # Partnership expenses are authoritative shared-ledger entries. Project them into
    # the payer's Expenses feed as a fallback, even if a mirrored BusinessRecord was
    # not created or an older client has not synced it yet.
    if module in (None, "Expenses"):
        shared_expenses = db.scalars(
            select(PartnershipExpense).where(PartnershipExpense.paid_by_tenant_id == user.tenant_id)
            .order_by(PartnershipExpense.expense_date.desc())
        ).all()
        # A deleted partnership projection must never be resurrected by this fallback.
        deleted_ids = set(db.scalars(select(ActivityEvent.record_id).where(
            ActivityEvent.tenant_id == user.tenant_id,
            ActivityEvent.action == "delete",
        )).all())
        existing_ids = {x["record_id"] for x in records}
        payer = db.get(Tenant, user.tenant_id)
        for expense in shared_expenses:
            record_id = f"partnership-expense-{expense.id}"
            if record_id in existing_ids or record_id in deleted_ids:
                continue
            partnership = db.get(Partnership, expense.partnership_id)
            business_label = expense.business_name or (partnership.name if partnership else "Partnership")
            records.append({
                "record_id": record_id,
                "module": "Expenses",
                "payload": {
                    "Date": expense.expense_date.date().isoformat(),
                    "Payment Account": f"Partnership - {business_label}",
                    "Expense": float(expense.amount),
                    "Details": f"{expense.description} | Partnership: {business_label} | Paid by: {payer.name if payer else 'Partner'}",
                    "Payment Mode": "Partnership",
                    "_syncId": record_id,
                    "_partnershipExpenseId": str(expense.id),
                    "_partnershipId": str(expense.partnership_id),
                    "_isPartnershipExpense": True,
                },
                "updated_at": expense.expense_date.isoformat(),
            })
    return {"records": records, "limit": safe_limit, "offset": safe_offset}


@app.get("/api/admin/activity")
def list_activity(limit: int = 100, offset: int = 0, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    safe_limit = max(1, min(limit, 500))
    safe_offset = max(0, offset)
    rows = db.scalars(select(ActivityEvent).order_by(ActivityEvent.created_at.desc()).offset(safe_offset).limit(safe_limit)).all()
    return {"activities": [{"id": str(x.id), "tenant_id": str(x.tenant_id), "actor_email": x.actor_email, "module": x.module, "record_id": x.record_id, "action": x.action, "before": x.before_data, "after": x.after_data, "created_at": x.created_at.isoformat()} for x in rows]}

@app.put("/api/records")
def upsert_record(data: RecordIn, background_tasks: BackgroundTasks, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    deleted = db.scalar(select(ActivityEvent.id).where(
        ActivityEvent.tenant_id == user.tenant_id,
        ActivityEvent.record_id == data.record_id,
        ActivityEvent.action == "delete",
    ).limit(1))
    if deleted:
        raise HTTPException(status_code=409, detail="This record was deleted and cannot be restored by an old sync client.")
    item = db.scalar(select(BusinessRecord).where(BusinessRecord.tenant_id == user.tenant_id, BusinessRecord.record_id == data.record_id))
    action = "update" if item else "create"
    before_data = dict(item.payload) if item else None
    if item: item.module, item.payload = data.module, data.payload
    else:
        item = BusinessRecord(tenant_id=user.tenant_id, record_id=data.record_id, module=data.module, payload=data.payload)
        db.add(item)
    db.add(AuditLog(tenant_id=user.tenant_id, user_id=user.id, action=action, module=data.module, record_id=data.record_id))
    event = ActivityEvent(tenant_id=user.tenant_id, actor_user_id=user.id, actor_email=user.email, module=data.module, record_id=data.record_id, action=action, before_data=before_data, after_data=data.payload)
    db.add(event); db.commit(); db.refresh(event)
    queued = _activity_email_allowed(user, action, data.record_id, data.module)
    if queued: background_tasks.add_task(_send_activity_emails_background, [str(event.id)])
    return {"ok": True, "record_id": data.record_id, "activity_logged": True, "email_sent": False, "email_queued": queued}

@app.put("/api/records/batch")
def batch_upsert(data: RecordBatchIn, background_tasks: BackgroundTasks, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    events = []
    for record in data.records:
        deleted = db.scalar(select(ActivityEvent.id).where(
            ActivityEvent.tenant_id == user.tenant_id,
            ActivityEvent.record_id == record.record_id,
            ActivityEvent.action == "delete",
        ).limit(1))
        if deleted:
            continue
        item = db.scalar(select(BusinessRecord).where(BusinessRecord.tenant_id == user.tenant_id, BusinessRecord.record_id == record.record_id))
        action = "update" if item else "create"
        before_data = dict(item.payload) if item else None
        if item: item.module, item.payload = record.module, record.payload
        else: db.add(BusinessRecord(tenant_id=user.tenant_id, record_id=record.record_id, module=record.module, payload=record.payload))
        db.add(AuditLog(tenant_id=user.tenant_id, user_id=user.id, action=action, module=record.module, record_id=record.record_id))
        event = ActivityEvent(tenant_id=user.tenant_id, actor_user_id=user.id, actor_email=user.email, module=record.module, record_id=record.record_id, action=action, before_data=before_data, after_data=record.payload)
        db.add(event); events.append(event)
    db.commit()
    # Bulk sync can touch many rows without user edits. Keep activity history, but
    # do not send one notification email per synced record.
    return {"ok": True, "saved": len(events), "activity_logged": len(events), "emails_sent": 0, "emails_queued": 0}
@app.post("/api/orders/parse-label-pdf")
async def parse_label_pdf(
    file: UploadFile = File(...),
    platform: str = Form(...),
    firm: str = Form(""),
    user: Principal = Depends(current_user),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a PDF file")
    raw = await file.read(20 * 1024 * 1024 + 1)
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF must be 20 MB or smaller")
    try:
        from pypdf import PdfReader
        import io, re
        reader = PdfReader(io.BytesIO(raw))
    except Exception:
        raise HTTPException(status_code=400, detail="Could not read this PDF")
    records = []
    skipped = 0
    for page_no, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        # Only inspect the shipping-label portion; never use invoice data.
        label = re.split(r"TAX\s+INVOICE", text, flags=re.I)[0]
        match = re.search(r"SKU\s+Size\s+Qty\s+Color\s+Order\s+No\.?\s*(.*)", label, flags=re.I|re.S)
        if not match:
            # Some Myntra label layouts use a compact item row.
            match = re.search(r"Product\s+Details\s*(.*)", label, flags=re.I|re.S)
        if not match:
            skipped += 1
            continue
        section = match.group(1)
        lines = [re.sub(r"\s+", " ", x).strip() for x in section.splitlines() if x.strip()]
        parsed = 0
        for line in lines:
            if re.search(r"^(SKU|Size|Qty|Color|Order No)", line, re.I):
                continue
            # Common Meesho label row: SKU, size, quantity, color, marketplace order id.
            row = re.match(r"^(\S+)\s+(.+?)\s+(\d+)\s+([A-Za-z][A-Za-z -]*?)\s+(\d{12,}(?:_\d+)?)$", line)
            if not row:
                continue
            sku, size, qty, color, order_id = row.groups()
            head = label[:match.start()]
            courier_match = re.search(r"\b(Delhivery|Shadowfax|Ecom Express|Blue Dart|Xpressbees|Ekart)\b", head, re.I)
            awb_match = re.search(r"(?<!\d)(?:SF)?[A-Z0-9]{10,22}(?!\w)", head)
            customer_match = re.search(r"Customer Address\s+(.+?)(?:\s+If undelivered|\s+COD:)", head, re.I|re.S)
            customer = re.sub(r"\s+", " ", customer_match.group(1)).strip() if customer_match else ""
            pin_match = re.search(r"\b(\d{6})\b", customer)
            records.append({
                "Date": datetime.now(timezone.utc).date().isoformat(),
                "Platform": platform.strip(),
                "Firm / Account": firm.strip(),
                "Order ID": order_id,
                "SKU / Product": sku,
                "Size": size.strip(),
                "Color": color.strip(),
                "Orders Qty": int(qty),
                "Courier": courier_match.group(1) if courier_match else "",
                "AWB / Tracking No.": awb_match.group(0) if awb_match else "",
                "Customer": customer,
                "Pincode": pin_match.group(1) if pin_match else "",
                "Source PDF": file.filename,
                "PDF Page": page_no,
                "Import Type": "Shipping Label",
            })
            parsed += 1
        if parsed == 0:
            skipped += 1
    return {"records": records, "pages": len(reader.pages), "skipped_pages": skipped, "parsed_lines": len(records)}


@app.delete("/api/records/{record_id}")
def remove_record(record_id: str, background_tasks: BackgroundTasks, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    item = db.scalar(select(BusinessRecord).where(BusinessRecord.tenant_id == user.tenant_id, BusinessRecord.record_id == record_id))
    if not item:
        # Partnership ledger projections may be virtual records (not persisted as BusinessRecord).
        # Deleting either projected bank row must delete the authoritative shared ledger row too.
        linked_kind = None
        linked_id = None
        for prefix, kind in (
            ("partnership-expense-", "expense"),
            ("partnership-settlement-debit-", "settlement"),
            ("partnership-settlement-receipt-", "settlement"),
        ):
            if record_id.startswith(prefix):
                linked_kind = kind
                try:
                    linked_id = UUID(record_id[len(prefix):])
                except ValueError:
                    linked_id = None
                break
        if linked_id and linked_kind == "expense":
            linked = db.get(PartnershipExpense, linked_id)
            if linked:
                if user.role != "super_admin" and linked.paid_by_tenant_id != user.tenant_id:
                    raise HTTPException(status_code=403, detail="Only the paying partner can delete this shared expense")
                members = {m.tenant_id for m, _ in _partnership_members(db, linked.partnership_id)}
                _sync_partnership_expense_to_business_expenses(db, linked, members, delete=True)
                db.delete(linked)
                db.commit()
                return {"ok": True, "partnership_entry_deleted": True}
        if linked_id and linked_kind == "settlement":
            linked = db.get(PartnershipSettlement, linked_id)
            if linked:
                if (user.role != "super_admin" or user.impersonating) and linked.from_tenant_id != user.tenant_id:
                    raise HTTPException(status_code=403, detail="Only the paying partner can delete this settlement")
                members = {m.tenant_id for m, _ in _partnership_members(db, linked.partnership_id)}
                _sync_partnership_settlement_to_business_records(db, linked, members, delete=True)
                db.delete(linked)
                db.commit()
                return {"ok": True, "partnership_entry_deleted": True}
        # Idempotent delete: preserve a tombstone even if the live row is already absent.
        existing = db.scalar(select(ActivityEvent.id).where(
            ActivityEvent.tenant_id == user.tenant_id,
            ActivityEvent.record_id == record_id,
            ActivityEvent.action == "delete",
        ).limit(1))
        if not existing:
            event = ActivityEvent(
                tenant_id=user.tenant_id,
                actor_user_id=user.id,
                actor_email=user.email,
                module="",
                record_id=record_id,
                action="delete",
                before_data={},
                after_data={},
            )
            db.add(event)
            db.add(AuditLog(tenant_id=user.tenant_id, user_id=user.id, action="delete", module="", record_id=record_id))
            db.commit()
        return {"ok": True, "already_deleted": True, "activity_logged": False}
    deleted_payload = dict(item.payload or {})
    # Persisted mirrors are linked to authoritative partnership entries. Remove both sides.
    linked_expense_id = deleted_payload.get("_partnershipExpenseId")
    linked_settlement_id = deleted_payload.get("_partnershipSettlementId")
    if linked_expense_id:
        try:
            linked = db.get(PartnershipExpense, UUID(str(linked_expense_id)))
        except ValueError:
            linked = None
        if linked:
            if user.role != "super_admin" and linked.paid_by_tenant_id != user.tenant_id:
                raise HTTPException(status_code=403, detail="Only the paying partner can delete this shared expense")
            members = {m.tenant_id for m, _ in _partnership_members(db, linked.partnership_id)}
            _sync_partnership_expense_to_business_expenses(db, linked, members, delete=True)
            db.delete(linked)
    if linked_settlement_id:
        try:
            linked = db.get(PartnershipSettlement, UUID(str(linked_settlement_id)))
        except ValueError:
            linked = None
        if linked:
            if (user.role != "super_admin" or user.impersonating) and linked.from_tenant_id != user.tenant_id:
                raise HTTPException(status_code=403, detail="Only the paying partner can delete this settlement")
            members = {m.tenant_id for m, _ in _partnership_members(db, linked.partnership_id)}
            _sync_partnership_settlement_to_business_records(db, linked, members, delete=True)
            db.delete(linked)
    db.add(AuditLog(tenant_id=user.tenant_id, user_id=user.id, action="delete", module=item.module, record_id=item.record_id))
    event = ActivityEvent(
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        actor_email=user.email,
        module=item.module,
        record_id=item.record_id,
        action="delete",
        before_data=deleted_payload,
        after_data=deleted_payload,
    )
    db.add(event)
    db.delete(item)
    db.commit()
    db.refresh(event)
    queued = _activity_email_allowed(user, "delete", record_id, item.module)
    if queued: background_tasks.add_task(_send_activity_emails_background, [str(event.id)])
    return {"ok": True, "activity_logged": True, "email_sent": False, "email_queued": queued}


def _partnership_members(db: Session, partnership_id: UUID):
    rows = db.execute(
        select(PartnershipMember, Tenant)
        .join(Tenant, Tenant.id == PartnershipMember.tenant_id)
        .where(PartnershipMember.partnership_id == partnership_id)
    ).all()
    return rows


def _partnership_access(db: Session, partnership_id: UUID, user: Principal):
    partnership = db.get(Partnership, partnership_id)
    if not partnership or partnership.status != "active":
        raise HTTPException(status_code=404, detail="Partnership not found")
    if user.role == "super_admin" and not user.impersonating:
        return partnership
    member = db.scalar(select(PartnershipMember).where(
        PartnershipMember.partnership_id == partnership_id,
        PartnershipMember.tenant_id == user.tenant_id,
    ))
    if not member:
        raise HTTPException(status_code=403, detail="You are not a member of this partnership")
    return partnership


def _partnership_summary(db: Session, partnership_id: UUID):
    members = _partnership_members(db, partnership_id)
    balances = {str(member.tenant_id): 0.0 for member, _ in members}
    for expense in db.scalars(select(PartnershipExpense).where(PartnershipExpense.partnership_id == partnership_id)).all():
        payer = str(expense.paid_by_tenant_id)
        balances[payer] = balances.get(payer, 0.0) + float(expense.amount)
        for member, _tenant in members:
            balances[str(member.tenant_id)] -= round(float(expense.amount) * float(member.share_percent) / 100, 2)
    # Settlement is cash paid by the debtor to the creditor:
    # the payer's negative balance moves toward zero; the receiver's
    # positive balance also moves toward zero.
    for item in db.scalars(select(PartnershipSettlement).where(PartnershipSettlement.partnership_id == partnership_id)).all():
        balances[str(item.from_tenant_id)] = balances.get(str(item.from_tenant_id), 0.0) + float(item.amount)
        balances[str(item.to_tenant_id)] = balances.get(str(item.to_tenant_id), 0.0) - float(item.amount)
    return [{"tenant_id": str(member.tenant_id), "partner_name": tenant.name,
             "share_percent": float(member.share_percent),
             "net_balance": round(balances[str(member.tenant_id)], 2)}
            for member, tenant in members]


@app.post("/api/admin/partnerships", status_code=201)
def create_partnership(data: dict, admin: Principal = Depends(current_user), db: Session = Depends(get_db)):
    name = str(data.get("name", "")).strip()
    business_name = str(data.get("business_name", "")).strip()
    members = data.get("members")
    if not name or not business_name or not isinstance(members, list) or len(members) < 2:
        raise HTTPException(status_code=422, detail="Name, business name and at least two partners are required")
    parsed = []
    seen = set()
    for item in members:
        try:
            tenant_id = UUID(str(item.get("tenant_id")))
            share = float(item.get("share_percent"))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=422, detail="Each partner needs a valid tenant ID and share percentage")
        if tenant_id in seen or not 0 < share <= 100:
            raise HTTPException(status_code=422, detail="Partner entries must be unique and shares must be between 0 and 100")
        partner = _partner_for_tenant(db, tenant_id)
        if not partner or partner.status != "active":
            raise HTTPException(status_code=422, detail="All selected partners must be active")
        seen.add(tenant_id)
        parsed.append((tenant_id, share))
    if round(sum(x[1] for x in parsed), 2) != 100:
        raise HTTPException(status_code=422, detail="Partner share percentages must total exactly 100")
    if admin.role != "super_admin":
        if admin.impersonating or admin.tenant_id is None:
            raise HTTPException(status_code=403, detail="Only a partner logged into their own account can create a partnership")
        if admin.tenant_id not in seen:
            raise HTTPException(status_code=403, detail="A partner can create a partnership only when including their own account")
    partnership = Partnership(name=name, business_name=business_name, created_by=admin.id)
    db.add(partnership)
    db.flush()
    for tenant_id, share in parsed:
        db.add(PartnershipMember(partnership_id=partnership.id, tenant_id=tenant_id, share_percent=share))
    db.commit()
    return {"partnership_id": str(partnership.id), "name": name, "business_name": business_name,
            "members": _partnership_summary(db, partnership.id)}


@app.get("/api/partnerships")
def list_partnerships(user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    query = select(Partnership).where(Partnership.status == "active")
    if user.role != "super_admin" or user.impersonating:
        query = query.join(PartnershipMember, PartnershipMember.partnership_id == Partnership.id).where(
            PartnershipMember.tenant_id == user.tenant_id)
    partnerships = db.scalars(query.order_by(Partnership.created_at.desc())).all()
    result = []
    for p in partnerships:
        result.append({"partnership_id": str(p.id), "name": p.name, "business_name": p.business_name,
                       "members": _partnership_summary(db, p.id)})
    return {"partnerships": result}


@app.get("/api/partnerships/{partnership_id}/ledger")
def partnership_ledger(partnership_id: UUID, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    partnership = _partnership_access(db, partnership_id, user)
    expenses = db.scalars(select(PartnershipExpense).where(
        PartnershipExpense.partnership_id == partnership_id).order_by(PartnershipExpense.expense_date.desc())).all()
    settlements = db.scalars(select(PartnershipSettlement).where(
        PartnershipSettlement.partnership_id == partnership_id).order_by(PartnershipSettlement.settlement_date.desc())).all()
    tenants = {str(t.id): t.name for t in db.scalars(select(Tenant)).all()}
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    # Backfill shared expenses and settlement cash movements into each member's bank ledgers.
    for expense in expenses:
        _sync_partnership_expense_to_business_expenses(db, expense, member_ids)
    for settlement in settlements:
        _sync_partnership_settlement_to_business_records(db, settlement, member_ids)
    if expenses or settlements:
        db.commit()
    return {"partnership_id": str(partnership.id), "name": partnership.name,
            "business_name": partnership.business_name,
            "members": _partnership_summary(db, partnership_id),
            "expenses": [{"id": str(x.id), "date": x.expense_date.date().isoformat(),
                          "business_name": x.business_name, "description": x.description,
                          "amount": float(x.amount), "paid_by_tenant_id": str(x.paid_by_tenant_id),
                          "paid_by": tenants.get(str(x.paid_by_tenant_id), "")} for x in expenses],
            "settlements": [{"id": str(x.id), "date": x.settlement_date.date().isoformat(),
                             "from_tenant_id": str(x.from_tenant_id), "from_partner": tenants.get(str(x.from_tenant_id), ""),
                             "to_tenant_id": str(x.to_tenant_id), "to_partner": tenants.get(str(x.to_tenant_id), ""),
                             "amount": float(x.amount), "notes": x.notes} for x in settlements]}


def _sync_partnership_expense_to_business_expenses(db: Session, item: PartnershipExpense, member_ids: set[UUID], delete: bool = False):
    """Record the shared expense once, in the actual payer's Bank Debit only."""
    record_id = f"partnership-expense-{item.id}"
    # Remove any mirrored copies from all non-payer partner tenants to prevent double counting.
    for tenant_id in member_ids:
        record = db.scalar(select(BusinessRecord).where(
            BusinessRecord.tenant_id == tenant_id,
            BusinessRecord.record_id == record_id,
        ))
        if delete or tenant_id != item.paid_by_tenant_id:
            if record:
                db.delete(record)
            continue
        payer = db.get(Tenant, tenant_id)
        business_label = item.business_name or "Partnership"
        payload = {
            "Date": item.expense_date.date().isoformat(),
            "Payment Account": f"Partnership - {business_label}",
            "Expense": float(item.amount),
            "Details": f"{item.description} | Partnership: {business_label} | Paid by: {payer.name if payer else 'Partner'}",
            "Payment Mode": "Partnership",
            "_syncId": record_id,
            "_partnershipExpenseId": str(item.id),
            "_partnershipId": str(item.partnership_id),
            "_isPartnershipExpense": True,
        }
        if record:
            record.module = "Expenses"
            record.payload = payload
        else:
            db.add(BusinessRecord(
                tenant_id=tenant_id,
                record_id=record_id,
                module="Expenses",
                payload=payload,
            ))


@app.post("/api/partnerships/{partnership_id}/expenses", status_code=201)
def create_partnership_expense(partnership_id: UUID, data: dict, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    try:
        amount = round(float(data.get("amount")), 2)
        paid_by = UUID(str(data.get("paid_by_tenant_id")))
        expense_date = datetime.fromisoformat(str(data.get("date")))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Valid amount, paying partner and date are required")
    description = str(data.get("description", "")).strip()
    business_name = str(data.get("business_name", "")).strip()
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    if user.role != "super_admin" and paid_by != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only record expenses they personally paid")
    if amount <= 0 or paid_by not in member_ids or not description or not business_name:
        raise HTTPException(status_code=422, detail="Expense details are invalid")
    item = PartnershipExpense(partnership_id=partnership_id, paid_by_tenant_id=paid_by,
        created_by=user.id, business_name=business_name, description=description,
        amount=amount, expense_date=expense_date)
    db.add(item)
    db.flush()
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    _sync_partnership_expense_to_business_expenses(db, item, member_ids)
    db.commit()
    return {"ok": True, "expense_id": str(item.id)}



def _sync_partnership_settlement_to_business_records(db: Session, item: PartnershipSettlement, member_ids: set[UUID], delete: bool = False):
    """Mirror settlement cash movement: payer Bank Debit, receiver Bank Received."""
    debit_id = f"partnership-settlement-debit-{item.id}"
    receipt_id = f"partnership-settlement-receipt-{item.id}"
    from_partner = db.get(Tenant, item.from_tenant_id)
    to_partner = db.get(Tenant, item.to_tenant_id)
    partnership = db.get(Partnership, item.partnership_id)
    label = (partnership.business_name or partnership.name) if partnership else "Partnership"
    desired = {
        debit_id: (item.from_tenant_id, "Expenses", {
            "Date": item.settlement_date.date().isoformat(),
            "Payment Account": f"Partnership Settlement - {label}",
            "Expense": float(item.amount),
            "Details": f"Settlement paid to {to_partner.name if to_partner else 'Partner'} | Partnership: {label} | From: {from_partner.name if from_partner else 'Partner'}",
            "Payment Mode": "Partnership Settlement",
            "_syncId": debit_id,
            "_partnershipSettlementId": str(item.id),
            "_isPartnershipSettlement": True,
        }),
        receipt_id: (item.to_tenant_id, "Bank Received", {
            "Date": item.settlement_date.date().isoformat(),
            "Platform": "Partnership Settlement",
            "Account Name": f"Partnership Settlement - {label}",
            "Amount": float(item.amount),
            "Details": f"Settlement received from {from_partner.name if from_partner else 'Partner'} | Partnership: {label}",
            "Brand": label,
            "_syncId": receipt_id,
            "_partnershipSettlementId": str(item.id),
            "_isPartnershipSettlement": True,
        }),
    }
    for tenant_id in member_ids:
        for record_id, (target_tenant, module, payload) in desired.items():
            record = db.scalar(select(BusinessRecord).where(
                BusinessRecord.tenant_id == tenant_id,
                BusinessRecord.record_id == record_id,
            ))
            if delete or tenant_id != target_tenant:
                if record:
                    db.delete(record)
            elif record:
                record.module = module
                record.payload = payload
            else:
                db.add(BusinessRecord(
                    tenant_id=tenant_id, record_id=record_id, module=module, payload=payload,
                ))


@app.put("/api/partnerships/{partnership_id}/expenses/{expense_id}")
def update_partnership_expense(partnership_id: UUID, expense_id: UUID, data: dict,
                              user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    item = db.scalar(select(PartnershipExpense).where(
        PartnershipExpense.id == expense_id, PartnershipExpense.partnership_id == partnership_id))
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    if user.role != "super_admin" and item.paid_by_tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only edit expenses they personally paid")
    try:
        amount = round(float(data.get("amount", item.amount)), 2)
        expense_date = datetime.fromisoformat(str(data.get("date", item.expense_date.date().isoformat())))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Valid amount and date are required")
    description = str(data.get("description", item.description)).strip()
    if amount <= 0 or not description:
        raise HTTPException(status_code=422, detail="Expense details are invalid")
    item.amount = amount
    item.expense_date = expense_date
    item.description = description
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    _sync_partnership_expense_to_business_expenses(db, item, member_ids)
    db.commit()
    return {"ok": True}


@app.delete("/api/partnerships/{partnership_id}/expenses/{expense_id}")
def delete_partnership_expense(partnership_id: UUID, expense_id: UUID,
                               user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    item = db.scalar(select(PartnershipExpense).where(
        PartnershipExpense.id == expense_id, PartnershipExpense.partnership_id == partnership_id))
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    if user.role != "super_admin" and item.paid_by_tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only delete expenses they personally paid")
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    _sync_partnership_expense_to_business_expenses(db, item, member_ids, delete=True)
    # Tombstone the projected bank-debit ID for every partner so stale sync/fallback
    # reads cannot recreate the deleted expense after the authoritative row is removed.
    record_id = f"partnership-expense-{item.id}"
    for tenant_id in member_ids:
        already_deleted = db.scalar(select(ActivityEvent.id).where(
            ActivityEvent.tenant_id == tenant_id,
            ActivityEvent.record_id == record_id,
            ActivityEvent.action == "delete",
        ).limit(1))
        if not already_deleted:
            db.add(ActivityEvent(
                tenant_id=tenant_id,
                actor_user_id=user.id,
                actor_email=user.email,
                module="Expenses",
                record_id=record_id,
                action="delete",
                before_data={},
                after_data={},
            ))
    db.delete(item)
    db.commit()
    return {"ok": True}


@app.put("/api/partnerships/{partnership_id}/settlements/{settlement_id}")
def update_partnership_settlement(partnership_id: UUID, settlement_id: UUID, data: dict,
                                  user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    item = db.scalar(select(PartnershipSettlement).where(
        PartnershipSettlement.id == settlement_id, PartnershipSettlement.partnership_id == partnership_id))
    if not item:
        raise HTTPException(status_code=404, detail="Settlement not found")
    if (user.role != "super_admin" or user.impersonating) and item.from_tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only edit settlements they paid")
    try:
        amount = round(float(data.get("amount", item.amount)), 2)
        settlement_date = datetime.fromisoformat(str(data.get("date", item.settlement_date.date().isoformat())))
        to_id = UUID(str(data.get("to_tenant_id", item.to_tenant_id)))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Valid amount, receiving partner and date are required")
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    if amount <= 0 or to_id == item.from_tenant_id or to_id not in member_ids:
        raise HTTPException(status_code=422, detail="Settlement details are invalid")
    item.amount = amount
    item.settlement_date = settlement_date
    item.to_tenant_id = to_id
    item.notes = str(data.get("notes", item.notes)).strip()
    _sync_partnership_settlement_to_business_records(db, item, member_ids)
    db.commit()
    return {"ok": True}


@app.delete("/api/partnerships/{partnership_id}/settlements/{settlement_id}")
def delete_partnership_settlement(partnership_id: UUID, settlement_id: UUID,
                                  user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    item = db.scalar(select(PartnershipSettlement).where(
        PartnershipSettlement.id == settlement_id, PartnershipSettlement.partnership_id == partnership_id))
    if not item:
        raise HTTPException(status_code=404, detail="Settlement not found")
    if (user.role != "super_admin" or user.impersonating) and item.from_tenant_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only delete settlements they paid")
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    _sync_partnership_settlement_to_business_records(db, item, member_ids, delete=True)
    # Tombstone both cash-movement projections in every partner workspace. This
    # prevents stale clients or old sync queues from restoring deleted settlement rows.
    for record_id, module in (
        (f"partnership-settlement-debit-{item.id}", "Expenses"),
        (f"partnership-settlement-receipt-{item.id}", "Bank Received"),
    ):
        for tenant_id in member_ids:
            already_deleted = db.scalar(select(ActivityEvent.id).where(
                ActivityEvent.tenant_id == tenant_id,
                ActivityEvent.record_id == record_id,
                ActivityEvent.action == "delete",
            ).limit(1))
            if not already_deleted:
                db.add(ActivityEvent(
                    tenant_id=tenant_id,
                    actor_user_id=user.id,
                    actor_email=user.email,
                    module=module,
                    record_id=record_id,
                    action="delete",
                    before_data={},
                    after_data={},
                ))
    db.delete(item)
    db.commit()
    return {"ok": True}

@app.post("/api/partnerships/{partnership_id}/settlements", status_code=201)
def create_partnership_settlement(partnership_id: UUID, data: dict, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    _partnership_access(db, partnership_id, user)
    try:
        amount = round(float(data.get("amount")), 2)
        from_id = UUID(str(data.get("from_tenant_id")))
        to_id = UUID(str(data.get("to_tenant_id")))
        settlement_date = datetime.fromisoformat(str(data.get("date")))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Valid amount, partners and date are required")
    member_ids = {m.tenant_id for m, _ in _partnership_members(db, partnership_id)}
    if (user.role != "super_admin" or user.impersonating) and from_id != user.tenant_id:
        raise HTTPException(status_code=403, detail="Partners can only record settlements paid from their own workspace")
    if amount <= 0 or from_id == to_id or from_id not in member_ids or to_id not in member_ids:
        raise HTTPException(status_code=422, detail="Settlement details are invalid")
    item = PartnershipSettlement(partnership_id=partnership_id, from_tenant_id=from_id,
        to_tenant_id=to_id, created_by=user.id, amount=amount,
        settlement_date=settlement_date, notes=str(data.get("notes", "")).strip())
    db.add(item)
    db.flush()
    _sync_partnership_settlement_to_business_records(db, item, member_ids)
    db.commit()
    return {"ok": True, "settlement_id": str(item.id)}
