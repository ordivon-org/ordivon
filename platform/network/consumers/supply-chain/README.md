# Supply-Chain consumer network profile

The HTTP proxy at `127.0.0.1:19581` uses the shared Gluetun carrier at `10.252.246.2:19680`; there is no direct outbound in its [sing-box configuration](config/egress.json). The registry/CDN entries in [authority.json](config/authority.json) describe intended OCI uses, not a transport allowlist.

`consumer:supply-chain:ready` probes Docker Hub, Google and Elastic endpoints plus an unrelated public HTTPS origin. It reports `unknownDestination=ORIGIN_PROVED` for that sample and `directFallback=NOT_EVALUATED`. The [carrier witness](../../acceptance/egress/live-carrier-witness.py) checks the installed configuration and observes traffic at the shared carrier. Forwarding is not proof of successful origin TLS, credential access, or an image pull.

`consumer:supply-chain:verify` also checks the Docker proxy binding. The separate `consumer:supply-chain:docker-rebind` recovery task restarts Docker and exercises the pinned OPA image pull; routine verification does neither.
