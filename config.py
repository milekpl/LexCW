"""
Configuration settings for the Lexicographic Curation Workbench.
"""

import os
import secrets
from datetime import timedelta


def resolve_secret_key(app) -> str:
    """Resolve a safe SECRET_KEY for the given app (fix: data-loss review A12).

    The old code fell back to the literal ``'hard-to-guess-string'`` whenever the
    ``SECRET_KEY`` env var was unset. That string is public (it lives in the repo),
    so every session cookie was signed with a known key — anyone could forge one
    and authenticate as any user. This function removes that fallback:

      * If ``SECRET_KEY`` is set (env var or instance config), use it.
        (The env var is checked directly as well as via the config class,
        because ``Config.SECRET_KEY`` snapshots the environment at import
        time and may miss vars set later by a launcher or a test.)
      * Else in production (``REQUIRE_SECRET_KEY``), fail startup loudly rather
        than run with a forgeable key.
      * Else (development/testing) generate a random key and persist it to the
        instance folder so dev sessions survive restarts without ever hardcoding
        a secret. If persistence fails, an ephemeral random key is used.
    """
    key = app.config.get('SECRET_KEY') or os.environ.get('SECRET_KEY')
    if key:
        return key

    if app.config.get('REQUIRE_SECRET_KEY', False):
        raise RuntimeError(
            'SECRET_KEY is not set. In production it MUST be provided via the '
            'SECRET_KEY environment variable (or instance/config.py). Generate one '
            "with: python -c 'import secrets; print(secrets.token_hex(32))'"
        )

    # Development / testing: generate a random key and persist it next to the
    # instance folder so sessions survive restarts (no more surprise logouts),
    # without ever embedding a secret in the source tree.
    instance_path = getattr(app, 'instance_path', None) or os.getcwd()
    try:
        os.makedirs(instance_path, exist_ok=True)
        key_path = os.path.join(instance_path, 'secret_key')
        if os.path.exists(key_path):
            with open(key_path, 'r', encoding='utf-8') as fh:
                stored = fh.read().strip()
            if stored:
                return stored
        generated = secrets.token_hex(32)
        with open(key_path, 'w', encoding='utf-8') as fh:
            fh.write(generated)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return generated
    except OSError:
        # Persistence failed (read-only FS, etc.) — fall back to an ephemeral
        # random key. Sessions won't survive a restart, but the key is never
        # the hardcoded public value.
        return secrets.token_hex(32)


class Config:
    """Base configuration class."""

    # No hardcoded fallback (data-loss review A12). Resolved at startup by
    # resolve_secret_key(): production must set SECRET_KEY; dev/testing get a
    # generated, persisted random key. REQUIRE_SECRET_KEY is flipped on in
    # ProductionConfig.
    SECRET_KEY = os.environ.get('SECRET_KEY')
    REQUIRE_SECRET_KEY = False

    # Session cookie hardening. None of these were set, which left the session
    # cookie readable by JavaScript (so any XSS becomes account takeover), sent
    # cross-site, and valid forever.
    #   HTTPONLY: JS cannot read the cookie.
    #   SAMESITE=Lax: the cookie is not attached to cross-site POSTs — defence in
    #     depth behind the CSRF token (docs/CSRF_POLICY.md), not a replacement.
    #   SECURE: HTTPS only. Off in development, where there is no TLS; ProductionConfig
    #     turns it on.
    #   PERMANENT_SESSION_LIFETIME: "remember me" sessions expire rather than
    #     lasting until the heat death of the universe.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = False
    PERMANENT_SESSION_LIFETIME = timedelta(days=14)

    # BaseX configuration
    BASEX_HOST = os.environ.get('BASEX_HOST') or 'localhost'
    BASEX_PORT = int(os.environ.get('BASEX_PORT') or 1984)
    BASEX_USERNAME = os.environ.get('BASEX_USERNAME') or 'admin'
    BASEX_PASSWORD = os.environ.get('BASEX_PASSWORD') or 'admin'
    BASEX_DATABASE = os.environ.get('BASEX_DATABASE') or 'dictionary'
    
    # Force BaseX connection (disable mock database)
    DEVELOPMENT_MODE = os.environ.get('DEVELOPMENT_MODE', 'false').lower() == 'true'
    USE_MOCK_DATABASE = os.environ.get('USE_MOCK_DATABASE', 'false').lower() == 'true'
    
    # PostgreSQL configuration
    PG_HOST = os.environ.get('POSTGRES_HOST') or 'localhost'
    PG_PORT = int(os.environ.get('POSTGRES_PORT') or 5432)
    PG_USER = os.environ.get('POSTGRES_USER') or 'dict_user'
    PG_PASSWORD = os.environ.get('POSTGRES_PASSWORD') or 'dict_pass'
    PG_DATABASE = os.environ.get('POSTGRES_DB') or 'dictionary_analytics'
    
    # SQLAlchemy configuration
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    
    # Pronunciation configuration
    GOOGLE_APPLICATION_CREDENTIALS = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')
    AUDIO_STORAGE_PATH = os.environ.get('AUDIO_STORAGE_PATH') or 'instance/audio'
    
    # LLM configuration
    OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY')
    LLM_MODEL = os.environ.get('LLM_MODEL') or 'gpt-4'
    
    # Export configuration
    EXPORT_PATH = os.environ.get('EXPORT_PATH') or 'instance/exports'

    # Lucene Corpus Service configuration
    LUCENE_CORPUS_URL = os.environ.get('LUCENE_CORPUS_URL') or 'http://localhost:8082'
    
    # Qdrant vector database (semantic embeddings)
    QDRANT_HOST = os.environ.get('QDRANT_HOST') or 'localhost'
    QDRANT_PORT = int(os.environ.get('QDRANT_PORT') or 6333)
    
    # Application base URL for generating password reset links
    # In production, set this to your public domain (e.g., 'https://example.com')
    BASE_URL = os.environ.get('BASE_URL') or 'http://localhost:5000'
    
    @staticmethod
    def init_app(app):
        """Initialize application with this configuration."""
        # Create necessary directories
        os.makedirs(os.path.join(app.instance_path, 'audio'), exist_ok=True)
        os.makedirs(os.path.join(app.instance_path, 'exports'), exist_ok=True)


class DevelopmentConfig(Config):
    """Development configuration."""

    DEBUG = True
    TESTING = False

    # Data-loss review A13: a 14-day "remember me" window is fine for production
    # but unnecessarily broad in development, where SECURE cookies are off (no
    # TLS) and the same machine may be shared. Keep dev sessions short.
    PERMANENT_SESSION_LIFETIME = timedelta(days=1)

    # Logging configuration to reduce noise
    LOG_EXEMPT_PATHS = frozenset({'/static/', '/favicon.ico', '/health', '/apidocs/', '/apispec.json'})
    LOG_BASEX_QUERIES = False  # Set to True for debugging

    # SQLAlchemy configuration
    SQLALCHEMY_DATABASE_URI = (
        f"postgresql://{os.environ.get('POSTGRES_USER') or 'dict_user'}:"
        f"{os.environ.get('POSTGRES_PASSWORD') or 'dict_pass'}@"
        f"{os.environ.get('POSTGRES_HOST') or 'localhost'}:"
        f"{int(os.environ.get('POSTGRES_PORT') or 5432)}/"
        f"{os.environ.get('POSTGRES_DB') or 'dictionary_analytics'}"
    )


class TestingConfig(Config):
    """Testing configuration."""

    DEBUG = False
    TESTING = True
    # Use a safe database name that passes the safety check (starts with 'test_', no protected patterns)
    BASEX_DATABASE = os.environ.get('TEST_DB_NAME') or 'test_entries_db'
    
    # Disable Redis caching during tests to ensure test isolation
    # Each test should start with a clean state without cached data from previous tests
    REDIS_ENABLED = False
    
    # PostgreSQL test configuration
    PG_HOST = os.environ.get('POSTGRES_TEST_HOST') or 'localhost'
    PG_PORT = int(os.environ.get('POSTGRES_TEST_PORT') or 5432)
    PG_USER = os.environ.get('POSTGRES_TEST_USER') or 'dict_user'
    PG_PASSWORD = os.environ.get('POSTGRES_TEST_PASSWORD') or 'dict_pass'
    PG_DATABASE = os.environ.get('POSTGRES_TEST_DB') or 'dictionary_test'
    
    # SQLAlchemy test configuration - use in-memory SQLite for testing
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    
    # Disable CSRF for testing
    WTF_CSRF_ENABLED = False


class ProductionConfig(Config):
    """Production configuration."""

    DEBUG = False
    TESTING = False

    # Data-loss review A12: production must never run with a generated or
    # hardcoded key. Fail startup if SECRET_KEY is unset.
    REQUIRE_SECRET_KEY = True

    # The session cookie is a bearer credential: never send it in the clear.
    SESSION_COOKIE_SECURE = True

    # Stated explicitly rather than inherited, so that disabling CSRF in production
    # has to be a deliberate act someone writes down. TestingConfig turns it off,
    # and config classes are easy to copy from.
    WTF_CSRF_ENABLED = True

    # SQLAlchemy configuration
    SQLALCHEMY_DATABASE_URI = (
        f"postgresql://{os.environ.get('POSTGRES_USER') or 'dict_user'}:"
        f"{os.environ.get('POSTGRES_PASSWORD') or 'dict_pass'}@"
        f"{os.environ.get('POSTGRES_HOST') or 'localhost'}:"
        f"{int(os.environ.get('POSTGRES_PORT') or 5432)}/"
        f"{os.environ.get('POSTGRES_DB') or 'dictionary_analytics'}"
    )
    
    # Use more secure settings in production
    @classmethod
    def init_app(cls, app):
        """Initialize application with production settings."""
        Config.init_app(app)
        
        # Log to syslog
        import logging
        from logging.handlers import SysLogHandler
        syslog_handler = SysLogHandler()
        syslog_handler.setLevel(logging.WARNING)
        app.logger.addHandler(syslog_handler)


config = {
    'development': DevelopmentConfig,
    'testing': TestingConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig
}
