Requires: none
Users with sign up, sign in, sign out, and account pages (HTML and htmx), plus a JSON API under /api/auth.
Sign up emails a 6-digit code, and the account cannot sign in until the code is entered. Password reset uses the same kind of code and then signs the user in.
API access tokens are short-lived JWTs. Refresh tokens are opaque, stored only as SHA-256 hashes, rotated on use, and revoked on sign out and password reset. Replaying a used token revokes all of the user's tokens.
Browser sessions are an httpOnly `session` JWT cookie. Sign out and password reset only clear or outlive it, because a cookie cannot be revoked on the server.
OAuth with GitHub and Google is enabled per provider when its client id and secret are set. A verified email links to an existing verified account or creates one.
Telegram Login is enabled when the bot token and username are set. Telegram shares no email, so each Telegram login gets its own account.
Sign in, sign up, and codes are rate limited per client IP and per email, in memory. Limits reset on restart.
Follow-ups not built: admin roles, 2FA, other providers.
