from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "SAP AI Assistant"
    APP_ENV: str = "development"           # "production" turns on strict startup checks
    ASSISTANT_NAME: str = "MIKE"
    LOG_LEVEL: str = "INFO"
    DOCS_ENABLED: bool = True              # /docs and /openapi.json (set false in production)
    CHAT_RATE_LIMIT_PER_MIN: int = 20      # per user; 0 disables
    # Reports (app/reports): how much SAP data one report may read, and how many rows it returns.
    REPORT_MAX_DOCUMENTS: int = 20000
    REPORT_MAX_ROWS: int = 2000
    REPORT_CACHE_SECONDS: int = 120
    REPORT_RATE_LIMIT_PER_MIN: int = 20
    REPORT_CONCURRENCY: int = 3
    REPORT_RESULT_CACHE_SECONDS: int = 60    # a finished report is reused this long (the Refresh button bypasses it)

    # Where reports read their data: "auto" = SQL Server when SQL_SERVER is set, else the Service Layer.
    # "sql" = SQL Server only (error if unavailable); "service_layer" = never touch SQL Server.
    # The SQL login only needs READ access (db_datareader) to the company database. Posting always uses the Service Layer.
    REPORT_SOURCE: str = "auto"
    SQL_SERVER: str = ""                     # e.g. localhost\SQLEXPRESS or sqlhost,1433
    SQL_DATABASE: str = ""                   # empty = SAP_COMPANY_DB
    SQL_USER: str = ""
    SQL_PASSWORD: str = ""
    SQL_TRUSTED_CONNECTION: bool = False     # Windows authentication instead of user/password
    SQL_DRIVER: str = "ODBC Driver 17 for SQL Server"
    SQL_TRUST_SERVER_CERT: bool = True
    SQL_TIMEOUT: int = 120                   # seconds per query
    SQL_READ_UNCOMMITTED: bool = True        # reports never block, or wait for, postings in progress
    AGGREGATE_MAX_RECORDS: int = 5000      # rows aggregate_records may pull per call
    DASHBOARD_CACHE_SECONDS: int = 60
    DASHBOARD_WIDGET_TIMEOUT: int = 120   # time budget per KPI (SAP_TIMEOUT applies to each page inside it)
    DASHBOARD_CONCURRENCY: int = 3        # KPIs read from SAP at the same time

    # Scheduled reports and alerts (sent through the company's own mail server)
    SCHEDULER_ENABLED: bool = True
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""                      # e.g. MIKE Reports <mike@yourcompany.com>
    SMTP_STARTTLS: bool = True               # port 587; set SMTP_SSL=true instead for port 465
    SMTP_SSL: bool = False
    SMTP_ALLOWED_DOMAINS: str = ""           # comma-separated, e.g. yourcompany.com; empty = any recipient
    JOBS_MAX_PER_USER: int = 20
    INSIGHTS_ENABLED: bool = True
    INSIGHTS_STALE_HOURS: float = 4      # opening 'What MIKE noticed' re-scans in the background when the last scan is older than this
    INSIGHTS_HOUR: int = 6               # the daily scan for 'things MIKE noticed' runs after this hour, server time
    FEED_RATE_LIMIT_PER_MIN: int = 30

    SAP_BASE_URL: str = "https://localhost:50000/b1s/v2"
    SAP_COMPANY_DB: str = ""
    SAP_USERNAME: str = ""
    SAP_PASSWORD: str = ""

    SAP_VERIFY_SSL: bool = True
    SAP_TIMEOUT: int = 30

    # Rows requested per page (Service Layer's own default is only 20).
    SAP_MAX_PAGE_SIZE: int = 100

    # Safety cap for get_all(): never pull more rows than this in one call.
    SAP_MAX_RECORDS: int = 20000

    # Comma-separated origins allowed to call this API from a browser
    # (the React frontend will run on one of these).
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:5173"

    # ---------------- LLM ----------------
    # "anthropic" (Messages API) or "openai" (any OpenAI-compatible
    # /chat/completions server: OpenAI, Azure, Ollama, vLLM, LM Studio...)
    LLM_PROVIDER: str = "gemini"    # gemini | anthropic | openai
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "claude-sonnet-5-5"
    LLM_BASE_URL: str = ""          # empty = provider default
    LLM_MAX_TOKENS: int = 2048
    LLM_TEMPERATURE: float = 0.0    # deterministic: this is an ERP assistant
    LLM_TIMEOUT: int = 90

    # Gemini is the default; Groq (OpenAI-compatible) is used automatically if Gemini fails.
    # GEMINI_API_KEY: str = ""
    # GEMINI_MODEL: str = "gemini-2.5-flash"
    # GROQ_API_KEY: str = ""
    # GROQ_MODEL: str = "openai/gpt-oss-120b"
    # GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    NVIDIA_API_KEY: str = ""
    NVIDIA_MODEL: str = "openai/gpt-oss-20b"
    NVIDIA_BASE_URL: str = "https://integrate.api.nvidia.com/v1"

    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "openrouter/free"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    # Gemini is the default; Groq (OpenAI-compatible) is used automatically if Gemini fails.
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    # Cloudflare Workers AI
    CLOUDFLARE_API_KEY: str = ""
    CLOUDFLARE_ACCOUNT_ID: str = ""
    CLOUDFLARE_MODEL: str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

    # Voice (natural speech out, accurate speech in). Needs the Gemini key (speech out) and/or the Groq key (speech in).
    VOICE_ENABLED: bool = True
    VOICE_TTS_MODEL: str = "gemini-2.5-flash-preview-tts"   # gemini-3* models use the newer Interactions API
    VOICE_TTS_FALLBACK_MODEL: str = ""                        # tried if the first model is unavailable
    VOICE_DEFAULT_VOICE: str = "Sulafat"
    VOICE_STT_MODEL: str = "whisper-large-v3-turbo"          # Groq Whisper; Gemini transcribes if no Groq key
    VOICE_RATE_LIMIT_PER_MIN: int = 40
    VOICE_MAX_AUDIO_MB: int = 8

    # ---------------- Agent ----------------
    AGENT_MAX_STEPS: int = 8                # tool-call rounds per question
    TOOL_RESULT_MAX_CHARS: int = 8000      # truncate what is fed back to the LLM
    CHAT_HISTORY_MESSAGES: int = 12         # prior turns sent to the LLM

    # ---------------- Auth / storage ----------------
    DATABASE_PATH: str = "data/assistant.db"
    JWT_SECRET: str = ""                    # REQUIRED in production; random per-run if empty
    JWT_EXPIRE_MINUTES: int = 480
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = ""                # seeds the first admin if no users exist
    PROTECT_SAP_ROUTES: bool = False        # require login for /api/sap/* too

    # ---------------- Planning defaults ----------------
    DEFAULT_LEAD_TIME_DAYS: int = 14
    DEFAULT_SERVICE_LEVEL: float = 0.95
    DEFAULT_COVER_DAYS: int = 30
    DEMAND_HISTORY_DAYS: int = 180

    # ---------------- Execution safety ----------------
    # "post":  an approved proposal is posted to SAP as a real document (a person still approves first).
    # "draft": approved proposals become SAP *drafts* a person posts inside SAP (or via a post_draft proposal).
    EXECUTION_MODE: str = "post"
    # false = never post anything for real: draftable documents become drafts and
    # payments / journals / goods movements / master data / close-cancel are refused.
    ALLOW_DIRECT_POSTING: bool = True
    # Segregation of duties: when false, the person who created a proposal
    # cannot approve it. Keep true only for single-user demos.
    ALLOW_SELF_APPROVAL: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.lower() in {"production", "prod"}

    def production_problems(self) -> list[str]:
        """Settings that must be fixed before running for real users."""
        issues = []
        if len(self.JWT_SECRET) < 32:
            issues.append("JWT_SECRET must be set to a random string of at least 32 characters.")
        weak = {"", "change-me-now", "admin", "password", "admin123", "123456"}
        if self.ADMIN_PASSWORD.lower() in weak or len(self.ADMIN_PASSWORD) < 10:
            issues.append("ADMIN_PASSWORD must be set to a strong password (10+ characters).")
        if not self.llm_configured:
            issues.append("The LLM API key is not set (GEMINI_API_KEY, or LLM_API_KEY for other providers).")
        if not (self.SAP_COMPANY_DB and self.SAP_USERNAME and self.SAP_PASSWORD):
            issues.append("SAP_COMPANY_DB, SAP_USERNAME and SAP_PASSWORD must be set.")
        if "*" in self.cors_origin_list:
            issues.append("CORS_ORIGINS must not contain '*'.")
        return issues

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def llm_configured(self) -> bool:
        kind = self.LLM_PROVIDER.lower()
        if kind == "gemini":
            return bool(self.GEMINI_API_KEY)
        if kind == "openai" and self.LLM_BASE_URL and not self.LLM_API_KEY:
            return True   # local server without a key
        return bool(self.LLM_API_KEY)

    @property
    def active_llm_model(self) -> str:
        """The model the primary provider is configured to use."""
        return self.GEMINI_MODEL if self.LLM_PROVIDER.lower() == "gemini" else self.LLM_MODEL

    @property
    def llm_has_fallback(self) -> bool:
        return self.LLM_PROVIDER.lower() == "gemini" and bool(self.GROQ_API_KEY)

    @property
    def sap_is_v2(self) -> bool:
        """True for the OData v4 endpoint (/b1s/v2), False for /b1s/v1."""
        return "/b1s/v1" not in self.SAP_BASE_URL.lower()


settings = Settings()
