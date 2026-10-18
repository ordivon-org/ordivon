# X Reality consumer network profile

This consumer owns transport authority only for `https://api.x.com:443`. It exposes `127.0.0.1:19681` as an HTTP proxy and lowers admitted traffic through the single Network v2 shared provider carrier at `10.252.246.2:19680`. Unknown destinations are rejected and there is no direct fallback.

Authentication is a separate authority. This Network consumer does not read, materialize, forward, inspect, fingerprint, or expose Bearer/OAuth credential bytes and does not claim a user-context principal. An unauthenticated `GET /2/users/me` returning HTTP 401 is the bounded transport consequence used for readiness; it is not an authentication attempt or principal proof.

Browser-authenticated X viewing is a separate browser/user-session authority. A persistent Windows Real Chrome profile may carry an authenticated X UI session without any API credential being materialized here. Therefore `credentialMaterialized=false` and `userContextProven=false` describe only this Network/API consumer and must not be used to infer absence of a browser session. Verify browser-authenticated status by live domain readback through the Real Chrome user-session provider. Never extract, copy, or repurpose Chrome `auth_token`, `ct0`, or other browser-session cookies as credentials for this Network consumer.

Historical continuity remains `task:ordivon-x-reality-source-connector-20260904`. The prior network blocker is satisfied only when this exact bounded route is live; app-only Bearer binding and user-context OAuth remain separate owner work.
