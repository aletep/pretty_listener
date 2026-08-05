#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
GITLAB_HOME=${GITLAB_HOME:-/srv/pretty-listener-gitlab}
ROOT_PASSWORD_FILE="${GITLAB_HOME}/root_password"
REMOTE_URL=http://192.168.0.237:11080/root/pretty-listener.git

cd "${ROOT}"
if [[ -n $(git status --porcelain) ]]; then
  echo "Warning: uncommitted changes are not included in the GitLab push." >&2
fi
"${ROOT}/infra/scripts/verify-local-gitlab.sh"

askpass=$(mktemp)
cleanup() {
  unset GITLAB_PASSWORD GITLAB_USERNAME GIT_ASKPASS
  if [[ -f ${askpass} ]]; then
    shred --remove "${askpass}"
  fi
}
trap cleanup EXIT
cat >"${askpass}" <<'SH'
#!/usr/bin/env sh
case "$1" in
  *sername*) printf '%s\n' "${GITLAB_USERNAME}" ;;
  *) printf '%s\n' "${GITLAB_PASSWORD}" ;;
esac
SH
chmod 700 "${askpass}"

export GITLAB_USERNAME=root
GITLAB_PASSWORD=$(sudo cat "${ROOT_PASSWORD_FILE}")
export GITLAB_PASSWORD
export GIT_ASKPASS="${askpass}"
export GIT_TERMINAL_PROMPT=0

if git remote get-url gitlab >/dev/null 2>&1; then
  git remote set-url gitlab "${REMOTE_URL}"
else
  git remote add gitlab "${REMOTE_URL}"
fi

git push --set-upstream gitlab main
git push gitlab --tags

local_head=$(git rev-parse HEAD)
remote_head=$(git ls-remote "${REMOTE_URL}" refs/heads/main | awk '{print $1}')
if [[ ${remote_head} != "${local_head}" ]]; then
  echo "Remote main does not match local HEAD." >&2
  exit 1
fi
printf 'Pushed %s to %s\n' "${local_head}" "${REMOTE_URL}"
