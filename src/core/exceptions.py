from schemas.github import GitHubOAuthError


class ApplicationError(Exception):
    pass


class NotFoundError(ApplicationError):
    pass


class ConflictError(ApplicationError):
    pass


class AuthenticationError(ApplicationError):
    pass


class PermissionDeniedError(ApplicationError):
    pass


class CSRFError(ApplicationError):
    pass


class GitHubError(ApplicationError):
    def __init__(
        self,
        message: str = "GitHub sign-in failed.",
        *,
        reason: GitHubOAuthError = GitHubOAuthError.AUTHENTICATION_FAILED,
    ) -> None:
        super().__init__(message)
        self.reason = reason
