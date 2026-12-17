import json
import logging

import jwt
import requests
from django.core.cache import cache
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

from abdm.service.helper import cm_id, timestamp, uuid
from abdm.service.v3.scan_pay import scan_pay_receipt_token_matches
from abdm.settings import plugin_settings as settings
from abdm.utils.user import get_or_create_abdm_user

logger = logging.getLogger(__name__)

JWK_CACHE_KEY_PREFIX = "abdm_gateway_jwk"
JWK_CACHE_TTL = 60 * 60 * 24  # ABDM rotates its signing key rarely


class ScanPayReceiptAuthentication(BaseAuthentication):
    """Authorize the public receipt URL with a query token bound to the order id."""

    def authenticate_header(self, request):
        # Without this DRF turns AuthenticationFailed into HTTP 403.
        return "Bearer"

    def authenticate(self, request):
        order_id = request.parser_context.get("kwargs", {}).get("order_external_id")
        if not order_id:
            return None

        token = request.query_params.get("token")
        if not token:
            raise AuthenticationFailed("Receipt token is required")
        if not scan_pay_receipt_token_matches(order_id, token):
            raise AuthenticationFailed("Invalid receipt token")

        return get_or_create_abdm_user(), token


class ABDMAuthentication(JWTAuthentication):
    def gateway_jwk(self, url, *, use_cache=True):
        """Fetch the gateway's signing key, cached.

        This runs on every inbound callback. Uncached and without a timeout it was
        a blocking call to ABDM in front of every callback endpoint -- so a slow or
        unreachable gateway held a worker open indefinitely, before the view could
        store the callback and hand it to celery.
        """
        cache_key = f"{JWK_CACHE_KEY_PREFIX}__{url}"

        if use_cache:
            jwk = cache.get(cache_key)
            if jwk:
                return jwk

        response = requests.get(
            url,
            headers={
                "REQUEST-ID": uuid(),
                "TIMESTAMP": timestamp(),
                "X-CM-ID": cm_id(),
            },
            timeout=settings.ABDM_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        jwk = response.json()["keys"][0]
        cache.set(cache_key, jwk, JWK_CACHE_TTL)
        return jwk

    def open_id_authenticate(self, url, token):
        try:
            return self.decode(token, self.gateway_jwk(url))
        except jwt.InvalidTokenError:
            # a rotated key would otherwise fail every callback until the TTL
            # expires; at most one refetch a minute, so bad tokens cannot make
            # every request a call to ABDM
            if not cache.add(f"{JWK_CACHE_KEY_PREFIX}__refetch__{url}", 1, 60):
                raise
            logger.info("ABDM token failed against cached JWK, refetching")
            return self.decode(token, self.gateway_jwk(url, use_cache=False))

    def decode(self, token, jwk):
        public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        claims = jwt.decode(
            token,
            key=public_key,
            audience="account",
            algorithms=["RS256"],
            options={"require": ["exp", "iat"]},
            leeway=30,
        )

        allowed = {
            client_id.strip()
            for client_id in settings.ABDM_GATEWAY_CLIENT_IDS.split(",")
            if client_id.strip()
        }
        client_id = claims.get("clientId") or claims.get("azp")
        if allowed and client_id not in allowed:
            raise jwt.InvalidTokenError("Token was not issued to the ABDM gateway")

        return claims

    def authenticate_header(self, request):
        return "Bearer"

    def authenticate(self, request):
        jwt_token = request.META.get("HTTP_AUTHORIZATION")
        if jwt_token is None:
            return None
        jwt_token = self.get_jwt_token(jwt_token)

        abdm_cert_url = f"{settings.ABDM_GATEWAY_URL}/gateway/v3/certs"
        validated_token = self.get_validated_token(abdm_cert_url, jwt_token)

        return self.get_user(validated_token), validated_token

    def get_jwt_token(self, token):
        scheme, _, value = token.strip().partition(" ")
        return value.strip() if scheme.lower() == "bearer" else token.strip()

    def get_validated_token(self, url, token):
        try:
            return self.open_id_authenticate(url, token)
        except Exception as e:
            logger.error(f"Error validating ABDM authorization token: {e}")
            raise InvalidToken({"detail": "Invalid Authorization token"}) from e

    def get_user(self, validated_token):
        return get_or_create_abdm_user()
