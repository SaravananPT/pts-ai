# Single image; the three services differ only by environment variables.
FROM python:3.12-slim

WORKDIR /app

# Install dependencies first (better layer caching), then the package.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

# Default port; overridden per service via SIM_PORT + compose.
EXPOSE 8080

CMD ["python", "-m", "opspilot_sim"]
