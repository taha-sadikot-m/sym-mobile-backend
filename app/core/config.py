from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: Literal["local", "test", "staging", "production"] = "local"
    version: str = "0.1.0"

    # postgresql+asyncpg://user:password@host:port/db  (add ?ssl=require for Neon)
    database_url: str
    # True when connecting through Neon's pooled endpoint (PgBouncer, transaction mode).
    # asyncpg's prepared-statement cache breaks behind it, so it is switched off.
    database_pooled: bool = False

    # Signs short-lived admin login challenges. Long random string in staging/production.
    secret_key: str = Field(min_length=32)

    # Signs student access tokens. Separate from SECRET_KEY so either can be rotated alone.
    jwt_secret: str = Field(min_length=32)
    # Django's default; must stay 1,000,000 outside tests so hashes match the website's.
    password_hash_iterations: int = Field(1_000_000, ge=1_000)
    access_token_minutes: int = 15
    refresh_token_days: int = 60

    # Browser origins allowed to call /v1 (the Expo web preview locally). Phones don't need CORS.
    cors_origins: list[str] = []

    # Email: "resend" sends for real; "log" writes emails to the log (local development, so test
    # sign-ups with made-up addresses never bounce and hurt the sending domain's reputation).
    email_delivery: Literal["resend", "log"] = "log"
    resend_api_key: str = ""
    resend_from_email: str = ""
    email_from_name: str = "Speak Your Mind"
    # Sender of feedback reports and parents' weekly summaries (v3.2 part 6), e.g. feedback@symedu.in.
    # Its domain needs SPF, DKIM and DMARC, and must be verified in Resend. Empty: RESEND_FROM_EMAIL.
    feedback_from_email: str = ""
    # This service's public address: unsubscribe links, the parent's weekly-summary link and the page
    # that opens the app from an email ("Practise this again", "Open the full report").
    public_base_url: str = "https://app.symedu.in"
    # The web app, if there is one: that page also offers to open the same screen there. Empty: app only.
    web_app_url: str = ""
    # Shown on the Privacy Policy and Terms pages; leave empty to point to the SYM website instead.
    support_email: str = ""
    # Where invite emails point (founder C12); the token is appended. The app opens these links, and the
    # backend's own /invite/<token> page hands over to the app (so this can also be <backend>/invite/).
    invite_link_base: str = "https://app.symedu.in/invite/"
    # Lets an outside scheduler call POST /v1/jobs/run (Authorization: Bearer <secret>); empty turns it off.
    cron_secret: str = ""

    # Outside services; features that need them fall back gracefully when a key is missing.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    # Search embeddings for the study-guide library (app.ai.embeddings). The vectors are stored with 768
    # numbers (mobile.guide_sections.embedding); a different model means re-embedding every section.
    gemini_embedding_model: str = "gemini-embedding-001"

    # Push notifications through Expo. The access token is optional (only if "enhanced security" is on).
    push_enabled: bool = True
    expo_access_token: str = ""
    deepgram_api_key: str = ""
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""

    # Payments (founder C6c). Each provider switches on when its keys are set; with none, the app says
    # "Payments coming soon" and nothing else changes. RevenueCat (Google Play, later the App Store): the
    # exact Authorization header value set on the webhook, and optionally the secret API key (sk_...) so a
    # purchase unlocks at once instead of waiting for the webhook.
    revenuecat_webhook_auth: str = ""
    revenuecat_secret_api_key: str = ""
    # Razorpay (web and parents): API keys, the webhook secret, and the monthly plans made in its dashboard.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    razorpay_plan_chanakya_monthly: str = ""
    razorpay_plan_mun_monthly: str = ""
    # Where Razorpay sends the payer after paying (a thank-you page); empty uses Razorpay's own page.
    payments_return_url: str = ""
    # The Android package, for the Play "manage subscription" link.
    play_package_name: str = "in.symedu.mun"

    # Google sign-in (spec 8): the OAuth client IDs whose ID tokens we accept, comma-separated. The app asks
    # Google for a token addressed to the Web client ID, so that one must be listed. Empty switches it off.
    google_client_ids: str = ""

    @property
    def google_audiences(self) -> list[str]:
        return [item.strip() for item in self.google_client_ids.split(",") if item.strip()]

    admin_session_hours: int = 12
    admin_max_failed_logins: int = 5
    admin_lockout_minutes: int = 15

    # Refuse to start when the web tables we depend on have changed shape.
    contract_check_on_startup: bool = True

    # How many proxies in front of us append to X-Forwarded-For (Render: 1; local: 0). See core/client_ip.py.
    trusted_proxy_hops: int = 0

    @property
    def is_deployed(self) -> bool:
        return self.environment in ("staging", "production")


@lru_cache
def get_settings() -> Settings:
    return Settings()
