# Discord egress

Discord's loopback proxy on 19981 uses the shared carrier; named Discord endpoints are readiness samples, not a transport allowlist. The [readiness check](ready.sh) requires Gateway discovery, WebSocket Hello and an independent public HTTPS origin. It neither logs in a user nor sends a Discord message.

From the Network directory, `DESTDIR="$pkgdir" task consumer:discord:materialize` stages the five source files into an existing absolute non-live package directory. It does not install into the running system or start units. After deployment by the operator, `task consumer:discord:verify` compares installed files and runs the transport check.
