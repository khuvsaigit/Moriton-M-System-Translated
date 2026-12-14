# Shared UAT frontend authentication

The shared UAT shell has a Cognito Authorization Code + PKCE path. The page is
in UAT mode by default and fails closed if `uat-config.js` is absent or contains
placeholders. It does not load `firebase.js`, the local dashboard demo, or the
PWA service worker. The local username/password form is replaced by the Moriton
UAT sign-in button. The UAT view is limited to the API-backed Lead Management /
Call Intake screen. Local preview requires an explicit `?localDemo=1` query.

## Configure the UAT static artifact

1. Obtain the approved Cognito User Pool ID, hosted UI domain, public app-client
   ID, callback URL, and sign-out URL. Configure an app client with **no client
   secret**, authorization-code grant, and PKCE (`S256`). Allow only the exact
   HTTPS UAT callback and sign-out URLs. Add the approved `openid` and `email`
   scopes.
2. Copy `uat-config.example.js` to `uat-config.js` in the frontend artifact and
   replace the placeholders. Set the issuer to
   `https://cognito-idp.ap-southeast-2.amazonaws.com/<pool-id>`, the hosted UI
   `domain` to its HTTPS origin, and `redirectUri` to the exact hosted UAT URL.
   `uat-config.js` is ignored by Git because it is deployment-specific. It must
   contain public Cognito identifiers only, never a client secret or AWS key.
3. Publish the static frontend files to the approved UAT web origin. Configure
   that origin's `/api/*` routing to the approved HTTPS API endpoint, preserving
   the Authorization header and returning API responses without browser
   cookies. The frontend intentionally calls relative `/api/v1/...` paths.
4. Invalidate the static site's cached `index.html`, `uat-config.js`,
   `uat-auth.mjs`, `p1-ui.mjs`, and `app.js` after a release. Verify that the
   deployed page has a Cognito sign-in button and that the browser never requests
   `firebase.js` or `dashboard-backend-demo.js`.

## Required backend and hosting work

This frontend change does not implement Cognito token verification in the
Clinical API. Before shared UAT can operate, the API must validate the Cognito
access-token signature, issuer, expiry and intended app client, map the identity
to an approved Moriton actor, and enforce branch-scoped permissions on every
request. `GET /api/v1/session` must return that server-resolved actor, branch and
permission set. It must not accept the local prototype session in UAT.

The current ECS service screenshot showed no load balancer or DNS name. A static
website cannot securely proxy `/api` to that service until the approved HTTPS
API origin and routing layer exist. Do not point the browser at a task public IP
or make the database public. Cognito pool/client values and the UAT site/API
origins must be provided and approved before deployment.

## Local development

Do not create `uat-config.js` locally when you intend to use the existing local
mock-session workflow. Without that file, the current Firebase/local-demo
behavior remains available for development. Never deploy that fallback build to
the shared UAT hostname.
