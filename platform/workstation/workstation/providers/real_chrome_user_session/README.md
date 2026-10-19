# Real Chrome user-session provider

This provider binds a persistent Windows Google Chrome carrier to the logged-in interactive
user through Windows Task Scheduler. Windows Runtime may invoke the provider, but the scheduled
task owns the browser process lifetime after the finite Runtime Job ends.

The provider does not grant BrowserControlAuthority or ProviderEffectAuthority. Chrome remote
debugging consent remains an explicit human gate. The default browser network binding is the
dedicated Network v2 Windows Real Chrome proxy at http://127.0.0.1:19781.
Chrome's implicit loopback bypass is disabled so localhost requests reach Network's
private-address rejection boundary, and non-proxied WebRTC UDP is disabled. The task also
binds the Default profile explicitly and allows only the localhost DevTools websocket origin
used by the first-party observer; this does not satisfy Chrome's separate per-client human
remote-debugging consent gate. The source/Task action is not proof of live browser egress or
a global OS firewall.

The persistent user-data profile may contain site-specific authenticated state owned by the
interactive user. This provider does not export cookies or transform a browser session into API
credentials. Site-specific authenticated status requires live domain readback and does not grant
API authority, ProviderEffectAuthority, or permission to transplant browser credentials into a
different carrier.

The materializer only copies exact source bytes to a content-addressed ProgramData path. It does
not register, start, stop, or remove a scheduled task.
