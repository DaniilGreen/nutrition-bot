#!/usr/bin/env bash
# Выкатка на малинке (D-97). Ключ CI в authorized_keys привязан к этому скрипту:
#   command="/opt/stacks/burnfat/scripts/deploy_pi.sh",restrict ssh-ed25519 …
# CI шлёт только хэш коммита — больше этот ключ ничего не умеет. Руками: deploy_pi.sh <sha>.
#
# Тело в main(): `git reset` ниже переписывает этот самый файл, а bash читает скрипт
# по ходу выполнения. Функция разбирается целиком до запуска — правка файла ей не страшна.
main() {
  set -euo pipefail
  local sha=${SSH_ORIGINAL_COMMAND:-${1:-}}
  [[ $sha =~ ^[0-9a-f]{40}$ ]] || { echo "нужен полный хэш коммита, пришло: ${sha:0:60}" >&2; exit 2; }

  cd /opt/stacks/burnfat
  git fetch --quiet origin main
  # Катим только то, что уже в main: ключ CI не должен уметь выкатить чужую ветку.
  git merge-base --is-ancestor "$sha" origin/main || { echo "$sha нет в main" >&2; exit 2; }
  git reset --hard --quiet "$sha"

  export IMAGE_TAG=$sha
  # Сеть до общего распознавания малинки (D-105): без неё compose не поднимется, а сервис
  # может быть и не поднят — голос тогда уйдёт в облако, бот от этого не зависит.
  docker network inspect stt-burnfat >/dev/null 2>&1 || docker network create stt-burnfat >/dev/null
  docker compose build --quiet
  docker compose up -d --remove-orphans
  echo "выкачен $sha"

  # Ждём УСЛОВИЕ, а не N секунд. Аппку проверяем по ПУБЛИЧНОМУ адресу: в одну проверку
  # попадают Cloudflare, туннель, Caddy и uvicorn — ровно то, что видит человек.
  local url=https://nutrition-calorie.greenjola.win bot_ok=0 api_ok=0
  for _ in $(seq 1 24); do
    # [[ ]], а не `| grep -q`: при pipefail ранний выход grep роняет пайп (SIGPIPE).
    [[ $(docker compose logs --since 5m bot 2>&1) == *"Run polling"* ]] && bot_ok=1
    curl -fsS -o /dev/null --max-time 5 "$url/health" 2>/dev/null && api_ok=1
    [ "$bot_ok$api_ok" = 11 ] && break
    sleep 5
  done
  [ "$bot_ok$api_ok" = 11 ] || {
    echo "не дождались за 2 минуты: бот=$bot_ok api=$api_ok" >&2
    docker compose ps >&2; docker compose logs --tail 30 bot >&2; exit 1; }

  local svc state img
  for svc in db bot api web cloudflared; do
    state=$(docker compose ps --format "{{.State}}" "$svc")
    [ "$state" = running ] || { echo "$svc: $state" >&2; exit 1; }
  done
  img=$(docker inspect -f "{{.Config.Image}}" "$(docker compose ps -q bot)")
  [ "$img" = "burnfat:$sha" ] || { echo "бот на образе $img" >&2; exit 1; }

  # Корень — HTML (статика смонтирована), /api/me без подписи — только 401 (MA-INV-6).
  [[ $(curl -sS -o /dev/null -w '%{content_type}' --max-time 20 "$url/") == text/html* ]] \
    || { echo "корень отдал не HTML" >&2; exit 1; }
  [ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$url/api/me")" = 401 ] \
    || { echo "api/me без подписи не 401" >&2; exit 1; }

  # Прошлые образы: держим только текущий, кэш сборки живёт отдельно и не страдает.
  docker images --format '{{.Repository}}:{{.Tag}}' \
    | grep -E '^burnfat(-web)?:' | grep -v ":$sha$" | xargs -r docker rmi -f >/dev/null || true
  echo "бот поллит, аппка отвечает по HTTPS, api под замком"
}
main "$@"; exit
