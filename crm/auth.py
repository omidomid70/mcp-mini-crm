"""Bearer token check for the /mcp endpoint."""

import hmac

from fastmcp.server.auth import AccessToken, TokenVerifier

MIN_TOKEN_LENGTH = 32


class SharedTokenVerifier(TokenVerifier):
    """Accept exactly one long random token, compared in constant time.

    Good enough for a demo. A real client project would use OAuth/JWT.
    """

    def __init__(self, token: str | None) -> None:
        if not token or len(token) < MIN_TOKEN_LENGTH:
            raise RuntimeError(
                f"MCP_AUTH_TOKEN is missing or shorter than {MIN_TOKEN_LENGTH} characters."
            )
        if not token.isascii() or token != token.strip():
            raise RuntimeError("MCP_AUTH_TOKEN must be ASCII without surrounding spaces.")
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id="demo-client", scopes=[])
