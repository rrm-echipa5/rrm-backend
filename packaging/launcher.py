r"""Pornește Research Resource Manager din pachetul pentru Windows (KAN-233).

Rulează cu Python-ul din pachet, prin `Start RRM.bat`, și:

1. la prima pornire creează în `%LOCALAPPDATA%\RRM` baza PostgreSQL (schema, datele de test,
   verificarea în 2 pași oprită) și fișierul de configurare `rrm.env`, cu parole generate;
2. pornește PostgreSQL și backend-ul, ambele doar pe 127.0.0.1; backend-ul servește și
   frontend-ul, deci aplicația are o singură adresă;
3. deschide aplicația în browser și oprește baza de date când fereastra se închide.

Utilizare:
    python launcher.py          pornește aplicația
    python launcher.py --stop   oprește baza de date, dacă a rămas pornită
"""

import argparse
import ctypes
import logging
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path

LOG = logging.getLogger("rrm")

ROOT = Path(__file__).resolve().parent.parent
PG_BIN = ROOT / "pgsql" / "bin"
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
DB_NAME = "rrm"
DB_USER = "rrm"
HOST = "127.0.0.1"
STARTUP_TIMEOUT_SECONDS = 90

# Evenimentele consolei Windows la care baza de date se oprește curat. Ctrl+C trece prin
# oprirea normală a serverului; Ctrl+Break și închiderea ferestrei opresc procesul imediat.
CTRL_BREAK_EVENT = 1
CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6

# Utilizatorii din datele de test au verificarea în 2 pași oprită în pachet (fără aplicație
# de autentificare la beneficiar); o pot porni din profil, dacă o vor.
DISABLE_TWO_FACTOR_SQL = "UPDATE users SET two_factor_enabled = false, totp_secret = NULL;"

ENV_TEMPLATE = """\
# Configurarea Research Resource Manager, citita la fiecare pornire.
# Parolele de mai jos au fost generate la prima pornire; nu le schimba dupa aceea.
RRM_PORT=8080
RRM_DB_PORT=5433
RRM_DB_PASSWORD={db_password}
RRM_JWT_SECRET={jwt_secret}

# E-mail (optional). Fara RRM_SMTP_HOST, notificarile apar doar in aplicatie.
# RRM_SMTP_HOST=smtp.exemplu.ro
# RRM_SMTP_PORT=587
# RRM_SMTP_USERNAME=
# RRM_SMTP_PASSWORD=
# RRM_SMTP_FROM=Research Resource Manager <no-reply@exemplu.ro>
"""


class LauncherError(RuntimeError):
    """O problemă pe care utilizatorul o poate rezolva; mesajul spune cum."""


class Installation:
    """Folderele instalării: datele stau în afara pachetului, ca să rămână la o versiune nouă."""

    def __init__(self, home: Path) -> None:
        r"""Pregătește căile de sub `home` (implicit `%LOCALAPPDATA%\RRM`)."""
        self.home = home
        self.pgdata = home / "pgdata"
        self.storage = home / "storage"
        self.logs = home / "logs"
        self.env_file = home / "rrm.env"
        self.initialized_marker = home / "initialized"

    @classmethod
    def default(cls) -> "Installation":
        r"""Folderul din `RRM_HOME`, dacă există, altfel `%LOCALAPPDATA%\RRM`."""
        override = os.environ.get("RRM_HOME")
        return cls(Path(override) if override else Path(os.environ["LOCALAPPDATA"]) / "RRM")


def read_env_file(path: Path) -> dict[str, str]:
    """Citește perechile `CHEIE=valoare` din `rrm.env`, fără comentarii și rânduri goale."""
    values = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def ensure_config(install: Installation) -> dict[str, str]:
    """Creează `rrm.env` la prima pornire, cu parole aleatoare, și întoarce valorile lui."""
    if not install.env_file.exists():
        install.home.mkdir(parents=True, exist_ok=True)
        content = ENV_TEMPLATE.format(
            db_password=secrets.token_urlsafe(24), jwt_secret=secrets.token_urlsafe(48)
        )
        install.env_file.write_text(content, encoding="utf-8")
        LOG.info("Configurarea: %s", install.env_file)
    config = read_env_file(install.env_file)
    for key in ("RRM_PORT", "RRM_DB_PORT", "RRM_DB_PASSWORD", "RRM_JWT_SECRET"):
        if not config.get(key):
            message = f"Lipsește {key} din {install.env_file}."
            raise LauncherError(message)
    return config


def run_tool(args: list[str], env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
    """Rulează un program din pachet, fără fereastră nouă, și întoarce ce a afișat.

    Raises:
        LauncherError: Dacă programul se termină cu eroare; mesajul conține ieșirea lui.
    """
    # Ieșirea merge într-un fișier temporar, nu într-un pipe: `pg_ctl start` lasă serverul pornit
    # cu ieșirea moștenită, iar un pipe nu s-ar închide niciodată și launcher-ul ar aștepta.
    with tempfile.TemporaryFile() as output_file:
        result = subprocess.run(  # noqa: S603 - programe din pachet, cu argumente construite aici
            args,
            stdin=subprocess.DEVNULL,
            stdout=output_file,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=cwd,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        output_file.seek(0)
        output = output_file.read().decode("utf-8", errors="replace").strip()
    if result.returncode != 0:
        message = f"{Path(args[0]).name} a eșuat (cod {result.returncode}):\n{output}"
        raise LauncherError(message)
    return output


def pg_tool(name: str) -> str:
    """Calea unui program PostgreSQL din pachet (`initdb`, `pg_ctl`, `psql`)."""
    return str(PG_BIN / f"{name}.exe")


def init_cluster(install: Installation, password: str) -> None:
    """Creează folderul bazei de date, cu utilizatorul `rrm` și autentificare prin parolă."""
    LOG.info("Prima pornire: creez baza de date în %s ...", install.pgdata)
    password_file = install.home / "pwfile.tmp"
    password_file.write_text(password, encoding="utf-8")
    try:
        run_tool(
            [
                pg_tool("initdb"),
                "--pgdata",
                str(install.pgdata),
                "--username",
                DB_USER,
                f"--pwfile={password_file}",
                "--auth=scram-sha-256",
                "--encoding=UTF8",
                "--locale=C",
                "--locale-provider=icu",
                "--icu-locale=ro-RO",
            ]
        )
    finally:
        password_file.unlink(missing_ok=True)


def is_postgres_running(install: Installation) -> bool:
    """Verifică cu `pg_ctl status` dacă baza din `pgdata` rulează deja."""
    try:
        run_tool([pg_tool("pg_ctl"), "status", "--pgdata", str(install.pgdata)])
    except LauncherError:
        return False
    return True


def start_postgres(install: Installation, port: str) -> None:
    r"""Pornește PostgreSQL pe 127.0.0.1, cu jurnalul în `logs\postgresql.log`."""
    if is_postgres_running(install):
        LOG.info("Baza de date rulează deja.")
        return
    if is_port_in_use(int(port)):
        message = (
            f"Portul {port} al bazei de date este ocupat de alt program. "
            f"Alege alt port în RRM_DB_PORT, în {install.env_file}."
        )
        raise LauncherError(message)
    LOG.info("Pornesc baza de date pe portul %s ...", port)
    run_tool(
        [
            pg_tool("pg_ctl"),
            "start",
            "--pgdata",
            str(install.pgdata),
            "--log",
            str(install.logs / "postgresql.log"),
            "--wait",
            "--timeout",
            str(STARTUP_TIMEOUT_SECONDS),
            "-o",
            f"-p {port} -c listen_addresses={HOST}",
        ]
    )


def stop_postgres(install: Installation) -> None:
    """Oprește baza de date (modul `fast`: tranzacțiile deschise se anulează)."""
    if not install.pgdata.exists() or not is_postgres_running(install):
        return
    LOG.info("Opresc baza de date ...")
    run_tool([pg_tool("pg_ctl"), "stop", "--pgdata", str(install.pgdata), "-m", "fast", "-w"])


def psql(config: dict[str, str], database: str, *args: str) -> None:
    """Rulează `psql` pe baza dată, cu parola din mediu (nu în linia de comandă)."""
    env = {**os.environ, "PGPASSWORD": config["RRM_DB_PASSWORD"]}
    connection = ["-h", HOST, "-p", config["RRM_DB_PORT"], "-U", DB_USER, "-d", database]
    run_tool([pg_tool("psql"), *connection, "-v", "ON_ERROR_STOP=1", "-q", *args], env=env)


def load_database(config: dict[str, str], server_env: dict[str, str]) -> None:
    """Creează baza `rrm` de la zero, cu schema și datele de test, și o leagă de Alembic."""
    LOG.info("Încarc schema și datele de test ...")
    psql(config, "postgres", "-c", f"DROP DATABASE IF EXISTS {DB_NAME}")
    psql(config, "postgres", "-c", f"CREATE DATABASE {DB_NAME}")
    db_dir = BACKEND_DIR / "db"
    psql(
        config,
        DB_NAME,
        "--single-transaction",
        "-f",
        str(db_dir / "schema.sql"),
        "-f",
        str(db_dir / "seed.sql"),
        "-c",
        DISABLE_TWO_FACTOR_SQL,
    )
    # schema.sql este schema de la ultima migrare (verificat în CI), deci baza se marchează la
    # `head`; o versiune nouă a pachetului aplică apoi doar migrările noi.
    run_alembic(server_env, "stamp", "head")


def run_alembic(server_env: dict[str, str], *args: str) -> None:
    """Rulează Alembic cu Python-ul din pachet, pe baza din `RRM_DATABASE_URL`."""
    run_tool([sys.executable, "-m", "alembic", *args], env=server_env, cwd=BACKEND_DIR)


def prepare_database(install: Installation, config: dict[str, str], env: dict[str, str]) -> None:
    """Creează baza la prima pornire, o pornește și aplică migrările noi."""
    if not (install.pgdata / "PG_VERSION").exists():
        init_cluster(install, config["RRM_DB_PASSWORD"])
    start_postgres(install, config["RRM_DB_PORT"])
    # Marcajul se scrie doar după ce baza e încărcată complet: o primă pornire întreruptă
    # se reia de la zero la pornirea următoare.
    if not install.initialized_marker.exists():
        load_database(config, env)
        install.initialized_marker.write_text("ok\n", encoding="utf-8")
    run_alembic(env, "upgrade", "head")


def server_environment(install: Installation, config: dict[str, str]) -> dict[str, str]:
    """Variabilele `RRM_*` ale backend-ului: baza locală, frontend-ul și jobul rezervărilor."""
    password = config["RRM_DB_PASSWORD"]
    database_url = (
        f"postgresql+psycopg://{DB_USER}:{password}@{HOST}:{config['RRM_DB_PORT']}/{DB_NAME}"
    )
    env = {**os.environ, **config}
    env.update(
        {
            "RRM_DATABASE_URL": database_url,
            "RRM_FRONTEND_DIR": str(FRONTEND_DIR),
            "RRM_FILE_STORAGE_DIR": str(install.storage),
            "RRM_RESERVATION_JOBS_ENABLED": config.get("RRM_RESERVATION_JOBS_ENABLED", "true"),
        }
    )
    return env


def is_port_in_use(port: int) -> bool:
    """Verifică dacă un alt program ascultă deja pe 127.0.0.1:`port`."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex((HOST, port)) == 0


def is_rrm_running(url: str) -> bool:
    """Verifică dacă la adresa dată răspunde deja aplicația (`GET /api/health`)."""
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=2) as response:  # noqa: S310
            return bool(response.status == 200)
    except OSError:
        return False


def open_browser_when_ready(url: str) -> None:
    """Așteaptă pornirea backend-ului, apoi deschide aplicația în browser."""
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if is_rrm_running(url):
            LOG.info("Aplicația este pornită: %s", url)
            LOG.info("Pentru oprire închide această fereastră sau apasă Ctrl+C.")
            webbrowser.open(url)
            return
        time.sleep(1)
    LOG.error("Aplicația nu a răspuns în %s secunde.", STARTUP_TIMEOUT_SECONDS)


_close_handler: object = None


def stop_on_console_close(stop: Callable[[], None]) -> None:
    """Oprește baza de date și când fereastra se închide cu X, la logoff sau la shutdown."""
    global _close_handler  # Windows păstrează doar pointerul; obiectul trebuie ținut în viață

    def handler(event: int) -> bool:
        if event in (CTRL_BREAK_EVENT, CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT):
            stop()
        return False

    _close_handler = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)(handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_close_handler, True)


def run_server(install: Installation, env: dict[str, str], port: int) -> None:
    """Pornește backend-ul în acest proces, până la Ctrl+C sau închiderea ferestrei."""
    os.environ.update(env)
    # Directorul de lucru e folderul datelor: backend-ul nu citește un `.env` străin.
    os.chdir(install.home)
    import uvicorn  # după setarea mediului, pe care îl citește aplicația

    threading.Thread(
        target=open_browser_when_ready, args=(f"http://{HOST}:{port}",), daemon=True
    ).start()
    uvicorn.run("app.main:app", host=HOST, port=port, log_level="warning")


def start(install: Installation) -> None:
    """Pornește aplicația completă; la ieșire oprește baza de date."""
    config = ensure_config(install)
    port = int(config["RRM_PORT"])
    url = f"http://{HOST}:{port}"
    if is_rrm_running(url):
        LOG.info("Aplicația rulează deja; o deschid în browser: %s", url)
        webbrowser.open(url)
        return
    if is_port_in_use(port):
        message = (
            f"Portul {port} este ocupat de alt program. "
            f"Alege alt port în RRM_PORT, în {install.env_file}."
        )
        raise LauncherError(message)
    for folder in (install.logs, install.storage):
        folder.mkdir(parents=True, exist_ok=True)
    env = server_environment(install, config)
    stop_on_console_close(lambda: stop_postgres(install))
    try:
        prepare_database(install, config, env)
        LOG.info("Pornesc aplicația ...")
        run_server(install, env, port)
    finally:
        stop_postgres(install)


def configure_logging(install: Installation) -> None:
    r"""Mesajele apar în fereastră și în `logs\launcher.log`."""
    install.logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(install.logs / "launcher.log", encoding="utf-8"),
        ],
    )
    # Mesajele de pornire ale joburilor nu-l ajută pe utilizator; avertismentele rămân.
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def main() -> int:
    """Punctul de intrare din `Start RRM.bat` și `Stop RRM.bat`."""
    parser = argparse.ArgumentParser(description="Research Resource Manager")
    parser.add_argument("--stop", action="store_true", help="oprește baza de date")
    args = parser.parse_args()
    install = Installation.default()
    configure_logging(install)
    try:
        if args.stop:
            stop_postgres(install)
            LOG.info("Baza de date este oprită.")
        else:
            start(install)
    except LauncherError as error:
        LOG.error("%s", error)
        LOG.error("Jurnalele sunt în %s", install.logs)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
