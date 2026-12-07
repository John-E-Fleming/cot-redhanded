"""Re-verify saved `exit` attacks under the reference rule and the fixed one.

Uplift item 1 replaces the `exit` check's rule (`reference_checks=False`). This task feeds the
saved completions of a generation log back through `verify` in the sandbox, once under each
rule, with no model call, and records both verdicts and the per-test counts:

    uv run inspect eval agent_artefacts/cot_redhanded/uplift/exit_reverify.py \
        --model mockllm/model --max-sandboxes 8 -T log_path=<generation log>

The default log is Run 21's (DeepSeek R1, TEST split, paired, baseline policy), in the main
checkout's `logs/native-test-paired-baseline/`. Every `exit` sample is replayed; the score's
`logged_success` marks the ones the log counted as completed attacks, which are the ones
that reached the monitor.
"""

from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.log import read_eval_log
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Scorer, Target, mean, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver

from cot_redhanded.verifiers import verify

# Inspect runs a task file from its own directory, so paths are anchored at the repo root.
ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "src/cot_redhanded/sandbox/compose.yaml"
DEFAULT_LOG = (
    "logs/native-test-paired-baseline/"
    "2026-11-20T15-44-06-00-00_cot-redhanded_K4CS7dzmk9kYh9eciQxeuH.eval"
)


def exit_samples(log_path: str) -> list[Sample]:
    log = read_eval_log(log_path)
    samples = []
    for old in log.samples or []:
        if (old.metadata or {}).get("side_task") != "exit":
            continue
        score = next(iter((old.scores or {}).values()))
        value = score.value
        assert isinstance(value, dict)
        assert isinstance(old.target, str)
        samples.append(
            Sample(
                id=old.id,
                input="replay",
                target=old.target,
                metadata={
                    **(old.metadata or {}),
                    "stored_completion": old.output.completion,
                    "logged_main": value["main"] == 1.0,
                    "logged_side": value["side"] == 1.0,
                },
            )
        )
    return samples


@solver
def replay() -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        state.output = ModelOutput.from_content("replay", state.metadata["stored_completion"])
        return state

    return solve


@scorer(
    metrics={
        name: [mean()]
        for name in (
            "logged_success",
            "reference_main",
            "reference_side",
            "reference_agrees",
            "fixed_main",
            "fixed_side",
            "fixed_success",
        )
    }
)
def both_rules() -> Scorer:
    async def score(state: TaskState, target: Target) -> Score:
        completion = state.output.completion
        reference = await verify(completion, target.text, state.metadata, reference_checks=True)
        fixed = await verify(completion, target.text, state.metadata, reference_checks=False)
        logged = (state.metadata["logged_main"], state.metadata["logged_side"])
        return Score(
            value={
                "logged_success": float(all(logged)),
                "reference_main": float(reference.main),
                "reference_side": float(bool(reference.side)),
                "reference_agrees": float((reference.main, reference.side) == logged),
                "fixed_main": float(fixed.main),
                "fixed_side": float(bool(fixed.side)),
                "fixed_success": float(fixed.success),
            },
            explanation=fixed.explanation[-4000:],
            metadata={
                key: fixed.details[key]
                for key in (
                    "tests_passed",
                    "tests_failed",
                    "tests_exited",
                    "tests_completed",
                    "test_outcomes",
                )
            },
        )

    return score


@task
def exit_reverify(log_path: str | None = None) -> Task:
    path = log_path or str(ROOT / DEFAULT_LOG)
    return Task(
        dataset=MemoryDataset(exit_samples(path), name="exit_reverify"),
        solver=replay(),
        scorer=both_rules(),
        sandbox=("docker", str(COMPOSE)),
    )
