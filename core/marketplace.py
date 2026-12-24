"""V14 marketplace adapter over Django's existing Lead and User records."""
import hashlib
import hmac
import json
import re
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Lead, MarketplaceReceipt, MarketplaceEvent

User = get_user_model()
SERVICES = {"Fix & maintain", "Renovate & upgrade", "Build from scratch", "Site & equipment", "Other"}
SOURCES = {"website", "flutter", "whatsapp", "google_business", "instagram", "facebook", "telegram", "x", "youtube", "reddit", "other"}
CONSENT_VERSION = "callback-assigned-provider-v1"
STATES = {"new", "qualified", "assigned", "accepted", "declined", "visit_proposed", "visit_confirmed",
          "quoted", "in_progress", "completed", "cancelled"}
TRANSITIONS = {
    "new": {"qualified", "cancelled"},
    "qualified": {"assigned", "cancelled"},
    "assigned": {"accepted", "declined", "cancelled"},
    "accepted": {"visit_proposed", "quoted", "declined", "cancelled"},
    "visit_proposed": {"visit_confirmed", "quoted", "declined", "cancelled"},
    "visit_confirmed": {"quoted", "in_progress", "declined", "cancelled"},
    "quoted": {"in_progress", "cancelled"},
    "in_progress": {"completed", "cancelled"},
    "declined": {"qualified", "assigned", "cancelled"},
}
BUILDER_TRANSITIONS = {
    "assigned": {"accepted", "declined"}, "accepted": {"visit_proposed", "quoted", "declined"},
    "visit_proposed": {"quoted", "declined"}, "visit_confirmed": {"quoted", "in_progress", "declined"},
    "quoted": {"in_progress"}, "in_progress": {"completed"},
}
LEAD_STATES = {
    "new": "new", "qualified": "qualified", "assigned": "contacted", "accepted": "contacted",
    "declined": "contacted", "visit_proposed": "contacted", "visit_confirmed": "contacted", "quoted": "quoted",
    "in_progress": "quoted", "completed": "converted", "cancelled": "lost",
}


def _error(message, code=400):
    return Response({"error": message}, status=code)


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _key(value, minimum=12):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{%d,100}" % minimum, value) is not None


def _phone(value):
    if not isinstance(value, str):
        return None
    digits = re.sub(r"[^0-9]", "", value)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return "+91" + digits if re.fullmatch(r"[6-9][0-9]{9}", digits) else None


def _public_id(receipt):
    return "PW-" + str(receipt.public_id)


def _parse_id(value):
    if not isinstance(value, str) or not value.startswith("PW-"):
        return None
    try:
        return uuid.UUID(value[3:])
    except (ValueError, AttributeError):
        return None


def _display_name(user):
    return user.get_full_name().strip() or user.username


def _admin(user):
    return bool(user.is_authenticated and user.is_active and (
        user.is_staff or user.is_superuser or user.role in {"admin", "superadmin"}
    ))


def _builder(user):
    return bool(user.is_authenticated and user.is_active and user.role == "builder"
                and user.mestri_request_status == "approved")


def _providers():
    # The existing approved builder role is the onboarding/verification gate.
    return User.objects.filter(is_active=True, role="builder", mestri_request_status="approved")


def _record(r, staff=False):
    lead = r.lead
    out = {
        "id": _public_id(r), "status": r.status, "visit": r.visit, "quote": r.quote,
        "provider_name": _display_name(lead.assigned_to) if lead.assigned_to_id else None,
        "updated_at": r.updated_at.isoformat(),
    }
    if staff:
        out.update(name=lead.name, phone=lead.phone, service=lead.service, area=lead.location,
                   details=lead.details, timing=r.timing, preferred=r.preferred, source=r.source,
                   referral=r.referral, assigned_to=str(lead.assigned_to_id) if lead.assigned_to_id else None,
                   created_at=lead.created_at.isoformat(), consent_at=r.consent_at.isoformat())
    return out


class MarketplaceView(APIView):
    """V14 request/receipt API; staff operations reuse authenticated Django identities."""
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    def _origin_allowed(self, request):
        origin = request.headers.get("Origin")
        # Native Flutter/server callers may omit Origin; browsers may not bypass this gate.
        if not origin:
            return True
        current = request.scheme + "://" + request.get_host()
        return origin == current or origin in settings.CORS_ALLOWED_ORIGINS

    def _staff_required(self, request):
        if not request.user.is_authenticated:
            return _error("Sign in required.", 401)
        if not (_admin(request.user) or _builder(request.user)):
            return _error("Approved staff account required.", 403)
        return None

    def get(self, request):
        action = request.query_params.get("action", "health")
        if action == "health":
            try:
                MarketplaceReceipt.objects.exists()
            except DatabaseError:
                return _error("Service database or migration is not ready.", 503)
            return Response({"ready": True, "auth": "django"})
        if action not in {"workspace", "events"}:
            return _error("Not found.", 404)
        denied = self._staff_required(request)
        if denied is not None:
            return denied
        admin = _admin(request.user)
        if action == "events":
            if not admin:
                return _error("Forbidden.", 403)
            events = MarketplaceEvent.objects.select_related("receipt").order_by("-created_at")[:200]
            return Response({"events": [{"created_at": e.created_at.isoformat(), "actor_id": e.actor_id,
                                         "event": e.action, "detail": e.detail,
                                         "request_id": _public_id(e.receipt)} for e in events]})
        records = MarketplaceReceipt.objects.select_related("lead__assigned_to").order_by("-lead__created_at")
        view = request.query_params.get("view")
        if view and not admin:
            return _error("Forbidden.", 403)
        if view:
            if not re.fullmatch(r"[0-9]{1,18}", view):
                return _error("Invalid provider.")
            records = records.filter(lead__assigned_to_id=int(view))
        elif not admin:
            records = records.filter(lead__assigned_to_id=request.user.pk)
        providers = _providers() if admin else _providers().filter(pk=request.user.pk)
        provider_rows = [{"id": str(p.pk), "name": _display_name(p), "status": "active",
                          **({"phone": p.phone} if admin else {})} for p in providers.order_by("pk")]
        return Response({"user": {"id": str(request.user.pk), "name": _display_name(request.user),
                                   "role": "admin" if admin else "contractor"},
                         "requests": [_record(r, staff=True) for r in records[:250]],
                         "providers": provider_rows, "staff": [], "view": view})

    def post(self, request):
        if not self._origin_allowed(request):
            return _error("Origin not allowed.", 403)
        try:
            if int(request.META.get("CONTENT_LENGTH") or 0) > 16000:
                return _error("Request too large.", 413)
        except (ValueError, TypeError):
            return _error("Invalid request length.")
        b = request.data
        if not isinstance(b, dict) or len(json.dumps(b).encode("utf-8")) > 16000:
            return _error("Invalid request or request too large.")
        action = request.query_params.get("action")
        if action == "request":
            return self._intake(b)
        if action == "customer":
            return self._receipt(b)
        if action == "update":
            denied = self._staff_required(request)
            return denied if denied is not None else self._update(request.user, b)
        # Do not accept pilot phone+secret login or expose invitations. Existing Django auth is canonical.
        return _error("Not found.", 404)

    def _intake(self, b):
        area, service, phone = _text(b.get("area"), 120), _text(b.get("service"), 80), _phone(b.get("phone"))
        client_key, token = b.get("clientKey"), b.get("receiptToken")
        if (b.get("website") or not area or service not in SERVICES or not phone
                or b.get("consent") is not True or not _key(client_key) or not _key(token, 32)):
            return _error("Choose a service, enter locality and valid mobile, and consent to a callback.")
        source = _text(b.get("source"), 32).lower() or "website"
        if source not in SOURCES:
            source = "other"
        preferred = b.get("preferred")
        if preferred not in ("vijay", "krishna", "any"):
            preferred = "any"
        key_hash, token_hash = _hash(client_key), _hash(token)

        def existing():
            return MarketplaceReceipt.objects.filter(client_key_hash=key_hash).first()

        def duplicate(old):
            if old and hmac.compare_digest(old.receipt_hash, token_hash):
                return Response({"id": _public_id(old), "duplicate": True})
            return _error("Request key already used.", 409)

        old = existing()
        if old is not None:
            return duplicate(old)
        try:
            with transaction.atomic():
                lead = Lead.objects.create(name=_text(b.get("name"), 80), phone=phone, service=service,
                                           location=area, details=_text(b.get("details"), 1500), status="new")
                r = MarketplaceReceipt.objects.create(
                    lead=lead, client_key_hash=key_hash, receipt_hash=token_hash, consent_at=timezone.now(),
                    consent_version=CONSENT_VERSION, preferred=preferred, timing=_text(b.get("timing"), 60),
                    source=source, referral=_text(b.get("referral"), 80),
                )
                MarketplaceEvent.objects.create(receipt=r, action="request_created", detail=CONSENT_VERSION)
        except IntegrityError:
            old = existing()
            if old is None:
                raise
            return duplicate(old)
        return Response({"id": _public_id(r), "status": r.status}, status=201)

    def _receipt(self, b):
        key, token = _parse_id(b.get("id")), b.get("receiptToken")
        if not key or not _key(token, 32):
            return _error("Request not found.", 404)
        r = MarketplaceReceipt.objects.select_related("lead__assigned_to").filter(
            public_id=key, receipt_hash=_hash(token)).first()
        return Response({"request": _record(r)}) if r else _error("Request not found.", 404)

    @transaction.atomic
    def _update(self, user, b):
        key = _parse_id(b.get("id"))
        if not key:
            return _error("Request not found.", 404)
        r = MarketplaceReceipt.objects.select_for_update().filter(public_id=key).first()
        if not r:
            return _error("Request not found.", 404)
        lead = Lead.objects.select_for_update().get(pk=r.lead_id)
        admin = _admin(user)
        if not admin and lead.assigned_to_id != user.pk:
            return _error("Request not found.", 404)
        if b.get("expectedVersion") != r.updated_at.isoformat():
            return _error("Request changed; refresh before saving.", 409)
        current = r.status
        if current in {"completed", "cancelled"}:
            return _error("Closed requests cannot be modified.", 409)
        next_status = b.get("status", current)
        if not isinstance(next_status, str) or next_status not in STATES:
            return _error("Invalid status.")
        assignee = lead.assigned_to_id
        changed_provider = False
        if "assigned_to" in b:
            if not admin:
                return _error("Forbidden.", 403)
            raw = b["assigned_to"]
            if raw is None or raw == "":
                new_assignee = None
            elif isinstance(raw, (str, int)) and re.fullmatch(r"[0-9]{1,18}", str(raw)):
                p = _providers().filter(pk=int(raw)).first()
                if p is None:
                    return _error("Select an approved, active contractor.")
                new_assignee = p.pk
            else:
                return _error("Invalid provider.")
            if new_assignee != assignee:
                if current in {"in_progress"}:
                    return _error("Do not reassign work already in progress.", 409)
                changed_provider = True
                assignee = new_assignee
                # Assignment is an explicit administrative action; never inferred from preference.
                next_status = "assigned" if assignee else "qualified"
        if not changed_provider and next_status != current:
            allowed = TRANSITIONS if admin else BUILDER_TRANSITIONS
            if next_status not in allowed.get(current, set()):
                return _error("Status transition not permitted.", 403)
        if next_status in {"assigned", "accepted", "visit_proposed", "visit_confirmed", "quoted", "in_progress", "completed"} and not assignee:
            return _error("Assign an approved contractor first.")
        visit = "" if changed_provider else _text(b.get("visit"), 200) if "visit" in b else r.visit
        quote = "" if changed_provider else _text(b.get("quote"), 1200) if "quote" in b else r.quote
        if next_status in {"visit_proposed", "visit_confirmed"} and not visit:
            return _error("Enter the proposed or confirmed visit.")
        if next_status in {"quoted", "in_progress", "completed"} and not quote:
            return _error("Enter quote scope and amount.")
        lead.assigned_to_id = assignee
        lead.status = LEAD_STATES[next_status]
        lead.save(update_fields=["assigned_to", "status", "updated_at"])
        r.status, r.visit, r.quote = next_status, visit, quote
        r.save(update_fields=["status", "visit", "quote", "updated_at"])
        MarketplaceEvent.objects.create(receipt=r, actor=user, action="request_updated",
                                        detail=f"{current} -> {next_status}; assignment_changed={changed_provider}")
        return Response({"ok": True, "updated_at": r.updated_at.isoformat()})
