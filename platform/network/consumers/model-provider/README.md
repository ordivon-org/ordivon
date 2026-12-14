# Model Provider egress

The loopback proxy on 19881 uses the shared carrier. Its six model API samples are not network allowlist rules. The [readiness check](ready.sh) also probes an independent public HTTPS origin. An anonymous HTTP challenge after a successful CONNECT can show transport; it cannot prove authenticated model access.

From the Network directory, `DESTDIR="$pkgdir" task consumer:model-provider:materialize` stages the five source files into an existing absolute non-live package directory. It does not install into the running system or start units. After deployment by the operator, `task consumer:model-provider:verify` compares installed files and runs the transport check.
