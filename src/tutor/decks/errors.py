from tutor.workflow.errors import TutorError


class DeckNotFound(TutorError):
    status_code = 404
    message = "Deck not found"


class NotEnoughNotes(TutorError):
    status_code = 422
    message = "Not enough notes there to make questions from. Pick a wider folder or another topic."


class GenerationFailed(TutorError):
    status_code = 502
    message = "Could not make good questions. Try again."


class GenerationUnavailable(TutorError):
    status_code = 503
    message = "Making questions is unavailable: no AI model is configured"


class DeckLimit(TutorError):
    status_code = 409
    message = "You have the most decks allowed. Delete one to make another."


class QuestionLimit(TutorError):
    status_code = 409
    message = "You have reached the question limit. Delete a deck to make more."
