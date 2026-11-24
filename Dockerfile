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
COPY --from=build /repo/server/dist server/dist
COPY --from=build /repo/server/migrations server/migrations
COPY --from=build /repo/web/dist web/dist
ENV NODE_ENV=production
CMD ["node", "server/dist/main.js"]
