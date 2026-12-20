# AGENTS.md – Project Instructions (`tools.epub-converter`)

## Local Development Instance

- **Always keep the dev instance running** after making changes or running verification so the user can test directly at `https://epub.dev.iops.at`.
- **Use Docker Compose** (`docker-compose.yml`) to manage the dev instance rather than standalone `docker run` commands.
- **Environment configuration (`.env`)**:
  - Maintain a local `.env` file (ignored by Git via `.gitignore`) containing all development settings.
  - `.env` activates the dev port override automatically via `COMPOSE_FILE=docker-compose.yml:docker-compose.dev.yml`.
  - Keep `.env.example` updated whenever new environment variables are introduced.
- **Host port & reverse proxy**:
  - Publish the dev container on host port **`19020`** (`HOST_PORT=19020` -> container port `8000`).
  - A host-level nginx reverse proxy exposes port `19020` externally at **`https://epub.dev.iops.at`**.
  - Do **not** add hardcoded `ports:` to `docker-compose.yml`; keep host port publishing in `docker-compose.dev.yml` so Coolify deployments remain free of host port conflicts.

## Common Workflows

- **Start / rebuild and keep dev instance running**:
  ```bash
  docker compose up -d --build
  ```
- **Check status and logs**:
  ```bash
  docker compose ps
  docker compose logs -f
  ```
- **Run the test suite without stopping the running dev instance**:
  ```bash
  docker compose run --rm --no-deps -v ./tests:/app/tests:ro ao3-epub python -m unittest discover -s /app/tests -v
  ```
