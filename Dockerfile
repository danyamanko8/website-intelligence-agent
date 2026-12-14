# Comes with the Chromium build that this Playwright version drives, so the tag
# must match playwright in requirements.in.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

WORKDIR /srv/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV PYTHONUNBUFFERED=1
USER pwuser
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
