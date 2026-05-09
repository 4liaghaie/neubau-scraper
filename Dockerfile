FROM mcr.microsoft.com/playwright/python:v1.52.0-jammy

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && playwright install chromium

COPY . .
ENV PYTHONPATH=/app/src

ENTRYPOINT ["python", "-m", "nbp_scraper.cli"]
