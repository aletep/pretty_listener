# Local GitLab CE

Pretty Listener uses a pinned GitLab CE Docker image for the workstation-hosted
source mirror. GitLab runs outside K3s because the Omnibus image is a single-node
container and the official deployment guidance recommends Docker rather than placing
that image directly in Kubernetes.

Install and verify it from the repository root:

```bash
infra/scripts/install-local-gitlab.sh
infra/scripts/verify-local-gitlab.sh
infra/scripts/push-to-local-gitlab.sh
```

Endpoints:

- Web: <http://192.168.0.237:11080>
- Pretty Listener: <http://192.168.0.237:11080/root/pretty-listener>
- Optional DNS alias: <http://gitlab.192.168.0.237.nip.io:11080>
- Git over SSH: `ssh://git@192.168.0.237:10022/root/pretty-listener.git`

Persistent data and the generated initial root password live under
`/srv/pretty-listener-gitlab`. Read the password with:

```bash
sudo cat /srv/pretty-listener-gitlab/root_password
```

The instance is configured for a personal or small-team workload. Puma clustered
mode and nonessential monitoring exporters are disabled, Sidekiq concurrency is
limited, and the container has a 6 GiB memory ceiling. Docker restarts the container
after reboot.

This deployment uses plain HTTP and development password authentication. Docker
publishes ports `11080` and `10022` only on the workstation's `192.168.0.237` LAN
address. Never forward those ports from the router to the public internet. Reserve
`192.168.0.237` for this workstation in DHCP.

The installer also adds the home LAN and local `nip.io` hostnames to the GNOME
desktop proxy bypass. Without that exception, system-proxy applications such as
Chrome can send the private address through Hiddify and receive an HTTP 502 even
while GitLab itself is healthy.

Operational commands:

```bash
sudo env GITLAB_HOME=/srv/pretty-listener-gitlab \
  docker compose -f infra/gitlab/compose.yaml ps
sudo docker logs --tail 200 pretty-listener-gitlab
sudo docker exec pretty-listener-gitlab gitlab-backup create
```
