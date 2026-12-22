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
  const cognitoRegion = new URL(config.issuer).hostname.split('.')[1];
  if (!cognitoRegion) throw new Error('Could not determine the configured Cognito region.');
  const identityEndpoint = `https://cognito-idp.${cognitoRegion}.amazonaws.com/`;
  const redirect = new URL(config.redirectUri, location.href);
  if (redirect.origin !== location.origin || redirect.pathname !== location.pathname) {
    throw new Error('Cognito redirect URI must point to this same UAT frontend page.');
  }
  let accessToken = '';
  let expiresAt = 0;
  let grantedScopes = new Set();
  let refreshToken = '';
  const persistedSessionKey = 'moriton.uat.session';

  function saveSession() {
    if (!refreshToken) return;
    try { sessionStorage.setItem(persistedSessionKey, JSON.stringify({
      refresh_token: refreshToken, scopes: [...grantedScopes],
    })); } catch { /* session restoration is optional when browser storage is unavailable */ }
  }
  function clearPersistedSession() {
    accessToken = ''; expiresAt = 0; grantedScopes = new Set(); refreshToken = '';
    try { sessionStorage.removeItem(persistedSessionKey); } catch { /* storage may be unavailable */ }
  }
  function acceptTokenResponse(result, fallbackScopes = []) {
    if (!result?.access_token) throw new Error('Cognito did not issue an access token. Please sign in again.');
    accessToken = result.access_token;
    expiresAt = Date.now() + (Number(result.expires_in || 3600) * 1000);
    grantedScopes = new Set(String(result.scope || fallbackScopes.join(' ')).split(/\s+/).filter(Boolean));
    if (result.refresh_token) refreshToken = result.refresh_token;
    saveSession();
  }
  async function refreshAccessToken() {
    if (!refreshToken) return false;
    const response = await fetch(new URL('/oauth2/token', authDomain), { method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ grant_type: 'refresh_token', client_id: config.clientId,
        refresh_token: refreshToken }),
      credentials: 'omit', cache: 'no-store', redirect: 'error' });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.access_token) {
      clearPersistedSession();
      return false;
    }
    const previousScopes = [...grantedScopes];
    acceptTokenResponse(result, previousScopes.length ? previousScopes : (config.scopes || ['openid', 'email']));
    return true;
  }
  async function restoreSession() {
    let stored;
    try { stored = JSON.parse(sessionStorage.getItem(persistedSessionKey) || 'null'); }
    catch { clearPersistedSession(); return false; }
    if (!stored?.refresh_token) return false;
    refreshToken = stored.refresh_token;
    grantedScopes = new Set(Array.isArray(stored.scopes) ? stored.scopes : (config.scopes || ['openid', 'email']));
    return refreshAccessToken();
  }

  async function signIn() {
    const verifier = randomVerifier();
    const state = randomVerifier();
    sessionStorage.setItem('moriton.uat.pkce', JSON.stringify({ verifier, state }));
    const challenge = await sha256(verifier);
    const url = new URL('/oauth2/authorize', authDomain);
    url.search = new URLSearchParams({ response_type: 'code', client_id: config.clientId,
      redirect_uri: config.redirectUri,
      scope: [...new Set(config.scopes || ['openid', 'email'])].join(' '),
      code_challenge_method: 'S256', code_challenge: challenge, state }).toString();
    location.assign(url);
  }

  async function finishRedirect() {
    const params = new URLSearchParams(location.search);
    if (params.has('error')) {
      const message = params.get('error_description') || params.get('error');
      history.replaceState({}, document.title, location.pathname + location.hash);
      throw new Error(message);
    }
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
    acceptTokenResponse(result, config.scopes || ['openid', 'email']);
    history.replaceState({}, document.title, location.pathname + location.hash);
    return true;
  }

  async function getAccessToken() {
    if ((!accessToken || Date.now() >= expiresAt - 30000) && !(await refreshAccessToken()))
      throw new Error('Your UAT sign-in has expired. Sign in again.');
    return accessToken;
  }
  function requireUserProfileScope() {
    if (!grantedScopes.has('aws.cognito.signin.user.admin')) {
      throw new Error('Profile editing and password changes require the Cognito app client to allow aws.cognito.signin.user.admin. Ask the AWS administrator to enable it, then sign in again.');
    }
  }
  async function identityCall(operation, payload) {
    const response = await fetch(identityEndpoint, {
      method: 'POST', headers: { 'Content-Type': 'application/x-amz-json-1.1',
        'X-Amz-Target': `AWSCognitoIdentityProviderService.${operation}` },
      body: JSON.stringify(payload), credentials: 'omit', cache: 'no-store', redirect: 'error',
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.message || 'The identity provider could not complete this request.');
    return result;
  }
  async function getProfile() { requireUserProfileScope(); return identityCall('GetUser', { AccessToken: await getAccessToken() }); }
  async function updateProfile(attributes) {
    requireUserProfileScope();
    const UserAttributes = Object.entries(attributes).map(([Name, Value]) => ({ Name, Value }));
    return identityCall('UpdateUserAttributes', { AccessToken: await getAccessToken(), UserAttributes });
  }
  async function verifyPhone(code) {
    requireUserProfileScope();
    return identityCall('VerifyUserAttribute', { AccessToken: await getAccessToken(), AttributeName: 'phone_number', Code: code });
  }
  async function changePassword(previousPassword, proposedPassword) {
    requireUserProfileScope();
    return identityCall('ChangePassword', { AccessToken: await getAccessToken(), PreviousPassword: previousPassword, ProposedPassword: proposedPassword });
  }
  async function forgotPassword(username) {
    return identityCall('ForgotPassword', { ClientId: config.clientId, Username: username });
  }
  async function confirmForgotPassword(username, code, password) {
    return identityCall('ConfirmForgotPassword', { ClientId: config.clientId, Username: username, ConfirmationCode: code, Password: password });
  }
  function signOut() {
    clearPersistedSession();
    const url = new URL('/logout', authDomain);
    url.search = new URLSearchParams({ client_id: config.clientId, logout_uri: config.redirectUri }).toString();
    location.assign(url);
  }

  window.moritonUatAuth = { getAccessToken, signOut, getProfile, updateProfile, verifyPhone, changePassword, forgotPassword, confirmForgotPassword };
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
    const forgot = document.createElement('a'); forgot.href = '#forgot-password'; forgot.className = 'forgot-password-link'; forgot.textContent = 'Forgot password?';
    const forgotPanel = document.createElement('div'); forgotPanel.id = 'forgot-password'; forgotPanel.className = 'uat-forgot-panel'; forgotPanel.hidden = true;
    forgotPanel.innerHTML = '<label>Username or email<input class="inp" name="username" autocomplete="username"></label><button type="button" class="btn" data-forgot-send>Send reset code</button><label>Code<input class="inp" name="code" autocomplete="one-time-code"></label><label>New password<input class="inp" name="password" type="password" autocomplete="new-password"></label><button type="button" class="btn btn-p" data-forgot-confirm>Set new password</button><div class="p1-api-status" role="status"></div>';
    forgot.addEventListener('click', (event) => { event.preventDefault(); forgotPanel.hidden = !forgotPanel.hidden; });
    forgotPanel.querySelector('[data-forgot-send]').addEventListener('click', async () => {
      const username = forgotPanel.querySelector('[name="username"]').value.trim();
      const status = forgotPanel.querySelector('[role="status"]');
      if (!username) { status.textContent = 'Enter the username or email for your account.'; return; }
      try { await forgotPassword(username); status.textContent = 'If the account is eligible, a reset code has been sent.'; }
      catch { status.textContent = 'If the account is eligible, a reset code has been sent. Check the username and try again if no code arrives.'; }
    });
    forgotPanel.querySelector('[data-forgot-confirm]').addEventListener('click', async () => {
      const username = forgotPanel.querySelector('[name="username"]').value.trim();
      const code = forgotPanel.querySelector('[name="code"]').value.trim();
      const password = forgotPanel.querySelector('[name="password"]').value;
      const status = forgotPanel.querySelector('[role="status"]');
      try { await confirmForgotPassword(username, code, password); status.textContent = 'Password reset complete. Sign in with the new password.'; }
      catch (cause) { status.textContent = cause.message || 'Could not reset the password. Check the code and password requirements.'; }
    });
    form.append(notice, button, forgot, forgotPanel, error);
    const uatStyles = document.createElement('style');
    uatStyles.textContent = [
      '.p1-api-connection{display:none!important}',
      '#page-dashboard>:not(#branch){display:none!important}',
      '#page-waiting>:not(#api-waiting-area){display:none!important}',
      '#page-waiting #legacy-waiting-view{display:none!important}',
      '#page-exam>.exam-wrap{display:none!important}',
      '#page-planned>:not(#appointments){display:none!important}',
      '#page-history>:not(#audit){display:none!important}',
      '#page-pharmacy #legacy-pharmacy-view{display:none!important}',
      '#page-leads .p1-api-connection{display:none!important}',
    ].join('');
    document.head.append(uatStyles);
    const activateUatSession = () => {
      document.getElementById('login').classList.add('hide');
      document.getElementById('app').style.display = 'flex';
      document.body.classList.add('p1-active');
      document.getElementById('p1-connect-card').hidden = true;
      document.getElementById('page-leads').prepend(document.getElementById('p1-status'));
      document.getElementById('p1-api-base').value = '';
      document.getElementById('p1-identity').textContent = 'Authenticated with Moriton UAT identity provider.';
      document.getElementById('p1-api-state').textContent = 'Connecting securely…';
      window.dispatchEvent(new Event('moriton-uat-authenticated'));
    };
    try {
      const signedInFromRedirect = await finishRedirect();
      const restored = signedInFromRedirect || await restoreSession();
      if (restored) {
        activateUatSession();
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
