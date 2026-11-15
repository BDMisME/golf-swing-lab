FROM node:22-alpine AS base
ENV NEXT_TELEMETRY_DISABLED=1

FROM base AS deps
WORKDIR /app
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci

FROM base AS builder
WORKDIR /workspace/apps/web
COPY --from=deps /app/node_modules ./node_modules
COPY apps/web ./
COPY packages/contracts/generated.ts /workspace/packages/contracts/generated.ts
ARG API_UPSTREAM_URL=http://api:8000
ENV API_UPSTREAM_URL=${API_UPSTREAM_URL}
RUN npm run build

FROM base AS runner
WORKDIR /app
ENV NODE_ENV=production
COPY --from=builder /workspace/apps/web ./
EXPOSE 3000
CMD ["npm", "run", "start", "--", "-p", "3000"]
