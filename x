#!/usr/bin/env sh
# Run a command in the pinned Node 24 + npm 12 toolbox container (the `toolbox` service in
# docker-compose.yml). The host needs only Docker, no local Node/npm. The repo is bind-mounted live;
# node_modules live in named volumes (container-only), so the Linux install never clobbers the host's.
#
#   ./x npm ci              # install from the lockfile
#   ./x npm install <pkg>   # add a dependency / regenerate the lockfile
#   ./x npm run build       # server (tsc) + web (vite)
#   ./x npm test            # vitest; the db tests use the ana_test database
#   ./x sh                  # a shell inside the toolbox
set -e
exec docker compose run --rm toolbox "$@"
