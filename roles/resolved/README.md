# Ansible Role:  `bodsch.systemd.resolved`

Configure systemd resolved.


## Role Variables

```yaml
systemd_resolved: {}
  # # Some examples of DNS servers which may be used for DNS= and FallbackDNS=:
  # # Cloudflare: 1.1.1.1#cloudflare-dns.com 1.0.0.1#cloudflare-dns.com 2606:4700:4700::1111#cloudflare-dns.com 2606:4700:4700::1001#cloudflare-dns.com
  # # Google:     8.8.8.8#dns.google 8.8.4.4#dns.google 2001:4860:4860::8888#dns.google 2001:4860:4860::8844#dns.google
  # # Quad9:      9.9.9.9#dns.quad9.net 149.112.112.112#dns.quad9.net 2620:fe::fe#dns.quad9.net 2620:fe::9#dns.quad9.net
  # dns: []
  # fallback_dns: []
  # #FallbackDNS=1.1.1.1#cloudflare-dns.com 9.9.9.9#dns.quad9.net 8.8.8.8#dns.google 2606:4700:4700::1111#cloudflare-dns.com 2620:fe::9#dns.quad9.net 2001:4860:4860::8888#dns.google
  # domains: []
  # dns_sec: false
  # dns_over_tls: false
  # multicast_dns: true
  # llmnr: true
  # cache: true
  # cache_from_localhost: false
  # dns_stub_listener: true
  # dns_stub_listener_extra: ""
  # read_etc_hosts: true
  # resolve_unicast_single_label: false
  # stale_retention_sec: 0

systemd_resolved_system_service: {}
  # service: systemd-resolved
  # enabled: true
  # state: started
```

### Service

`systemd_resolved_system_service` controls the `systemd-resolved` service. Keys
that are not set keep their defaults (`service: systemd-resolved`,
`enabled: true`). Without an explicit `state`, the state follows `enabled`:
`started` when enabled, `stopped` when disabled.

Disable the service on hosts that run their own resolver (unbound, dnsmasq, ...):

```yaml
systemd_resolved_system_service:
  enabled: false
```

Before stopping systemd-resolved, make sure `/etc/resolv.conf` does not point to
its stub resolver (`/run/systemd/resolve/stub-resolv.conf`): this role does not
touch `/etc/resolv.conf`, and the host loses name resolution until the own
resolver takes over. If systemd-resolved should keep running next to another
resolver, `systemd_resolved.dns_stub_listener: false` frees port 53 instead.

Do not combine a disabled service with `systemd_networkd_profiles.enable_resolved: true`
from the `networkd` role - that role starts systemd-resolved again.

Debian and Ubuntu ship `systemd-resolved` as a separate package, which this role
does not install. If the unit is not installed, only `/etc/systemd/resolved.conf`
is written and the service settings are skipped.

A changed configuration restarts the service, unless it is meant to be stopped.

## freedesktop

[systemd resolved](https://www.freedesktop.org/software/systemd/man/resolved.conf.html)

---

## Author

- Bodo Schulz
