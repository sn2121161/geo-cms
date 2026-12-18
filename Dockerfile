FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check
COPY manage.py .
COPY cms cms
COPY worker worker
RUN mkdir media staticfiles && chown 10001:10001 media staticfiles
USER 10001:10001
RUN CMS_LOCAL=1 CMS_SECRET=$(python -c 'import secrets; print(secrets.token_urlsafe(60))') CMS_OTP_KEY=$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())') python manage.py collectstatic --noinput
CMD ["gunicorn","--bind=0.0.0.0:8000","--workers=1","--threads=2","cms.wsgi:application"]
