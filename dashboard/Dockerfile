# syntax=docker/dockerfile:1.7
# Agent Studio (Next.js standalone). Build context: dashboard/.
# NEXT_PUBLIC_* values are inlined into the client bundle at build time: pass the Supabase URL and the
# PUBLISHABLE (anon) key only. Never pass a service-role key here.
FROM node:22.23.5-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
# Optional extra CA (only for build hosts behind a TLS-inspecting proxy); never copied into the image.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm ci --no-audit --no-fund

FROM node:22.23.5-alpine AS build
WORKDIR /app
ARG NEXT_PUBLIC_SUPABASE_URL
ARG NEXT_PUBLIC_SUPABASE_ANON_KEY
ENV NEXT_PUBLIC_SUPABASE_URL=$NEXT_PUBLIC_SUPABASE_URL \
    NEXT_PUBLIC_SUPABASE_ANON_KEY=$NEXT_PUBLIC_SUPABASE_ANON_KEY \
    NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npx next build

FROM node:22.23.5-alpine AS runtime
RUN addgroup -S -g 10001 prcuisa && adduser -S -u 10001 -G prcuisa -h /app -s /sbin/nologin prcuisa
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
COPY --from=build --chown=prcuisa:prcuisa /app/.next/standalone ./
COPY --from=build --chown=prcuisa:prcuisa /app/.next/static ./.next/static
COPY --from=build --chown=prcuisa:prcuisa /app/public ./public
USER prcuisa
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD wget -q -O /dev/null --spider http://127.0.0.1:3000/login || exit 1
CMD ["node", "server.js"]
