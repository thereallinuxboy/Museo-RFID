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

from app_accesso import app as accesso_app
from app_museo import app as museo_app

application = DispatcherMiddleware(museo_app, {"/accesso": accesso_app})
application = ProxyFix(application, x_for=1, x_proto=1, x_host=1)

if __name__ == "__main__":
    from werkzeug.serving import run_simple
    from condiviso import opzione_debug

    # Di default solo su questo PC e senza debugger (MUSEO_DEBUG=1 per attivarlo in locale)
    host, debug = opzione_debug()
    run_simple(host, int(os.environ.get("PORT", 5000)), application,
               use_reloader=debug, use_debugger=debug)
