# Web app image (build context: repository root). nginx serves the built SPA;
# entrypoint.sh writes /config.json from the environment at container start.

# The SPA is the same static files for every target platform, so it is built once
# on the builder's own platform: Node never runs emulated, where QEMU can kill it
# with SIGILL and leave the build hanging. Only the nginx stage is per platform.
FROM --platform=$BUILDPLATFORM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
COPY webapp/package.json webapp/package.json
COPY mobile/package.json mobile/package.json
COPY packages/chat-core/package.json packages/chat-core/package.json
COPY packages/client/package.json packages/client/package.json
RUN npm ci --workspace webapp --workspace @opencuria/chat-core --workspace @opencuria/client --include-workspace-root --ignore-scripts

# The workspaces' tsconfigs extend the repository's strictest flags.
COPY tsconfig.strictest.json ./
COPY packages ./packages
COPY webapp ./webapp
# The release CI builds the image for; open tabs compare it with the server's.
ARG VITE_OPENCURIA_VERSION=0.0-local
ENV VITE_OPENCURIA_VERSION=$VITE_OPENCURIA_VERSION
RUN npm run build-only --workspace webapp
# nginx serves these files as they are (gzip_static), so opening the editor does
# not compress megabytes of code for every visitor.
RUN find webapp/dist/assets -type f -size +1k \
    \( -name '*.js' -o -name '*.css' -o -name '*.svg' -o -name '*.ttf' \) -exec gzip -9 -k {} +

FROM nginx:alpine

# Fixes Alpine published after the base image was built. CI passes the day, so that
# no cached layer keeps older packages.
ARG PACKAGES_AS_OF
RUN apk upgrade --no-cache

COPY webapp/nginx.conf /etc/nginx/conf.d/default.conf
COPY webapp/entrypoint.sh /docker-entrypoint.d/40-runtime-config.sh
RUN chmod +x /docker-entrypoint.d/40-runtime-config.sh
COPY --from=build /app/webapp/dist /usr/share/nginx/html

EXPOSE 80
