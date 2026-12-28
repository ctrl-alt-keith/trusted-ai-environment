from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trusted_ai_environment.bundle_validate import (
    ValidationError,
    contains_internal_url,
    load_json,
    load_jsonl,
    validate_bundle,
)
from trusted_ai_environment.checksum import byte_len, sha256_text, write_checksums
from trusted_ai_environment.fake_bundle import create_fake_bundle
from trusted_ai_environment.synthesize_stub import main as synthesize_main


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8")


class BundleValidationTests(unittest.TestCase):
    def test_text_checksum_helpers_use_utf8_bytes(self) -> None:
        self.assertEqual(byte_len("café"), 5)
        self.assertEqual(
            sha256_text("café"),
            "850f7dc43910ff890f8879c0ed26fe697c93a067ad93a7d50f466a7028a9bf4e",
        )

    def test_fake_bundle_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            self.assertEqual(validate_bundle(bundle_dir), [])

    def test_missing_bundle_directory_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "missing-bundle"
            self.assertEqual(
                validate_bundle(bundle_dir),
                [f"bundle directory does not exist: {bundle_dir}"],
            )

    def test_bundle_root_symlink_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bundle-target"
            create_fake_bundle(target)
            bundle_dir = Path(tmp) / "bundle-link"
            bundle_dir.symlink_to(target, target_is_directory=True)

            errors = validate_bundle(bundle_dir)

        self.assertEqual(errors, [f"bundle path must not be a symbolic link: {bundle_dir}"])

    def test_count_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            bundle = load_json(bundle_dir / "bundle.json")
            bundle["contents"]["chunk_count"] = 99
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertIn("bundle.contents.chunk_count must be 6", errors)

    def test_non_object_bundle_metadata_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            write_json(bundle_dir / "bundle.json", [])
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

        self.assertEqual(errors, ["bundle.json: expected object, got array"])

    def test_naive_bundle_timestamp_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            bundle = load_json(bundle_dir / "bundle.json")
            bundle["created_at"] = "2026-01-15T12:00:00"
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

        self.assertIn("bundle.json.created_at: date-time must include a timezone", errors)

    def test_unsupported_bundle_timestamps_are_rejected(self) -> None:
        for timestamp in (
            "2026-01-15 12:00:00+00:00",
            "2026-W03-4T12:00:00+00:00",
            "2026-01-15T12:00:00+00:99",
            "2026-01-15t12:00:00z",
            "2016-12-31T23:59:60Z",
        ):
            with self.subTest(timestamp=timestamp), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                bundle = load_json(bundle_dir / "bundle.json")
                bundle["created_at"] = timestamp
                write_json(bundle_dir / "bundle.json", bundle)
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertIn("bundle.json.created_at: invalid date-time", errors)

    def test_numeric_offset_bundle_timestamp_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            bundle = load_json(bundle_dir / "bundle.json")
            bundle["created_at"] = "2026-01-15T12:00:00+05:30"
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)

            self.assertEqual(validate_bundle(bundle_dir), [])

    def test_invalid_jsonl_after_blank_line_reports_physical_line_number(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "items.jsonl"
            path.write_text('\n{"item_id":\n', encoding="utf-8")

            with self.assertRaisesRegex(
                ValidationError,
                rf"^{re.escape(str(path))}:2: invalid JSONL row:",
            ):
                load_jsonl(path)

    def test_duplicate_json_keys_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            metadata_path = Path(tmp) / "bundle.json"
            metadata_path.write_text('{"bundle_id":"first","bundle_id":"second"}', encoding="utf-8")
            rows_path = Path(tmp) / "items.jsonl"
            rows_path.write_text('{"item_id":"first","item_id":"second"}\n', encoding="utf-8")

            with self.assertRaisesRegex(ValidationError, "duplicate object key: bundle_id"):
                load_json(metadata_path)
            with self.assertRaisesRegex(ValidationError, "duplicate object key: item_id"):
                load_jsonl(rows_path)

    def test_nonstandard_numeric_constants_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            metadata_path = Path(tmp) / "bundle.json"
            metadata_path.write_text('{"source_count":NaN}', encoding="utf-8")
            rows_path = Path(tmp) / "items.jsonl"
            rows_path.write_text('\n{"size_bytes":Infinity}\n', encoding="utf-8")

            with self.assertRaisesRegex(ValidationError, "nonstandard JSON value NaN"):
                load_json(metadata_path)
            with self.assertRaisesRegex(
                ValidationError,
                rf"^{re.escape(str(rows_path))}:2: invalid JSONL row: .*Infinity",
            ):
                load_jsonl(rows_path)

    def test_chunk_bundle_id_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            chunks = load_jsonl(bundle_dir / "chunks.jsonl")
            chunks[0]["bundle_id"] = "wrong-bundle"
            write_jsonl(bundle_dir / "chunks.jsonl", chunks)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertTrue(any("bundle_id must match bundle.bundle_id" in error for error in errors))

    def test_chunk_source_item_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            chunks = load_jsonl(bundle_dir / "chunks.jsonl")
            chunks[0]["source_id"] = "src-recovery-guide"
            write_jsonl(bundle_dir / "chunks.jsonl", chunks)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertTrue(
                any("source_id must match parent item.source_id" in error for error in errors)
            )

    def test_item_source_system_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            items = load_jsonl(bundle_dir / "items.jsonl")
            items[0]["source_ref"]["system"] = "different-synthetic-system"
            write_jsonl(bundle_dir / "items.jsonl", items)
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

        self.assertIn(
            "item-stale-runbook: source_ref.system must match parent source.system",
            errors,
        )

    def test_malformed_item_and_chunk_reference_ids_are_reported(self) -> None:
        cases = (
            ("items.jsonl", "source_id", [], "source_id: expected string, got array"),
            ("chunks.jsonl", "item_id", {}, "item_id: expected string, got object"),
            ("chunks.jsonl", "source_id", [], "source_id: expected string, got array"),
        )
        for filename, field, value, expected in cases:
            with self.subTest(filename=filename, field=field), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                rows = load_jsonl(bundle_dir / filename)
                rows[0][field] = value
                write_jsonl(bundle_dir / filename, rows)
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertTrue(any(expected in error for error in errors), errors)

    def test_item_content_ref_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            items = load_jsonl(bundle_dir / "items.jsonl")
            items[0]["body"] = f"{items[0]['body']} Extra synthetic sentence."
            write_jsonl(bundle_dir / "items.jsonl", items)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertIn("item-stale-runbook: content_ref.sha256 must match body", errors)
            self.assertIn(
                "item-stale-runbook: content_ref.size_bytes must match body byte length",
                errors,
            )

    def test_chunk_hash_and_span_mismatch_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            chunks = load_jsonl(bundle_dir / "chunks.jsonl")
            chunks[0]["text"] = f"{chunks[0]['text']} Extra synthetic sentence."
            write_jsonl(bundle_dir / "chunks.jsonl", chunks)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertIn("chunk-stale-runbook-0: chunk_sha256 must match text", errors)
            self.assertIn(
                "chunk-stale-runbook-0: text must match parent item body char span",
                errors,
            )

    def test_missing_nested_relation_endpoint_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            relations = load_jsonl(bundle_dir / "relations.jsonl")
            relations[0]["from"]["id"] = "item-missing-reference"
            write_jsonl(bundle_dir / "relations.jsonl", relations)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertTrue(any("from.id does not exist" in error for error in errors))

    def test_malformed_relation_endpoint_values_are_reported_without_type_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            relations = load_jsonl(bundle_dir / "relations.jsonl")
            relations[0]["from"]["type"] = []
            relations[0]["to"]["id"] = {"unexpected": "object"}
            write_jsonl(bundle_dir / "relations.jsonl", relations)
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

        self.assertTrue(any("from.type: expected string, got array" in error for error in errors))
        self.assertTrue(any("from.type is invalid" in error for error in errors))
        self.assertTrue(any("to.id does not exist" in error for error in errors))

    def test_missing_relation_observation_endpoint_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            relations = load_jsonl(bundle_dir / "relations.jsonl")
            relations[0]["observed_in"]["id"] = "chunk-missing-observation"
            write_jsonl(bundle_dir / "relations.jsonl", relations)
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

        self.assertIn(
            "rel-runbook-overlaps-guide: observed_in.id does not exist: "
            "chunk-missing-observation",
            errors,
        )

    def test_duplicate_record_ids_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            duplicate_cases = [
                ("sources.jsonl", "source_id", "source_count", "sources.jsonl: duplicate source_id"),
                ("items.jsonl", "item_id", "item_count", "items.jsonl: duplicate item_id"),
                ("chunks.jsonl", "chunk_id", "chunk_count", "chunks.jsonl: duplicate chunk_id"),
                (
                    "relations.jsonl",
                    "relation_id",
                    "relation_count",
                    "relations.jsonl: duplicate relation_id",
                ),
            ]
            bundle = load_json(bundle_dir / "bundle.json")
            contents = bundle["contents"]
            assert isinstance(contents, dict)
            for filename, _key, count_key, _expected_prefix in duplicate_cases:
                rows = load_jsonl(bundle_dir / filename)
                rows.append(dict(rows[0]))
                write_jsonl(bundle_dir / filename, rows)
                contents[count_key] = len(rows)
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)

            errors = validate_bundle(bundle_dir)

            for filename, key, _count_key, expected_prefix in duplicate_cases:
                rows = load_jsonl(bundle_dir / filename)
                self.assertIn(f"{expected_prefix}: {rows[0][key]}", errors)

    def test_checksum_mismatch_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            with (bundle_dir / "items.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("\n")
            errors = validate_bundle(bundle_dir)
            self.assertIn("checksum mismatch for items.jsonl", errors)

    def test_duplicate_checksum_entries_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            checksum_path = bundle_dir / "checksums.sha256"
            first_entry = checksum_path.read_text(encoding="utf-8").splitlines()[0]
            with checksum_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{first_entry}\n")

            with self.assertRaisesRegex(ValueError, "duplicate checksum entry for README.md"):
                validate_bundle(bundle_dir)

    def test_missing_checksum_entry_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            checksum_path = bundle_dir / "checksums.sha256"
            lines = checksum_path.read_text(encoding="utf-8").splitlines()
            checksum_path.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")

            errors = validate_bundle(bundle_dir)

        self.assertIn("checksums.sha256 is missing README.md", errors)

    def test_unexpected_checksum_entry_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            checksum_path = bundle_dir / "checksums.sha256"
            with checksum_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{'0' * 64}  notes.md\n")

            errors = validate_bundle(bundle_dir)

        self.assertIn("checksums.sha256 has unexpected entry notes.md", errors)

    def test_missing_reference_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            text = (bundle_dir / "chunks.jsonl").read_text(encoding="utf-8")
            text = text.replace("item-stale-runbook", "item-missing-reference", 1)
            (bundle_dir / "chunks.jsonl").write_text(text, encoding="utf-8")
            errors = validate_bundle(bundle_dir)
            self.assertTrue(any("item_id does not exist" in error for error in errors))

    def test_unexpected_bundle_entries_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            (bundle_dir / "notes.md").write_text("Synthetic sidecar file.\n", encoding="utf-8")
            (bundle_dir / "attachments").mkdir()

            errors = validate_bundle(bundle_dir)

            self.assertIn("unexpected bundle entry: notes.md", errors)
            self.assertIn("unexpected bundle entry: attachments/", errors)

    def test_required_file_symlink_is_rejected_before_bundle_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            external = Path(tmp) / "external.json"
            external.write_text('{}\n', encoding="utf-8")
            (bundle_dir / "bundle.json").unlink()
            (bundle_dir / "bundle.json").symlink_to(external)

            errors = validate_bundle(bundle_dir)

        self.assertEqual(
            errors,
            ["bundle entry must not be a symbolic link: bundle.json"],
        )

    def test_unexpected_symlink_is_rejected_explicitly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            external = Path(tmp) / "external.txt"
            external.write_text("Synthetic external text.\n", encoding="utf-8")
            (bundle_dir / "notes.md").symlink_to(external)

            errors = validate_bundle(bundle_dir)

        self.assertIn("bundle entry must not be a symbolic link: notes.md", errors)

    def test_public_safety_markers_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            readme = (bundle_dir / "README.md").read_text(encoding="utf-8")
            (bundle_dir / "README.md").write_text(
                f"{readme}\nThis synthetic fixture says Confidential for scanner coverage.\n",
                encoding="utf-8",
            )
            sources = load_jsonl(bundle_dir / "sources.jsonl")
            sources[0]["origin_ref"] = "https://intranet.example.invalid/fake-corpus/doc"
            write_jsonl(bundle_dir / "sources.jsonl", sources)
            write_checksums(bundle_dir)
            errors = validate_bundle(bundle_dir)
            self.assertIn("README.md: contains suspicious marker 'confidential'", errors)
            self.assertIn("sources.jsonl: contains an internal-looking URL", errors)

    def test_public_safety_internal_network_urls_are_reported(self) -> None:
        internal_urls = (
            "http://localhost/private",
            "http://service.localhost/private",
            "http://local%68ost/private",
            "http://localhost./private",
            "http://printer.local/private",
            "http://LOCAL./private",
            "http://127.0.0.2/private",
            "http://127.0.0.1./private",
            "http://10.0.0.1./private",
            "http://0.0.0.0/private",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/private",
            "http://[::]/private",
            "http://[fd00::1]/private",
            "http://[fe80::1]/private",
            "http://[febf::1]/private",
            "http://[fe80::1%25eth0]/private",
            "http://[fe80::1%en0]/private",
            "http://[febf::1%25eth0]/private",
        )
        for internal_url in internal_urls:
            with self.subTest(internal_url=internal_url), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                sources = load_jsonl(bundle_dir / "sources.jsonl")
                sources[0]["origin_ref"] = internal_url
                write_jsonl(bundle_dir / "sources.jsonl", sources)
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertIn("sources.jsonl: contains an internal-looking URL", errors)

    def test_public_safety_allows_local_text_outside_local_domain(self) -> None:
        self.assertFalse(contains_internal_url("https://localization.example.invalid/fake"))

    def test_public_safety_detects_alternate_private_ip_forms(self) -> None:
        internal_urls = (
            "http://2130706433/private",
            "http://0x7f000001/private",
            "http://0177.0.0.1/private",
            "http://0x7f.0x0.0x0.0x1/private",
            "http://127.1/private",
            "http://10.1/private",
            "http://172.16.1/private",
            "http://192.168.1/private",
            "http://0x7f.1/private",
            "http://[::ffff:127.0.0.1]/private",
            "http://[::ffff:10.0.0.1]/private",
        )
        for internal_url in internal_urls:
            with self.subTest(internal_url=internal_url), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                sources = load_jsonl(bundle_dir / "sources.jsonl")
                sources[0]["origin_ref"] = internal_url
                write_jsonl(bundle_dir / "sources.jsonl", sources)
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertIn("sources.jsonl: contains an internal-looking URL", errors)

    def test_public_safety_detects_internal_urls_before_prose_punctuation(self) -> None:
        for punctuation in (".", ",", ";", "]", "}"):
            with self.subTest(punctuation=punctuation):
                self.assertTrue(contains_internal_url(f"See http://127.0.0.1{punctuation}"))
                self.assertTrue(contains_internal_url(f"See http://[::1]{punctuation}"))

    def test_public_safety_detects_angle_bracketed_internal_urls(self) -> None:
        for internal_url in ("http://127.0.0.1", "http://[::1]", "http://localhost"):
            with self.subTest(internal_url=internal_url), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                sources = load_jsonl(bundle_dir / "sources.jsonl")
                sources[0]["origin_ref"] = f"<{internal_url}>"
                write_jsonl(bundle_dir / "sources.jsonl", sources)
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertIn("sources.jsonl: contains an internal-looking URL", errors)

    def test_public_safety_detects_decimal_and_hexadecimal_integer_loopbacks(self) -> None:
        self.assertTrue(contains_internal_url("http://0127/private"))
        self.assertTrue(contains_internal_url("http://0x7f000001/private"))

    def test_public_safety_detects_encoded_internal_hostname(self) -> None:
        self.assertTrue(contains_internal_url("https://in%74ernal.example.invalid/fake"))

    def test_public_safety_detects_json_escaped_internal_url(self) -> None:
        for escaped_url in (
            r"https://\u0069nternal.example.invalid/fake",
            r"https:\/\/internal.example.invalid/fake",
        ):
            with self.subTest(escaped_url=escaped_url), tempfile.TemporaryDirectory() as tmp:
                bundle_dir = Path(tmp) / "bundle"
                create_fake_bundle(bundle_dir)
                sources_path = bundle_dir / "sources.jsonl"
                rows = load_jsonl(sources_path)
                rows[0]["origin_ref"] = "https://internal.example.invalid/fake"
                write_jsonl(sources_path, rows)
                sources_path.write_text(
                    sources_path.read_text(encoding="utf-8").replace(
                        "https://internal.example.invalid/fake", escaped_url
                    ),
                    encoding="utf-8",
                )
                write_checksums(bundle_dir)

                errors = validate_bundle(bundle_dir)

                self.assertIn("sources.jsonl: contains an internal-looking URL", errors)

    def test_synthesis_cli_rejects_invalid_bundle_without_creating_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "reports" / "synthesis.md"
            create_fake_bundle(bundle_dir)
            bundle = load_json(bundle_dir / "bundle.json")
            bundle["contents"]["source_count"] = 99
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)

            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertFalse(output_path.exists())

    def test_synthesis_cli_writes_deterministic_custom_output_outside_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            first_output = Path(tmp) / "reports" / "first.md"
            second_output = Path(tmp) / "reports" / "second.md"
            create_fake_bundle(bundle_dir)

            for output_path in (first_output, second_output):
                with contextlib.redirect_stdout(io.StringIO()):
                    exit_code = synthesize_main(
                        [str(bundle_dir), "--output", str(output_path)]
                    )
                self.assertEqual(exit_code, 0)
                self.assertTrue(output_path.is_file())

            self.assertTrue(first_output.read_bytes())
            self.assertEqual(first_output.read_bytes(), second_output.read_bytes())
            self.assertEqual(validate_bundle(bundle_dir), [])

    def test_synthesis_cli_preserves_existing_report_for_invalid_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "synthesis.md"
            create_fake_bundle(bundle_dir)
            original_report = "Previously generated synthetic report.\n"
            output_path.write_text(original_report, encoding="utf-8")

            bundle = load_json(bundle_dir / "bundle.json")
            bundle["contents"]["source_count"] = 99
            write_json(bundle_dir / "bundle.json", bundle)
            write_checksums(bundle_dir)

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertIn("bundle.contents.source_count must be", stdout.getvalue())
            self.assertEqual(output_path.read_text(encoding="utf-8"), original_report)

    def test_synthesis_cli_preserves_existing_report_when_write_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "synthesis.md"
            create_fake_bundle(bundle_dir)
            output_path.write_text("Previous synthetic report.\n", encoding="utf-8")
            original_write = Path.write_text

            def interrupted_write(path: Path, text: str, *, encoding: str) -> int:
                if path == output_path or path.name.startswith(".synthesis.md."):
                    original_write(path, "partial report", encoding=encoding)
                    raise OSError("simulated write failure")
                return original_write(path, text, encoding=encoding)

            with mock.patch.object(Path, "write_text", interrupted_write):
                with contextlib.redirect_stdout(io.StringIO()):
                    exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertEqual(output_path.read_text(encoding="utf-8"), "Previous synthetic report.\n")
            self.assertEqual(list(Path(tmp).glob(".synthesis.md.*")), [])

    def test_synthesis_cli_preserves_existing_report_when_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "synthesis.md"
            create_fake_bundle(bundle_dir)
            output_path.write_text("Previous synthetic report.\n", encoding="utf-8")

            with mock.patch("trusted_ai_environment.synthesize_stub.os.replace", side_effect=OSError("replace failed")):
                with contextlib.redirect_stdout(io.StringIO()):
                    exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertEqual(output_path.read_text(encoding="utf-8"), "Previous synthetic report.\n")
            self.assertEqual(list(Path(tmp).glob(".synthesis.md.*")), [])

    def test_synthesis_cli_preserves_existing_report_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "synthesis.md"
            create_fake_bundle(bundle_dir)
            output_path.write_text("Previous synthetic report.\n", encoding="utf-8")
            output_path.chmod(0o640)

            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 0)
            self.assertEqual(output_path.stat().st_mode & 0o777, 0o640)

    def test_synthesis_cli_preserves_output_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            target_path = Path(tmp) / "target.md"
            output_path = Path(tmp) / "synthesis.md"
            create_fake_bundle(bundle_dir)
            target_path.write_text("Previous synthetic report.\n", encoding="utf-8")
            output_path.symlink_to(target_path)

            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 0)
            self.assertTrue(output_path.is_symlink())
            self.assertIn("# Synthetic Synthesis Report", target_path.read_text(encoding="utf-8"))

    def test_synthesis_cli_rejects_output_inside_input_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            create_fake_bundle(bundle_dir)
            original_manifest = (bundle_dir / "bundle.json").read_bytes()
            alias = Path(tmp) / "bundle-alias"
            alias.symlink_to(bundle_dir, target_is_directory=True)

            for output_path in (
                bundle_dir / "bundle.json",
                bundle_dir / "report.md",
                alias / "report.md",
            ):
                with self.subTest(output_path=output_path):
                    stdout = io.StringIO()
                    with contextlib.redirect_stdout(stdout):
                        exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

                    self.assertEqual(exit_code, 1)
                    self.assertIn("report output must be outside the input bundle", stdout.getvalue())
                    self.assertEqual((bundle_dir / "bundle.json").read_bytes(), original_manifest)
                    self.assertFalse((bundle_dir / "report.md").exists())
                    self.assertEqual(validate_bundle(bundle_dir), [])

    def test_synthesis_cli_reports_malformed_json_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "reports" / "synthesis.md"
            create_fake_bundle(bundle_dir)
            (bundle_dir / "items.jsonl").write_text('{"item_id":\n', encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertIn("synthesis stub failed:", stdout.getvalue())
            self.assertIn("invalid JSONL row", stdout.getvalue())
            self.assertNotIn("Traceback", stdout.getvalue())
            self.assertFalse(output_path.exists())

    def test_synthesis_cli_rejects_malformed_checksum_without_echoing_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_path = Path(tmp) / "reports" / "synthesis.md"
            malformed_digest = "MALFORMED_DIGEST_MUST_NOT_BE_ECHOED"
            create_fake_bundle(bundle_dir)
            (bundle_dir / "checksums.sha256").write_text(
                f"{malformed_digest}  README.md\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertIn("synthesis stub failed: ", stdout.getvalue())
            self.assertIn("invalid sha256 digest", stdout.getvalue())
            self.assertNotIn("Traceback", stdout.getvalue())
            self.assertNotIn(malformed_digest, stdout.getvalue())
            self.assertFalse(output_path.exists())

    def test_synthesis_cli_reports_output_path_failure_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "bundle"
            output_parent = Path(tmp) / "not-a-directory"
            output_path = output_parent / "synthesis.md"
            create_fake_bundle(bundle_dir)
            output_parent.write_text("synthetic blocking file\n", encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = synthesize_main([str(bundle_dir), "--output", str(output_path)])

            self.assertEqual(exit_code, 1)
            self.assertIn("synthesis stub failed:", stdout.getvalue())
            self.assertNotIn("Traceback", stdout.getvalue())
            self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()
