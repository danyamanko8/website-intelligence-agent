# Playwright's own image ships matching browser binaries + OS deps already
# installed, which avoids the classic "playwright install worked on my machine"
# drift between the Python package version and the browser build it drives.
FROM mcr.microsoft.com/playwright/python:v1.49.0-jammy

WORKDIR /srv/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
