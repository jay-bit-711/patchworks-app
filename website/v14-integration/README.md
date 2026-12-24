# Patchworks V14 / Django integration — preview only

This change implements the Django adapter using the canonical Lead/User models. The existing /api/leads/ endpoint and current Flutter routes are preserved. A migration adds only marketplace-specific lifecycle, consent, receipts and events.

## Integration contract

- GET /api/marketplace/?action=health verifies database access + required receipt migration.
- POST action=request accepts V14 service, area, phone, consent=true, clientKey and receiptToken; name optional; source and referral optional. It atomically creates one canonical Lead and stores only hashes of receipt and idempotency key.
- POST action=customer returns status, visit, quote, provider name and version only when the private receipt matches. No PII or receipt hashes are returned.
- GET action=workspace returns the admin view or only a verified builder's assigned leads. GET action=events is admin-only.
- POST action=update requires an authenticated staff identity, matching request version (expectedVersion = updated_at), scoped assignment and validated lifecycle transitions. Only approved, active builder accounts are selectable. Lead CRM status stays in sync.
- Staff authentication uses the existing Django identity model (Firebase bearer or CSRF-protected Django session). The V14 pilot phone/code login and standalone invite/provider actions are intentionally unsupported. The existing approved-builder onboarding flow and explicitly bound staff Firebase UIDs must be used. Never set a staff role based on email/phone equality alone.

## Preview steps (not run against any existing database)

1. Confirm preview uses an isolated Neon branch, not production; configure DATABASE_URL, DJANGO_SECRET_KEY, PII_HASH_SALT and canonical Firebase identity settings. Confirm the correct Firebase project/bucket before enabling evidence.
2. Run `python manage.py migrate --plan` and make a verified backup/snapshot. Apply migrations on isolated preview only, then check health.
3. Copy the tested marketplace.mjs in this directory over V14 api/marketplace.mjs; configure PW_DJANGO_API_URL to the exact HTTPS Django preview /api/marketplace/ location. Do not expose database secrets to the V14 static project. If preview protection blocks the server-to-server request, use an approved scoped Vercel access configuration; never disable protection or paste bypass credentials in source.
4. Configure CORS_ALLOWED_ORIGINS to include the exact hosted frontend preview origin and the production domain only when releasing. Do not allow all origins. The bridge forwards Origin unmodified.
5. Replace the V14 staff phone/code UI with existing Firebase sign-in using the canonical project and send the Firebase ID token as Authorization: Bearer. Remove pilot invite/provider edit actions; approve builders via existing admin flow. Send expectedVersion on every staff update; catch 409 and reload. Customer request/tracking form already matches the endpoint, but must be retested via the bridge. Add source/referral from the approved channel-link parameters.
6. Verify explicitly bound founder identity and verified contractor identities, no role elevation on phone/email, no cross-contractor access, no duplicate request, customer receipt privacy, real Postgres persistence, 4–5 devices, and end-to-end customer confirmation/evidence before production.
7. Make production-specific configuration only after preview acceptance and rollback review. Do not migrate production or publish V14 from this draft.

## Tests and known gaps

- Run `python manage.py test core.test_marketplace core.tests.PublicLeadIntakeTests` with a local disposable SQLite DB.
- Run `node website/v14-integration/bridge.test.mjs`.
- Existing project test suite has baseline failures in job cap and evidence paths (storage unavailable in local configuration); fix/verify before production.
- Local tests do not verify Neon migrations, Firebase credential validity, serverless distributed throttling, external webhooks, actual customer confirmation, or live browser/mobile staff sign-in. No production deployment or social publishing is authorized by this change.
