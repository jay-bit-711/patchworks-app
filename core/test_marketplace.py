from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from .models import Lead, MarketplaceReceipt, MarketplaceEvent

User = get_user_model()
BASE = "/api/marketplace/?action="


@override_settings(CORS_ALLOWED_ORIGINS=["https://patchworks.in"])
class MarketplaceTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="operator", password="test-secret", role="superadmin")
        self.first = User.objects.create_user(username="first", role="builder", mestri_request_status="approved")
        self.second = User.objects.create_user(username="second", role="builder", mestri_request_status="approved")
        self.candidate = User.objects.create_user(username="candidate", role="builder", mestri_request_status="pending")
        self.customer = User.objects.create_user(username="customer", role="homeowner")
        self.payload = dict(service="Fix & maintain", area="Patancheru", phone="9876543210",
                            consent=True, clientKey="k"*48, receiptToken="t"*48, source="instagram", referral="launch")

    def create_request(self):
        result = self.client.post(BASE+"request", self.payload, format="json")
        self.assertEqual(result.status_code, 201, result.data)
        return result.data["id"]

    def update(self, public_id, **data):
        r = MarketplaceReceipt.objects.get(public_id=public_id[3:])
        return self.client.post(BASE+"update", {"id": public_id, "expectedVersion": r.updated_at.isoformat(), **data}, format="json")

    def test_health_and_legacy_lead_compatible(self):
        self.assertEqual(self.client.get(BASE+"health").status_code, 200)
        legacy = self.client.post("/api/leads/", {"name":"Legacy", "phone":"9876543211"}, format="json")
        self.assertEqual(legacy.status_code, 201)

    def test_three_fields_and_consent_saved_no_duplicate_lead(self):
        rid = self.create_request()
        r = MarketplaceReceipt.objects.get()
        self.assertEqual(r.lead.name, "")
        self.assertEqual(r.lead.phone, "+919876543210")
        self.assertEqual(r.source, "instagram")
        self.assertEqual(r.referral, "launch")
        self.assertEqual(r.consent_version, "callback-assigned-provider-v1")
        self.assertNotEqual(r.receipt_hash, self.payload["receiptToken"])
        dup = self.client.post(BASE+"request", self.payload, format="json")
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(dup.data["id"], rid)
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(MarketplaceEvent.objects.count(), 1)
        bad = {**self.payload, "receiptToken":"z"*48}
        self.assertEqual(self.client.post(BASE+"request", bad, format="json").status_code, 409)

    def test_invalid_consent_phone_origin_and_honeypot(self):
        for change in ({"consent":False}, {"consent":"true"}, {"phone":"+911234567890"},
                       {"area":""}, {"service":"Unknown"}, {"website":"bot"}, {"receiptToken":"short"}):
            r = self.client.post(BASE+"request", {**self.payload, **change}, format="json")
            self.assertEqual(r.status_code, 400, change)
        self.assertEqual(self.client.post(BASE+"request", self.payload, format="json",
                                         HTTP_ORIGIN="https://untrusted.example").status_code, 403)
        self.assertEqual(Lead.objects.count(), 0)

    def test_tracking_requires_receipt_and_redacts_pii(self):
        rid = self.create_request()
        for token in ("z"*48, "", "short"):
            self.assertEqual(self.client.post(BASE+"customer", {"id":rid,"receiptToken":token}, format="json").status_code, 404)
        result = self.client.post(BASE+"customer", {"id":rid,"receiptToken":self.payload["receiptToken"]}, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result["Cache-Control"], "no-store")
        self.assertEqual(set(result.data["request"]), {"id", "status", "visit", "quote", "provider_name", "updated_at"})
        self.assertEqual(result.data["request"]["id"], rid)

    def test_workspace_permission_and_unapproved_candidate(self):
        rid = self.create_request()
        self.assertEqual(self.client.get(BASE+"workspace").status_code, 401)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(BASE+"workspace").status_code, 403)
        self.client.force_authenticate(self.candidate)
        self.assertEqual(self.client.get(BASE+"workspace").status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.update(rid, assigned_to=str(self.candidate.pk)).status_code, 400)
        self.assertEqual(len(self.client.get(BASE+"workspace").data["requests"]), 1)

    def test_assignment_isolation_and_lifecycle(self):
        rid = self.create_request()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.update(rid, status="qualified").status_code, 200)
        self.assertEqual(self.update(rid, assigned_to=str(self.first.pk)).status_code, 200)
        self.client.force_authenticate(self.second)
        self.assertEqual(self.client.get(BASE+"workspace").data["requests"], [])
        self.assertEqual(self.update(rid, status="accepted").status_code, 404)
        self.assertEqual(self.client.get(BASE+"events").status_code, 403)
        self.client.force_authenticate(self.first)
        self.assertEqual(len(self.client.get(BASE+"workspace").data["requests"]), 1)
        self.assertEqual(self.update(rid, assigned_to=str(self.second.pk)).status_code, 403)
        self.assertEqual(self.update(rid, status="completed").status_code, 403)
        self.assertEqual(self.update(rid, status="accepted").status_code, 200)
        self.assertEqual(self.update(rid, status="visit_proposed").status_code, 400)
        self.assertEqual(self.update(rid, status="visit_proposed", visit="Agreed slot").status_code, 200)
        self.assertEqual(self.update(rid, status="visit_confirmed").status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.update(rid, status="visit_confirmed").status_code, 200)
        self.client.force_authenticate(self.first)
        self.assertEqual(self.update(rid, status="quoted", quote="Indicative ₹1000").status_code, 200)
        self.assertEqual(self.update(rid, status="in_progress").status_code, 200)
        self.assertEqual(self.update(rid, status="completed").status_code, 200)
        self.assertEqual(Lead.objects.get().status, "converted")
        self.assertEqual(self.update(rid, status="quoted").status_code, 409)

    def test_stale_staff_update_rejected_and_no_pilot_secret_login(self):
        rid = self.create_request()
        self.client.force_authenticate(self.admin)
        fail = self.client.post(BASE+"update", {"id": rid, "expectedVersion":"old", "status":"qualified"}, format="json")
        self.assertEqual(fail.status_code, 409)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(BASE+"login", {"phone":"9876543210","code":"v"*32}, format="json").status_code, 404)


class FirebaseStaffBindingTests(APITestCase):
    @patch("core.authentication.verify_id_token")
    def test_unbound_privileged_email_cannot_grant_staff_access(self, verify):
        User.objects.create_user(username="staff", email="staff@example.com", role="superadmin")
        verify.return_value = {"uid":"unlinked", "email":"staff@example.com", "email_verified":True}
        response = self.client.get(BASE+"workspace", HTTP_AUTHORIZATION="Bearer fake")
        self.assertIn(response.status_code, (401, 403))
        self.assertIsNone(User.objects.get(username="staff").firebase_uid)

    @patch("core.authentication.verify_id_token")
    def test_explicitly_bound_active_staff_is_authorized(self, verify):
        User.objects.create_user(username="staff", email="staff@example.com", role="superadmin", firebase_uid="bound")
        verify.return_value = {"uid":"bound", "email":"staff@example.com", "email_verified":True}
        self.assertEqual(self.client.get(BASE+"workspace", HTTP_AUTHORIZATION="Bearer fake").status_code, 200)

    @patch("core.authentication.verify_id_token")
    def test_disabled_user_is_denied(self, verify):
        User.objects.create_user(username="staff", role="superadmin", firebase_uid="bound", is_active=False)
        verify.return_value = {"uid":"bound"}
        self.assertIn(self.client.get(BASE+"workspace", HTTP_AUTHORIZATION="Bearer fake").status_code, (401,403))

    @patch("core.authentication.verify_id_token")
    def test_unverified_email_does_not_link_homeowner(self, verify):
        User.objects.create_user(username="home", email="home@example.com", role="homeowner")
        verify.return_value = {"uid":"someone", "email":"home@example.com", "email_verified":False}
        self.assertIn(self.client.get("/api/auth/sync/", HTTP_AUTHORIZATION="Bearer fake").status_code, (401,403))
        self.assertIsNone(User.objects.get(username="home").firebase_uid)
