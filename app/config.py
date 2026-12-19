"""All settings come from environment variables (see .env.example)."""
import os


def _normalize_db_url(url: str) -> str:
    # Hosts give "postgres://..." or "postgresql://...".
    # SQLAlchemy needs to know which driver to use.
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    # Neon only accepts secure connections. Add that if the pasted address left it out.
    host_part = url.split("@")[-1].split("/")[0]
    is_neon = host_part.endswith((".neon.tech", ".neon.com"))
    if is_neon and "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


class Settings:
    def __init__(self) -> None:
        self.secret_key = os.getenv("SECRET_KEY", "dev-only-change-me")
        self.database_url = _normalize_db_url(
            os.getenv("DATABASE_URL", "sqlite:///./link_shortener.db")
        )
        self.redis_url = os.getenv("REDIS_URL", "")  # empty = run without cache
        self.base_url = os.getenv("BASE_URL", "").rstrip("/")
        self.https_only = os.getenv("HTTPS_ONLY", "false").lower() == "true"
        self.cache_ttl = int(os.getenv("CACHE_TTL", "3600"))
        # Most sign-up codes the site will email per day (Brevo's free plan allows about 300 emails)
        self.signup_code_daily_limit = int(os.getenv("SIGNUP_CODES_PER_DAY", "200"))
        # Most password-reset emails the site will send per day (they share the same email quota)
        self.reset_email_daily_limit = int(os.getenv("RESET_EMAILS_PER_DAY", "50"))
        # Click-alert emails (link reached its limit, N clicks, ends soon): most per day, in all
        # and for one person. They share the same email quota.
        self.alert_email_daily_limit = int(os.getenv("ALERT_EMAILS_PER_DAY", "100"))
        self.alert_user_daily_limit = int(os.getenv("ALERT_EMAILS_PER_USER", "10"))
        # A password for /run-alerts, so a free cron service can ask the site to send the alerts
        # that are due, such as "ends soon" (empty = that address is switched off).
        self.cron_secret = os.getenv("CRON_SECRET", "")
        # Email (for OTP codes). Render's free tier blocks SMTP, so we use HTTPS email APIs.
        self.brevo_api_key = os.getenv("BREVO_API_KEY", "")
        self.resend_api_key = os.getenv("RESEND_API_KEY", "")
        self.mail_from = os.getenv("MAIL_FROM", "")
        self.mail_from_name = os.getenv("MAIL_FROM_NAME", "Link Shortener")
        # brevo | resend | console (prints to logs, dev only) | none
        backend = os.getenv("EMAIL_BACKEND", "").lower()
        if not backend:
            backend = "brevo" if self.brevo_api_key else "resend" if self.resend_api_key else "none"
        self.email_backend = backend
        # Where a click came from (country and city). Hosts such as Cloudflare send it in a header;
        # otherwise the visitor's IP is looked up once (never stored) and cached for a week.
        self.geo_lookup = os.getenv("GEO_LOOKUP", "true").lower() == "true"
        self.geo_url = os.getenv(
            "GEO_URL", "http://ip-api.com/json/{ip}?fields=status,countryCode,city"
        )
        # Link check when a link is made or its destination changes (see app/linkcheck.py).
        # BLOCKED_DOMAINS (comma-separated) are always refused, with all their subdomains.
        self.link_check = os.getenv("LINK_CHECK", "true").lower() == "true"
        self.link_check_timeout = float(os.getenv("LINK_CHECK_TIMEOUT", "3"))
        self.link_check_budget = float(os.getenv("LINK_CHECK_BUDGET", "5"))  # seconds, in all
        self.blocked_domains = tuple(
            d.strip().lower().lstrip(".") for d in os.getenv("BLOCKED_DOMAINS", "").split(",")
            if d.strip()
        )
        # Unshorten: how many short links one person may look up per hour (see app/unshorten.py)
        self.unshorten_per_hour = int(os.getenv("UNSHORTEN_PER_HOUR", "30"))
        # optional: a free key from Google Safe Browsing
        self.safe_browsing_key = os.getenv("SAFE_BROWSING_API_KEY", "")
        # Comma-separated usernames allowed to open /admin, e.g. "r_tirth,alice"
        self.admin_usernames = {
            u.strip().lower() for u in os.getenv("ADMIN_USERNAMES", "").split(",") if u.strip()
        }


settings = Settings()
