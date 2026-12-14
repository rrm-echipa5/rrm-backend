from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configurarea aplicației, citită din variabile de mediu sau din fișierul `.env`.

    Fiecare câmp se poate suprascrie cu o variabilă de mediu cu prefixul `RRM_`,
    de exemplu `RRM_DATABASE_URL=postgresql+psycopg://rrm:rrm@localhost:5432/rrm`.
    """

    model_config = SettingsConfigDict(env_prefix="RRM_", env_file=".env", extra="ignore")

    app_name: str = "Research Resource Manager API"
    api_prefix: str = "/api"
    database_url: str = "postgresql+psycopg://rrm:rrm@localhost:5432/rrm"
    # Dimensiunea pool-ului SQLAlchemy (KAN-232): valorile implicite 5 + 10 se epuizau la 100 de
    # cereri simultane (P01-P03), deoarece threadpool-ul FastAPI rulează până la 40 de fire în
    # paralel. Cu 20 + 30 = 50 conexiuni acoperim toate firele fără a depăși limita implicită
    # `max_connections = 100` din PostgreSQL.
    db_pool_size: int = Field(default=20, ge=1)
    db_max_overflow: int = Field(default=30, ge=0)
    db_pool_timeout: float = Field(default=30.0, gt=0)
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    # Cheia de semnare a token-urilor JWT (HS256). Valoarea implicită e doar pentru dezvoltare
    # locală și teste; pe orice alt mediu se setează RRM_JWT_SECRET (cel puțin 32 de caractere).
    jwt_secret: str = "rrm-dev-secret-doar-pentru-dezvoltare-locala"  # noqa: S105
    jwt_algorithm: str = "HS256"
    # Durata token-ului de acces când lipsește setarea globală `auth.accessTokenMinutes`.
    access_token_minutes: int = 15
    # Sesiunea expiră după atâtea minute fără activitate: fiecare `POST /auth/refresh` reușit
    # emite un token de reînnoire nou, valabil încă atâtea minute (KAN-66).
    refresh_token_minutes: int = 60
    # Limitarea încercărilor de login greșite (KAN-228): după atâtea eșecuri în fereastra dată,
    # pe același e-mail sau de pe aceeași adresă IP, login-ul răspunde 429 până se eliberează
    # fereastra. Valorile sunt propunerea din tichet, de confirmat cu echipa.
    login_max_failures_per_email: int = 5
    login_max_failures_per_ip: int = 20
    login_failure_window_minutes: int = 15
    # Serverul SMTP pentru notificările pe e-mail (KAN-112). Fără `RRM_SMTP_HOST`, e-mailurile
    # rămân netrimise în `notifications`, iar jobul de reîncercare nu pornește.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    smtp_from: str = "Research Resource Manager <no-reply@rrm.local>"
    smtp_timeout_seconds: float = 10.0
    # Jobul care anulează rezervările fără check-in în termen, le încheie pe cele terminate
    # (KAN-79) și trimite reminderele (KAN-114). Implicit e oprit, ca să nu schimbe datele de
    # test din baza locală; pe server se pornește cu RRM_RESERVATION_JOBS_ENABLED=true.
    reservation_jobs_enabled: bool = False
    # Folderul stocării de fișiere (diagrama de componente 5.3): manualele PDF și pozele
    # resurselor (KAN-89). În tabelul `resource_files` rămân doar metadatele.
    file_storage_dir: Path = Path("storage")
    # Folderul cu frontend-ul compilat (`npm run build` în rrm-frontend, folderul `dist`).
    # Implicit lipsește și backend-ul servește doar API-ul, ca până acum; pachetul de instalare
    # pentru Windows (KAN-233, folderul `packaging/`) îl setează, ca aplicația să ruleze pe un
    # singur port, fără Vite și fără CORS.
    frontend_dir: Path | None = None


@lru_cache
def get_settings() -> Settings:
    """Întoarce configurarea, citită o singură dată la pornirea aplicației."""
    return Settings()
