FROM python:3.12-slim

# Install uv from official image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Copy dependency lockfiles first for layer caching
COPY pyproject.toml uv.lock .python-version ./

# Install exact dependencies from uv.lock without creating a separate venv path issue
RUN uv sync --frozen --no-dev --no-install-project

# Copy the rest of the application
COPY . .

# Run the bot using the project environment
CMD ["uv", "run", "--no-sync", "python", "main.py"]