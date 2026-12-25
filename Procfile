web: gunicorn wsgi:app --bind 0.0.0.0:${PORT:-10000} --workers 1 --threads 6 --worker-class gthread --timeout 120 --keep-alive 5 --access-logfile - --error-logfile -
