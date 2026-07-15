FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY elogim ./elogim
COPY wsgi.py ./

RUN pip install --no-cache-dir .[postgres,deploy]

# SQLite lives on a mounted volume in production
# (ignored when DATABASE_URL points at Postgres)
ENV ELOGIM_DB=/data/elogim.db
VOLUME /data

EXPOSE 8080

CMD ["gunicorn", "-w", "1", "--threads", "8", "-b", "0.0.0.0:8080", "wsgi:app"]
