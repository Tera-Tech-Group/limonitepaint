#!/usr/bin/env python3
"""Source contracts for packaging workflows.

The upstream nightly producer, signer and dispatcher are not in this tree.
Parser checks that used to read those files run on synthetic fixtures.
The live tree is checked against the local Norite release workflow.
"""
import json
from pathlib import Path
import re
import base64
import hashlib
import unittest

ROOT = Path(__file__).resolve().parents[1]
DISPATCHER = ROOT / ".github/workflows/nightly-dispatch.yml"
REMOVED_UPSTREAM_WORKFLOWS = (
    ".github/workflows/nightly.yml",
    ".github/workflows/nightly-sign.yml",
    ".github/workflows/nightly-dispatch.yml",
    ".github/nightly-signing-policy.json",
)
LOCAL_RELEASE_WORKFLOW = "release.yml"


def assert_removed_upstream_nightly(test):
    """The upstream nightly producer, signer, dispatcher and installed policy stay gone."""
    for relative in REMOVED_UPSTREAM_WORKFLOWS:
        test.assertFalse((ROOT / relative).exists(), relative)


def assert_nightly_serialization(source):
    """Fail closed unless this app's plain root concurrency block retains its contract.

    This is a deliberately narrow source guard, not a general YAML parser; actionlint
    still checks all other syntax. Expressions, aliases and alternate block shapes
    refuse rather than delegating queue-value validation to the old linter.
    """
    lines = source.splitlines()
    roots = [index for index, line in enumerate(lines) if line.startswith("concurrency:")]
    if len(roots) != 1 or lines[roots[0]] != "concurrency:":
        raise ValueError("one plain root concurrency block is required")
    values = {}
    for line in lines[roots[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        row = re.fullmatch(r"  (group|cancel-in-progress|queue): ([^#]+?)(?: +#.*)?", line)
        if row is None or row[1] in values:
            raise ValueError("malformed or duplicate nightly concurrency entry")
        values[row[1]] = row[2].rstrip()
    if values != {"group": "limonitepaint-nightly-release", "cancel-in-progress": "false", "queue": "max"}:
        raise ValueError("nightly serialization must use its stable group, max queue and no cancellation")


def literal_off(condition):
    expression = " ".join(condition.split())
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    if expression == "false":
        return True
    if not expression.startswith("false && "):
        return False
    # A top-level OR could override the leading false; parentheses must balance.
    expression = re.sub(r"'(?:''|[^'])*'", "''", expression)
    depth = 0
    for token in re.findall(r"\(|\)|\|\|", expression):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                return False
        elif depth == 0:
            return False
    return depth == 0


def job_conditions(jobs):
    """Each job-level `if:` as (block indicator or None, the whole expression YAML would read).

    A narrow source reader, not a YAML parser: every following line indented deeper than the
    job keys continues the value, for block scalars and plain multi-line scalars alike, so a
    continuation line can never hide from the guard checks.
    """
    lines = jobs.splitlines()
    found = []
    for index, line in enumerate(lines):
        head = re.fullmatch(r"    if:(?: (.*))?", line)
        if head is None:
            continue
        value = (head[1] or "").strip()
        continuation = []
        for follow in lines[index + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip(" ")) <= 4:
                break
            continuation.append(follow.strip())
        indicator = value if re.fullmatch(r"[>|][+-]?", value) else None
        parts = continuation if indicator else [value] + continuation
        found.append((indicator, " ".join(part for part in parts if part)))
    return found


NIGHTLY_PLATFORMS = ("windows-x86_64", "linux-x86_64", "macos-aarch64", "macos-x86_64")
# Each platform's one trust field in policy v3, and the public stable identity it must name.
NIGHTLY_TRUST = {
    "windows-x86_64": ("publisher_subject",
                       "CN=Learning Machines Inc, O=Learning Machines Inc, L=Atlanta, S=Georgia, C=US"),
    "linux-x86_64": ("fingerprint", "2B76741B414AAD6CD33E631213A005C0B9D7C3ED"),
    "macos-aarch64": ("apple_team_id", "DJ6XS33FX8"),
    "macos-x86_64": ("apple_team_id", "DJ6XS33FX8"),
}
LINUX_KEY = ROOT / ".github/nightly-linux-signing-key.asc"


def openpgp_primary_fingerprints(armored):
    """Return the v4 fingerprints of every primary public-key packet in one armored block.

    A narrow reader for the committed public key, not a general OpenPGP parser: anything
    other than one well-formed public-key block refuses.
    """
    lines = armored.strip().splitlines()
    if lines[:1] != ["-----BEGIN PGP PUBLIC KEY BLOCK-----"] or lines[-1:] != ["-----END PGP PUBLIC KEY BLOCK-----"]:
        raise ValueError("exactly one armored public key block is required")
    body = lines[1:-1]
    if "" not in body:
        raise ValueError("armor header separator missing")
    body = body[body.index("") + 1:]
    if not body or not body[-1].startswith("="):
        raise ValueError("armor checksum missing")
    data = base64.b64decode("".join(body[:-1]), validate=True)
    fingerprints, offset = [], 0
    while offset < len(data):
        header = data[offset]
        if not header & 0x80:
            raise ValueError("invalid packet header")
        if header & 0x40:
            tag, offset = header & 0x3F, offset + 1
            first = data[offset]
            if first < 192:
                length, offset = first, offset + 1
            elif first < 224:
                length, offset = ((first - 192) << 8) + data[offset + 1] + 192, offset + 2
            elif first == 255:
                length, offset = int.from_bytes(data[offset + 1:offset + 5], "big"), offset + 5
            else:
                raise ValueError("partial packet lengths are not a public key")
        else:
            tag, kind, offset = (header >> 2) & 0x0F, header & 0x03, offset + 1
            if kind == 3:
                raise ValueError("indeterminate packet length")
            size = 1 << kind
            length, offset = int.from_bytes(data[offset:offset + size], "big"), offset + size
        packet = data[offset:offset + length]
        if len(packet) != length:
            raise ValueError("truncated packet")
        if tag == 5 or tag == 7:
            raise ValueError("secret key material must never be committed")
        if tag == 6:
            if packet[:1] != b"\x04":
                raise ValueError("only v4 primary keys are expected")
            fingerprints.append(hashlib.sha1(b"\x99" + length.to_bytes(2, "big") + packet).hexdigest().upper())
        offset += length
    return fingerprints


def producer_platforms(source):
    """Read the one producer job's literal platform list; a narrow source guard, not YAML.

    One producer run builds every listed platform for one all-or-nothing release, so the
    list must be a compact JSON list of distinct known platforms that keeps Windows.
    """
    rows = re.findall(r"(?m)^      platforms: (.*)$", source)
    if len(rows) != 1:
        raise ValueError("exactly one producer platform list is required")
    literal = re.fullmatch(r"'(\[[^']*\])'", rows[0])
    if literal is None:
        raise ValueError("the platform list must be one single-quoted literal")
    platforms = json.loads(literal[1])
    if not isinstance(platforms, list) or json.dumps(platforms, separators=(",", ":")) != literal[1]:
        raise ValueError("the platform list must be compact JSON")
    if len(set(platforms)) != len(platforms) or not set(platforms) <= set(NIGHTLY_PLATFORMS):
        raise ValueError("platforms must be distinct known nightly targets")
    if "windows-x86_64" not in platforms:
        raise ValueError("the Windows row stays in the producer")
    if ("macos-aarch64" in platforms) != ("macos-x86_64" in platforms):
        raise ValueError("the producer must build both macOS architectures together")
    return platforms


# The pinned nightly-apps.json LimonitePaint row has Windows, Linux and macOS targets.
# These are the corresponding names from the pinned nightly_signer_settings.py.
NIGHTLY_SIGNER_SECRETS = {
    "APPLE_CERTIFICATE", "APPLE_CERTIFICATE_PASSWORD", "APPLE_ID", "APPLE_PASSWORD",
    "APPLE_TEAM_ID", "KEYCHAIN_PASSWORD", "LINUX_SIGNING_KEY", "AZURE_CERT_PROFILE",
    "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "AZURE_SIGNING_ACCOUNT",
    "AZURE_SIGNING_ENDPOINT", "AZURE_TENANT_ID",
}


def assert_nightly_caller_secrets(source, signer):
    """Check the callers' plain block layout without adding a YAML dependency to CI.

    This is a narrow source guard, not a YAML parser. Noncanonical job/key syntax
    fails closed; the shared signer preflight separately parses YAML.
    """
    lines = [line for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    roots = [line for line in lines if line == line.lstrip()]
    if (not roots or roots[-1] != "jobs:" or
            any(not re.fullmatch(r"(?:name|on|permissions|concurrency):(?: .*)?", line)
                for line in roots[:-1])):
        raise ValueError("expected one plain root jobs block")
    job = "release" if signer else "unsigned"
    start = lines.index("jobs:")
    if any(re.search(r"\bsecrets\b", line, re.IGNORECASE) for line in lines[:start]):
        raise ValueError("no secret references outside the signer mapping")
    if lines[start + 1:start + 2] != [f"  {job}:"]:
        raise ValueError(f"expected one plain {job} job")
    keys, mapping = set(), {}
    field = None
    for line in lines[start + 2:]:
        if not line.startswith("      "):
            match = re.fullmatch(r"    (if|permissions|uses|with|secrets):(?: .+)?", line)
            if match is None or match[1] in keys:
                raise ValueError("expected unique plain caller job keys and no environment binding")
            field = match[1]
            keys.add(field)
            if field == "secrets" and (not signer or line != "    secrets:"):
                raise ValueError("only the signer may declare a plain secrets mapping")
        elif field == "secrets":
            match = re.fullmatch(r"      ([A-Z][A-Z0-9_]*): \$\{\{ secrets\.([A-Z][A-Z0-9_]*) \}\}", line)
            if match is None or match[1] in mapping:
                raise ValueError("expected unique literal secret references")
            mapping[match[1]] = match[2]
            continue
        if field != "secrets" and re.search(r"\bsecrets\b", line, re.IGNORECASE):
            raise ValueError("no secret references outside the signer mapping")
    if signer and mapping != {name: name for name in NIGHTLY_SIGNER_SECRETS}:
        raise ValueError("the signer must forward exactly the target-specific same-name references")


def retired_signer_source():
    """Fixture for the retired shared-signer caller. Not a workflow in this tree."""
    secrets = "".join(
        f"      {name}: ${{{{ secrets.{name} }}}}\n" for name in sorted(NIGHTLY_SIGNER_SECRETS))
    return (
        "name: Nightly sign\n"
        "on:\n"
        "  workflow_dispatch:\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  release:\n"
        "    if: false\n"
        "    permissions:\n"
        "      contents: read\n"
        "    uses: storytold/craft-common-actions/.github/workflows/nightly-release.yml@main\n"
        "    with:\n"
        "      app-name: limonitepaint\n"
        "    secrets:\n"
        + secrets
    )


def synthetic_signer_concurrency():
    """The retired signer's root concurrency block, as a fixture rather than a file."""
    return (
        "name: Sign\n"
        "concurrency:\n"
        "  group: limonitepaint-nightly-release\n"
        "  cancel-in-progress: false\n"
        "  queue: max\n"
        "jobs:\n"
        "  release:\n"
    )


def retired_unsigned_source():
    """Fixture for the retired unsigned producer caller. Not a workflow in this tree."""
    return (
        "name: Nightly\n"
        "on:\n"
        "  workflow_dispatch:\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  unsigned:\n"
        "    if: false\n"
        "    permissions:\n"
        "      contents: read\n"
        "    uses: storytold/craft-common-actions/.github/workflows/nightly-unsigned.yml@main\n"
        "    with:\n"
        "      app-name: limonitepaint\n"
    )


class NightlyCallerSecrets(unittest.TestCase):
    def test_signer_forwards_exactly_the_target_specific_secret_names(self):
        assert_nightly_caller_secrets(retired_signer_source(), signer=True)

    def test_unsigned_caller_has_no_secret_inputs(self):
        assert_nightly_caller_secrets(retired_unsigned_source(), signer=False)

    def test_signer_refuses_noncanonical_or_mismatched_forwarding(self):
        source = retired_signer_source()
        start = "    secrets:\n"
        key = "      LINUX_SIGNING_KEY: ${{ secrets.LINUX_SIGNING_KEY }}\n"
        self.assertIn(start, source)
        self.assertIn(key, source)
        for case, bad in {
            "missing": source.replace(key, ""),
            "extra": source.replace(key, key + "      UNUSED: ${{ secrets.UNUSED }}\n"),
            "different name": source.replace(key, key.replace("secrets.LINUX_SIGNING_KEY", "secrets.APPLE_ID")),
            "duplicate name": source.replace(key, key + key),
            "duplicate map": source.replace(start, start + start),
            "inherit": source.replace(start, "    secrets: inherit\n"),
            "YAML anchor": source.replace(start, "    secrets: &forwarded\n"),
            "YAML alias": source.replace(key, key.replace("${{ secrets.LINUX_SIGNING_KEY }}", "*forwarded")),
            "environment binding": source.replace(start, "    environment: release\n" + start),
        }.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                assert_nightly_caller_secrets(bad, signer=True)

    def test_unsigned_refuses_a_secret_map_or_reference(self):
        source = retired_unsigned_source()
        for extra in ("    secrets: inherit\n", "    secrets: {}\n", "    'secrets': {}\n",
                      "      unintended: ${{ secrets['UNUSED'] }}\n"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                assert_nightly_caller_secrets(source + extra, signer=False)

    def test_upstream_nightly_callers_are_not_in_this_tree(self):
        assert_removed_upstream_nightly(self)


class DispatchBoundary(unittest.TestCase):
    """The upstream nightly-dispatch workflow is not part of this tree."""

    def test_nightly_dispatch_workflow_stays_removed(self):
        self.assertFalse(DISPATCHER.exists())
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            self.assertNotIn("nightly-sign.yml/dispatches", path.read_text(), path.name)


class TrustedSourcePreparation(unittest.TestCase):
    def test_sonar_classifies_only_the_exact_test_runners(self):
        source = (ROOT / "sonar-project.properties").read_text()
        self.assertEqual(re.findall(r"(?m)^sonar.sources=(.*)$", source), ["."])
        self.assertEqual(re.findall(r"(?m)^sonar.tests=(.*)$", source), ["packaging,tests/regression"])
        inclusions = re.findall(r"(?m)^sonar.test.inclusions=(.*)$", source)
        self.assertEqual(len(inclusions), 1)
        entries = inclusions[0].split(",")
        expected = {
            "packaging/macos/nightly_plist_tests.py",
            "packaging/macos/nightly_sign_tests.py",
            "packaging/nightly-archive-tests.py",
            "packaging/nightly-release-tests.py",
            "packaging/nightly-tests.py",
            "packaging/windows/nightly-package-tests.ps1",
            "packaging/windows/nightly-signing-tests.ps1",
            "tests/regression/automation_release.py",
            "tests/regression/autosave_recovery.py",
            "tests/regression/brush_pressure.py",
            "tests/regression/document_smoke.py",
            "tests/regression/editor_release.py",
            "tests/regression/psd_live_shape.py",
            "tests/regression/workspace_release.py",
        }
        self.assertEqual(set(entries), expected, "use explicit paths to packaging fixtures and release tests")
        self.assertEqual(len(entries), len(expected), "duplicate test classification")

    def test_policy_example_keeps_explicit_v3_and_no_actor_authority(self):
        policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        expected = {"schema", "repository", "repository_id", "producer_workflow_id",
                    "producer_workflow_path", "producer_tooling_revision", "producer_workflow_ref",
                    "signer_workflow_path", "signer_tooling_revision", "release_branch", "manual_actors",
                    "automatic_signer_actors", "max_age_seconds", "candidate_policy",
                    "max_artifact_bytes", "platforms"}
        self.assertEqual(set(policy), expected, "no single-platform v2 fields or implicit migration")
        self.assertEqual(policy["schema"], "craft-nightly-release-policy/v3")
        self.assertEqual(policy["manual_actors"], [])
        self.assertEqual(policy["automatic_signer_actors"], [])
        for key in ("repository_id", "producer_workflow_id", "producer_tooling_revision",
                    "producer_workflow_ref", "signer_tooling_revision", "max_age_seconds",
                    "max_artifact_bytes"):
            with self.subTest(unresolved=key):
                self.assertIsNone(policy[key], "the example must not invent production authority")

    def test_policy_platforms_are_exactly_what_the_producer_builds(self):
        # The producer workflow is gone. The example still names the four retired platforms.
        self.assertFalse((ROOT / ".github/workflows/nightly.yml").exists())
        policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        self.assertEqual(set(policy["platforms"]), set(NIGHTLY_PLATFORMS))
        for platform, row in policy["platforms"].items():
            field, _ = NIGHTLY_TRUST[platform]
            with self.subTest(platform=platform):
                expected_keys = {"unsigned_artifact_name", "trust", "package_formats"} if platform == "linux-x86_64" and "package_formats" in row else {"unsigned_artifact_name", "trust"}
                self.assertEqual(set(row), expected_keys)
                self.assertEqual(set(row["trust"]), {field}, "each platform has only its own trust anchor")

    def test_candidate_example_has_exact_v3_fields_without_provider_scope_claim(self):
        candidate = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())["candidate_policy"]
        self.assertEqual(set(candidate), {"schema", "epoch", "repository", "branch", "required_workflows", "sonar"})
        self.assertEqual(candidate["schema"], "craft-nightly-candidate-policy/v3")
        self.assertIsNone(candidate["required_workflows"])
        self.assertEqual(set(candidate["sonar"]), {"organization", "project", "app_id", "check_name",
                         "details_url", "issue_types", "accepted_conditions", "required_conditions", "debt"})
        self.assertTrue(all(value is None for value in candidate["sonar"].values()), "real identity/debt is unresolved")

    def test_scheduled_dispatch_watches_producer_on_main(self):
        self.assertFalse(DISPATCHER.exists())
        self.assertFalse((ROOT / ".github/workflows/nightly.yml").exists())
        release = (ROOT / ".github/workflows/release.yml").read_text()
        events = release.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertNotIn("schedule:", events, "the local release workflow is not on a cron")

    def test_one_producer_and_one_signer_job_carry_every_platform(self):
        for name in ("nightly.yml", "nightly-sign.yml"):
            self.assertFalse((ROOT / ".github/workflows" / name).exists(), name)
        release = (ROOT / ".github/workflows/release.yml").read_text().split("\njobs:\n", 1)[1]
        jobs = re.findall(r"(?m)^  ([^\s#][^:]*):", release)
        self.assertIn("windows", jobs)
        self.assertIn("windows-unsigned", jobs)
        self.assertNotIn("unsigned", jobs)
        self.assertNotRegex(release, r"(?m)^\s*platforms?:")

    def test_malformed_or_narrowed_platform_lists_are_rejected(self):
        current = "platforms: '[\"windows-x86_64\",\"linux-x86_64\",\"macos-aarch64\",\"macos-x86_64\"]'"
        source = "jobs:\n  unsigned:\n    with:\n      " + current + "\n"
        self.assertEqual(producer_platforms(source), list(NIGHTLY_PLATFORMS))
        for new in ("platforms: '[\"linux-x86_64\"]'",
                    "platforms: '[\"linux-x86_64\",\"macos-aarch64\"]'",
                    "platforms: '[\"windows-x86_64\",\"linux-x86_64\",\"linux-x86_64\"]'",
                    "platforms: '[\"windows-x86_64\",\"macos-x86_64\"]'",
                    "platforms: '[\"windows-x86_64\",\"linux-arm64\"]'",
                    "platforms: '[\"windows-x86_64\", \"linux-x86_64\"]'",
                    "platforms: [\"windows-x86_64\",\"linux-x86_64\"]",
                    "platforms: ${{ vars.NIGHTLY_PLATFORMS }}",
                    "platforms: '{\"windows-x86_64\":1}'",
                    current + "\n      " + current):
            with self.subTest(change=new), self.assertRaises(ValueError):
                producer_platforms(source.replace(current, new))
        with self.assertRaises(ValueError):
            producer_platforms(source.replace("      " + current + "\n", ""))

    def test_continuation_lines_of_any_scalar_form_reach_the_guard_checks(self):
        source = (
            "name: Dispatch\n"
            "on:\n"
            "  workflow_run:\n"
            "permissions:\n"
            "  contents: read\n"
            "jobs:\n"
            "  dispatch:\n"
            "    if: >-\n"
            "      false && github.event_name == 'workflow_run'\n"
        )
        guard = re.search(r"(?m)^    if: >-\n(?:      [^\n]*\n)+", source)[0]
        for replacement in ("    if: false && github.event_name == 'workflow_run'\n      || true\n",
                            "    if: false && github.event_name == 'workflow_run'\n     || true\n",
                            "    if: >-\n      false && github.event_name == 'workflow_run'\n        || true\n",
                            "    if: |\n      false && github.event_name == 'workflow_run'\n      || true\n"):
            jobs = source.replace(guard, replacement).split("\njobs:\n", 1)[1]
            with self.subTest(replacement=replacement):
                (_, expression), = job_conditions(jobs)
                self.assertTrue(expression.endswith("|| true"))
                self.assertFalse(literal_off(expression))

    def test_dormancy_guard_rejects_activation_and_top_level_or(self):
        for condition in ("true", "vars.ENABLE_NIGHTLY", "false || true", "false && true || true",
                          "false && (true || true", "false && true) || true"):
            with self.subTest(condition=condition):
                self.assertFalse(literal_off(condition))
        self.assertTrue(literal_off("${{ false }}"))
        self.assertTrue(literal_off("false && (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')"))

    def test_nightly_workflow_triggers_and_schedule(self):
        assert_removed_upstream_nightly(self)
        release = (ROOT / ".github/workflows/release.yml").read_text()
        events = release.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        triggers = [line for line in events.splitlines() if line.startswith("  ")
                    and not line.startswith("   ") and line.strip() and not line.lstrip().startswith("#")]
        self.assertEqual(triggers, ["  push:", "  workflow_dispatch:"])
        self.assertNotIn("schedule:", events)

    def test_signer_serialization_contract_is_enforced(self):
        assert_nightly_serialization(synthetic_signer_concurrency())
        release = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertIn(
            "concurrency:\n  group: release-${{ github.ref }}\n  cancel-in-progress: false\n",
            release,
        )
        self.assertNotIn("\n  queue:", release)

    def test_weakened_or_malformed_serialization_is_rejected(self):
        source = synthetic_signer_concurrency()
        for old, new in (
            ("queue: max", "queue: single"),
            ("queue: max", "queue: invalid"),
            ("queue: max", "queue: ${{ github.run_id }}"),
            ("queue: max", "queue:"),
            ("queue: max", "queue: max\n  queue: single"),
            ("cancel-in-progress: false", "cancel-in-progress: true"),
            ("cancel-in-progress: false", "cancel-in-progress: ${{ github.event_name == 'push' }}"),
            ("cancel-in-progress: false\n", ""),
            ("group: limonitepaint-nightly-release", "group: ${{ github.run_id }}"),
            ("group: limonitepaint-nightly-release", "group: release-${{ github.ref }}"),
            ("concurrency:\n", "concurrency: ${{ github.run_id }}\n"),
            ("concurrency:\n", "  concurrency:\n"),
        ):
            with self.subTest(change=new), self.assertRaises(ValueError):
                assert_nightly_serialization(source.replace(old, new))

    def test_no_cache_actions_or_cache_setup_options_in_app_trusted_closure(self):
        # The trusted nightly closure was removed. Nothing in this tree may
        # bring those workflows, or a shared craft-common-actions callee, back.
        assert_removed_upstream_nightly(self)
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            self.assertNotIn("storytold/craft-common-actions", path.read_text(), path.name)

    def test_generic_closure_recognizes_environment_keys_in_each_caller(self):
        source = "jobs:\n  unsigned:\n    runs-on: ubuntu-latest\n    if: >-\n      false\n"
        job_field = "    if: >-\n"
        self.assertEqual(workflow_environment_problems(source), [])
        for key in ("environment:", "environment :"):
            with self.subTest(key=key):
                with_binding = source.replace(job_field, f"    {key} release\n" + job_field, 1)
                self.assertNotEqual(source, with_binding)
                self.assertRegex("\n".join(workflow_environment_problems(with_binding)),
                                 r"(?m)^line \d+: direct environment key$")

    def test_generic_closure_ignores_environment_text_in_dispatch_script(self):
        source = "jobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          import json\n"
        with_annotation = source.replace(
            "          import json\n",
            '          environment : str = "release"\n          import json\n',
            1,
        )
        self.assertNotEqual(source, with_annotation)
        self.assertEqual(workflow_environment_problems(with_annotation), [])


class NightlyTrustAnchors(unittest.TestCase):
    """The public stable identities each platform's signed nightly must carry (all four platforms)."""

    def setUp(self):
        self.policy = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())

    def test_each_platform_row_names_its_fixed_artifact_kind_and_stable_identity(self):
        self.assertEqual(set(self.policy["platforms"]), set(NIGHTLY_TRUST))
        for platform, (field, value) in NIGHTLY_TRUST.items():
            row = self.policy["platforms"][platform]
            with self.subTest(platform=platform):
                self.assertEqual(row["unsigned_artifact_name"], f"nightly-unsigned-{platform}",
                                 "the artifact kind is fixed by platform, never a caller pattern")
                self.assertEqual(row["trust"], {field: value}, "trust must be stable's public identity")

    def test_trust_values_have_the_shapes_the_shared_signer_accepts(self):
        rows = self.policy["platforms"]
        self.assertRegex(rows["macos-aarch64"]["trust"]["apple_team_id"], r"^[A-Z0-9]{10}$")
        self.assertRegex(rows["linux-x86_64"]["trust"]["fingerprint"], r"^[0-9A-F]{40}$")
        subject = rows["windows-x86_64"]["trust"]["publisher_subject"]
        self.assertTrue(0 < len(subject) <= 2048 and not set(subject) & {"\r", "\n", "\0"})

    def test_committed_linux_key_is_exactly_the_one_stable_public_key(self):
        self.assertFalse(LINUX_KEY.is_symlink(), "the key file must be a regular committed file")
        armored = LINUX_KEY.read_text(encoding="ascii")
        self.assertEqual(armored.count("-----BEGIN PGP"), 1, "exactly one armored block")
        self.assertEqual(openpgp_primary_fingerprints(armored), [NIGHTLY_TRUST["linux-x86_64"][1]],
                         "exactly one primary key, and it is the stable release key the policy trusts")

    def test_key_reader_refuses_secret_or_extra_material(self):
        armored = LINUX_KEY.read_text(encoding="ascii")
        for change in (armored.replace("PUBLIC KEY BLOCK", "PRIVATE KEY BLOCK"),
                       armored.replace("-----END PGP PUBLIC KEY BLOCK-----\n", ""),
                       "Comment: extra\n" + armored):
            with self.subTest(change=change[:40]), self.assertRaises(ValueError):
                openpgp_primary_fingerprints(change)

    def test_both_callers_use_one_shared_pin_in_uses_and_tooling_revision(self):
        for name in ("nightly.yml", "nightly-sign.yml"):
            self.assertFalse((ROOT / ".github/workflows" / name).exists(), name)
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            self.assertNotIn("storytold/craft-common-actions", path.read_text(), path.name)


def job_block(source, job):
    match = re.search(rf"(?ms)^  {re.escape(job)}:\n(.*?)(?=^  [^ \n#]|\Z)", source)
    if match is None:
        raise AssertionError(f"missing job {job}")
    return match.group(1)


class NightlyEnabledCallers(unittest.TestCase):
    """The local release workflow is the only job set that may bind environment: release."""

    def test_enabled_jobs_keep_exact_context_guards(self):
        release = (ROOT / ".github/workflows" / LOCAL_RELEASE_WORKFLOW).read_text()
        self.assertNotIn("nightly-signer", release)
        self.assertNotIn("storytold/craft-common-actions", release)
        self.assertNotIn("manual-actors:", release)
        environments = re.findall(r"(?m)^    environment:.*$", release)
        self.assertTrue(environments)
        self.assertTrue(all(line == "    environment: release" for line in environments))
        for job in ("windows", "macos", "macos-universal", "linux", "linux-riscv64", "flatpak", "publish"):
            with self.subTest(job=job):
                self.assertIn("    environment: release\n", job_block(release, job))
        for job in ("windows-unsigned", "web", "freebsd"):
            with self.subTest(job=job):
                self.assertNotIn("environment:", job_block(release, job))
        self.assertNotIn("secrets.", job_block(release, "windows-unsigned"))


def producer_web_packages(source):
    """Accept the producer's canonical literal input syntax; reject ambiguous keys."""
    lines = source.splitlines()
    inputs = [i for i, line in enumerate(lines) if line == "    with:"]
    if len(inputs) != 1:
        raise ValueError("producer must have one literal with: block")
    values = {}
    for line in lines[inputs[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(line) - len(line.lstrip(" ")) <= 4:
            break
        entry = re.fullmatch(r"      ([a-z][a-z0-9-]*): (.+)", line)
        if not entry or entry[1] in values:
            raise ValueError("producer inputs must use distinct plain keys")
        values[entry[1]] = entry[2]
    setting = values.get("web-packages", "false")
    if setting not in ("true", "false"):
        raise ValueError("web-packages must use a literal true or false")
    return setting == "true"


class NightlyInstalledPolicy(unittest.TestCase):
    """Norite does not install the upstream nightly signing policy."""

    def test_exact_v3_fields_and_repository_identity(self):
        assert_removed_upstream_nightly(self)

    def test_producer_web_setting_rejects_noncanonical_keys(self):
        caller = "    with:\n      app-name: limonitepaint\n"
        self.assertFalse(producer_web_packages(caller))
        self.assertFalse(producer_web_packages(caller + "      web-packages: false\n"))
        self.assertTrue(producer_web_packages(caller + "      web-packages: true\n"))
        for spelling in ('"web-packages"', "'web-packages'"):
            with self.subTest(spelling=spelling), self.assertRaisesRegex(ValueError, "plain keys"):
                producer_web_packages(caller + f"      {spelling}: true\n")
        with self.assertRaisesRegex(ValueError, "plain keys"):
            producer_web_packages("    with:\n     web-packages: true\n")


SIGNER_BRANCH = "nightly-signer"
SHARED = "storytold/craft-common-actions/.github/workflows/"


def app_workflows():
    return {path.name: path.read_text() for path in sorted((ROOT / ".github/workflows").glob("*.y*ml"))}


WORKFLOW_KEY = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s'"#{}\[\],:&*!|>%@`?-][^:#,{}]*?|-[^\s:#][^:#,{}]*?)\s*:(?:\s+(.*))?$''')


def _workflow_key(text):
    if text.startswith('"'):
        return None if "\\" in text else text[1:-1]
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    return text


def _workflow_value(text):
    """A one-line scalar value without its comment and quotes; None when escaped or unterminated."""
    text = text.strip()
    if text.startswith('"'):
        quoted = re.match(r'"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$', text)
        return None if quoted is None or "\\" in quoted.group(1) else quoted.group(1)
    if text.startswith("'"):
        quoted = re.match(r"'((?:[^']|'')*)'\s*(?:#.*)?$", text)
        return None if quoted is None else quoted.group(1).replace("''", "'")
    return re.split(r"\s+#", text, maxsplit=1)[0].strip()


def _strip_comment(text):
    """(text without its comment, unterminated) using a quote-aware scan.

    As in YAML, a quote opens a quoted scalar only where a scalar starts (line start or after
    `:`, `-`, `,`, `{` or `[`), and a `#` starts a comment only outside quotes, at the start or
    after whitespace.
    """
    quote, index = None, 0
    while index < len(text):
        char = text[index]
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
        elif quote == "'":
            if char == "'":
                if text[index + 1:index + 2] == "'":
                    index += 2
                    continue
                quote = None
        elif char in "\"'" and text[:index].rstrip()[-1:] in ("", ":", "-", ",", "{", "["):
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t"):
            return text[:index].rstrip(), False
        index += 1
    return text.rstrip(), quote is not None


FLOW_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'")
FLOW_FORBIDDEN_KEYS = {"environment", "uses"}


def workflow_entries(source):
    """Every mapping entry in a workflow, plus the YAML forms this reader refuses.

    A narrow reader, not a YAML parser (none ships with the runner's Python). Each entry is
    (line, key, value, multiline): plain, single- and double-quoted keys and one-line values in
    block and simple one-line flow mappings. Block scalar bodies are skipped, and an entry whose
    value is a block scalar or continues on the next lines is marked multiline. It refuses whatever
    could hide a key from it: escaped double-quoted keys, explicit `?` keys, merge keys, anchors,
    aliases, tags, tab indentation and nested or multi-line flow.
    """
    lines = source.splitlines()
    entries, refused, block = [], [], None

    def continues(index, indent):
        for follow in lines[index + 1:]:
            stripped = follow.strip()
            if not stripped or stripped.startswith("#"):
                continue
            deeper = len(follow) - len(follow.lstrip(" ")) > indent
            return deeper and not stripped.startswith("- ") and WORKFLOW_KEY.match(stripped) is None
        return False

    for index, raw in enumerate(lines):
        number = index + 1
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" "))
        if block is not None:
            if not stripped or indent > block:
                continue
            block = None
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in raw[:indent + 1]:
            refused.append(f"line {number}: tab indentation"); continue
        body, unterminated = _strip_comment(stripped)
        if unterminated:
            refused.append(f"line {number}: unterminated or multi-line quoted scalar"); continue
        if not body:
            continue
        while body.startswith("- "):
            body = body[2:].lstrip()
        if body == "?" or body.startswith("? "):
            refused.append(f"line {number}: explicit key"); continue
        match = WORKFLOW_KEY.match(body)
        value = body
        if match is not None:
            key, value = _workflow_key(match.group(1)), match.group(2) or ""
            if key is None:
                refused.append(f"line {number}: escaped double-quoted key"); continue
            if key == "<<":
                refused.append(f"line {number}: merge key"); continue
        plain = re.sub(r"\$\{\{.*?\}\}", "", value).strip()
        bare = re.sub(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^']|'')*'", "''", plain)
        if re.match(r"[&*!]", plain):
            refused.append(f"line {number}: anchor, alias or tag")
        is_block = re.fullmatch(r"[|>][0-9+-]*", plain) is not None
        if match is not None:
            entries.append((number, key, _workflow_value(value),
                            is_block or ((value == "" or not is_block) and continues(index, indent))))
        if "{" in bare and bare != "{}":
            flow = re.fullmatch(r"\{([^{}\[\]]*)\}", FLOW_QUOTED.sub("''", value.strip()))
            if any(set(scalar[1:-1]) & set("#{}[],") for scalar in FLOW_QUOTED.findall(value)):
                refused.append(f"line {number}: flow mapping quoted scalar with # or flow punctuation")
            elif flow is None:
                refused.append(f"line {number}: nested or multi-line flow mapping")
            elif not re.fullmatch(r"\{([^{}\[\]]*)\}", value.strip()):
                refused.append(f"line {number}: nested or multi-line flow mapping")
            else:
                for item in flow.group(1).split(","):
                    entry = WORKFLOW_KEY.match(item.strip())
                    key = _workflow_key(entry.group(1)) if entry else None
                    if key is None:
                        refused.append(f"line {number}: unreadable flow mapping entry")
                    elif key in FLOW_FORBIDDEN_KEYS:
                        refused.append(f"line {number}: {key} in a flow mapping (must be block style)")
                    else:
                        entries.append((number, key, _workflow_value(entry.group(2) or ""), False))
        if match is not None and is_block:
            block = indent
    return entries, refused


def workflow_keys(source):
    """(line, key) for every mapping entry, plus the refused YAML forms."""
    entries, refused = workflow_entries(source)
    return [(number, key) for number, key, _, _ in entries], refused


def workflow_environment_problems(source):
    keys, refused = workflow_keys(source)
    return refused + [f"line {line}: direct environment key" for line, key in keys if key.casefold() == "environment"]


INSPECTED_KEYS = {"environment", "uses"}


def trust_closure_problems(workflows):
    """Scan app workflows. Empty when this tree matches the local Norite release.

    release.yml may bind the one-line environment value ``release``. No other
    workflow may bind an environment. The removed upstream nightly workflows
    must not come back, and no workflow may call storytold/craft-common-actions.
    Every key comes from workflow_entries(), never a regex over the raw text.
    """
    problems = []
    removed = {Path(relative).name for relative in REMOVED_UPSTREAM_WORKFLOWS}
    for name in sorted(removed & set(workflows)):
        problems.append(f"{name} is not part of the Norite release workflows")
    for name, source in workflows.items():
        entries, refused = workflow_entries(source)
        problems.extend(name + " uses YAML the scan cannot read (" + reason + ")" for reason in refused)
        for number, key, value, multiline in entries:
            if key not in INSPECTED_KEYS:
                continue
            if key == "environment":
                allowed = name == LOCAL_RELEASE_WORKFLOW and not multiline and value == "release"
                if not allowed:
                    problems.append(f"{name} binds an environment directly (line {number})")
                continue
            if value is None or multiline:
                problems.append(f"{name} has a uses value the scan cannot read (line {number})")
                continue
            if re.search(r"craft-common-actions", value, re.IGNORECASE):
                problems.append(f"{name} calls storytold/craft-common-actions (line {number})")
    return problems


class NightlySignerBranchTrustClosure(unittest.TestCase):
    """Only the local release workflow may bind environment: release."""

    def test_trust_closure_scan_passes_on_this_tree(self):
        self.assertEqual(trust_closure_problems(app_workflows()), [])

    def test_trust_closure_scan_refuses_each_route_into_an_environment(self):
        tree = app_workflows()
        bad = {
            "a workflow binds an environment": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    environment: release\n"},
            "a double-quoted environment key": {**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environment": release\n'},
            "a single-quoted environment key": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    'environment' : release\n"},
            "an environment mapping": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    environment:\n      name: release\n"},
            "an environment in a flow mapping": {**tree, "extra.yml": "jobs:\n  x: {runs-on: ubuntu-latest, environment: release}\n"},
            "an escaped key": {**tree, "extra.yml": 'jobs:\n  x:\n    runs-on: ubuntu-latest\n    "environ\\u006dent": release\n'},
            "a merge key": {**tree, "extra.yml": "base: &b\n  runs-on: ubuntu-latest\njobs:\n  x:\n    <<: *b\n"},
            "an explicit key": {**tree, "extra.yml": "jobs:\n  x:\n    ? environment\n    : release\n"},
            "a nested flow mapping": {**tree, "extra.yml": "jobs:\n  x: {steps: [{run: a}]}\n"},
            "a double-quoted uses key copying the signer": {**tree, "extra.yml": 'jobs:\n  x:\n    "uses": ' + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a single-quoted uses key": {**tree, "extra.yml": "jobs:\n  x:\n    'uses': " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a quoted uses value": {**tree, "extra.yml": 'jobs:\n  x:\n    uses: "' + SHARED + "nightly-release.yml@" + "a" * 40 + '"\n'},
            "uses in a flow mapping": {**tree, "extra.yml": "jobs:\n  x: {uses: " + SHARED + "nightly-release.yml@" + "a" * 40 + "}\n"},
            "a differently cased owner": {**tree, "extra.yml": "jobs:\n  x:\n    uses: Storytold/Craft-Common-Actions/.github/workflows/nightly-release.yml@" + "a" * 40 + "\n"},
            "a folded uses value": {**tree, "extra.yml": "jobs:\n  x:\n    uses: >-\n      " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a continued uses value": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "\n      nightly-release.yml@" + "a" * 40 + "\n"},
            "a quoted second signer call": {**tree, "extra.yml": "jobs:\n  again:\n    \"uses\": " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "the local release workflow binds another environment": {**tree, "release.yml": tree["release.yml"].replace("    environment: release\n", "    environment: production\n", 1)},
            "a hash inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "a} # b", runs-on: ubuntu-latest, environment: release, steps: []}\n'},
            "a single-quoted hash in a flow scalar": {**tree, "extra.yml": "jobs:\n  x: {name: 'a # b', runs-on: ubuntu-latest}\n"},
            "a comma inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "a, environment: release", runs-on: ubuntu-latest}\n'},
            "a bracket inside a quoted flow scalar": {**tree, "extra.yml": 'jobs:\n  x: {name: "[a]", runs-on: ubuntu-latest}\n'},
            "an unterminated quote": {**tree, "extra.yml": 'jobs:\n  x:\n    name: "a\n      b"\n    runs-on: ubuntu-latest\n'},
            "environment in any flow mapping": {**tree, "extra.yml": "jobs:\n  x:\n    runs-on: ubuntu-latest\n    with: {environment: release}\n"},
            "uses in any flow mapping": {**tree, "extra.yml": "jobs:\n  x:\n    steps:\n      - {uses: actions/checkout@v4}\n"},
            "another caller of the signer": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "nightly-release.yml@" + "a" * 40 + "\n"},
            "a signer caller on a non-main branch or tag ref": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "nightly-release.yml@v1\n"},
            "a new stable release caller": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "release.yml@main\n"},
            "a stable caller on a branch or tag ref": {**tree, "extra.yml": "jobs:\n  x:\n    uses: " + SHARED + "release.yml@v1\n"},
            "a restored upstream nightly workflow": {**tree, "nightly.yml": "name: Nightly\non:\n  workflow_dispatch:\njobs:\n  unsigned:\n    runs-on: ubuntu-latest\n"},
        }
        for label, workflows in bad.items():
            with self.subTest(case=label):
                self.assertTrue(trust_closure_problems(workflows))

    def test_signer_dispatch_guard_and_policy_name_the_same_branch(self):
        self.assertFalse((ROOT / ".github/workflows/nightly-sign.yml").exists())
        self.assertFalse(DISPATCHER.exists())
        release = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertNotIn(SIGNER_BRANCH, release)
        self.assertIn("branches: [release]", release)
        example = json.loads((ROOT / "docs/nightly-signing-policy.example.json").read_text())
        self.assertEqual(example["release_branch"], SIGNER_BRANCH)


if __name__ == "__main__":
    unittest.main(verbosity=2)
