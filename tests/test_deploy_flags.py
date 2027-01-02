"""gcloud flags files in deploy/ and the publish workflow's match with the provider rule.

1. Layout: gcloud reads --flags-file with location_value=True, which leaves a BEL character
   (\\u0007) at every fold of a ">-" or "|" block, so a folded --attribute-condition failed with
   "token recognition error" when the provider was created (2027-01-01). Every value in a flags
   file must therefore sit on its own line: a flag with a one-line value, or a flag whose value
   is a mapping of one-line entries.
2. TD-120: .github/workflows/publish-image.yml still meets deploy/wif-github-provider.yaml's
   attribute condition (file name, ref, event, runner) and keeps the token rules (permissions,
   id-token in the push job only, no checkout there, SHA pins, no credentials file).

Line-based on purpose: the project has no YAML parser dependency, and these files are small and
written to a fixed shape. Each rule has a negative control below.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
PROVIDER = DEPLOY / "wif-github-provider.yaml"
WORKFLOW_REL = ".github/workflows/publish-image.yml"
WORKFLOW = ROOT / WORKFLOW_REL

FLAG = re.compile(r"^--[a-z][a-z0-9-]*:(?: (?P<value>.*))?$")
ENTRY = re.compile(r"^  [A-Za-z_][A-Za-z0-9_.-]*: (?P<value>\S.*)$")
CONTROL = re.compile(r"[\u0000-\u0008\u000b-\u001f\u007f]")
RULE_PART = re.compile(r"^assertion\.(?P<claim>[a-z_]+) == '(?P<value>[^']*)'$")
PINNED = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}(?: #.*)?$")
HOSTED_LABEL = re.compile(r"^(?:ubuntu|windows|macos)-(?:latest|\d+(?:\.\d+)?)$")
# The provider trusts exactly this repository (numeric ids from runbook B5, confirmed with gh).
REPOSITORY = "ajinjue/salesinplain-api"
REPOSITORY_ID = "1475763758"
OWNER_ID = "100845693"
FLAGS_FILES = {"wif-github-provider.yaml", "cloud-run-flags.yaml"}
# Mutations name pinned actions as <checkout>, <auth> and <upload>; the test fills in the pins the
# workflow uses at run time, so no commit hash is written here (CI's secret scan reads a named
# 40-character hex value as a key: generic-api-key, 2027-01-02).
PIN_NAMES = {
    "<checkout>": "actions/checkout",
    "<auth>": "google-github-actions/auth",
    "<upload>": "actions/upload-artifact",
}
EXPECTED_CLAIMS = {
    "repository_id",
    "repository_owner_id",
    "ref",
    "workflow_ref",
    "event_name",
    "runner_environment",
}


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def _value_problem(value: str) -> str | None:
    if value[:1] in (">", "|"):
        return "a folded or block value (>, |): gcloud leaves a BEL at each fold"
    if value[:1] in ('"', "'") and (len(value) < 2 or value[-1] != value[0]):
        return "a quoted value that does not close on the same line"
    return None


def layout_problems(text: str) -> list[str]:
    """Why a flags file's layout could change a value when gcloud reads it (empty when fine)."""
    problems = []
    mapping_open = False
    for number, line in enumerate(_lines(text), start=1):
        if CONTROL.search(line):
            problems.append(f"line {number}: a control character")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        flag, entry = FLAG.match(line), ENTRY.match(line)
        if flag:
            value = flag.group("value") or ""
            mapping_open = not value
        elif entry and mapping_open:
            value = entry.group("value")
        else:
            problems.append(f"line {number}: not a flag or a one-line mapping entry (multi-line?)")
            continue
        problem = _value_problem(value.strip())
        if problem:
            problems.append(f"line {number}: {problem}")
    return problems


def provider_rule(text: str) -> dict[str, str]:
    """The --attribute-condition as {claim: required value}; it must be a one-line quoted value."""
    matches = [
        FLAG.match(line) for line in _lines(text) if line.startswith("--attribute-condition:")
    ]
    assert len(matches) == 1 and matches[0], "exactly one --attribute-condition line"
    value = (matches[0].group("value") or "").strip()
    assert len(value) > 1 and value[0] == value[-1] == '"', "condition in double quotes"
    rule = {}
    for part in value[1:-1].split(" && "):
        match = RULE_PART.match(part.strip())
        assert match, f"unexpected condition part: {part!r}"
        rule[match.group("claim")] = match.group("value")
    return rule


def _block(lines: list[str], header: str, indent: int) -> list[str]:
    """The lines under `header` (at `indent` spaces) until the next line at that indent or less."""
    start = lines.index(" " * indent + header)
    body = []
    for line in lines[start + 1 :]:
        if line.strip() and _indent(line) <= indent:
            break
        body.append(line)
    return body


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _code(lines: list[str]) -> list[str]:
    """The lines without comments (whole-line and trailing ` # ...`)."""
    result = []
    for line in lines:
        if line.strip() and not line.lstrip().startswith("#"):
            result.append(re.sub(r"\s+#.*$", "", line))
    return result


def _jobs(lines: list[str]) -> dict[str, list[str]]:
    """Every job under `jobs:`: each line indented exactly 2 is a job header."""
    jobs: dict[str, list[str]] = {}
    current = None
    for line in _code(_block(lines, "jobs:", 0)):
        if _indent(line) == 2:
            header = re.fullmatch(r"  ([A-Za-z0-9_-]+):", line.rstrip())
            assert header, f"unexpected line in jobs: {line!r}"
            current = header.group(1)
            jobs[current] = []
        else:
            assert current is not None, f"a line before the first job: {line!r}"
            jobs[current].append(line)
    return jobs


def _job_permissions(body: list[str]) -> str | dict[str, str] | None:
    """A job's permissions: a one-line value (write-all, {}), a {scope: access} map, or None."""
    for index, line in enumerate(body):
        found = re.fullmatch(r"    permissions:(.*)", line.rstrip())
        if found:
            if found.group(1).strip():
                return found.group(1).strip()
            entries = {}
            for entry in body[index + 1 :]:
                if _indent(entry) <= 4:
                    break
                scope, _, access = entry.strip().partition(":")
                entries[scope.strip()] = access.strip().strip("'\"")
            return entries
    return None


def _steps(body: list[str]) -> list[list[str]]:
    steps: list[list[str]] = []
    for line in body:
        if line.startswith("      - "):
            steps.append([line])
        elif steps and _indent(line) > 6:
            steps[-1].append(line)
    return steps


def rule_problems(workflow: str, rule: dict[str, str], workflow_rel: str) -> list[str]:
    """How the workflow and the provider condition disagree (empty when they match)."""
    problems = []
    if set(rule) != EXPECTED_CLAIMS:
        problems.append(f"condition claims {sorted(rule)} are not {sorted(EXPECTED_CLAIMS)}")
    ids = (rule.get("repository_id"), rule.get("repository_owner_id"))
    if ids != (REPOSITORY_ID, OWNER_ID):
        problems.append(f"repository and owner ids {ids} are not {REPOSITORY_ID}, {OWNER_ID}")
    if rule.get("ref") != "refs/heads/main":
        problems.append(f"condition ref {rule.get('ref')!r} is not refs/heads/main")
    expected_ref = f"{REPOSITORY}/{workflow_rel}@refs/heads/main"
    if rule.get("workflow_ref") != expected_ref:
        problems.append(f"condition workflow_ref {rule.get('workflow_ref')!r} != {expected_ref!r}")
    on_block = _code(_block(_lines(workflow), "on:", 0))
    triggers = [m.group(1) for line in on_block if (m := re.match(r"^  (\w+):", line))]
    if rule.get("event_name") != "workflow_dispatch" or triggers != ["workflow_dispatch"]:
        problems.append(f"triggers {triggers} and event {rule.get('event_name')!r}: dispatch only")
    runners = [r.strip() for r in re.findall(r"^\s+runs-on:(.*)$", workflow, flags=re.MULTILINE)]
    hosted = bool(runners) and all(HOSTED_LABEL.match(runner) for runner in runners)
    if rule.get("runner_environment") != "github-hosted" or not hosted:
        problems.append(f"runner rule and runs-on {runners}: GitHub-hosted only")
    return problems


def _may_write(permissions: str | dict[str, str] | None) -> bool:
    """True for a one-line value such as write-all, or a map with write or any id-token entry."""
    if isinstance(permissions, str):
        return permissions != "{}"
    if not permissions:
        return False
    return "write" in permissions.values() or "id-token" in permissions


def permission_problems(workflow: str) -> list[str]:
    """Only the push job may hold a token with write access, and only id-token."""
    lines = _code(_lines(workflow))
    problems = []
    if [line for line in lines if line.startswith("permissions:")] != ["permissions: {}"]:
        problems.append("top-level permissions must be exactly {}")
    for name, body in _jobs(lines).items():
        permissions = _job_permissions(body)
        if name == "push":
            if permissions != {"id-token": "write"}:
                problems.append(f"push permissions {permissions!r} must be id-token: write only")
        elif _may_write(permissions):
            problems.append(f"{name}: permissions {permissions} (only push may have write)")
    return problems


def gating_problems(workflow: str) -> list[str]:
    """build runs on main only, and push runs only after build."""
    jobs = _jobs(_code(_lines(workflow)))
    problems = []
    if "    if: ${{ github.ref == 'refs/heads/main' }}" not in jobs.get("build", []):
        problems.append("the build job needs: if: ${{ github.ref == 'refs/heads/main' }}")
    if "    needs: build" not in jobs.get("push", []):
        problems.append("the push job needs: needs: build")
    return problems


def step_problems(workflow: str) -> list[str]:
    """No repository code beside the token; every checkout and auth step keeps its settings."""
    problems = []
    for name, body in _jobs(_code(_lines(workflow))).items():
        for step in _steps(body):
            text = "\n".join(step)
            settings = {line.strip() for line in step}
            if "actions/checkout@" in text and name == "push":
                problems.append("the push job must not check out repository code")
            elif "actions/checkout@" in text and "persist-credentials: false" not in settings:
                problems.append(f"{name}: a checkout without persist-credentials: false")
            needed = {"create_credentials_file: false", "export_environment_variables: false"}
            if "google-github-actions/auth@" in text and not needed <= settings:
                problems.append(f"{name}: an auth step without {sorted(needed - settings)}")
            if name == "push" and re.search(r"\bgit\s+(clone|fetch|checkout|pull)\b", text):
                problems.append("the push job must not fetch repository code with git")
    return problems


def pin_problems(workflow: str) -> list[str]:
    uses = re.findall(r"uses:\s*(\S+)", "\n".join(_code(_lines(workflow))))
    problems = [f"not pinned to a commit SHA: {used}" for used in uses if not PINNED.match(used)]
    return problems + ([] if uses else ["no uses: lines found"])


def token_problems(workflow: str) -> list[str]:
    """How the workflow could expose the Google token or run unpinned code (empty when fine)."""
    return (
        permission_problems(workflow)
        + gating_problems(workflow)
        + step_problems(workflow)
        + pin_problems(workflow)
    )


def _current() -> tuple[str, dict[str, str]]:
    workflow = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    return workflow, provider_rule(PROVIDER.read_text(encoding="utf-8"))


FLAGS_PATHS = sorted(DEPLOY.glob("*.y*ml"))


def test_every_deploy_flags_file_is_checked() -> None:
    assert {path.name for path in FLAGS_PATHS} >= FLAGS_FILES


@pytest.mark.parametrize("path", FLAGS_PATHS, ids=lambda p: p.name)
def test_deploy_flags_files_have_one_line_values(path: Path) -> None:
    assert layout_problems(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "text",
    [
        "--attribute-condition: >-\n  a == 'b' &&\n  c == 'd'\n",
        "--attribute-condition: |\n  a == 'b'\n",
        "--flag: first part\n  second part\n",
        '--flag: "opened and\n  closed later"\n',
        "--map:\n  key: >\n    folded\n",
        "--flag: bell\u0007here\n",
    ],
    ids=["folded", "literal", "plain-continuation", "open-quote", "folded-entry", "control"],
)
def test_layout_check_catches_multi_line_values(text: str) -> None:
    assert layout_problems(text) != []


def test_layout_check_accepts_the_allowed_shapes() -> None:
    text = (
        "# comment\n--a: one line\n--b:\n--map:\n  KEY: value\n  other.key: 'quoted'\n"
        '--c: "x && y"\n'
    )
    assert layout_problems(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "--attribute-condition: assertion.ref == 'refs/heads/main'\n",
        "--attribute-condition: 'assertion.ref == \"refs/heads/main\"'\n",
        "--attribute-condition: \"assertion.ref == 'a'\"\n"
        "--attribute-condition: \"assertion.ref == 'a'\"\n",
        "--attribute-condition: \"assertion.ref == 'a' || assertion.ref == 'b'\"\n",
        "--display-name: no condition\n",
    ],
    ids=["unquoted", "single-quoted", "two-lines", "or", "missing"],
)
def test_provider_parser_refuses_other_shapes(text: str) -> None:
    with pytest.raises(AssertionError):
        provider_rule(text)


def test_publish_workflow_matches_the_provider_rule() -> None:
    workflow, rule = _current()
    assert rule_problems(workflow, rule, WORKFLOW_REL) == []
    assert token_problems(workflow) == []


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        ("ref", "refs/heads/dev"),
        ("event_name", "push"),
        ("runner_environment", None),
        ("repository_id", "1"),
        ("repository_owner_id", "owner"),
        ("workflow_ref", f"someone/else/{WORKFLOW_REL}@refs/heads/main"),
        ("actor", "anyone"),
    ],
    ids=[
        "other-ref",
        "other-event",
        "runner-rule-dropped",
        "other-repository-id",
        "non-numeric-owner",
        "other-repository",
        "extra-claim",
    ],
)
def test_rule_check_catches_a_changed_condition(claim: str, value: str | None) -> None:
    workflow, rule = _current()
    changed = {k: v for k, v in rule.items() if k != claim}
    if value is not None:
        changed[claim] = value
    assert rule_problems(workflow, changed, WORKFLOW_REL) != []


def test_rule_check_catches_a_renamed_workflow_file() -> None:
    workflow, rule = _current()
    assert rule_problems(workflow, rule, ".github/workflows/publish.yml") != []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n"),
        ("runs-on: ubuntu-latest", "runs-on: self-hosted"),
    ],
    ids=["push-trigger", "self-hosted"],
)
def test_rule_check_catches_a_changed_workflow(old: str, new: str) -> None:
    workflow, rule = _current()
    assert old in workflow
    assert rule_problems(workflow.replace(old, new, 1), rule, WORKFLOW_REL) != []


BUILD_IF = "    if: ${{ github.ref == 'refs/heads/main' }}\n"
TOKEN_MUTATIONS = {
    "token-in-build": ("      contents: read\n", "      contents: read\n      id-token: write\n"),
    "quoted-write-in-build": (
        "      contents: read\n",
        "      contents: read\n      id-token: 'write'\n",
    ),
    "build-write-all": ("    permissions:\n      contents: read\n", "    permissions: write-all\n"),
    "top-level-write-all": ("permissions: {}\n", "permissions: write-all\n"),
    "capitalised-job-with-token": (
        "jobs:\n",
        "jobs:\n  Prep:\n    runs-on: ubuntu-latest\n    permissions:\n      id-token: write\n"
        "    steps:\n      - run: echo prep\n",
    ),
    "main-check-only-in-a-comment": (BUILD_IF, "    # " + BUILD_IF.lstrip()),
    "needs-removed": ("    needs: build\n", ""),
    "checkout-in-push": (
        "      - uses: actions/download-artifact@",
        "      - uses: <checkout>\n      - uses: actions/download-artifact@",
    ),
    "git-clone-in-push": (
        "          docker load -i",
        "          git clone https://x.invalid/r\n          docker load -i",
    ),
    "second-checkout-in-build": (
        "      - name: Build and smoke-test the image\n",
        "      - uses: <checkout>\n      - name: Build and smoke-test the image\n",
    ),
    "second-auth-in-push": (
        "      - name: Push and print the digest\n",
        "      - uses: <auth>\n        with:\n"
        "          token_format: access_token\n      - name: Push and print the digest\n",
    ),
    "credentials-file": ("create_credentials_file: false", "create_credentials_file: true"),
    "exported-variables": (
        "export_environment_variables: false",
        "export_environment_variables: true",
    ),
    "persisted-credentials": ("persist-credentials: false", "persist-credentials: true"),
    "unpinned": ("<upload>", "actions/upload-artifact@v7"),
}


def _fill_pins(text: str, workflow: str) -> str:
    """Replace <checkout>, <auth> and <upload> with the pinned `uses:` value from the workflow."""
    for placeholder, action in PIN_NAMES.items():
        if placeholder in text:
            pins = re.findall(rf"uses: ({re.escape(action)}@[0-9a-f]{{40}})", workflow)
            assert pins, f"{action} is not pinned in the workflow"
            text = text.replace(placeholder, pins[0])
    return text


@pytest.mark.parametrize("case", sorted(TOKEN_MUTATIONS))
def test_token_check_catches_a_changed_workflow(case: str) -> None:
    old, new = (_fill_pins(text, _current()[0]) for text in TOKEN_MUTATIONS[case])
    workflow, _ = _current()
    assert old in workflow
    assert token_problems(workflow.replace(old, new, 1)) != []
