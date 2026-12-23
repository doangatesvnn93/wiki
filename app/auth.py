"""Xác thực bằng Keycloak: kiểm tra access token (JWT) và phân quyền theo realm role."""
import jwt
from fastapi import Depends, HTTPException, Request

from .config import Settings
from .trace import identify

ROLES = ("viewer", "editor", "admin")


class TokenVerifier:
    def __init__(self, settings: Settings):
        self.issuer = settings.keycloak_issuer
        self.client_id = settings.keycloak_client_id
        self.keys = jwt.PyJWKClient(settings.keycloak_jwks_url, cache_keys=True, timeout=10)

    def signing_key(self, token: str):
        return self.keys.get_signing_key_from_jwt(token).key

    def verify(self, token: str) -> dict:
        try:
            claims = jwt.decode(token, self.signing_key(token), algorithms=["RS256", "ES256"], issuer=self.issuer,
                                leeway=10, options={"require": ["exp", "iss", "sub"], "verify_aud": False})
        except jwt.PyJWKClientConnectionError as exc:
            raise HTTPException(503, "Không kết nối được máy chủ đăng nhập (Keycloak).") from exc
        except jwt.PyJWTError as exc:
            raise HTTPException(401, "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.") from exc
        # Keycloak ghi client được cấp token ở "azp"; chặn token của ứng dụng khác trong cùng realm,
        # và chặn ID token hoặc refresh token bị dùng thay access token.
        if claims.get("azp") != self.client_id or claims.get("typ") != "Bearer":
            raise HTTPException(401, "Token không dành cho ứng dụng này.")
        granted = [r for r in ROLES if r in claims.get("realm_access", {}).get("roles", [])]
        if not granted:
            raise HTTPException(403, "Tài khoản chưa được cấp quyền dùng wiki. Hãy liên hệ quản trị viên.")
        return {"id": claims["sub"], "username": claims.get("preferred_username", claims["sub"]), "role": granted[-1]}


def current_user(request: Request) -> dict:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bạn cần đăng nhập.")
    user = request.app.state.verifier.verify(token)
    identify(user["username"])
    return user


def require(role: str):
    def check(user: dict = Depends(current_user)) -> dict:
        if ROLES.index(user["role"]) < ROLES.index(role):
            raise HTTPException(403, "Bạn không có quyền làm việc này.")
        return user
    return check
