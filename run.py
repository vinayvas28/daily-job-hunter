"""Start the dashboard.

    .venv\\Scripts\\python run.py          # waitress (stable, use this normally)
    .venv\\Scripts\\python run.py --debug  # Flask dev server with auto-reload

The dashboard is only a viewer/controller. Scheduled work runs via
``python -m app.cli ...`` and does not need this server running.
"""
from __future__ import annotations

import argparse
import logging

from app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Job Hunter dashboard")
    parser.add_argument("--debug", action="store_true", help="use the Flask development server")
    args = parser.parse_args()

    app = create_app()
    settings = app.extensions["settings"]
    host, port = settings.dashboard_host, settings.dashboard_port
    if host not in {"127.0.0.1", "localhost"}:
        logging.getLogger(__name__).warning(
            "Dashboard bound to %s, so it is reachable from other machines on your network.", host
        )

    if args.debug:
        app.run(host=host, port=port, debug=True)
    else:
        from waitress import serve

        print(f"Dashboard running at http://{host}:{port}  (Ctrl+C to stop)")
        serve(app, host=host, port=port, threads=4)


if __name__ == "__main__":
    main()
