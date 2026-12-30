import asyncio

from tutor.grading.compare import compare
from tutor.grading.models import RunOutcome, RunStatus, Verdict
from tutor.grading.runner import SandboxRunner
from tutor.questions.catalog import Catalog, Question

HIDDEN_FEEDBACK = (
    "Correct on the sample data but fails on hidden test data. Check ties, NULLs and edge cases."
)

FAILURE_FEEDBACK = {
    RunStatus.TIMEOUT: "Your query took too long to run. Look for a missing join condition "
    "or an unnecessary cross join.",
    RunStatus.TOO_LARGE: "Your query returned too much data. Select only what is asked for.",
    RunStatus.REJECTED: "Only a single read-only SELECT query is allowed.",
}


def explain_failure(outcome: RunOutcome) -> str:
    if outcome.status is RunStatus.SQL_ERROR:
        return f"Your query failed: {outcome.message}"
    return FAILURE_FEEDBACK.get(outcome.status, "Your query could not be run. Please try again.")


class SqlGrader:
    def __init__(self, catalog: Catalog, runner: SandboxRunner) -> None:
        self.catalog = catalog
        self.runner = runner

    async def grade(self, question: Question, answer: str, user_id: int | None = None) -> Verdict:
        """Correct only if the SQL in `answer` matches `question.reference_sql` on EVERY dataset.

        Run independent executions concurrently. If the learner's query fails, explain why.
        If *our* reference query fails, that is a server error: raise, don't blame the learner.
        SQL is graded locally, so whose answer it is makes no difference.
        Feedback must not reveal rows from datasets other than the first (visible) one.
        """
        if question.reference_sql is None:
            raise ValueError(f"{question.id} is not a SQL question")
        async with asyncio.TaskGroup() as group:
            tasks = [
                (
                    group.create_task(
                        self.runner.run(self.catalog.dataset_sql(name), question.reference_sql)
                    ),
                    group.create_task(self.runner.run(self.catalog.dataset_sql(name), answer)),
                )
                for name in question.datasets
            ]
        for index, (reference_task, learner_task) in enumerate(tasks):
            reference, learner = reference_task.result(), learner_task.result()
            if reference.status is not RunStatus.OK:
                raise RuntimeError(f"Reference query failed on {question.id}: {reference.message}")
            if learner.status is not RunStatus.OK:
                return Verdict(False, explain_failure(learner) if index == 0 else HIDDEN_FEEDBACK)
            verdict = compare(reference, learner, ordered=question.ordered)
            if not verdict.correct:
                return verdict if index == 0 else Verdict(False, HIDDEN_FEEDBACK)
        return Verdict(True, "Correct: your query matches the expected result on all test data.")
