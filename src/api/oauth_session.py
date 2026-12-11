from fastapi import Request
from pydantic import ValidationError

from schemas.github import OAuthSessionData
from utils.oauth import is_oauth_session_valid


def save_oauth_session(request: Request, data: OAuthSessionData) -> None:
    request.session["github_oauth"] = {
        "state": data.state.get_secret_value(),
        "code_verifier": data.code_verifier.get_secret_value(),
        "expires_at": data.expires_at.isoformat(),
    }


def consume_oauth_session(
    request: Request, state: str | None
) -> OAuthSessionData | None:
    raw_data = request.session.pop("github_oauth", None)
    try:
        data = OAuthSessionData.model_validate(raw_data)
    except ValidationError:
        return None
    return data if is_oauth_session_valid(data, state) else None
