"""WSGI entry point: gunicorn console.wsgi:app

One worker process only. The console holds one MQTT connection, one publish
counter and its rate limits in that process; use threads for concurrency.
"""

from console.app import create_app

app = create_app()
