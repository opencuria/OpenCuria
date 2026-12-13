# Web app image (build context: repository root). nginx serves the built SPA;
# entrypoint.sh writes /config.json from the environment at container start.

FROM node:22-alpine AS build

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
RUN npm run build-only --workspace webapp

FROM nginx:alpine

COPY webapp/nginx.conf /etc/nginx/conf.d/default.conf
COPY webapp/entrypoint.sh /docker-entrypoint.d/40-runtime-config.sh
RUN chmod +x /docker-entrypoint.d/40-runtime-config.sh
COPY --from=build /app/webapp/dist /usr/share/nginx/html

EXPOSE 80
