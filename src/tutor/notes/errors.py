from tutor.workflow.errors import TutorError


class NotesUnavailable(TutorError):
    status_code = 503
    message = "Notes need a database"


class VaultNotFound(TutorError):
    status_code = 404
    message = "Vault not found"


class InvalidInput(TutorError):
    status_code = 422
    message = "Invalid request"


class SyncIncomplete(TutorError):
    status_code = 409
    message = "Some notes were not uploaded; nothing was changed. Run the sync again."


class QuotaExceeded(TutorError):
    status_code = 413
    message = "Storage limit reached"


class ExplainRateLimited(TutorError):
    status_code = 429
    message = "Too many explanations, try again in a minute"
