"""The grounding check's behaviour fingerprint (TD-060): fixed inputs and their expected verdicts.

tests/grounding_corpus/ holds a fixed set of inputs to app.ai.grounding.check_grounding (texts
and the presented result they are checked against) and, for each one, the expected verdict and
problems in order. --check runs the check over every input and fails on any difference, so a
refactor of the grounding check cannot change a verdict without being noticed (CI runs it on
every push and pull request; scripts/fingerprints.py runs it too).

Where the inputs come from (recorded once, from main):
- the test suite: every check_grounding call made while the fast tests run (pytest -m "not db"),
  except calls made inside Hypothesis tests (generated inputs differ from run to run);
- the saved evaluation runs (eval/results/*.json, tracked files only): each answer's visible
  texts and each explanation draft's texts, against the presented result rebuilt from the
  saved tool and parameters, as eval/rescore.py rebuilds it (the tools are deterministic).
Duplicates are removed. Each presented result is stored once (keyed by the SHA-256 of its JSON).

Re-recording rule (owner, 2026-12-25): the inputs and the expected results are re-recorded only
for an intended change to the grounding check, in a pull request of its own that lists the
changed verdicts (--check prints them: case, expected, now). Never re-record inside a refactor:
a refactor must leave every verdict unchanged.

Usage:
    uv run python scripts/grounding_corpus.py --check             # exit 1 on any difference
    uv run python scripts/grounding_corpus.py --record-expected   # intended grounding change
    uv run python scripts/grounding_corpus.py --record-inputs     # new input set (rare)
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai import grounding  # noqa: E402
from app.ai.grounding import GroundingReport, check_grounding  # noqa: E402
from app.schemas.analysis import PresentedResult  # noqa: E402

CORPUS = ROOT / "tests" / "grounding_corpus"
INPUTS = CORPUS / "inputs.json.gz"  # about 12 MB as plain JSON
EXPECTED = CORPUS / "expected.json"
SHOWN_DIFFERENCES = 10

Json = dict[str, Any]


def _dumps(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(data: Any) -> str:
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(_text(data))


def _write_gzip(path: Path, data: Any) -> None:
    """Gzip with no file name and mtime 0: the same bytes on every run and every OS."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        path.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as f,
    ):
        f.write(_text(data).encode("utf-8"))


def _read_text(path: Path) -> str:
    if path.suffix == ".gz":
        return gzip.decompress(path.read_bytes()).decode("utf-8")
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _read(path: Path) -> Any:
    return json.loads(_read_text(path))


def verdict(report: GroundingReport) -> Json:
    return {"ok": report.ok, "problems": [[p.kind, p.text] for p in report.problems]}


class Corpus:
    """Unique cases, each presented result stored once."""

    def __init__(self) -> None:
        self.results: dict[str, Json] = {}
        self.cases: list[Json] = []
        self._seen: set[str] = set()

    def add(self, texts: list[str], result: Json, source: str) -> None:
        key = _sha(_dumps(result))
        case_key = _sha(_dumps([texts, key]))
        if case_key in self._seen:
            return
        self._seen.add(case_key)
        self.results.setdefault(key, result)
        self.cases.append({"from": source, "result": key, "texts": texts})


# ----- inputs from the test suite -----


class Recorder:
    """A pytest plugin that records check_grounding's inputs while the tests run.

    check_grounding calls the module globals _allowed(result, payload) and then
    _check_texts(texts, allowed, ...); both are wrapped, and a call is recorded only when
    _check_texts receives the very object _allowed just returned, so other users of
    _check_texts are never mixed in.
    """

    def __init__(self, corpus: Corpus) -> None:
        self.corpus = corpus
        self.item: Any = None
        self.pending: tuple[Any, Any] | None = None
        self.hypothesis_calls = 0
        self.other_results = 0
        self.lossy = 0
        self.verifying = False

    def wrap(self) -> Callable[[], None]:
        allowed_fn, check_fn = grounding._allowed, grounding._check_texts

        def allowed(result: Any, payload: Any) -> Any:
            out = allowed_fn(result, payload)
            self.pending = (out, result)
            return out

        def check(texts: Iterable[str], allowed: Any, locale: str, currency: str) -> Any:
            texts = list(texts)
            report = check_fn(texts, allowed, locale, currency)
            pending, self.pending = self.pending, None
            if pending is not None and pending[0] is allowed and not self.verifying:
                self.verifying = True  # the round-trip check below calls check_grounding
                try:
                    self._record(texts, pending[1], report)
                finally:
                    self.verifying = False
            return report

        grounding._allowed = allowed  # type: ignore[assignment]
        grounding._check_texts = check  # type: ignore[assignment]

        def undo() -> None:
            grounding._allowed = allowed_fn  # type: ignore[assignment]
            grounding._check_texts = check_fn  # type: ignore[assignment]

        return undo

    def _record(self, texts: list[str], result: Any, report: GroundingReport) -> None:
        test = getattr(self.item, "obj", None)
        if getattr(test, "is_hypothesis_test", False):
            self.hypothesis_calls += 1
            return
        if not isinstance(result, PresentedResult):
            self.other_results += 1
            return
        dumped = result.model_dump(mode="json")
        # The stored JSON must give the same verdict as the live object.
        if verdict(check_grounding(texts, PresentedResult.model_validate(dumped))) != verdict(
            report
        ):
            self.lossy += 1
            return
        source = getattr(self.item, "nodeid", "tests")
        self.corpus.add(texts, dumped, source)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: Any, nextitem: Any) -> Iterator[None]:
        self.item = item
        yield
        self.item = None


def record_tests(corpus: Corpus) -> Recorder:
    recorder = Recorder(corpus)
    undo = recorder.wrap()
    try:
        code = pytest.main(["-q", "-m", "not db", "-p", "no:cacheprovider"], plugins=[recorder])
    finally:
        undo()
    if code != 0:
        raise SystemExit(f"the fast tests failed (exit {code}): nothing recorded")
    return recorder


# ----- inputs from the saved evaluation runs -----


def _tracked_runs() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "eval/results/*.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.split()
    return [ROOT / p for p in sorted(listed)]


def record_eval(corpus: Corpus) -> dict[str, int]:
    from eval.items import read_items
    from eval.rescore import _presented
    from eval.run_eval import Worlds
    from eval.world import eval_settings

    items = {i.id: i for i in read_items()}
    worlds = Worlds(eval_settings(model="m", effort="medium"))
    counts = {"runs": 0, "records": 0, "unknown_items": 0, "no_result": 0}
    try:
        for path in _tracked_runs():
            counts["runs"] += 1
            for record in _read(path).get("records", []):
                item = items.get(record.get("id"))
                if item is None:
                    counts["unknown_items"] += 1
                    continue
                presented = _presented(worlds.get(item), record)
                if presented is None:
                    counts["no_result"] += 1
                    continue
                counts["records"] += 1
                source = f"eval/results/{path.name}#{record['id']}"
                texts = [t for t in record.get("texts") or [] if isinstance(t, str)]
                if texts:
                    corpus.add(texts, presented, source)
                for draft in record.get("drafts") or []:
                    draft_texts = [t for t in draft.get("texts") or [] if isinstance(t, str)]
                    if draft_texts:
                        corpus.add(draft_texts, presented, source + "/draft")
    finally:
        worlds.close()
    return counts


# ----- expected results and the check -----


def _load_inputs() -> Json:
    try:
        data = _read(INPUTS)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {INPUTS.relative_to(ROOT)}: {exc}") from exc
    return data


def _inputs_hash() -> str:
    return _sha(_read_text(INPUTS))


def compute(inputs: Json) -> list[Json]:
    results = {k: PresentedResult.model_validate(v) for k, v in inputs["results"].items()}
    return [verdict(check_grounding(c["texts"], results[c["result"]])) for c in inputs["cases"]]


def record_expected() -> None:
    inputs = _load_inputs()
    verdicts = compute(inputs)
    _write(EXPECTED, {"inputs_sha256": _inputs_hash(), "verdicts": verdicts})
    failing = sum(not v["ok"] for v in verdicts)
    print(f"Wrote {EXPECTED.relative_to(ROOT)}: {len(verdicts)} verdicts, {failing} not grounded")


def check() -> int:
    started = time.perf_counter()
    inputs = _load_inputs()
    try:
        expected = _read(EXPECTED)
    except (OSError, ValueError) as exc:
        print(f"cannot read {EXPECTED.relative_to(ROOT)}: {exc}")
        return 1
    if expected.get("inputs_sha256") != _inputs_hash():
        print("expected.json was not recorded from these inputs (inputs_sha256 differs)")
        return 1
    now = compute(inputs)
    before = expected["verdicts"]
    if len(now) != len(before):
        print(f"{len(now)} cases but {len(before)} expected verdicts")
        return 1
    differ = [i for i, (a, b) in enumerate(zip(before, now, strict=True)) if a != b]
    seconds = time.perf_counter() - started
    for i in differ[:SHOWN_DIFFERENCES]:
        case = inputs["cases"][i]
        print(f"case {i} ({case['from']}): expected {_dumps(before[i])}, now {_dumps(now[i])}")
    print(
        f"{len(now)} cases, {len(inputs['results'])} results, {len(differ)} verdicts differ "
        f"({seconds:.1f} s)"
    )
    return 1 if differ else 0


def record_inputs() -> None:
    corpus = Corpus()
    recorder = record_tests(corpus)
    from_tests = len(corpus.cases)
    counts = record_eval(corpus)
    _write_gzip(
        INPUTS,
        {
            "note": "Generated by scripts/grounding_corpus.py --record-inputs; see its rules.",
            "results": corpus.results,
            "cases": corpus.cases,
        },
    )
    print(
        f"Wrote {INPUTS.relative_to(ROOT)}: {len(corpus.cases)} cases ({from_tests} from the "
        f"tests, {len(corpus.cases) - from_tests} from the eval runs), "
        f"{len(corpus.results)} results; skipped {recorder.hypothesis_calls} Hypothesis calls, "
        f"{recorder.other_results} calls with another result type, {recorder.lossy} whose "
        f"stored result changed the verdict; eval: {counts}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--record-expected", action="store_true")
    mode.add_argument("--record-inputs", action="store_true")
    args = parser.parse_args()
    if args.record_inputs:
        record_inputs()
        return 0
    if args.record_expected:
        record_expected()
        return 0
    return check()


if __name__ == "__main__":
    sys.exit(main())
