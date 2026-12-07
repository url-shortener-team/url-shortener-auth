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
