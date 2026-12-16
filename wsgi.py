"""Avvia Accesso e Sito Museo in un unico server (es. un solo servizio Render).

    /            -> SitoMuseo (dashboard + API per gli ESP32: /api/eventi, ...)
    /accesso/    -> Accesso (login, registrazione, recupero password)

Render:  gunicorn wsgi:application --workers 1 --threads 4
Locale:  python3 wsgi.py   ->  http://127.0.0.1:5000/accesso/
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Con un unico server i due siti si trovano con indirizzi relativi.
os.environ.setdefault("ACCESSO_URL", "/accesso/")
os.environ.setdefault("SITO_MUSEO_URL", "/")

sys.path.insert(0, os.path.join(BASE_DIR, "Accesso"))
sys.path.insert(0, os.path.join(BASE_DIR, "SitoMuseo"))

from werkzeug.middleware.dispatcher import DispatcherMiddleware  # noqa: E402
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

from app_accesso import app as accesso_app  # noqa: E402
from app_museo import app as museo_app  # noqa: E402

application = DispatcherMiddleware(museo_app, {"/accesso": accesso_app})
# Render sta dietro un proxy HTTPS: usa i suoi header per schema e host corretti.
application = ProxyFix(application, x_for=1, x_proto=1, x_host=1)

if __name__ == "__main__":
    from werkzeug.serving import run_simple
    run_simple("0.0.0.0", int(os.environ.get("PORT", 5000)), application,
               use_reloader=True, use_debugger=True)
