"""Single-provider OIDC code flow; each pending sign-in lives in a sealed browser cookie."""

import base64
import binascii
import copy
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import httpx2
from authlib.integrations.httpx_client import OAuth2Client
from authlib.oauth2 import OAuth2Error
from authlib.oidc.core import CodeIDToken
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .git.identity import oidc_identity
from .util import Problem, uid

CALLBACK_PATH = "/api/oidc/callback"
TRANSACTION_LIFETIME = 600
# Starts reuse the provider's metadata for this long, so that anonymous starts cost no request.
DISCOVERY_LIFETIME = 300
MAX_COOKIE = 1024
INVALID_STATE = "Invalid sign-in state"
SIGNING_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512"]
DEFAULTS = {
    "enabled": False,
    "label": "Single sign-on",
    "issuer": "",
    "client_id": "",
    "public_url": "",
    "allow_signup": True,
}


class OIDCSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    label: str = Field(default="Single sign-on", min_length=1, max_length=80)
    issuer: str = Field(default="", max_length=2048)
    client_id: str = Field(default="", max_length=512)
    public_url: str = Field(default="", max_length=2048)
    # Omitted or blank preserves the existing secret; it is never returned.
    client_secret: SecretStr | None = None
    allow_signup: bool = True


def validate_url(value, *, local=False):
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = urlsplit(value)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.query
            or "\\" in value
            or any(ord(c) <= 32 for c in value)
            or (parsed.scheme != "https" and not (local and is_loopback_url(value)))
        ):
            raise ValueError
        _ = parsed.port
    except (ValueError, TypeError) as error:
        raise Problem(
            "Use an HTTPS URL without credentials, query or fragment (HTTP is allowed on loopback)."
        ) from error
    return parsed


def is_loopback_url(value):
    parsed = urlsplit(value)
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")


class OIDC:
    def __init__(self, store, auth):
        self.store = store
        self.auth = auth
        # A pending sign-in is sealed into the browser's cookie, so starting one stores nothing on
        # the server. The key lives in memory: a restart ends the sign-ins in progress.
        self.cookies = AESGCM(AESGCM.generate_key(bit_length=256))
        self.discovered: tuple[tuple[str, str], float, dict] | None = None

    def settings(self):
        return self.store.get("settings", "oidc", DEFAULTS.copy())

    def public_settings(self):
        config = self.settings()
        return {
            **{key: config[key] for key in DEFAULTS},
            "has_secret": bool(config.get("client_secret")),
            "redirect_uri": config["public_url"] + CALLBACK_PATH if config["public_url"] else "",
        }

    def save(self, data: OIDCSettings):
        config = data.model_dump(exclude={"client_secret"})
        for key in ("label", "issuer", "client_id", "public_url"):
            config[key] = config[key].strip()
        config["public_url"] = config["public_url"].rstrip("/")
        previous = self.settings()
        secret = data.client_secret.get_secret_value() if data.client_secret else ""
        if len(secret) > 4096:
            raise Problem("Client secret is too long")
        # Never silently send a saved credential to a different provider/client.
        same_client = all(config[k] == previous[k] for k in ("issuer", "client_id"))
        config["client_secret"] = secret or (previous.get("client_secret", "") if same_client else "")
        if not config["label"]:
            raise Problem("Provide a sign-in button label")
        if config["issuer"]:
            validate_url(config["issuer"], local=True)
        if config["public_url"] and validate_url(config["public_url"], local=True).path:
            raise Problem("The application URL must be an origin without a path")
        if config["enabled"]:
            if not all(config[k] for k in ("issuer", "client_id", "client_secret", "public_url")):
                raise Problem(
                    "Provide the issuer, client ID, client secret and application URL before enabling SSO"
                )
            self.discover(config)
        # A new revision also ends the sign-ins started with the previous settings.
        config["revision"] = secrets.token_hex(16)
        self.store.put("settings", "oidc", config)
        return self.public_settings()

    @staticmethod
    def get_json(url):
        with httpx2.Client(timeout=10, follow_redirects=False) as client:
            response = client.get(url)
            response.raise_for_status()
            return response.json()

    def discover(self, config):
        try:
            metadata = self.get_json(config["issuer"].rstrip("/") + "/.well-known/openid-configuration")
            if metadata["issuer"] != config["issuer"] or "code" not in metadata["response_types_supported"]:
                raise ValueError
            for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                validate_url(metadata[key], local=is_loopback_url(config["issuer"]))
            methods = metadata.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
            metadata["auth_method"] = next(
                m for m in ("client_secret_basic", "client_secret_post") if m in methods
            )
            metadata["algorithms"] = [
                alg for alg in metadata["id_token_signing_alg_values_supported"] if alg in SIGNING_ALGORITHMS
            ]
            if not metadata["algorithms"]:
                raise ValueError
            if (
                "code_challenge_methods_supported" in metadata
                and "S256" not in metadata["code_challenge_methods_supported"]
            ):
                raise ValueError
        except (httpx2.HTTPError, ValueError, KeyError, TypeError, StopIteration, Problem) as error:
            raise Problem(
                "Could not validate OIDC discovery. Check the issuer and provider support for code flow, PKCE S256 and client secrets."
            ) from error
        return metadata

    def discovery(self, config):
        """The provider metadata of the current settings, fetched at most every few minutes."""
        key, cached = (config["issuer"], config["revision"]), self.discovered
        if not cached or cached[0] != key or cached[1] <= time.monotonic():
            cached = self.discovered = (key, time.monotonic() + DISCOVERY_LIFETIME, self.discover(config))
        return copy.deepcopy(cached[2])

    def seal(self, pending):
        nonce = os.urandom(12)
        data = self.cookies.encrypt(nonce, json.dumps(pending).encode(), CALLBACK_PATH.encode())
        return base64.urlsafe_b64encode(nonce + data).decode().rstrip("=")

    def unseal(self, cookie):
        try:
            if not cookie or len(cookie) > MAX_COOKIE:
                raise ValueError
            data = base64.urlsafe_b64decode(cookie + "=" * (-len(cookie) % 4))
            return json.loads(self.cookies.decrypt(data[:12], data[12:], CALLBACK_PATH.encode()))
        except (ValueError, binascii.Error, InvalidTag):
            raise Problem(INVALID_STATE) from None

    @staticmethod
    def client(config, metadata):
        return OAuth2Client(
            config["client_id"],
            config["client_secret"],
            token_endpoint_auth_method=metadata["auth_method"],
            redirect_uri=config["public_url"] + CALLBACK_PATH,
            scope="openid profile email",
            code_challenge_method="S256",
            timeout=10,
            follow_redirects=False,
        )

    def start(self):
        """The provider's authorization URL and the sealed cookie value that binds it to the browser."""
        config = self.settings()
        if not config["enabled"]:
            raise Problem("Single sign-on is disabled")
        metadata = self.discovery(config)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        with self.client(config, metadata) as client:
            url, _ = client.create_authorization_url(
                metadata["authorization_endpoint"],
                state=state,
                nonce=nonce,
                code_verifier=verifier,
                response_mode="query",
            )
        browser = self.seal(
            {
                "state": state,
                "nonce": nonce,
                "verifier": verifier,
                "revision": config["revision"],
                "expires": time.time() + TRANSACTION_LIFETIME,
            }
        )
        return url, browser

    def finish(self, params, browser):
        """Complete the sign-in that the browser's cookie started.

        The callback deletes the cookie, and the provider accepts each code once, so a callback
        cannot be replayed.
        """
        transaction = self.unseal(browser)
        if not hmac.compare_digest(transaction["state"].encode(), params.get("state", "").encode()):
            raise Problem(INVALID_STATE)
        config = self.settings()
        if (
            not config["enabled"]
            or config.get("revision") != transaction["revision"]
            or transaction["expires"] < time.time()
            or params.get("error")
            or not params.get("code")
            or (params.get("iss") and params["iss"] != config["issuer"])
        ):
            raise Problem("Sign-in expired or was declined")
        metadata = self.discovery(config)
        try:
            with self.client(config, metadata) as client:
                token = client.fetch_token(
                    metadata["token_endpoint"], code=params["code"], code_verifier=transaction["verifier"]
                )
            keys = KeySet.import_key_set(self.get_json(metadata["jwks_uri"]))
            decoded = jwt.decode(token["id_token"], keys, algorithms=metadata["algorithms"])
            claims = CodeIDToken(
                decoded.claims,
                decoded.header,
                {
                    "iss": {"essential": True, "value": config["issuer"]},
                    "aud": {"essential": True, "value": config["client_id"]},
                },
                {
                    "nonce": transaction["nonce"],
                    "client_id": config["client_id"],
                    "access_token": token.get("access_token"),
                },
            )
            claims.validate(leeway=30)
            if not isinstance(claims["sub"], str) or not 1 <= len(claims["sub"]) <= 255:
                raise ValueError
        except (httpx2.HTTPError, OAuth2Error, JoseError, ValueError, KeyError, TypeError) as error:
            raise Problem("The identity provider response could not be verified") from error
        return self.create_session(config, claims)

    def create_session(self, config, claims):
        identity = {"issuer": config["issuer"], "subject": claims["sub"]}
        with self.store.transaction():
            if self.settings().get("revision") != config["revision"]:
                raise Problem("SSO configuration changed; sign in again")
            user = self.store.find_oidc_user(identity["issuer"], identity["subject"])
            if user is None:
                if not config["allow_signup"]:
                    raise Problem("New SSO accounts are disabled")
                name = claims.get("preferred_username") or claims.get("name") or "user"
                name = re.sub(r"[^a-zA-Z0-9_.-]", "-", str(name))[:40].strip("-.") or "user"
                while True:
                    username = name + "-sso-" + secrets.token_hex(4)
                    if self.store.find_user(username) is None:
                        break
                user = {
                    "id": uid("user_"),
                    "username": username,
                    "role": "member",
                    "active": True,
                    "oidc": identity,
                }
            if not user["active"]:
                raise Problem("Account is inactive")
            # Refresh attribution on every verified sign-in; account linkage still uses issuer/sub.
            user["commit_identity"] = oidc_identity(user, claims)
            self.store.put("user", user["id"], user)
            return self.auth.start_session(user, oidc_revision=config["revision"])
