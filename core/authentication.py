import hashlib
from django.contrib.auth import get_user_model
from rest_framework import authentication, exceptions

from .firebase import verify_id_token

User = get_user_model()

class FirebaseAuthentication(authentication.BaseAuthentication):
    keyword = "Bearer"

    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        if not header:
            return None

        parts = header.split(" ", 1)
        if len(parts) != 2 or parts[0] != self.keyword:
            raise exceptions.AuthenticationFailed("Invalid authorization header format.")

        token = parts[1].strip()
        if not token:
            raise exceptions.AuthenticationFailed("Missing token.")

        try:
            decoded = verify_id_token(token)
        except ValueError as exc:
            raise exceptions.AuthenticationFailed(str(exc)) from exc

        uid = decoded.get("uid")
        email = decoded.get("email") or ""
        phone_number = decoded.get("phone_number") or ""
        if not uid:
            raise exceptions.AuthenticationFailed("Token missing uid.")

        # A Firebase UID is the identity binding. Never grant a privileged role
        # through phone, email equality, or an unverified token email.
        username = "fb_" + hashlib.sha256(uid.encode("utf-8")).hexdigest()[:32]
        matches = list(User.objects.filter(firebase_uid=uid)[:2])
        if len(matches) > 1:
            raise exceptions.AuthenticationFailed("Identity requires administrator review.")
        user = matches[0] if matches else None
        if user is None and email:
            candidates = list(User.objects.filter(email__iexact=email)[:2])
            if candidates:
                candidate = candidates[0]
                privileged = (candidate.is_staff or candidate.is_superuser
                              or candidate.role in {"admin", "superadmin", "builder"})
                if (len(candidates) != 1 or privileged or candidate.firebase_uid
                        or not candidate.is_active or decoded.get("email_verified") is not True):
                    raise exceptions.AuthenticationFailed("Account requires administrator review.")
                # Ordinary verified, unlinked homeowner only. Staff UID bindings
                # must be established by a trusted administrator independently.
                eligible = User.objects.filter(pk=candidate.pk, role="homeowner", is_active=True,
                                               is_staff=False, is_superuser=False)
                updated = eligible.filter(firebase_uid__isnull=True).update(firebase_uid=uid)
                if not updated:
                    updated = eligible.filter(firebase_uid="").update(firebase_uid=uid)
                if not updated:
                    raise exceptions.AuthenticationFailed("Account requires administrator review.")
                candidate.refresh_from_db()
                user = candidate

        if user is None:
            user = User.objects.create(
                firebase_uid=uid,
                username=username,
                email=email if decoded.get("email_verified") is True else "",
                first_name=decoded.get("name", "")[:150],
            )
        if not user.is_active:
            raise exceptions.AuthenticationFailed("Account is disabled.")

        changed = False
        if email and decoded.get("email_verified") is True and user.email != email:
            user.email = email
            changed = True
        if not user.username:
            user.username = username
            changed = True
        if phone_number and user.phone != phone_number:
            user.phone = phone_number
            changed = True
        if user.is_superuser and user.role != "superadmin":
            user.role = "superadmin"
            changed = True
        elif user.is_staff and user.role not in {"admin", "superadmin"}:
            user.role = "admin"
            changed = True
        if changed:
            user.save(update_fields=["email", "username", "phone", "role"])

        return user, token
