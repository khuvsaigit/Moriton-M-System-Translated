/* Shared UAT authentication: Cognito Authorization Code + PKCE, no client secret.
 * Provide window.MORITON_UAT_CONFIG in uat-config.js at deployment time. */
const config = window.MORITON_UAT_CONFIG;
const isUatMode = window.MORITON_UAT_MODE;
const isConfigured = config && ['issuer', 'domain', 'clientId', 'redirectUri'].every((key) => typeof config[key] === 'string' && config[key] && !config[key].includes('REPLACE_WITH'));

function base64url(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function randomVerifier() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return base64url(bytes);
}
async function sha256(value) {
  return base64url(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value)));
}
function validIssuer(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash || url.pathname.endsWith('/')) {
    throw new Error('UAT Cognito issuer must be an HTTPS issuer URL without a trailing slash.');
  }
  return url.origin + url.pathname;
}

if (isUatMode && !isConfigured) {
  document.addEventListener('DOMContentLoaded', () => {
    const form = document.querySelector('#login .login-form');
    if (!form) return;
    form.replaceChildren();
    const notice = document.createElement('p');
    notice.className = 'p1-api-status error';
    notice.textContent = 'UAT sign-in is not configured. Ask the deployment owner to add the approved Cognito settings; local sign-in is disabled here.';
    form.append(notice);
  });
}

if (isUatMode && isConfigured) {
  const issuer = validIssuer(config.issuer);
  const domainUrl = new URL(config.domain || issuer);
  if (domainUrl.protocol !== 'https:' || domainUrl.username || domainUrl.password || domainUrl.pathname !== '/' || domainUrl.search || domainUrl.hash) {
    throw new Error('Cognito hosted UI domain must be an HTTPS origin.');
  }
  const authDomain = domainUrl.origin;
  const redirect = new URL(config.redirectUri, location.href);
  if (redirect.origin !== location.origin || redirect.pathname !== location.pathname) {
    throw new Error('Cognito redirect URI must point to this same UAT frontend page.');
  }
  let accessToken = '';
  let expiresAt = 0;

  async function signIn() {
    const verifier = randomVerifier();
    const state = randomVerifier();
    sessionStorage.setItem('moriton.uat.pkce', JSON.stringify({ verifier, state }));
    const challenge = await sha256(verifier);
    const url = new URL('/oauth2/authorize', authDomain);
    url.search = new URLSearchParams({ response_type: 'code', client_id: config.clientId,
      redirect_uri: config.redirectUri, scope: (config.scopes || ['openid', 'email']).join(' '),
      code_challenge_method: 'S256', code_challenge: challenge, state }).toString();
    location.assign(url);
  }

  async function finishRedirect() {
    const params = new URLSearchParams(location.search);
    if (params.has('error')) throw new Error(params.get('error_description') || params.get('error'));
    const code = params.get('code');
    if (!code) return false;
    const stored = JSON.parse(sessionStorage.getItem('moriton.uat.pkce') || 'null');
    sessionStorage.removeItem('moriton.uat.pkce');
    if (!stored || !stored.verifier || params.get('state') !== stored.state) throw new Error('Cognito sign-in state validation failed. Please sign in again.');
    const response = await fetch(new URL('/oauth2/token', authDomain), { method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ grant_type: 'authorization_code', client_id: config.clientId,
        code, redirect_uri: config.redirectUri, code_verifier: stored.verifier }),
      credentials: 'omit', cache: 'no-store', redirect: 'error' });
    const result = await response.json();
    if (!response.ok || !result.access_token) throw new Error('Cognito did not issue an access token. Check the app client callback URL, scopes, and PKCE settings.');
    accessToken = result.access_token;
    expiresAt = Date.now() + (Number(result.expires_in || 3600) * 1000);
    history.replaceState({}, document.title, location.pathname + location.hash);
    return true;
  }

  async function getAccessToken() {
    if (!accessToken || Date.now() >= expiresAt - 30000) throw new Error('Your UAT sign-in has expired. Sign in again.');
    return accessToken;
  }
  function signOut() {
    accessToken = ''; expiresAt = 0;
    const url = new URL('/logout', authDomain);
    url.search = new URLSearchParams({ client_id: config.clientId, logout_uri: config.redirectUri }).toString();
    location.assign(url);
  }

  window.moritonUatAuth = { getAccessToken, signOut };
  document.addEventListener('DOMContentLoaded', async () => {
    const form = document.querySelector('#login .login-form');
    if (!form) return;
    form.replaceChildren();
    const notice = document.createElement('p');
    notice.className = 'p1-api-note';
    notice.textContent = 'Sign in with your approved Moriton UAT account. Local demo credentials are disabled in this build.';
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'btn btn-p'; button.style.width = '100%';
    button.textContent = 'Sign in to Moriton UAT'; button.addEventListener('click', () => signIn().catch(showError));
    const error = document.createElement('div'); error.id = 'uat-auth-error'; error.className = 'p1-api-status error';
    form.append(notice, button, error);
    const uatStyles = document.createElement('style');
    uatStyles.textContent = '#sb [data-page]:not([data-page="leads"]),#drawer [data-page]:not([data-page="leads"]){display:none!important}.main>.page:not(#page-leads){display:none!important}.p1-api-connection{display:none!important}';
    document.head.append(uatStyles);
    try {
      if (await finishRedirect()) {
        document.getElementById('login').classList.add('hide');
        document.getElementById('app').style.display = 'flex';
        document.body.classList.add('p1-active');
        document.getElementById('p1-connect-card').hidden = true;
        document.getElementById('page-leads').prepend(document.getElementById('p1-status'));
        document.getElementById('p1-api-base').value = '';
        document.getElementById('p1-identity').textContent = 'Authenticated with Moriton UAT identity provider.';
        document.getElementById('p1-api-state').textContent = 'Connecting securely…';
        window.dispatchEvent(new Event('moriton-uat-authenticated'));
      } else {
        // Remove any persisted legacy login from this browser before the UAT shell is shown.
        try { localStorage.removeItem('mt_user'); } catch { /* storage may be disabled */ }
      }
    } catch (cause) { showError(cause); }
  });
  function showError(error) {
    const node = document.getElementById('uat-auth-error');
    if (node) node.textContent = error.message || 'UAT sign-in failed.';
  }
}
