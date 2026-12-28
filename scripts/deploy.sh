#!/usr/bin/env bash
# Installed beside docker-compose.yaml on each monorepo host.
set -euo pipefail
cd "$(dirname "$0")"
digest=''
services=()
while (( $# )); do
    case "$1" in
        --image-id) digest=$2 ;;
        --service) services+=("$2") ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
    shift 2
done
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ && ${#services[@]} -gt 0 ]] || exit 2
key=DOCKER_TAG_API
for service in "${services[@]}"; do
    case "$service" in
        printers-api)
            [[ ${#services[@]} == 1 ]] || exit 2
            key=DOCKER_TAG_PRINTERS
            ;;
        music-room-bot|printers-bot|[a-z]*-api) ;;
        *) echo "Invalid application service: $service" >&2; exit 2 ;;
    esac
done

exec 9>.deploy.lock
flock -n 9 || exit 1
[[ -w .env ]] || exit 1
export "$key=main@$digest"
compose=(docker compose -p monorepo)
"${compose[@]}" pull --quiet "${services[@]}"
if [[ $key == DOCKER_TAG_PRINTERS ]]; then
    "${compose[@]}" up -d --no-recreate --pull never printers-cups printers-unoserver
fi
for service in "${services[@]}"; do
    if [[ $service == *-bot ]]; then
        api=$("${compose[@]}" ps -q "${service%-bot}-api")
        [[ $(docker inspect -f '{{.State.Health.Status}}' "$api") == healthy ]]
    fi
done
"${compose[@]}" up --no-deps --force-recreate --wait --wait-timeout 180 "${services[@]}"

# Persist only the pin that passed health checks, leaving the other image and local settings intact.
if grep -q "^${key}=" .env; then
    sed -i "s/^${key}=.*/${key}=${!key}/" .env
else
    printf '\n%s=%s\n' "$key" "${!key}" >> .env
fi
