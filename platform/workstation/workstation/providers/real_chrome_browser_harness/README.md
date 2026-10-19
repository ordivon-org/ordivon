# Real Chrome Browser Harness carrier

This Workstation provider owns one persistent Windows Browser Harness daemon for the already-running Real Chrome user-session carrier. Windows Task Scheduler owns the daemon process lifetime outside a finite Windows Runtime Job; Runtime may install/start/observe/stop the provider, but it does not become the long-lived daemon owner.

The provider runs Browser Harness in **local Chrome** mode under the logged-in interactive user. `BU_CDP_WS` and `BU_CDP_URL` stay unset so Browser Harness preserves Chrome's per-connection approval handshake. The exact Browser Harness Python comes from the existing Workstation Jev/Browser Harness materialization and is bound into the scheduled task action.

Chrome itself remains owned by `RealChromeUserSessionProvider`; this provider never launches or takes over Chrome. Chrome's per-connection **Allow remote debugging?** UI remains a human/browser permission gate. A pending approved connection is never silently replaced by an automatic retry.

This is a physical carrier only. It does not grant `BrowserControlAuthority` or `ProviderEffectAuthority`; Browser Router and BrowserControlPort keep their existing authority and qualification boundaries. The provider does not export cookies, saved credentials, the DevTools WebSocket capability, or unrelated page contents.
