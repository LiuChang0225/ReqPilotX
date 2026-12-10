# Desktop shell

`app_desktop.py`, `build_desktop.py`, `ReqPilotX.spec`, `scripts/` and `release/`
are the authoritative desktop launcher, packaging policy and verification tools.
The former prototype entries only forward here.

Build the Web artifact at the repository root with `npm ci && npm run build`.
Prepare `apps/desktop/.venv` with `prototype/requirements.txt` and installed
engine/server wheels. Run `.venv/bin/python build_desktop.py` for the default
SQLite artifact. Use `--postgres-root /absolute/postgresql` to bundle an
optional PostgreSQL distribution for explicit PostgreSQL deployments. The
builder requires committed source inputs and runs the artifact self-test.
Frontend comes from `apps/web/dist`, frozen as `frontend/dist`; server resources
and engine modules retain the existing collection policy. Writable storage is
outside the installed application.

Unfrozen, non-portable checkout launches (including the old prototype entry)
default to that checkout's `prototype/storage`. Explicit `REQPILOT_STORAGE_DIR`
still takes precedence; frozen/portable launches retain their per-user directory,
and artifact smoke requires its isolated absolute root. No data migration occurs.

Independent self-test: `.venv/bin/python -m scripts.artifact_self_test --dist dist`.
This uses isolated test/SQLite/local object storage, no model or worker. It is
separate from Pair's installed PostgreSQL check. macOS signing/notarization and
Windows/Linux/fresh-machine distribution require their own verification.

Normal desktop launch opens the owned local SQLite storage root and runs the
shared API with one durable worker. To use a managed PostgreSQL runtime, set
`REQPILOT_DATABASE_BACKEND=postgresql` and, for an unfrozen installation,
`REQPILOT_DESKTOP_POSTGRES_BIN`. Setting `REQPILOT_DATABASE_URL` selects an
existing external PostgreSQL instance. The launcher acquires its application
lease before startup and opens the window after the API and the worker have
acknowledged readiness. On shutdown it stops its own worker and API. The
local database, object files and task records remain for restart.

Run a local SQLite database/API/worker smoke without opening a GUI:

```sh
REQPILOT_STORAGE_DIR=/absolute/private/empty/storage \
python apps/desktop/app_desktop.py --runtime-smoke-seconds 2
```

The launcher only starts Qdrant when `REQPILOT_ALIYUN_RETRIEVAL_BACKEND=qdrant`
is explicitly configured; a DashScope key alone does not enable retrieval or
imply that Qdrant is bundled. Native task locks use the shared Windows/POSIX
file lease. The artifact self-test still uses isolated test storage; it does not
exercise the bundled PostgreSQL binary, the durable worker or either provider's
Agent tool loop. These must be checked on the built artifact separately.
In the frozen executable, portable tool subprocesses reenter through a restricted
Python child dispatcher. It accepts only scripts inside the registered plugin's
`scripts/` directory, the source capture module and the owned worker entry. The installed Windows
artifact still needs a real tool call test; source Python tests cannot prove that
PyInstaller collected every dependency.
