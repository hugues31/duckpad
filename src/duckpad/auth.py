"""Accounts, expiring sessions and hashed API tokens, outside project repositories."""

import base64
import hashlib
import hmac
import re
import secrets
import threading
from urllib.parse import urlsplit

from .git.identity import account_identity
from .throttle import Backoff, Throttle
from .util import Problem, from_now, now, timestamp, uid

SESSION_LIFETIME = 7 * 24 * 3600
API_TOKEN_PREFIX = "dpk_"
# What an API token opens: the whole API with its account's roles, or only the agent API.
API_TOKEN_SCOPES = ("full", "agent", "catalog")
AGENT_ONLY = "This token only works with the agent API"
CATALOG_ONLY = "This token only reads published datasets, with the catalog tools of the agent API"
# Access tokens that apps receive through OAuth (see `oauth`); they only open the agent API.
OAUTH_TOKEN_PREFIX = "dpo_"
BEARER_PREFIXES = (API_TOKEN_PREFIX, OAUTH_TOKEN_PREFIX)
# Password and setup-link attempts per client network and minute; failures per account also
# slow down (see `throttle.Backoff`).
LOGIN_ATTEMPTS = 12
LOGIN_WINDOW = 60
TOO_MANY_ATTEMPTS = "Too many login attempts. Try again in a minute."
# The associated data of device cookies sealed with the master key (see `Auth.device`).
DEVICE = "device"
SETUP_LINK_INVALID = (
    "This setup link no longer works: it was already used, the admin password was changed, or "
    "Duckpad restarted. Sign in instead. If you lost your password, run duckpad reset-password "
    "on the computer where Duckpad runs."
)


# New password hashes use scrypt with N = 2**PASSWORD_COST, r = 8 and p = 1 (OWASP guidance). A
# derivation then holds 128 MiB for a fraction of a second; the test suite lowers the cost.
PASSWORD_COST = 17
SCRYPT_BLOCK_SIZE = 8
SCRYPT_PARALLELISM = 1
# Hashes name their parameters (PHC string format), so that older ones still verify: salt and
# key in base64 without padding.
PASSWORD_HASH = re.compile(
    r"\$scrypt\$ln=([1-9][0-9]?),r=([1-9][0-9]{0,2}),p=([1-9][0-9]{0,2})\$([A-Za-z0-9+/]+)\$([A-Za-z0-9+/]+)"
)
# Bounds the memory that concurrent sign-ins take.
DERIVATIONS = threading.BoundedSemaphore(4)


def session_key(token):
    """Sessions are stored by token hash, so the database never holds a usable token."""
    return hashlib.sha256((token or "").encode()).hexdigest()


def scrypt(password, salt, cost, block_size, parallelism, length):
    n = 2**cost
    with DERIVATIONS:
        return hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=n,
            r=block_size,
            p=parallelism,
            # What OpenSSL allocates; hashlib refuses more than 32 MiB unless told.
            maxmem=128 * block_size * (n + parallelism + 2),
            dklen=length,
        )


def encoded_hash(cost, block_size, parallelism, salt, key):
    def b64(data):
        return base64.b64encode(data).decode().rstrip("=")

    return f"$scrypt$ln={cost},r={block_size},p={parallelism}${b64(salt)}${b64(key)}"


def hash_password(password):
    """A new hash of a password, with the current parameters."""
    salt = secrets.token_bytes(32)
    parameters = (PASSWORD_COST, SCRYPT_BLOCK_SIZE, SCRYPT_PARALLELISM)
    return encoded_hash(*parameters, salt, scrypt(password, salt, *parameters, 64))


def password_parameters(encoded):
    """The scrypt cost, block size, parallelism, salt and key of a stored hash."""
    match = PASSWORD_HASH.fullmatch(encoded)
    if not match:
        raise ValueError("Unsupported password hash")
    salt, key = (
        base64.b64decode(value + "=" * (-len(value) % 4), validate=True) for value in match.groups()[3:]
    )
    return (*map(int, match.groups()[:3]), salt, key)


def verify_password(password, encoded):
    cost, block_size, parallelism, salt, key = password_parameters(encoded)
    return hmac.compare_digest(scrypt(password, salt, cost, block_size, parallelism, len(key)), key)


def outdated(encoded):
    """Whether a hash was made with other parameters than new ones."""
    return password_parameters(encoded)[:3] != (PASSWORD_COST, SCRYPT_BLOCK_SIZE, SCRYPT_PARALLELISM)


def reset_password(store, username):
    """Give a local account a new generated password, from the server's command line.

    This is the way back in for an administrator who lost every password. It signs out the
    account's sessions, including those of a server that is running.
    """
    password = secrets.token_urlsafe(18)
    credentials = Auth.credentials(password)
    with store.transaction():
        user = store.find_user(username)
        if not user:
            raise Problem(f"No account is named {username}")
        if user.get("service"):
            raise Problem(f"{user['username']} is a service account; it signs in with API tokens only")
        if user.get("oidc"):
            raise Problem(f"{user['username']} signs in with single sign-on; change its password there")
        if not user["active"]:
            raise Problem(
                f"{user['username']} is deactivated. Reset an active administrator's password, "
                "then reactivate it in Instance settings → Users and permissions"
            )
        store.put("user", user["id"], {**user, **credentials, "session_version": user["session_version"] + 1})
    return user["username"], password


class Auth:
    def __init__(self, store):
        self.store = store
        self.initial_password = None
        # The first launch also prints a link that lets its reader choose the administrator's
        # password instead. The token lives in memory only, so a restart revokes it.
        self.setup_token = None
        self._initial_admin = self._initial_hash = None
        if not store.all("user"):
            self.initial_password = secrets.token_urlsafe(18)
            self.setup_token = secrets.token_urlsafe(32)
            credentials = self.credentials(self.initial_password)
            self._initial_admin, self._initial_hash = uid("user_"), credentials["password_hash"]
            store.put(
                "user",
                self._initial_admin,
                {
                    "id": self._initial_admin,
                    "username": "admin",
                    "role": "admin",
                    "active": True,
                    **credentials,
                },
            )
        self.attempts = Throttle(LOGIN_ATTEMPTS, LOGIN_WINDOW)
        self.accounts = Backoff()

    @staticmethod
    def credentials(password):
        """The stored form of a new password.

        Changing an account's password also increments its `session_version`, which signs out
        its sessions.
        """
        if not isinstance(password, str) or not 12 <= len(password) <= 1024:
            raise Problem("Use a password between 12 and 1024 characters")
        return {"password_hash": hash_password(password)}

    @staticmethod
    def public(user):
        result = {key: user[key] for key in ("id", "username", "role", "active")}
        if user.get("service"):
            result.update(auth_method="service", description=user["description"])
        elif user.get("oidc"):
            result["auth_method"] = "oidc"
        return result

    def create_user(self, username, password=None, role="member", *, service=False, description=""):
        if not isinstance(username, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", username):
            raise Problem("Use a username of 1-64 letters, numbers, dots, hyphens or underscores")
        if role not in ("admin", "member"):
            raise Problem("Unknown instance role")
        if service and (role != "member" or password is not None):
            raise Problem("Service accounts must be Members without a password")
        if not isinstance(description, str) or len(description) > 1000:
            raise Problem("Use a description of at most 1000 characters")
        credentials = {} if service else self.credentials(password)
        with self.store.transaction():
            if self.store.find_user(username):
                raise Problem("Username already exists", 409)
            user = {
                "id": uid("user_"),
                "username": username,
                "role": role,
                "active": True,
                "service": service,
                "description": description.strip(),
                **credentials,
            }
            self.store.put("user", user["id"], user)
        return self.public(user)

    def attempt(self, peer, account=None, device=None):
        """Count a password or setup-link attempt from a client, and for an account.

        Peers are client addresses; behind a reverse proxy, Uvicorn only reports them when
        FORWARDED_ALLOW_IPS trusts that proxy (see docs/INSTALLATION.md). A browser where the
        account already signed in skips the account's slowdown: others' failures cannot lock
        its owner out.
        """
        attempt = self.attempts.take(peer)
        if attempt is None:
            raise Problem(TOO_MANY_ATTEMPTS, 429)
        if account is not None and not self.known_device(device, account):
            self.accounts.attempt(account)
        return attempt

    def device(self, username):
        """The cookie value that marks a browser where an account signed in with its password.

        Sealed with the master key, so it cannot be forged and survives restarts.
        """
        return self.store.keys.seal(username.casefold(), DEVICE)

    def known_device(self, cookie, username):
        if not cookie or len(cookie) > 512:
            return False
        try:
            return self.store.keys.open(cookie, DEVICE) == username.casefold()
        except Problem:
            return False

    def succeeded(self, attempt, account=None):
        """Successful attempts count against neither limit."""
        self.attempts.refund(attempt)
        if account is not None:
            self.accounts.succeeded(account)

    def login(self, username, password, peer="local", device=None):
        """Sign in with a password; a hash made with older parameters is replaced by a new one."""
        attempt = self.attempt(peer, username, device)
        user = self.store.find_user(username)
        valid = self.password_matches(user, password)
        # Derived before the transaction, which other requests wait for, and even when the
        # password is wrong: an older hash verifies faster, which would tell its account apart.
        encoded = (user or {}).get("password_hash")
        rehashed = hash_password(password) if encoded and outdated(encoded) else None
        if not user or user.get("oidc") or user.get("service") or not user["active"] or not valid:
            raise Problem("Invalid username or password", 401)
        with self.store.transaction():
            current = self.store.get("user", user["id"])
            # The password was changed, or the account deactivated, since it was checked.
            if not current["active"] or current["session_version"] != user["session_version"]:
                raise Problem("Invalid username or password", 401)
            if rehashed and current["password_hash"] == user["password_hash"]:
                self.store.put("user", user["id"], {**current, "password_hash": rehashed})
            self.succeeded(attempt, username)
            return self.start_session(current)

    def finish_setup(self, token, password, peer="local"):
        """Let the first launch's setup link choose the administrator's password, then sign in.

        The link works once, and only while the administrator still has the generated
        initial password: changing that password by any means also revokes it.
        """
        attempt = self.attempt(peer)
        # Check the token before deriving the new hash, then again once another request
        # can no longer use it.
        self._check_setup_token(token)
        credentials = self.credentials(password)
        with self.store.transaction():
            self._check_setup_token(token)
            user = self.store.get("user", self._initial_admin)
            if not user or not user["active"] or user.get("password_hash") != self._initial_hash:
                self.setup_token = None
                raise Problem(SETUP_LINK_INVALID, 403)
            user = {**user, **credentials, "session_version": user["session_version"] + 1}
            self.store.put("user", user["id"], user)
            self.setup_token = None
            self.succeeded(attempt)
            return self.start_session(user)

    def _check_setup_token(self, token):
        expected = self.setup_token
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            raise Problem(SETUP_LINK_INVALID, 403)

    @staticmethod
    def password_matches(user, password):
        """Check a local password; accounts without passwords run a derivation that never matches."""
        encoded = (user or {}).get("password_hash") or encoded_hash(
            PASSWORD_COST, SCRYPT_BLOCK_SIZE, SCRYPT_PARALLELISM, bytes(32), bytes(64)
        )
        return verify_password(password[:1024], encoded) and len(password) <= 1024

    def confirm_password(self, identity, password, peer="local"):
        """Require an account's current password before it changes its own credentials.

        The check shares the sign-in limits, so a session or token cannot guess the password. The
        browser's device cookie does not skip them: a stolen session would carry it.
        """
        user = self.store.get("user", identity)
        if user.get("service"):
            raise Problem("Service accounts cannot use passwords")
        if user.get("oidc"):
            raise Problem("SSO accounts authenticate with their identity provider")
        attempt = self.attempt(peer, user["username"])
        if not self.password_matches(user, password):
            raise Problem("Current password is incorrect", 403)
        self.succeeded(attempt, user["username"])

    def start_session(self, user, **binding):
        """Store a session for a verified account and return its token.

        A session ends when its account's `session_version` changes: deactivation, or a new
        password. Sessions of identity provider accounts are also bound to the SSO
        configuration revision (`oidc_revision`).
        """
        if user.get("service") or user.get("auth_method") == "service":
            raise Problem("Service accounts cannot sign in interactively", 403)
        token = secrets.token_urlsafe(32)
        with self.store.transaction():
            self.store.purge_sessions(now())
            self.store.put(
                "session",
                session_key(token),
                {
                    "user": user["id"],
                    "version": user.get("session_version", 0),
                    "expires": from_now(SESSION_LIFETIME),
                    **binding,
                },
            )
        return token

    def check(self, token):
        session = self.store.get("session", session_key(token))
        user = self.store.get("user", session["user"]) if session else None
        if (
            not session
            or session["expires"] < now()
            or not user
            or not user["active"]
            or user.get("service")
            or session["version"] != user.get("session_version", 0)
        ):
            raise Problem("Authentication required", 401)
        if user.get("oidc"):
            config = self.store.get("settings", "oidc", {})
            if not config.get("enabled") or session.get("oidc_revision") != config.get("revision"):
                raise Problem("Authentication required", 401)
        return self.public(user)

    def logout(self, token):
        self.store.delete("session", session_key(token))

    @staticmethod
    def public_token(token):
        return {key: token[key] for key in ("id", "name", "scope", "created", "expires", "last_used")}

    def token_account(self, actor, identity, *, create=False):
        user = self.store.get("user", identity)
        if not user:
            raise Problem("User not found", 404)
        if user.get("service"):
            allowed = actor["role"] == "admin"
        else:
            allowed = actor["id"] == identity or (not create and actor["role"] == "admin")
        if not allowed:
            raise Problem("You cannot manage this account's API tokens", 403)
        return user

    def list_api_tokens(self, actor, identity):
        self.token_account(actor, identity)
        return [self.public_token(token) for token in self.store.api_tokens(identity)]

    def create_api_token(self, actor, identity, name, expires=None, scope="full"):
        """Create a token; `expires`, an aware datetime, ends it."""
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 128:
            raise Problem("Use a token name of 1-128 characters")
        if scope not in API_TOKEN_SCOPES:
            raise Problem("Unknown token scope")
        created = now()
        try:
            expires = timestamp(expires) if expires is not None else None
        except OverflowError:
            raise Problem("Token expiration is out of range") from None
        if expires is not None and expires <= created:
            raise Problem("Token expiration must be in the future")
        with self.store.transaction():
            user = self.token_account(actor, identity, create=True)
            if not user["active"]:
                raise Problem("Activate the account before creating API tokens", 409)
            secret = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
            token = {
                "id": uid("token_"),
                "user": identity,
                "hash": session_key(secret),
                "name": name.strip(),
                "scope": scope,
                "created": created,
                "expires": expires,
                "last_used": None,
            }
            self.store.put("api_token", token["id"], token)
        return {**self.public_token(token), "token": secret}

    def revoke_api_token(self, actor, identity, token_id):
        with self.store.transaction():
            self.token_account(actor, identity)
            token = self.store.get("api_token", token_id)
            if not token or token["user"] != identity:
                raise Problem("API token not found", 404)
            self.store.delete("api_token", token_id)

    def usable(self, user):
        """Whether a person's account may still use the apps it authorized; service accounts cannot."""
        return bool(
            user
            and user["active"]
            and not user.get("service")
            and not (user.get("oidc") and not self.store.get("settings", "oidc", {}).get("enabled"))
        )

    def check_api_token(self, secret, audience=None, *, agent=True):
        """The account and token name behind an API token or an app's OAuth access token.

        OAuth access tokens are also checked against `audience`, the resource of the request's
        origin, when the caller knows it. `agent` tells whether the token is presented to the
        agent API: tokens limited to it are refused everywhere else.
        """
        if secret.startswith(OAUTH_TOKEN_PREFIX):
            if not agent:
                raise Problem("Tokens that apps receive through OAuth only work with the agent API", 403)
            return self.check_oauth_token(secret, audience)
        with self.store.transaction():
            token = (
                self.store.find_api_token(session_key(secret))
                if secret.startswith(API_TOKEN_PREFIX)
                else None
            )
            user = self.store.get("user", token["user"]) if token else None
            current = now()
            if (
                not token
                or not user
                or not user["active"]
                or (token["expires"] is not None and token["expires"] <= current)
                or (user.get("oidc") and not self.store.get("settings", "oidc", {}).get("enabled"))
            ):
                raise Problem("Authentication required", 401)
            if token["scope"] != "full" and not agent:
                raise Problem(CATALOG_ONLY if token["scope"] == "catalog" else AGENT_ONLY, 403)
            if token["last_used"] is None or token["last_used"] <= from_now(-60):
                token["last_used"] = current
                self.store.put("api_token", token["id"], token)
            return self.public(user), token["name"]

    def check_oauth_token(self, secret, audience=None):
        current = now()
        with self.store.transaction():
            token = self.store.get("oauth_token", session_key(secret))
            grant = (
                self.store.get("oauth_grant", token["grant"]) if token and token["kind"] == "access" else None
            )
            user = self.store.get("user", grant["user"]) if grant else None
            client = self.store.get("oauth_client", grant["client"]) if grant else None
            if (
                not token
                or token["expires"] <= current
                or not grant
                or grant["expires"] <= current
                or not client
                or not self.usable(user)
                or (audience is not None and grant["resource"] != audience)
            ):
                raise Problem("Authentication required", 401)
            if grant["last_used"] is None or grant["last_used"] <= from_now(-60):
                self.store.put("oauth_grant", grant["id"], {**grant, "last_used": current})
            name = (
                client["name"]
                or urlsplit(client["id"] if client["document"] else client["redirect_uris"][0]).netloc
            )
            return self.public(user), name

    def catalog_only(self, secret):
        """Whether a bearer token only opens the catalog tools of the agent API."""
        if secret.startswith(OAUTH_TOKEN_PREFIX):
            token = self.store.get("oauth_token", session_key(secret))
            record = self.store.get("oauth_grant", token["grant"]) if token else None
        else:
            record = self.store.find_api_token(session_key(secret))
        if not record:
            raise Problem("Authentication required", 401)
        return "catalog" in record["scope"].split()

    def credential(self, secret):
        """A stable key for what a bearer token belongs to: its API token, or the app's authorization.

        OAuth access tokens are renewed every hour; approvals and concurrency limits follow the
        authorization instead of each token.
        """
        if secret.startswith(OAUTH_TOKEN_PREFIX):
            token = self.store.get("oauth_token", session_key(secret))
            if not token:
                raise Problem("Authentication required", 401)
            return "grant:" + token["grant"]
        return "token:" + session_key(secret)

    def commit_identity(self, user):
        record = self.store.get("user", user["id"])
        return record.get("commit_identity") or account_identity(record)
