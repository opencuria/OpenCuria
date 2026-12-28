# Backend image: API (entrypoint.sh), execution and recovery processes. compose.yml
# runs all three from it; install.sh writes its .env with the secrets.
FROM python:3.12-slim

# Requests run in many short-lived threads. glibc gives each its own arena, which
# keeps what it freed: a loaded API held twice the memory without the limit.
ENV DJANGO_ENV=production MALLOC_ARENA_MAX=2
WORKDIR /app

# Every dependency ships wheels for amd64 and arm64: no compiler, no libpq. The
# Claude SDK bundles a CLI of 300 MB that never runs here (agents run in
# workspaces). Slim images lack the standard library's bytecode; without it every
# new container compiles what it imports.
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && rm -r /usr/local/lib/python3.12/site-packages/claude_agent_sdk/_bundled \
    && python -m compileall -q -x 'site-packages|ensurepip|idlelib|lib2to3' \
        /usr/local/lib/python3.12

# Fixes Debian published after the base image was built. CI passes the day, so that
# no cached layer keeps older packages.
ARG PACKAGES_AS_OF
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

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
