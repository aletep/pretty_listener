#!/usr/bin/env bash

# Shared local-cluster address resolution. Callers may pin both values for a
# stable LAN endpoint; otherwise the primary route's IPv4 address is used.
pretty_listener_resolve_local_environment() {
  local detected_ip="${PRETTY_LISTENER_LOCAL_IP:-}"
  if [[ -z ${detected_ip} ]] && command -v ip >/dev/null 2>&1; then
    detected_ip=$(ip -4 route get 1.1.1.1 2>/dev/null \
      | awk '{for (field = 1; field <= NF; field++) if ($field == "src") {print $(field + 1); exit}}')
  fi
  if [[ -z ${detected_ip} ]]; then
    detected_ip=$(hostname -I 2>/dev/null \
      | awk '{for (field = 1; field <= NF; field++) if ($field !~ /^127\./ && $field !~ /:/) {print $field; exit}}')
  fi
  if [[ ! ${detected_ip} =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
    echo "Could not determine a valid local IPv4 address; set PRETTY_LISTENER_LOCAL_IP." >&2
    return 1
  fi

  local octet
  local -a octets
  IFS=. read -r -a octets <<<"${detected_ip}"
  for octet in "${octets[@]}"; do
    if ((10#${octet} > 255)); then
      echo "PRETTY_LISTENER_LOCAL_IP contains an invalid IPv4 octet: ${detected_ip}" >&2
      return 1
    fi
  done
  if [[ ${detected_ip} == 0.0.0.0 || ${detected_ip} == 255.255.255.255 ]]; then
    echo "PRETTY_LISTENER_LOCAL_IP is not a usable host address: ${detected_ip}" >&2
    return 1
  fi

  local detected_host="${PRETTY_LISTENER_LOCAL_HOST:-pretty-listener.${detected_ip}.nip.io}"
  detected_host=${detected_host%.}
  if [[ ! ${detected_host} =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] \
    || [[ ${detected_host} != *.* ]] \
    || [[ ${detected_host} == *..* ]]; then
    echo "PRETTY_LISTENER_LOCAL_HOST must be a bare DNS hostname: ${detected_host}" >&2
    return 1
  fi

  PRETTY_LISTENER_LOCAL_IP=${detected_ip}
  PRETTY_LISTENER_LOCAL_HOST=${detected_host,,}
  PRETTY_LISTENER_LOCAL_ADMIN_HOST="admin.${PRETTY_LISTENER_LOCAL_HOST}"
  PRETTY_LISTENER_LOCAL_AUTH_HOST="auth.${PRETTY_LISTENER_LOCAL_HOST}"
  PRETTY_LISTENER_LOCAL_OBJECTS_HOST="objects.${PRETTY_LISTENER_LOCAL_HOST}"
  PRETTY_LISTENER_LOCAL_MINIO_HOST="minio.${PRETTY_LISTENER_LOCAL_HOST}"
  export PRETTY_LISTENER_LOCAL_IP PRETTY_LISTENER_LOCAL_HOST
  export PRETTY_LISTENER_LOCAL_ADMIN_HOST PRETTY_LISTENER_LOCAL_AUTH_HOST
  export PRETTY_LISTENER_LOCAL_OBJECTS_HOST PRETTY_LISTENER_LOCAL_MINIO_HOST
}
