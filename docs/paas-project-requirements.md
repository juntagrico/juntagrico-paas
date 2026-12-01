# Preparing a Juntagrico project for the PaaS

This guide covers only what an existing Django/Juntagrico project needs to work with the hosted Juntagrico PaaS. For creating and configuring a Juntagrico project in general, follow the [official installation guide](https://juntagrico.readthedocs.io/en/latest/intro/installation.html).

## Project layout and startup

The PaaS checks out the project repository and builds its own app container. Keep a `requirements.txt` and `manage.py` in the repository root. The PaaS installs the requirements and runs Django management commands from that root; it does not use a project-provided Dockerfile or startup script.

The PaaS runs the configured WSGI application with Gunicorn. For the V2 architecture (the default), install Gunicorn by including it in `requirements.txt`; the V3 architecture will install the latest version automatically. If you want to isntall a specific version: V3 requires `gunicorn>=25.1.0`.
Make sure the WSGI module is importable and exposes `application`. If the WSGI setting is not in `{appname}/wsgi.py`, contact the system administrator.

## Use the PaaS environment

The PaaS injects per-app environment variables when it runs migrations, collects static files, and starts the app. Configure Django to read these values instead of hard-coding database credentials, domain names, or PaaS storage paths in `settings.py`.

| Environment variables | PaaS-specific use |
| --- | --- |
| `JUNTAGRICO_DATABASE_ENGINE`, `JUNTAGRICO_DATABASE_NAME`, `JUNTAGRICO_DATABASE_USER`, `JUNTAGRICO_DATABASE_PASSWORD`, `JUNTAGRICO_DATABASE_HOST`, `JUNTAGRICO_DATABASE_PORT` | PostgreSQL connection. The host can vary with the app's network configuration, so read it from the environment. |
| `JUNTAGRICO_SECRET_KEY` | Django secret key configured for the app. Do not commit this value. |
| `JUNTAGRICO_DEBUG` | Set to `False` by the PaaS; keep Django debug mode disabled in production. |
| `JUNTAGRICO_DOMAINS` | Comma-separated domains configured for the app; use these for allowed hosts. |
| `JUNTAGRICO_ADMIN_EMAIL` | Admin address configured for error reports. |
| `JUNTAGRICO_EMAIL_HOST`, `JUNTAGRICO_EMAIL_PORT`, `JUNTAGRICO_EMAIL_USER`, `JUNTAGRICO_EMAIL_PASSWORD`, `JUNTAGRICO_EMAIL_TLS`, `JUNTAGRICO_EMAIL_SSL` | SMTP settings configured for the app. |
| `JUNTAGRICO_STATIC_ROOT` | Static collection target, `/code/static/`. |
| `JUNTAGRICO_MEDIA_ROOT` | Uploaded media target, `/code/media/`. |
| `JUNTAGRICO_STAGING` | Set to `1` for staging instances. |

The PaaS app settings also allow additional environment variables for project-specific configuration. Read secrets and other deployment-specific values from the environment; do not store them in the repository.

## Keep settings imports side-effect-free

During setup and redeployment, the PaaS runs `python -m manage migrate --noinput` and `python -m manage collectstatic --noinput -c` in temporary containers before restarting the app. These commands can import `settings.py` independently of the web process, and the migration and static-collection steps may run concurrently.

Do not create or modify files, make database changes, or perform network-dependent setup while importing `settings.py` or other modules loaded by settings. In particular, do not generate configuration files in the project directory at import time. Perform such work explicitly in an appropriate management command or at runtime, and write only to storage intended for that data.

## Static files and uploads

Use the paths supplied by the PaaS in the Django settings:

```python
import os

STATIC_URL = '/static/'
STATIC_ROOT = os.environ['JUNTAGRICO_STATIC_ROOT']  # /code/static/
MEDIA_ROOT = os.environ['JUNTAGRICO_MEDIA_ROOT']    # /code/media/
```

Keep static source files in the project's normal static-file locations; `STATIC_ROOT` is the collected output directory, not a source directory. The PaaS mounts that output separately and nginx serves it at `/static/`. Do not replace the injected root with a path inside the checked-out source tree.

`MEDIA_ROOT` is a persistent upload mount in the running app container. The default PaaS nginx configuration does not serve `/media/`. If the project needs public media URLs, ask the system administrator to enable it.

The PaaS also mounts `/code/internal_files/` for private runtime files that must persist across app container restarts. These mounts are not available to every temporary management-command container, so do not depend on them during settings import or migrations.

## Readiness checklist

- `requirements.txt` and `manage.py` are at the repository root.
- The configured WSGI module imports and exposes `application`.
- Django reads the PaaS-provided database, domain, secret, and storage settings from environment variables.
- `settings.py` and its imports do not write files or perform setup work.
- Static assets are collected to `JUNTAGRICO_STATIC_ROOT`, with `STATIC_URL` set to `/static/`.
- If uploaded media needs public URLs, nginx serving for `/media/` has been enabled by the system administrator.