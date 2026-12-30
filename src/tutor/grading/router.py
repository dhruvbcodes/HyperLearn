"""Pick the grader for a question by its grader_type."""

from tutor.grading.models import Verdict
from tutor.grading.rubric import RubricGrader
from tutor.grading.service import SqlGrader
from tutor.questions.catalog import Question
from tutor.timing import stage


class GradingRouter:
    def __init__(self, sql: SqlGrader, rubric: RubricGrader) -> None:
        self._sql = sql
        self._rubric = rubric

    async def grade(self, question: Question, answer: str, user_id: int) -> Verdict:
        with stage(f"grade_{question.grader_type}"):
            if question.grader_type == "rubric":
                return await self._rubric.grade(question, answer, user_id)
            return await self._sql.grade(question, answer)
