# Local accounts

Use HTTPS and serve the dashboard and API on the same origin. In Compose,
mount the account file read-only in dri-agent and set DRI_USERS_FILE to its
container path. Leave the separate scraper key enabled. The dashboard proxy's
shared header cannot authenticate a person when accounts are configured.

Generate a user entry without putting a password in shell history.

```sh
umask 077
python -m dri.api.access alex operator > accounts.json
```

To add another user, merge the generated JSON objects under distinct names.
Roles are viewer (read only), operator and admin (can also acknowledge alerts,
run AI analysis and decide or roll back actions). Admin includes access to
administrative routes as they are introduced. For an automation identity,
generate a random token with at least 32 bytes of entropy, store the token
in a secret manager, and use the same command with --token to store only its
digest. Send it as a Bearer token. Never commit the account file.

Restart to reload accounts or revoke all sessions. Sessions expire after
eight hours or logout. Five failed attempts from a peer in one minute pause
logins for that peer. A reverse proxy sharing one source address shares that
limit. Health and session status remain public.

## Team notifications

Set DRI_NOTIFICATION_ROUTES to a JSON array. For example, use the following
routes for database alerts and proposed restarts.

```json
[
  {"provider":"slack","url_env":"DB_SLACK","container":"db-*","severity":"critical","cooldown":300},
  {"provider":"teams","url_env":"OPS_TEAMS","severity":"restart"}
]
```

Supply the HTTPS URLs through the named environment variables. Use a Slack
incoming webhook or a Teams workflow accepting Adaptive Cards. The severity
filter matches the alert type, including action types. Container and severity
filters accept shell wildcards. Cooldowns are in seconds and apply separately
to alerts and approval requests. Payloads omit raw logs and alert evidence.
