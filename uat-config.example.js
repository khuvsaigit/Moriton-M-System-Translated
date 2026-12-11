/* Copy to uat-config.js in the UAT frontend artifact and fill with the
 * Moriton-approved Cognito User Pool app-client values. These are public IDs;
 * never put a client secret or AWS credentials in frontend configuration. */
window.MORITON_UAT_CONFIG = {
  // Example issuer: https://cognito-idp.ap-southeast-2.amazonaws.com/ap-southeast-2_EXAMPLE
  issuer: 'https://cognito-idp.ap-southeast-2.amazonaws.com/REPLACE_WITH_USER_POOL_ID',
  // Use the Cognito hosted UI domain, e.g. https://example.auth.ap-southeast-2.amazoncognito.com
  domain: 'https://REPLACE_WITH_COGNITO_DOMAIN',
  clientId: 'REPLACE_WITH_PUBLIC_APP_CLIENT_ID',
  redirectUri: 'https://REPLACE_WITH_APPROVED_UAT_HOST/',
  scopes: ['openid', 'email'],
};
