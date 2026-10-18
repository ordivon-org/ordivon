# Discord Network consumer

This consumer owns bounded transport authority for Discord user-read acquisition. It does not own
Discord credentials, provider semantics, historical archive truth, Agent retrieval semantics, or the
shared VPN identity.

The host listener is 127.0.0.1:19981 (HTTP CONNECT proxy). Admitted HTTPS destinations are
discord.com, gateway.discord.gg, cdn.discordapp.com, and media.discordapp.net. The sole outbound is
the Network v2 semantic provider-egress stable proxy at 10.252.246.2:19680; unknown destinations are
rejected and directFallback is false.

The consumer does not own or materialize a WireGuard identity. In particular, it does not require
Windows Surfshark, Windows WireGuard, OpenVPN, or a second provider session. Windows applications
that need this authority may consume a separately qualified localhost projection; the Discord
Provider itself runs in WSL and binds directly to this scoped proxy.

Authentication remains a Workstation/credential authority concern. Network readiness never reads,
prints, copies, or validates Discord credential bytes.
