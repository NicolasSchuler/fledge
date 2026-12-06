"""Redaction of secrets in report data and scrubbing of local directory paths.

Redaction hides secret values, credentials in URLs and private keys together with their repeats
elsewhere in the data, leaves ordinary text and structure unchanged, and fails closed beyond its
bounds; scrubbing replaces the home and temporary directories with generic labels.
"""

from __future__ import annotations

import json
import unittest
from typing import ClassVar
from unittest.mock import patch
from urllib.parse import quote

from latexprep.core.redaction import (
    LIMIT_REDACTION,
    REDACTED,
    local_directory_labels,
    redact_data,
    scrub_local_paths,
)


class RedactionTests(unittest.TestCase):
    """What :func:`redact_data` hides, what it keeps and where it fails closed."""

    def test_long_plain_tokens_and_marker_runs_remain_unchanged(self) -> None:
        value = {"text": "a" * 12000, "punctuation": "." * 12000, "markers": "?" * 12000}
        self.assertEqual(redact_data(value), value)

    def assert_hidden(self, result: object, *values: str) -> None:
        """Assert that none of ``values`` appears in the JSON form of ``result``.

        Args:
            result: The redacted data.
            *values: The secrets that must not appear.
        """
        serialized = json.dumps(result)
        for value in values:
            self.assertNotIn(value, serialized)

    def test_clean_tree_retains_types_values_and_original(self) -> None:
        original = {
            "findings": [{"rule": "pdf.metadata", "details": {"Title": "A useful result"}}],
            "settings": {"scan_secrets": True, "online_max_requests": 20},
            "optional": None,
            "size": 10.5,
            "tuple": ("title", "author"),
            "url": "https://example.org/paper?q=two%20words",
        }
        result = redact_data(original)
        self.assertEqual(result, original)
        self.assertIsNot(result, original)
        self.assertIsNot(result["findings"], original["findings"])
        result["findings"][0]["details"]["Title"] = "Changed copy"
        self.assertEqual(original["findings"][0]["details"]["Title"], "A useful result")

    def test_standalone_signatures_redact_complete_long_values(self) -> None:
        tokens = (
            "AKIA" + "A1" * 8,
            "ghp_" + "B2" * 20,
            "github_pat_" + "C3" * 20,
            "sk-proj-" + "D4" * 200,
            "xoxb-" + "E5" * 20,
        )
        result = redact_data({"log": "\n".join(tokens), "suggestion": tokens[-1]})
        self.assert_hidden(result, *tokens, "D4" * 30)
        self.assertEqual(result["suggestion"], REDACTED)

    def test_sensitive_nested_keys_redact_repeats_across_earlier_fields(self) -> None:
        token = "PrivateCredentialValue7235"
        original = {
            "findings": [
                {
                    "message": "Observed " + token,
                    "details": {"Author": token},
                    "suggestion": "Review " + token,
                }
            ],
            "changes": [{"diff": "+" + token}],
            "settings": {"nested": {"api_key": token, "password": "short-pass"}},
        }
        result = redact_data(original)
        self.assert_hidden(result, token, "short-pass")
        self.assertEqual(result["settings"]["nested"]["api_key"], REDACTED)
        self.assertEqual(original["settings"]["nested"]["api_key"], token)

    def test_secret_assignments_and_bearer_values_include_quoted_spaces(self) -> None:
        result = redact_data(
            {
                "log": "password='correct horse battery'\nAPI_KEY=abcdef123456\n"
                "Authorization: Bearer bearer-value-8675",
                "metadata": "correct horse battery / abcdef123456 / bearer-value-8675",
            }
        )
        self.assert_hidden(result, "correct horse battery", "abcdef123456", "bearer-value-8675")

    def test_escaped_and_unclosed_secret_assignments_do_not_leak(self) -> None:
        secret = "EscapedCredential8765"
        result = redact_data({"log": r"password=\"" + secret + r"\"", "metadata": secret})
        self.assert_hidden(result, secret)
        self.assertEqual(result["metadata"], REDACTED)
        self.assertEqual(redact_data({"log": 'password="unclosed secret'}), LIMIT_REDACTION)

    def test_url_userinfo_and_query_values_are_redacted_and_reused_values_removed(self) -> None:
        password = "Secret/with:punctuation"
        token = "QueryCredential77394"
        result = redact_data(
            {
                "settings": {
                    "urls": [
                        "https://username:"
                        + quote(password, safe="")
                        + "@example.org/paper?access_token="
                        + token
                        + "&page=2"
                    ]
                },
                "message": password + " " + token + " username",
            }
        )
        self.assert_hidden(result, password, quote(password, safe=""), token)
        # The user:password pair vanishes from the URL; a bare username is not secret.
        self.assertNotIn("username:", result["settings"]["urls"][0])
        self.assertEqual(result["message"], REDACTED + " " + REDACTED + " username")
        self.assertIn("example.org", result["settings"]["urls"][0])
        self.assertIn("page=2", result["settings"]["urls"][0])

    def test_encoded_query_keys_and_values_and_encoded_repeat_text(self) -> None:
        token = "Encoded Token / 7235"
        encoded = quote(token, safe="")
        result = redact_data(
            {
                "settings": {"url": "https://example.org/?%74oken=" + encoded},
                "metadata": token,
                "log": encoded,
            }
        )
        self.assert_hidden(result, token, encoded, "7235")
        self.assertEqual(result["metadata"], REDACTED)

    def test_query_context_handles_short_auth_names_without_treating_bib_keys_as_secrets(
        self,
    ) -> None:
        result = redact_data(
            {
                "url": "https://example.org/?key=QueryCredential8945&auth=AuthCredential7845",
                "bibliography": {"key": "citation-key"},
                "log": "QueryCredential8945 AuthCredential7845",
            }
        )
        self.assert_hidden(result, "QueryCredential8945", "AuthCredential7845")
        self.assertEqual(result["bibliography"]["key"], "citation-key")

    def test_short_secret_does_not_replace_letters_inside_structural_mapping_keys(self) -> None:
        result = redact_data(
            {
                "password": "a",
                "findings": [{"message": "a", "path": "a.tex"}],
                "changes": [],
                "main": "main.tex",
            }
        )
        self.assertEqual(set(result), {"password", "findings", "changes", "main"})
        self.assertEqual(set(result["findings"][0]), {"message", "path"})
        self.assertEqual(result["findings"][0]["message"], REDACTED)
        self.assertEqual(redact_data({"token": "message", "message": "value"})[REDACTED], "value")

    def test_malformed_and_schemeless_credential_urls_are_sanitized(self) -> None:
        result = redact_data(
            {
                "urls": [
                    "https://reader:privatepass@[invalid?token=QuerySecret4825",
                    "reader:privatepass@example.org/path",
                    "example.org/?api_key=SecondSecret9284",
                ],
                "metadata": "privatepass QuerySecret4825 SecondSecret9284",
            }
        )
        self.assert_hidden(result, "reader", "privatepass", "QuerySecret4825", "SecondSecret9284")
        self.assertEqual(result["urls"][1], REDACTED + "@example.org/path")

    def test_username_only_userinfo_and_mailto_are_not_credentials(self) -> None:
        original = {
            "log": "Cloning ssh://git@github.com/org/repo.git; contact mailto:alice@example.org",
            "message": "A digital github repository by Malice, alice and git users",
            "urls": [
                "https://git@example.org/path",
                "MAILTO:bob@example.org",
                "<mailto:eve@x.org>",
            ],
        }
        self.assertEqual(redact_data(original), original)

    def test_token_like_username_without_password_is_redacted_everywhere(self) -> None:
        token = "ghx9A7kQ2mZ4pL0vR8sT1uW3"
        encoded = quote(token, safe="")
        result = redact_data(
            {
                "log": "Cloning https://" + token + "@github.com/o/r.git",
                "message": "Remote uses " + token + " and git@github.com",
                "diff": "+url = https://" + token + "@github.com/o/r.git",
                "metadata": {"remote": encoded, "other": "ssh://git@github.com/o/r.git"},
            }
        )
        self.assert_hidden(result, token, encoded)
        self.assertEqual(result["log"], "Cloning https://" + REDACTED + "@github.com/o/r.git")
        self.assertEqual(result["metadata"]["other"], "ssh://git@github.com/o/r.git")
        letters = redact_data({"log": "https://QpLzXkWmNvBtRyHsDf@github.com/o/r.git"})
        self.assertEqual(letters["log"], "https://" + REDACTED + "@github.com/o/r.git")

    def test_plain_usernames_in_authorities_stay_visible(self) -> None:
        original = {
            "urls": [
                "ssh://git@github.com/org/repo.git",
                "https://oauth2@gitlab.com/o/r.git",
                "https://alice@example.org/",
                "https://administratoraccount@example.org/",
                "https://x-access-token@github.com/o/r.git",
            ],
            "message": "A digital github repository by Malice; git, alice and oauth2",
        }
        self.assertEqual(redact_data(original), original)

    def test_authority_password_pair_is_redacted_for_any_user_including_schemes(self) -> None:
        result = redact_data(
            {
                "log": "https://x-access-token:SECRETVALUE123@github.com/o/r.git "
                "https://mailto:privatepass@example.org/",
                "message": "x-access-token SECRETVALUE123 privatepass mailto",
            }
        )
        self.assertEqual(
            result["log"],
            "https://" + REDACTED + "@github.com/o/r.git https://" + REDACTED + "@example.org/",
        )
        self.assertEqual(
            result["message"], "x-access-token " + REDACTED + " " + REDACTED + " mailto"
        )

    def test_userinfo_password_is_secret_but_username_and_scheme_are_not(self) -> None:
        result = redact_data(
            {
                "log": "Cloning https://git:hunter2@example.org/repo.git",
                "message": "A digital github repository by Malice; user git; password hunter2",
            }
        )
        self.assertEqual(result["log"], "Cloning https://" + REDACTED + "@example.org/repo.git")
        self.assertEqual(
            result["message"],
            "A digital github repository by Malice; user git; password " + REDACTED,
        )

    def test_short_secrets_are_replaced_only_at_token_boundaries(self) -> None:
        result = redact_data(
            {
                "settings": {"password": "git"},
                "message": "A digital github repository; git, (git) and git.tex; Malice",
            }
        )
        self.assertEqual(
            result["message"],
            "A digital github repository; "
            + ", ".join([REDACTED, "(" + REDACTED + ")"])
            + " and "
            + REDACTED
            + ".tex; Malice",
        )
        # Secrets of eight or more characters are still replaced inside other text.
        long_result = redact_data({"password": "PrivateWord", "log": "xPrivateWordy"})
        self.assertEqual(long_result["log"], "x" + REDACTED + "y")

    def test_private_key_blocks_and_truncated_blocks_hide_body_and_repeats(self) -> None:
        body = "MIIExamplePrivateBody9876543210+/="
        block = "-----BEGIN RSA PRIVATE KEY-----\n" + body + "\n-----END RSA PRIVATE KEY-----"
        result = redact_data({"source": block, "metadata": body})
        self.assertEqual(result["source"], REDACTED)
        self.assert_hidden(result, body, "BEGIN RSA PRIVATE KEY")
        result = redact_data({"diff": "+-----BEGIN PRIVATE KEY-----\n+" + body})
        self.assert_hidden(result, body, "BEGIN PRIVATE KEY")

    def test_private_key_body_lines_without_key_material_are_not_secrets(self) -> None:
        # A diff of removed TeX comments leaves "-%" lines inside the block.
        diff = (
            "-% -----BEGIN PRIVATE KEY-----\n-% MIIExampleBody98765\n-% \n"
            "-% -----END PRIVATE KEY-----\n+%\n+%\n"
        )
        result = redact_data({"diff": diff, "message": "Use % for a comment; see -% and +."})
        self.assert_hidden(result, "MIIExampleBody98765")
        self.assertEqual(result["message"], "Use % for a comment; see -% and +.")
        self.assertTrue(result["diff"].endswith("\n+%\n+%\n"), result["diff"])

    def test_keys_name_no_secret_inside_descriptive_records(self) -> None:
        value = {
            "findings": [
                {
                    "message": "Fast PDF parsing on a GPU",
                    "details": {"tokens": ["PDF", "GPU"], "nested": {"password": "parsing"}},
                },
                {"message": "Fast", "details": {"log_tail": "password=LoggedSecret8642"}},
            ],
            "settings": {"password": "Fast"},
            "summary": "LoggedSecret8642 in a log",
        }
        result = redact_data(value, descriptive_keys={"details"})
        first, second = result["findings"]
        self.assertEqual(first["details"], value["findings"][0]["details"])
        self.assertEqual(first["message"], "Fast PDF parsing on a GPU".replace("Fast", REDACTED))
        # Text inside a descriptive record is still searched, and keys outside still count.
        self.assertEqual(second["details"]["log_tail"], "password=" + REDACTED)
        self.assert_hidden(result, "LoggedSecret8642")
        self.assertEqual(result["settings"]["password"], REDACTED)
        # Below a sensitive key, a descriptive key does not lift the secret.
        self.assertEqual(
            redact_data({"password": {"details": "hunter"}}, descriptive_keys={"details"}),
            {"password": {"details": REDACTED}},
        )
        # Without descriptive keys, a secret-like key name marks its words, as before.
        self.assert_hidden(redact_data(value)["findings"][0], "PDF", "GPU", "parsing")

    def test_sensitive_lists_and_encoded_mapping_keys(self) -> None:
        result = redact_data(
            {
                "nested": {"%61pi_key": ["FirstSecret9825", "SecondSecret9836"]},
                "other": "FirstSecret9825 SecondSecret9836",
            }
        )
        self.assert_hidden(result, "FirstSecret9825", "SecondSecret9836")
        self.assertEqual(result["nested"]["%61pi_key"], [REDACTED, REDACTED])

    def test_bounds_cycles_and_unsupported_values_fail_closed(self) -> None:
        with patch("latexprep.core.redaction.MAX_TEXT_CHARS", 8):
            self.assertEqual(redact_data({"log": "too much source text"}), LIMIT_REDACTION)
        with patch("latexprep.core.redaction.MAX_NODES", 2):
            self.assertEqual(redact_data([1, 2, 3]), LIMIT_REDACTION)
        with patch("latexprep.core.redaction.MAX_DEPTH", 1):
            self.assertEqual(redact_data([["value"]]), LIMIT_REDACTION)
        with patch("latexprep.core.redaction.MAX_SECRETS", 1):
            self.assertEqual(redact_data({"password": "alpha", "token": "beta"}), LIMIT_REDACTION)
        with patch("latexprep.core.redaction.MAX_REPLACEMENT_WORK", 1):
            self.assertEqual(redact_data({"password": "alpha"}), LIMIT_REDACTION)
        with patch("latexprep.core.redaction.MAX_DISCOVERIES", 1):
            self.assertEqual(redact_data("password=repeat\npassword=repeat"), LIMIT_REDACTION)
        deeply_encoded = "%61"
        for _ in range(4):
            deeply_encoded = quote(deeply_encoded, safe="")
        self.assertEqual(redact_data(deeply_encoded), LIMIT_REDACTION)
        cycle = []
        cycle.append(cycle)
        self.assertEqual(redact_data(cycle), LIMIT_REDACTION)

        class UnsafeRepresentation:
            def __repr__(self) -> str:
                raise AssertionError("Unsupported objects must not be stringified")

        self.assertEqual(redact_data(UnsafeRepresentation()), "[REDACTED: unsupported value]")

    def test_repeated_redaction_preserves_the_redacted_copy(self) -> None:
        result = redact_data({"password": "SecretValue87654", "log": "SecretValue87654"})
        self.assertEqual(redact_data(result), result)


class LocalPathScrubbingTests(unittest.TestCase):
    """Replacing local directories in a data tree with generic labels.

    Attributes:
        LABELS: The directories and labels that most tests scrub with.
    """

    LABELS: ClassVar[dict[str, str]] = {"/home/ann": "~", "/var/tmp/x": "<tmp>"}

    def test_home_and_temporary_directories_become_generic_everywhere_in_a_tree(self) -> None:
        value = {
            "a": "Cannot read /home/ann/paper/fledge.toml: denied",
            "b": ["/var/tmp/x/build/main.log", ("see (/home/ann/papers)",)],
            "c": {"nested": "file:///home/ann/x.pdf"},
            "d": 3,
        }
        self.assertEqual(
            scrub_local_paths(value, self.LABELS),
            {
                "a": "Cannot read ~/paper/fledge.toml: denied",
                "b": ["<tmp>/build/main.log", ("see (~/papers)",)],
                "c": {"nested": "file://~/x.pdf"},
                "d": 3,
            },
        )

    def test_project_relative_paths_and_look_alike_directories_are_unchanged(self) -> None:
        value = [
            "sections/intro.tex",
            "/home/anna/paper.tex",
            "/home/ann.old/paper.tex",
            "/srv/home/ann/paper.tex",
            "x/home/ann",
            "Ann's home is /home/ann.",
        ]
        self.assertEqual(scrub_local_paths(value, self.LABELS), [*value[:-1], "Ann's home is ~."])

    def test_dictionary_keys_keep_their_names(self) -> None:
        self.assertEqual(
            scrub_local_paths({"/home/ann": "/home/ann"}, self.LABELS), {"/home/ann": "~"}
        )

    def test_the_longer_directory_wins_when_one_contains_the_other(self) -> None:
        labels = {"/home/ann": "~", "/home/ann/tmp": "<tmp>"}
        self.assertEqual(scrub_local_paths("/home/ann/tmp/a /home/ann/b", labels), "<tmp>/a ~/b")

    def test_machine_directories_come_from_the_home_and_temporary_directories(self) -> None:
        labels = local_directory_labels()
        self.assertIn("~", labels.values())
        self.assertIn("<tmp>", labels.values())
        self.assertNotIn("/", labels)


if __name__ == "__main__":
    unittest.main()
