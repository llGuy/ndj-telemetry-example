# Incandor Telemetry — Integration

The SDK collects behavioral signal from your users' browsers. Your backend acts as a stateless reverse proxy between the browser and Incandor.

The integration gives you:

- The browser only ever issues requests to your own domain — no third-party origin in your page source.
- Your publishable key is never visible to the page.
- The browser never receives a real Incandor session token — only an opaque handle wrapped under a key you control.
- You attach authoritative user labels at session-start time, in one round trip.

The proxy is **stateless**: one master key in your environment plus your Incandor credentials. Restart-safe by construction.

---

## Your platform credentials

```
publishable_key:  pk_xxx
secret_key:       sk_xxx
```

Treat the secret key like any other server-side credential. Never put it in client code, page source, or anywhere a browser can reach.

You will also need to generate a **handle key** of your own — 32 random bytes, used to encrypt and decrypt the session handles handed to the browser. AES-256-GCM is the recommended cipher. Generate it once, store it in your secrets manager / env, never rotate without accepting that all in-flight sessions become invalid.

---

## Frontend

A single script tag is all you put on the page:

```html
<script src="https://your.site/ndj.js"></script>
```

That's the entire frontend surface. The SDK auto-starts a session on page load, captures behavioral events (mouse moves, clicks, keystrokes, touches, scroll, viewport changes, etc.), batches them, and posts them to your backend roughly every 500 ms. It also flushes outstanding events when the user closes the tab.

You do **not** call any APIs from page JavaScript. All of `/ndj/session_start`, `/ndj/chunk`, and `/ndj/session_end` are issued automatically by the SDK against your backend. The integration work below is entirely on your backend — implementing the four routes that proxy that traffic upstream to Incandor.

The SDK exposes two optional hooks if you want them (though you will likely not use them):

| | |
|---|---|
| `NDJ.setAttrs({...})` | Attach key/value labels to the current session from page JS. Sent by the browser, so not authoritative — for trust-anchored labels (user IDs, plans, fraud verdicts), use the `X-NDJ-Attrs` header at session start or `/ndj/server_attrs` server-to-server. |
| `NDJ.requestMotion()` | Opt-in for accelerometer/gyroscope on iOS. Must be called from a user gesture (button tap). |

---

## Architecture

```
  Browser                  Your backend                Incandor
  (your.site)              (your.site)                 (api.incandor.com)

  GET  /ndj.js     ─────▶  pipe from upstream  ─────▶  GET /ndj.js
                                                ◀─────
                   ◀─────

  POST /ndj/session_start
        body: fingerprint
                   ─────▶  inject pk + attrs
                           as headers          ─────▶  POST /ndj/session_start
                                                       (mints session)
                                                ◀───── {token: <ndj_token>}
                           wrap ndj_token →
                           opaque handle
                   ◀───── {token: <handle>}

  POST /ndj/chunk
   Authorization:
     Bearer <handle>
   body: events    ─────▶  decrypt handle →
                           real ndj_token      ─────▶  POST /ndj/chunk
                                                       Authorization:
                                                         Bearer <ndj_token>
                                                       body: events (verbatim)
                                                ◀─────
                   ◀─────

  POST /ndj/session_end
        (same handle/decrypt pattern as /chunk)
```

---

## Backend routes (called by the SDK)

The SDK issues these requests against **your** domain. Implement all four.

### `GET /ndj.js`

Returns the SDK JavaScript. The simplest implementation proxies the file from `https://api.incandor.com/ndj.js`. The slightly faster implementation downloads the file once at deploy time and serves it as a static asset from your CDN. Either is fine.

### `POST /ndj/session_start`

The SDK posts a binary fingerprint payload (screen dimensions, user agent, WebGL strings, etc.). Your job:

1. Read your authenticated user from the request (cookie, header, whatever you already use).
2. Forward the request to `POST https://api.incandor.com/ndj/session_start` with two added headers:
   - `X-NDJ-Site-Key: <your publishable key>`
   - `X-NDJ-Attrs: <a JSON object of labels>` *(optional but recommended — see "Labeling" below)*
3. The body is passed through verbatim. Do not parse, modify, or decode it.
4. Incandor responds with `{"token": "<ndj_token>"}`. Wrap that token using AES-256-GCM with your handle key:
   - Generate a 12-byte random nonce.
   - Encrypt the token bytes with the nonce, no associated data.
   - Concatenate `nonce || ciphertext || auth_tag`.
   - Base64url-encode the result. This is the **handle**.
5. Return `{"token": "<handle>"}` to the browser.

### `POST /ndj/chunk`

The SDK posts batched event data every ~500 ms. Your job:

1. Read the handle from the `Authorization: Bearer <handle>` header.
2. Base64url-decode it. The first 12 bytes are the nonce, the last 16 bytes are the auth tag, the middle is ciphertext.
3. Decrypt with your handle key to recover the original ndj_token.
4. Forward the request to `POST https://api.incandor.com/ndj/chunk` with `Authorization: Bearer <ndj_token>` and the body passed through verbatim.
5. Return Incandor's response to the browser.

If decryption fails (forged or stale handle), respond `401`.

### `POST /ndj/session_end`

Same as `/ndj/chunk`, but the body is empty. Sent by the SDK when the user closes the tab or navigates away.

---

## Backend → Incandor

The Incandor endpoints your backend talks to:

| Endpoint | Required headers | Body |
|---|---|---|
| `POST /ndj/session_start` | `X-NDJ-Site-Key`, optional `X-NDJ-Attrs` | binary fingerprint (passed through from browser) |
| `POST /ndj/chunk` | `Authorization: Bearer <ndj_token>` | binary events (passed through from browser) |
| `POST /ndj/session_end` | `Authorization: Bearer <ndj_token>` | empty |
| `POST /ndj/server_attrs` | none — JSON body carries `secret_key` | JSON: `{"secret_key": "...", "token": "<ndj_token>", "attrs": {...}}` |

`/ndj/server_attrs` is the only endpoint that uses your secret key directly. Use it for authoritative labels and any updates that happen after `/ndj/session_start` has already returned.

---

## Labeling sessions

You have three places to attach labels to a session:

1. **At `/ndj/session_start`** via the `X-NDJ-Attrs` header — recommended for known-at-start facts (user ID, plan, page name). Atomic with session creation, no second round trip.
2. **On any `/ndj/chunk`** — your backend already has both the auth cookie and the decrypted ndj_token in scope. If you want, call `/ndj/server_attrs` from there when a chunk arrives and the user's state has changed.
3. **Out-of-band via `/ndj/server_attrs`** — for verdicts assigned after the fact (e.g. a fraud review marks a session days later). This requires you to remember which ndj_token corresponds to which of your sessions, which means storing state somewhere of your own.

For the third pattern, the recommended approach is to store the **handle** (the opaque base64url string the browser carried) alongside your own session ID. The handle is meaningless to anyone without your handle key, so it's safe to keep in the same database as your other session metadata. To label later, decrypt the handle to recover the ndj_token and call `/ndj/server_attrs`.

---

## Integration checklist

1. [ ] Provision a 32-byte handle key. Store in your secrets manager. Never check it in.
2. [ ] Add the publishable and secret keys above to your environment.
3. [ ] Implement the four routes (`GET /ndj.js`, `POST /ndj/session_start`, `POST /ndj/chunk`, `POST /ndj/session_end`) on your domain.
4. [ ] Verify `GET /ndj.js` on your domain returns the SDK and the correct `Content-Type: application/javascript`.
5. [ ] Add `<script src="/ndj.js"></script>` to your page.
6. [ ] Open the page in a browser and confirm in DevTools → Network that:
   - All ndj-related requests go to your domain only.
   - `/ndj/session_start` returns `200` with a base64url-looking `token`.
   - `/ndj/chunk` requests fire every ~500 ms with `Authorization: Bearer <handle>`.
7. [ ] Confirm with Incandor that sessions are landing under your platform.

---

## What this integration does **not** do for you

- **Rate limiting.** Browsers can replay against your `/ndj/chunk` endpoint until your session ages out (60 seconds of inactivity by default). Apply your normal API protections.
- **Authentication.** The integration passes through whatever auth your existing session uses. If you want to require a logged-in user before accepting telemetry, gate the routes with your existing middleware.
- **Privacy review.** You are now responsible for the data flowing through your infrastructure. Use the `/chunk` chokepoint to redact or filter if your privacy posture requires it.

---
