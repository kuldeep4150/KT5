# Builds the web terminal and serves it with Nginx, which also fronts the API (TLS).
# Build context is the repository root: it needs frontend/ and infra/nginx/.
FROM node:22-alpine AS build
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
RUN rm /etc/nginx/conf.d/default.conf
COPY infra/nginx/kt5.conf /etc/nginx/conf.d/kt5.conf
COPY infra/nginx/security-headers.conf infra/nginx/proxy.conf /etc/nginx/snippets/
COPY --from=build /src/dist /usr/share/nginx/html
