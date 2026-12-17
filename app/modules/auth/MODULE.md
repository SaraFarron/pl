Requires: none
Users with sign up, sign in, sign out, and account pages (HTML and htmx), plus a JSON API under /api/auth.
API access tokens are short-lived JWTs. Refresh tokens are opaque, stored only as SHA-256 hashes, rotated on use, and revoked on sign out. Replaying a used token revokes all of the user's tokens.
Browser sessions are an httpOnly `session` JWT cookie. Sign out only clears it, because a cookie cannot be revoked on the server.
OAuth with GitHub and Google is enabled per provider when its client id and secret are set. A verified email links to an existing account or creates one. Unverified emails are refused.
Follow-ups not built: email verification, password reset, admin roles, rate limiting, 2FA, other providers.
