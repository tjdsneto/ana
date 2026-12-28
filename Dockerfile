# deps   — toolchain + `npm ci` from the manifests only. Also the toolbox image (./x).
# build  — deps + the source + `npm run build`. Intermediate; never run.
# server — deps + only the built server and web app. What Compose runs.
FROM node:24-bookworm-slim AS deps
WORKDIR /repo
RUN npm i -g npm@latest
COPY package.json package-lock.json tsconfig.base.json ./
COPY server/package.json server/package.json
COPY web/package.json web/package.json
RUN npm ci

FROM deps AS build
COPY server server
COPY web web
RUN npm run build

FROM deps AS server
# Guard: refuse to build the server image from a git worktree (.git is a file, not a directory).
RUN --mount=type=bind,target=/ctx \
    test -d /ctx/.git || { \
      echo "ERROR: refusing to build ana server from a worktree; run docker compose up -d --build server from the main checkout (/Users/tjdsneto/projects/ana)." >&2; \
      exit 1; \
    }
COPY --from=build /repo/server/dist server/dist
COPY --from=build /repo/server/migrations server/migrations
COPY --from=build /repo/web/dist web/dist
ENV NODE_ENV=production
CMD ["node", "server/dist/main.js"]
