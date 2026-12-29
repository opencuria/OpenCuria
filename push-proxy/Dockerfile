# OpenCuria push proxy: stateless, end-to-end encrypted APNs/FCM relay.
#   docker build -t opencuria-push-proxy .
# Python minor and Debian release are pinned; each build takes their patches.
FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Bytecode is compiled here because the root filesystem is read-only at runtime;
# slim images lack that of the standard library.
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
  && python -m compileall -q -x 'site-packages|ensurepip|idlelib|lib2to3' \
    /usr/local/lib/python3.12

# Fixes Debian published after the base image was built. CI passes the day, so that
# no cached layer keeps older packages.
ARG PACKAGES_AS_OF
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

COPY push_proxy ./push_proxy
# Readable for the unprivileged user whatever the build host's umask. UID/GID
# 10001 own the provider keys mounted at /run/secrets.
RUN python -m compileall -q push_proxy && chmod -R a+rX push_proxy \
  && groupadd --system --gid 10001 push-proxy \
  && useradd --system --uid 10001 --gid 10001 --no-create-home push-proxy
USER 10001:10001

# Published to the host's loopback or the reverse proxy's network by Compose.
ENV HOST=0.0.0.0
EXPOSE 8080
CMD ["python", "-m", "push_proxy"]
