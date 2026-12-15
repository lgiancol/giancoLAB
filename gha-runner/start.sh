#!/bin/bash

set -e

if [ -z "$GITHUB_TOKEN" ]; then
  echo "Error: GITHUB_TOKEN environment variable is required"
  exit 1
fi

if [ -z "$GITHUB_REPOSITORY" ] && [ -z "$GITHUB_ORG" ]; then
  echo "Error: Either the GITHUB_REPOSITORY or the GITHUB_ORG must be set"
  exit 1
fi

RUNNER_NAME=${RUNNER_NAME:-$(hostname)}

# Prefer per-runner dirs on the host bind mount so scaled replicas don't collide.
if [ -d /mnt/runner-work ]; then
  WORK_DIR="/mnt/runner-work/${RUNNER_NAME}"
  mkdir -p "${WORK_DIR}"
else
  WORK_DIR="_work"
fi

# Determine registration URL and token URL
if [ -n "$GITHUB_REPOSITORY" ]; then
  # Repository runner
  REGISTRATION_URL="https://github.com/${GITHUB_REPOSITORY}"
  API_BASE="https://api.github.com/repos/${GITHUB_REPOSITORY}/actions/runners"
else
  # Organization runner
  REGISTRATION_URL="https://github.com/${GITHUB_ORG}"
  API_BASE="https://api.github.com/orgs/${GITHUB_ORG}/actions/runners"
fi

github_token() {
  local endpoint="$1"
  curl -sX POST \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer ${GITHUB_TOKEN}" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "${API_BASE}/${endpoint}" | jq .token --raw-output
}

# Registration tokens expire quickly, so fetch a remove token at shutdown.
cleanup() {
  if [ ! -f ".runner" ]; then
    return 0
  fi

  echo "Removing runner..."
  local remove_token
  remove_token="$(github_token remove-token)" || true
  if [ -z "${remove_token}" ] || [ "${remove_token}" = "null" ]; then
    echo "Warning: failed to obtain a remove token; leaving the existing runner configuration in place"
    return 0
  fi
  ./config.sh remove --token "${remove_token}" || true
}

# Deregister only on an explicit stop. run.sh also exits for its own restarts
# (for example a runner update); removing the config in that case is what left
# .runner behind and made the next start fail with "already configured".
stop() {
  if [ -n "${RUNNER_PID:-}" ] && kill -0 "${RUNNER_PID}" 2>/dev/null; then
    kill -TERM "${RUNNER_PID}" 2>/dev/null || true
    wait "${RUNNER_PID}" 2>/dev/null || true
  fi
  cleanup
  exit 0
}

trap stop TERM INT

# config.sh will not replace an existing local configuration. A restarted
# container keeps .runner, so start the listener again instead of reconfiguring.
if [ -f ".runner" ]; then
  echo "Runner already configured. Skipping configuration."
else
  echo "Obtaining registration token..."
  RUNNER_TOKEN="$(github_token registration-token)"

  if [ -z "$RUNNER_TOKEN" ] || [ "$RUNNER_TOKEN" = "null" ]; then
    echo "Error: Failed to get registration token"
    exit 1
  fi

  echo "Configuring runner..."
  ./config.sh \
    --url "${REGISTRATION_URL}" \
    --token "${RUNNER_TOKEN}" \
    --name "${RUNNER_NAME}" \
    --labels "${RUNNER_LABELS:-docker}" \
    --work "${WORK_DIR}" \
    --unattended \
    --replace
fi

echo "Starting runner..."
./run.sh &
RUNNER_PID=$!
wait "${RUNNER_PID}"
