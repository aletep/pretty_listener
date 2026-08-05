#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -eq 0 ]]; then
  echo "Run this script as the desktop user; it invokes sudo only for host prerequisites." >&2
  exit 1
fi

sudo apt-get update
sudo apt-get install -y buildah fuse-overlayfs skopeo uidmap
printf '%s\n' 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/99-pretty-listener-k3s.conf >/dev/null
sudo sysctl --system >/dev/null

delegate_dropin=/etc/systemd/system/user@.service.d/90-pretty-listener-rootless.conf
sudo install -d -m 755 "$(dirname "${delegate_dropin}")"
printf '%s\n' \
  '[Service]' \
  'Delegate=cpu cpuset io memory pids' \
  | sudo tee "${delegate_dropin}" >/dev/null
sudo systemctl daemon-reload

# The drop-in applies after the next login. Enable the same controllers in the
# already-running user manager so the cluster can start without ending the session.
user_cgroup="/sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service"
for cgroup in \
  /sys/fs/cgroup \
  /sys/fs/cgroup/user.slice \
  "/sys/fs/cgroup/user.slice/user-$(id -u).slice" \
  "${user_cgroup}"; do
  printf '%s\n' '+cpu +cpuset +io' | sudo tee "${cgroup}/cgroup.subtree_control" >/dev/null
done
systemctl --user daemon-reexec

sudo loginctl enable-linger "${USER}"
if command -v ufw >/dev/null; then
  sudo ufw allow from 192.168.0.0/24 to any port 10080 proto tcp
fi

echo "Rootless K3s host prerequisites are installed."
