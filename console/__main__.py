"""Development server: python -m console (http://localhost:5001).

For anything real, run it under gunicorn as the Docker image does:
gunicorn --workers 1 --threads 8 --no-control-socket console.wsgi:app
"""

from console.app import create_app

if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5001)
