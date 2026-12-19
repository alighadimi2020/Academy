#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import sys


def main():
    """Run administrative tasks."""
    if sys.argv[1:2] == ["test"]:
        from pathlib import Path
        from dotenv import load_dotenv

        load_dotenv(Path(__file__).with_name(".env"))
        if os.getenv("TEST_PG_VIRTUALENV") == "1":
            if not os.getenv("PG_CLUSTER_CONF_ROOT"):
                os.execvp("pg_virtualenv", ["pg_virtualenv", "-t", sys.executable, *sys.argv])
            # pg_virtualenv supplies credentials for a disposable PostgreSQL cluster.
            for key in ("USER", "PASSWORD", "HOST", "PORT"):
                os.environ["DB_" + key] = os.environ["PG" + key]
            os.environ["DB_NAME"] = os.environ["PGDATABASE"]

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == '__main__':
    main()
