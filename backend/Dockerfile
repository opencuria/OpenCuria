# Backend image: API (entrypoint.sh), execution and recovery processes. compose.yml
# runs all three from it; install.sh writes its .env with the secrets.

# The wheels of the PostgreSQL driver bundle libraries of CentOS 7 and AlmaLinux 8,
# which no update of the image reaches. Built here, the driver uses Debian's.
FROM python:3.12-slim AS driver
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev libpq-dev
COPY requirements.txt ./
RUN pip wheel --no-cache-dir --no-deps --no-binary psycopg2-binary \
    --wheel-dir /wheels "$(grep '^psycopg2-binary' requirements.txt)"

FROM python:3.12-slim

# Requests run in many short-lived threads. glibc gives each its own arena, which
# keeps what it freed: a loaded API held twice the memory without the limit.
ENV DJANGO_ENV=production MALLOC_ARENA_MAX=2
WORKDIR /app

# Every other dependency ships wheels for amd64 and arm64: no compiler. The Claude
# SDK bundles a CLI of 300 MB that never runs here (agents run in workspaces). Slim
# images lack the standard library's bytecode; without it every new container
# compiles what it imports.
COPY requirements.txt constraints.txt ./
RUN --mount=from=driver,source=/wheels,target=/wheels \
    pip install --no-cache-dir /wheels/*.whl -r requirements.txt \
    && rm -r /usr/local/lib/python3.12/site-packages/claude_agent_sdk/_bundled \
    && python -m compileall -q -x 'site-packages|ensurepip|idlelib|lib2to3' \
        /usr/local/lib/python3.12

# The driver's library, and fixes Debian published after the base image was built.
# CI passes the day, so that no cached layer keeps older packages.
ARG PACKAGES_AS_OF
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY manage.py entrypoint.sh ./
COPY common ./common
COPY config ./config
COPY apps ./apps

# Production settings refuse to load without these; the placeholders exist only
# for this command.
RUN python -m compileall -q common config apps \
    && DJANGO_SECRET_KEY=placeholder-of-the-image-build-that-never-serves-a-request \
        CREDENTIAL_ENCRYPTION_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= \
        MCP_OAUTH_CALLBACK_URL=http://localhost \
        MCP_OAUTH_FRONTEND_RETURN_URL=http://localhost \
        python manage.py collectstatic --noinput

# The release CI builds the image for; last, so that no other layer depends on it.
ARG OPENCURIA_VERSION=0.0-local
ENV OPENCURIA_VERSION=$OPENCURIA_VERSION

EXPOSE 8000

ENTRYPOINT ["/bin/bash", "/app/entrypoint.sh"]
