#!/bin/bash
# Sensible vars read from macOS Keychain — never touch disk
# export ANTHROPIC_API_KEY=$(security find-generic-password -a anthropic -s capi -w 2>/dev/null)
# export DEEPSEEK_API_KEY=$(security find-generic-password -a deepseek -s capi -w 2>/dev/null)
export GEMINI_API_KEY=$(security find-generic-password -a gemini -s capi -w 2>/dev/null)
export OPENAI_API_KEY=$(security find-generic-password -a openai -s capi -w 2>/dev/null)
export POSTGRES_PASSWORD=$(security find-generic-password -a postgres -s capi -w 2>/dev/null)
export REDIS_PASSWORD=$(security find-generic-password -a redis -s capi -w 2>/dev/null)
export SECRET_KEY=$(security find-generic-password -a secretkey -s capi -w 2>/dev/null)

missing=false
required_vars=(
  # ANTHROPIC_API_KEY
  # DEEPSEEK_API_KEY
  GEMINI_API_KEY
  OPENAI_API_KEY
  POSTGRES_PASSWORD
  REDIS_PASSWORD
  SECRET_KEY
)
for var in "${required_vars[@]}"; do
  eval "val=\$$var"
  if [ -z "$val" ]; then
    echo "MISSING: $var not found in Keychain."
    missing=true
  fi
done

if [ "$missing" = true ]; then
  echo ""
  echo "Save them first:"
  echo "  security add-generic-password -U -a anthropic -s capi -w"
  echo "  security add-generic-password -U -a deepseek  -s capi -w"
  echo "  security add-generic-password -U -a gemini    -s capi -w"
  echo "  security add-generic-password -U -a openai    -s capi -w"
  echo "  security add-generic-password -U -a postgres  -s capi -w"
  echo "  security add-generic-password -U -a redis     -s capi -w"
  echo "  security add-generic-password -U -a secretkey -s capi -w"
  exit 1
fi

# Rebuild images and refresh anonymous dependency volumes from the new images.
# Persistent application data uses bind mounts under DATA_PATH.
docker compose -f docker-compose.dev.yml --env-file .env.dev up -d --build --force-recreate --renew-anon-volumes
