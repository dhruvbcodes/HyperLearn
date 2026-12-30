class TutorError(Exception):
    status_code = 400
    message = "Request could not be completed"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message


class SessionNotFound(TutorError):
    status_code = 404
    message = "Session not found"


class NoSampleTables(TutorError):
    status_code = 404
    message = "This question has no sample tables"


class UnknownSkill(TutorError):
    status_code = 404
    message = "Unknown skill"


class StaleQuestion(TutorError):
    status_code = 409
    message = "The event refers to a different question or version"


class SessionClosed(TutorError):
    status_code = 409
    message = "Session is already completed"


class EventConflict(TutorError):
    status_code = 409
    message = "Event ID was already used for something else"


class Unauthorized(TutorError):
    status_code = 401
    message = "Authentication required"


class TokenNotFound(TutorError):
    status_code = 404
    message = "Token not found"


class RateLimited(TutorError):
    status_code = 429
    message = "Too many answers, try again in a minute"


class TooManyOpenSessions(TutorError):
    status_code = 429
    message = "Too many unanswered questions today. Answer the current one or come back tomorrow."


class LlmBudgetExhausted(TutorError):
    status_code = 503
    message = "The daily AI budget is used up. Try again tomorrow."


class UserLlmBudgetExhausted(TutorError):
    """One user's share of the shared key. Not a subclass of LlmBudgetExhausted: stored graph
    errors are rebuilt from direct TutorError subclasses only."""

    status_code = 503
    message = "You have used all your AI calls for today. Try again tomorrow."


class LoginUnavailable(TutorError):
    status_code = 503
    message = "Login is not configured"


class LoginFailed(TutorError):
    status_code = 400
    message = "Login failed"


class GradingUnavailable(TutorError):
    status_code = 503
    message = "Answer grading is unavailable right now. Nothing was recorded; try again later."


def error_by_name(name: str, message: str) -> TutorError:
    """Rebuild an error that was stored in graph state."""
    known = {cls.__name__: cls for cls in TutorError.__subclasses__()}
    return known.get(name, TutorError)(message)
