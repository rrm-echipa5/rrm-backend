# rrm-backend

API-ul REST al aplicației **Research Resource Manager** (echipa 5, Ingineria Programelor, USV), scris în Python cu FastAPI. Contractul API este `rrm-api.yaml`, atașat Documentului de Arhitectură din Confluence.

## Cerințe

- Python 3.14 (minimum 3.13)
- [uv](https://docs.astral.sh/uv/) pentru dependențe și mediul virtual
- Docker, pentru baza de date PostgreSQL 18 locală (Docker Desktop pe Windows și macOS)
- Git

## Instalare și pornire

Pașii de mai jos pornesc de la o mașină fără proiect. Comenzile sunt aceleași în PowerShell, cu excepția lui `cp` (în PowerShell: `Copy-Item .env.example .env`).

```bash
git clone https://github.com/rrm-echipa5/rrm-backend.git
cd rrm-backend
cp .env.example .env                 # configurarea locală; .env nu intră în Git
docker compose up -d                 # PostgreSQL cu schema și datele de test din db/
docker compose ps                    # așteaptă starea "healthy"
uv sync                              # Python, dependențele și uneltele de dezvoltare
uv run pre-commit install           # hook-urile pre-commit, commit-msg și pre-push
uv run uvicorn app.main:app --reload --port 8080
```

Verificarea instalării:

- `http://localhost:8080/api/health` răspunde cu `{"status": "ok", "database": "ok"}`; `"database": "unavailable"` înseamnă că baza nu e pornită (vezi [Probleme cunoscute](#probleme-cunoscute)).
- Swagger UI se deschide la `http://localhost:8080/api/docs`.
- `uv run pytest`, `uv run ruff check` și `uv run mypy` trec.

## Aplicația completă (cu rrm-frontend)

Frontend-ul [rrm-frontend](https://github.com/rrm-echipa5/rrm-frontend) trimite cererile `/api` la backend-ul de pe portul **8080**, deci backend-ul trebuie pornit pe acest port.

```bash
# terminalul 1, în rrm-backend
docker compose up -d
uv run uvicorn app.main:app --reload --port 8080

# terminalul 2, în rrm-frontend
npm ci
npm run dev                          # http://localhost:5173
```

Toate endpoint-urile, în afară de `/api/health` și de cele de autentificare, cer antetul `Authorization: Bearer <token>`, cu token-ul primit la `POST /api/auth/login` (și `POST /api/auth/2fa/verify` pentru conturile cu verificare în 2 pași). În Swagger UI (`/api/docs`), token-ul se pune cu butonul „Authorize”. Toate conturile din datele de test (`db/seed.sql`) au parola `Test-RRM-2026!`; Elena, Andrei și Ana au verificarea în 2 pași, cu secretele TOTP din `seed.sql`:

| Id | Nume | Rol | Ce se vede în aplicație |
| --- | --- | --- | --- |
| 1 | Elena Marin | `SYSTEM_ADMIN` | Poate modifica orice resursă și o poate scoate din catalog |
| 2 | Andrei Rusu | `RESEARCHER` | Coordonează echipa 1; o rezervare confirmată pe microscopul SEM |
| 3 | Ana Popescu | `STUDENT` | Rezervări în mai multe stări; certificată pentru SEM și Raman |
| 4 | Mihai Ionescu | `RESOURCE_ADMIN` | Administrează SEM, TEM și Raman |
| 5 | Ioana Dumitru | `STUDENT` | O cerere în așteptare; certificarea pentru TEM e revocată |
| 6 | Radu Stan | `RESEARCHER` | Coordonează echipa 2 |
| 7 | Vlad Popa | `RESOURCE_ADMIN` | Administrează clusterul HPC și sala de seminar |

## Pachetul pentru Windows (versiunea 1.0)

Pentru livrare, aplicația completă se distribuie ca arhivă `RRM-<versiune>-windows.zip`, care rulează pe un Windows fără Docker, Python sau Node.js (KAN-233). Instalarea, conturile, configurarea și problemele cunoscute sunt în pagina **Research Resource Manager - Ghid de instalare 1.0** din Confluence.

Arhiva se construiește cu `packaging/build.ps1` (local, pe Windows) sau cu workflow-ul `release-windows.yml` din GitHub Actions:

```powershell
.\packaging\build.ps1 -FrontendDir ..\rrm-frontend   # rezultatul: packaging\out\RRM-1.0-windows.zip
```

În pachet, backend-ul servește și frontend-ul compilat, prin `RRM_FRONTEND_DIR`; fără această variabilă, backend-ul servește doar API-ul, ca în dezvoltare.

## Baza de date

`db/schema.sql` și `db/seed.sql` sunt scripturile din pagina **Research Resource Manager - Baza de date** din Confluence (KAN-55, KAN-56). La prima pornire, containerul le rulează în ordine, deci baza conține de la început utilizatorii, echipele, cele 5 resurse și rezervările din prototipuri. Conexiunea se configurează cu `RRM_DATABASE_URL`.

Pentru a reîncărca datele de test de la zero (de exemplu după o modificare în `db/`):

```bash
docker compose down -v && docker compose up -d
```

Fără Docker, pe un PostgreSQL instalat local:

```bash
createdb rrm
psql -d rrm -f db/schema.sql -f db/seed.sql
```

### Instalare în producție (fără date de test)

Pentru livrarea la beneficiar (KAN-207), baza de date se inițializează cu `db/production.sql` în loc de `db/seed.sql`: conține doar categoriile de resurse (`resource_categories`) și setările globale implicite (`app_settings`), fără utilizatori, resurse sau rezervări de test. Contul inițial `SYSTEM_ADMIN` se creează apoi cu `scripts/create_admin.py`:

```bash
createdb rrm
psql -d rrm -f db/schema.sql -f db/production.sql
uv run alembic stamp 0001
uv run alembic upgrade head
uv run python -m scripts.create_admin --name "Administrator RRM" --email admin@institutie.ro
```

Pentru un container Docker curat de producție (fără `seed.sql`), se montează doar `db/schema.sql` și `db/production.sql` în `/docker-entrypoint-initdb.d/`, se setează `RRM_JWT_SECRET` (minim 32 de caractere) și `RRM_RESERVATION_JOBS_ENABLED=true`, apoi se verifică `GET /api/health` (`{"status": "ok", "database": "ok"}`) și autentificarea cu contul de administrator creat mai sus.

### Migrări

Odată cu KAN-85 (#10), schema e descrisă în trei locuri care trebuie să rămână identice: `db/schema.sql`, modelele SQLAlchemy (`app/modules/*/models.py`) și migrările Alembic (`migrations/`). `db/schema.sql` rămâne scriptul din care docker compose și CI creează baza cu datele de test, iar CI le leagă pe toate trei: `tests/test_models_schema.py` compară modelele cu baza din `schema.sql`, iar `alembic check` compară migrările cu modelele, pe o bază goală. O modificare a schemei atinge deci toate trei locurile.

Baza din docker compose are deja tabelele din `schema.sql`. Înainte de prima migrare nouă se marchează o singură dată ca fiind la revizia `0001`; altfel primul `alembic upgrade head` încearcă să creeze din nou tabelele și pică:

```bash
uv run alembic stamp 0001        # o singură dată, pe o bază creată din db/schema.sql
uv run alembic upgrade head
```

O migrare nouă:

```bash
uv run alembic revision --autogenerate -m "descriere"
uv run alembic upgrade head
uv run alembic check             # "No new upgrade operations detected."
```

### Stocarea fișierelor

Manualele PDF și pozele resurselor se salvează în folderul din `RRM_FILE_STORAGE_DIR` (implicit `storage/`, ignorat de git); în tabelul `resource_files` rămân doar metadatele. Conținutul fișierelor din `db/seed.sql` (manualul și poza SEM, procedura Raman) e în `db/seed-files/`, cu aceeași cale ca `storage_key`; după încărcarea datelor de test, se copiază în stocare cu:

```bash
uv run python -m scripts.seed_files
```

Scriptul nu suprascrie fișierele deja prezente. Fără el, descărcarea acestor fișiere întoarce 404 („Conținutul fișierului ... nu mai este stocat”).
### Job-urile periodice

La pornire, aplicația pornește Scheduler-ul (APScheduler): la fiecare minut, blocările de mentenanță programate trec în `ACTIVE` la început (resursa în `MAINTENANCE`, sau `FAULTY` fără dată de sfârșit) și în `ENDED` la sfârșit (resursa înapoi în `ACTIVE`). Cu `RRM_SMTP_HOST`, același Scheduler reia și e-mailurile netrimise (KAN-112).

## Endpoint-uri

Toate căile au prefixul `/api`. Coloana „Tichet” arată unde a fost adăugat fiecare endpoint. Anularea (KAN-78), calendarul (KAN-70) și certificările (KAN-154) ajung în `main` odată cu PR-urile lor.

| Metodă și cale | Ce face | Tichet |
| --- | --- | --- |
| `GET /health` | Starea serverului și a bazei de date | KAN-123 |
| `GET /resource-categories` | Categoriile de resurse | KAN-124 |
| `GET /resources` | Catalogul, paginat (`page`, `size`, `sort=name,asc`), cu filtrele `categoryId`, `status`, `q`, `tag` și `administeredByMe` | KAN-124, KAN-87 |
| `GET /resources/{resourceId}` | Fișa resursei, cu regulile de utilizare și `userCertified` | KAN-124, KAN-88 |
| `POST /resources` | Adaugă o resursă (201, antet `Location`) | KAN-124 |
| `PUT /resources/{resourceId}` | Modifică fișa resursei | KAN-124 |
| `GET /resources/{resourceId}/usage-rules` | Regulile de utilizare și fluxul de aprobare ale resursei | KAN-92 |
| `PUT /resources/{resourceId}/usage-rules` | Modifică regulile (durate, pauză, check-in 15-30 min, nivelul de certificare) și fluxul de aprobare; se aplică doar cererilor noi | KAN-92 |
| `DELETE /resources/{resourceId}` | Scoate resursa din catalog (ștergere logică); 409 `RESOURCE_HAS_RESERVATIONS` dacă are rezervări viitoare | KAN-124 |
| `GET /resources/{resourceId}/calendar` | Intervalele ocupate dintre `start` și `end` (cel mult 31 de zile) și regulile de utilizare | KAN-70 |
| `GET /calendar` | Calendarul consolidat al unui laborator: pentru fiecare resursă din locația dată (`location`, potrivire pe început, de exemplu „Corp C”), aceleași intervale ca mai sus, între `from` și `to`, cu `categoryId` opțional; fără resursele defecte | KAN-224 |
| `GET /users/me/reservations` | Rezervările mele, paginate, cu filtrele `status`, `from`, `to` | KAN-77 |
| `GET /reservations/{reservationId}` | Detaliile rezervării, cu istoricul aprobărilor | KAN-77 |
| `POST /reservations/{reservationId}/cancel` | Anulează o cerere în așteptare sau o rezervare confirmată; 409 `INVALID_STATE` altfel | KAN-78 |
| `GET /users/me/certifications` | Certificările mele, cu starea `ACTIVE`, `EXPIRED` sau `REVOKED` | KAN-154 |
| `GET /resources/{resourceId}/files` | Manualele PDF și pozele resursei | KAN-89 |
| `POST /resources/{resourceId}/files` | Încarcă un manual (PDF) sau o poză (JPEG / PNG / WebP) de cel mult 20 MB, multipart cu `file`, `type` și `title`; tipul se verifică după conținut | KAN-89 |
| `GET /resources/{resourceId}/files/{fileId}` | Descarcă fișierul, cu tipul lui | KAN-89 |
| `DELETE /resources/{resourceId}/files/{fileId}` | Șterge un manual sau o poză | KAN-89 |
| `GET /resources/{resourceId}/certifications` | Certificările resursei, paginate, cu filtrele `status` și `q` (nume sau e-mail) | KAN-93 |
| `POST /resources/{resourceId}/certifications` | Certifică un utilizator; 409 `CERTIFICATION_EXISTS`, 422 `USER_NOT_FOUND` sau `INTERVAL_IN_PAST`; utilizatorul e notificat | KAN-93 |
| `PUT /resources/{resourceId}/certifications/{certificationId}` | Schimbă nivelul sau data de expirare (și prelungește una expirată); 409 dacă e retrasă | KAN-93 |
| `POST /resources/{resourceId}/certifications/{certificationId}/revoke` | Retrage certificarea, cu motiv; utilizatorul e notificat | KAN-93 |
| `POST /resources/{resourceId}/maintenance/preview` | Rezervările și cererile pe care o blocare le-ar anula, orele returnate și sesiunea în desfășurare, fără să salveze nimic; 409 `MAINTENANCE_OVERLAP`, 422 `INTERVAL_IN_PAST` | KAN-95 |
| `POST /resources/{resourceId}/maintenance` | Blochează resursa: anulează rezervările și cererile din interval (orele revin în buget) și îi notifică pe solicitanți și pe coordonatori, cu sloturi alternative; `inProgressHandling` pentru sesiunea în desfășurare | KAN-96 |
| `GET /resources/{resourceId}/maintenance/{maintenanceId}` | Blocarea, cu rezervările anulate din cauza ei | KAN-96 |
| `GET /resources/{resourceId}/maintenance` | Istoricul blocărilor, cu filtrele `status`, `from`, `to` (motivul doar pentru administratori) | KAN-97 |
| `PUT /resources/{resourceId}/maintenance/{maintenanceId}` | Modifică o blocare: extinderea anulează rezervările din partea nouă, scurtarea eliberează intervalul și îi anunță pe cei afectați | KAN-97 |
| `POST /resources/{resourceId}/maintenance/{maintenanceId}/end` | Încheie acum o blocare în curs; resursa revine în `ACTIVE` (și din `FAULTY`) | KAN-97 |
| `POST /resources/{resourceId}/maintenance/{maintenanceId}/cancel` | Anulează o blocare programată | KAN-97 |

Erorile au corp `application/problem+json`, cu un `code` stabil (`VALIDATION_FAILED`, `NOT_FOUND`, `ACCESS_DENIED`, `RESOURCE_HAS_RESERVATIONS`, `INVALID_STATE`) și, la validare, lista `errors` cu câmpurile greșite.

## Teste

Testele rulează pe baza de date locală, fiecare într-o tranzacție anulată la final, deci datele de test rămân neschimbate:

```bash
docker compose up -d
uv run pytest
```

## Probleme cunoscute

| Problema | Cauza și rezolvarea |
| --- | --- |
| `GET /api/health` arată `"database": "unavailable"` sau testele pică cu `connection refused` / `ConnectionTimeout` | Baza nu rulează. `docker compose ps` trebuie să arate `rrm-db` cu starea `healthy`; altfel `docker compose up -d` și se așteaptă câteva secunde. |
| `docker compose up -d` pornește baza, dar după un minut conexiunea dispare (Docker instalat direct în WSL, fără Docker Desktop) | WSL oprește distribuția când nu mai rulează nicio sesiune. Baza se pornește în prim-plan, într-un terminal separat: `wsl -d Ubuntu -- docker compose up`. |
| Portul `5432` este ocupat | Rulează deja un PostgreSQL local. Se oprește serviciul sau se schimbă portul din `docker-compose.yml` și din `RRM_DATABASE_URL`. |
| Portul `8080` este ocupat | Pe Windows, `netstat -ano \| findstr :8080` arată procesul. Se oprește procesul sau se pornește backend-ul pe alt port, iar frontend-ul primește adresa în `RRM_API_TARGET` (de exemplu `http://localhost:8081`). |
| `ruff format --check` raportează toate fișierele pe Windows, deși `git diff` e gol | Copia a fost clonată înainte de `.gitattributes` (KAN-159) și are fișiere cu CRLF, iar Ruff cere LF. Clonele noi au LF pe orice sistem. O copie mai veche se repară după ce toate modificările sunt comise (altfel se pierd): `git rm -r --cached . && git reset --hard`. |
| După rescrierea lui `main` din 16.11, `git pull` dă conflicte sau commit-uri duplicate | Copia locală are istoricul vechi. Fără modificări locale: `git fetch origin`, `git checkout main`, `git reset --hard origin/main`. Un branch început înainte de 16.11 se mută peste noul `main` cu `git rebase --onto origin/main <ultimul-commit-vechi-din-main> <branch>`. |
| Datele de test nu corespund cu `db/seed.sql` după un `git pull` | Containerul rulează scripturile doar la prima pornire. `docker compose down -v && docker compose up -d` le reîncarcă. |

## Structura

```text
app/
  main.py         # aplicația FastAPI și routerele
  core/           # configurare
  core/errors.py  # erorile application/problem+json
  db/             # conexiunea SQLAlchemy la PostgreSQL
  modules/
    reservations/ # rezervările mele, detaliile, anularea și calendarul resursei
    resources/    # catalogul, fișa resursei și certificările mele
    projects/     # echipele și proiectele (referința din rezervări)
    users/        # modelul utilizatorului
db/               # schema.sql și seed.sql
scripts/          # verificarea convențiilor Git (branch, commit, titlu PR)
tests/            # teste pytest
```

## Contribuții

Fluxul de lucru, coding style-ul și verificările automate sunt descrise în [CONTRIBUTING.md](CONTRIBUTING.md).
