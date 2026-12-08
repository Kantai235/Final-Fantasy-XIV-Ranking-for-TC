from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fflogs_pipeline import state_store


class StateStoreTest(unittest.TestCase):
    def test_write_migrates_inline_checked_reports_without_losing_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state = {
                "last_scanned_at": 1780000000000,
                "encounters": {
                    "ultimate_bahamut": {
                        "checked_reports": {
                            "old_report": {"status": "skipped_no_clear", "processed_at": 1780000000000},
                            "saved_report": {"status": "saved", "processed_at": 1780000001000},
                        },
                        "processed_reports": {},
                    },
                },
            }

            state_store.write_state(state_path, state)

            main_state = state_store.read_json(state_path, {})
            shard_path = state_store.checked_reports_shard_path(state_path, "ultimate_bahamut")
            shard = state_store.read_json(shard_path, {})
            restored = state_store.load_state(state_path)

            self.assertNotIn("checked_reports", main_state["encounters"]["ultimate_bahamut"])
            self.assertEqual(
                main_state[state_store.CHECKED_REPORTS_STORAGE_FIELD],
                {"format": state_store.CHECKED_REPORTS_STORAGE_FORMAT, "path": state_store.CHECKED_REPORTS_DIRECTORY},
            )
            self.assertEqual(shard, state["encounters"]["ultimate_bahamut"]["checked_reports"])
            self.assertEqual(
                restored["encounters"]["ultimate_bahamut"]["checked_reports"],
                state["encounters"]["ultimate_bahamut"]["checked_reports"],
            )

    def test_load_merges_interrupted_migration_with_newer_shard_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            shard_path = state_store.checked_reports_shard_path(state_path, "savage_m1s")
            state_path.parent.mkdir(parents=True, exist_ok=True)
            shard_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "encounters": {
                            "savage_m1s": {
                                "checked_reports": {
                                    "report_a": {
                                        "status": "skipped_no_clear",
                                        "processed_at": 100,
                                        "legacy_reason": "old",
                                    },
                                },
                            },
                        },
                    },
                ),
                encoding="utf-8",
            )
            shard_path.write_text(
                json.dumps(
                    {
                        "report_a": {
                            "status": "saved",
                            "processed_at": 200,
                            "has_clear": True,
                        },
                        "report_b": {"status": "skipped_inaccessible", "processed_at": 150},
                    },
                ),
                encoding="utf-8",
            )

            restored = state_store.load_state(state_path)
            reports = restored["encounters"]["savage_m1s"]["checked_reports"]

            self.assertEqual(reports["report_a"]["status"], "saved")
            self.assertEqual(reports["report_a"]["processed_at"], 200)
            self.assertEqual(reports["report_a"]["legacy_reason"], "old")
            self.assertTrue(reports["report_a"]["has_clear"])
            self.assertEqual(reports["report_b"]["status"], "skipped_inaccessible")

    def test_invalid_encounter_key_cannot_escape_shard_directory(self) -> None:
        with self.assertRaises(RuntimeError):
            state_store.checked_reports_shard_path(Path("data/state.json"), "../outside")

    def test_progress_updates_only_main_file_without_serializing_shards(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state = {
                "encounters": {
                    key: {
                        "checked_reports": {"old_report": {"status": "saved", "processed_at": 100}},
                        "processed_reports": {},
                    }
                    for key in ("savage_m1s", "savage_m2s")
                },
            }
            state_store.write_state(state_path, state)
            state = state_store.load_state(state_path)
            shard_paths = [state_store.checked_reports_shard_path(state_path, key) for key in state["encounters"]]
            before_shards = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in shard_paths}
            state["encounters"]["savage_m1s"]["active_scan"] = {"stage": "淺層掃描", "current_window": 3}

            with patch.object(state_store, "compact_json_bytes", wraps=state_store.compact_json_bytes) as serialize:
                sizes = state_store.write_progress_state(state_path, state)

            self.assertEqual(serialize.call_count, 1)
            main_state = state_store.read_json(state_path, {})
            self.assertEqual(sizes, {state_path: state_path.stat().st_size})
            self.assertEqual(main_state["encounters"]["savage_m1s"]["active_scan"]["current_window"], 3)
            for key in state["encounters"]:
                self.assertNotIn("checked_reports", main_state["encounters"][key])
            self.assertEqual(
                {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in shard_paths},
                before_shards,
            )
            self.assertEqual(state_store.load_state(state_path), state)

    def test_progress_preserves_persisted_and_pending_checkpoints_after_reload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            old_reports = {
                "old_report": {"status": "skipped_no_clear", "processed_at": 100, "legacy_reason": "舊欄位"},
                "unchanged_report": {"status": "saved", "processed_at": 100},
            }
            state_store.write_state(state_path, {"encounters": {"savage_m1s": {
                "checked_reports": old_reports,
                "processed_reports": {},
            }}})
            state = state_store.load_state(state_path)
            encounter = state["encounters"]["savage_m1s"]
            pending = {
                "old_report": {"status": "saved", "processed_at": 200, "has_clear": True},
                "new_report": {"status": "skipped_inaccessible", "processed_at": 201},
            }
            encounter["checked_reports"].update(pending)
            encounter["processed_reports"].update(pending)
            encounter["active_scan"] = {"stage": "深層過濾與成績整理", "current_report_index": 2}
            state_store.write_progress_state(state_path, state)

            shard_path = state_store.checked_reports_shard_path(state_path, "savage_m1s")
            self.assertEqual(state_store.read_json(shard_path, {}), old_reports)
            restored = state_store.load_state(state_path)
            reports = restored["encounters"]["savage_m1s"]["checked_reports"]
            self.assertEqual(set(reports), {"old_report", "unchanged_report", "new_report"})
            self.assertEqual(reports["old_report"]["status"], "saved")
            self.assertEqual(reports["old_report"]["legacy_reason"], "舊欄位")
            self.assertEqual(reports["new_report"], pending["new_report"])

            # 另一輪進度寫入不能丟掉已存在主檔、但還沒搬回分片的差量。
            restored["encounters"]["savage_m1s"]["processed_reports"] = {}
            state_store.write_progress_state(state_path, restored)
            self.assertEqual(state_store.load_state(state_path)["encounters"]["savage_m1s"]["checked_reports"], reports)
            state_store.write_state(state_path, restored)
            self.assertNotIn("checked_reports", state_store.read_json(state_path, {})["encounters"]["savage_m1s"])
            self.assertEqual(state_store.load_state(state_path)["encounters"]["savage_m1s"]["checked_reports"], reports)

    def test_progress_keeps_legacy_inline_until_full_checkpoint_migrates_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            legacy = {"encounters": {"savage_m1s": {
                "checked_reports": {"legacy_report": {"status": "saved", "processed_at": 100}},
                "processed_reports": {},
            }}}
            state_path.parent.mkdir(parents=True)
            state_path.write_bytes(state_store.compact_json_bytes(legacy))
            state = state_store.load_state(state_path)
            state["encounters"]["savage_m1s"]["active_scan"] = {"stage": "淺層掃描"}
            state_store.write_progress_state(state_path, state)

            shard_path = state_store.checked_reports_shard_path(state_path, "savage_m1s")
            self.assertFalse(shard_path.exists())
            self.assertEqual(state_store.load_state(state_path), state)
            state_store.write_state(state_path, state)
            self.assertEqual(
                state_store.read_json(shard_path, {}),
                legacy["encounters"]["savage_m1s"]["checked_reports"],
            )
            self.assertEqual(state_store.load_state(state_path)["encounters"], state["encounters"])

    def test_progress_initializes_new_state_and_preserves_encounters_without_shards(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state = {"encounters": {"savage_m1s": {
                "checked_reports": {"first_report": {"status": "saved", "processed_at": 100}},
                "processed_reports": {},
            }}}
            state_store.write_progress_state(state_path, state)
            self.assertEqual(state_store.load_state(state_path), state)
            state_store.write_state(state_path, state)
            state = state_store.load_state(state_path)
            state["encounters"]["savage_m2s"] = {
                "checked_reports": {"new_encounter_report": {"status": "saved", "processed_at": 200}},
                "processed_reports": {},
            }
            state_store.write_progress_state(state_path, state)

            self.assertFalse(state_store.checked_reports_shard_path(state_path, "savage_m2s").exists())
            self.assertEqual(state_store.load_state(state_path), state)

    def test_progress_does_not_trust_uncommitted_or_unknown_storage_marker(self) -> None:
        for marker in (
            None,
            {"format": "unknown", "path": state_store.CHECKED_REPORTS_DIRECTORY},
            {"format": state_store.CHECKED_REPORTS_STORAGE_FORMAT, "path": "unknown"},
        ):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as directory:
                state_path = Path(directory) / "data" / "state.json"
                shard_path = state_store.checked_reports_shard_path(state_path, "savage_m1s")
                shard_path.parent.mkdir(parents=True)
                shard_path.write_bytes(state_store.compact_json_bytes({
                    "shard_report": {"status": "saved", "processed_at": 100},
                }))
                legacy = {"encounters": {"savage_m1s": {"checked_reports": {
                    "inline_report": {"status": "saved", "processed_at": 101},
                }}}}
                if marker is not None:
                    legacy[state_store.CHECKED_REPORTS_STORAGE_FIELD] = marker
                state_path.write_bytes(state_store.compact_json_bytes(legacy))
                state = state_store.load_state(state_path)
                state[state_store.CHECKED_REPORTS_STORAGE_FIELD] = {
                    "format": state_store.CHECKED_REPORTS_STORAGE_FORMAT,
                    "path": state_store.CHECKED_REPORTS_DIRECTORY,
                }
                state_store.write_progress_state(state_path, state)

                inline_reports = state_store.read_json(state_path, {})["encounters"]["savage_m1s"]["checked_reports"]
                self.assertEqual(set(inline_reports), {"inline_report", "shard_report"})
                self.assertEqual(state_store.load_state(state_path), state)

    def test_failed_progress_replace_keeps_previous_state_and_can_retry_pending_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state_store.write_state(state_path, {"encounters": {"savage_m1s": {
                "checked_reports": {"old_report": {"status": "saved", "processed_at": 100}},
                "processed_reports": {},
                "active_scan": {"current_report_index": 1},
            }}})
            before_state = state_store.load_state(state_path)
            before_main = state_path.read_bytes()
            shard_path = state_store.checked_reports_shard_path(state_path, "savage_m1s")
            before_shard = shard_path.read_bytes()
            state = state_store.load_state(state_path)
            encounter = state["encounters"]["savage_m1s"]
            record = {"status": "saved", "processed_at": 200}
            encounter["checked_reports"]["pending_report"] = dict(record)
            encounter["processed_reports"]["pending_report"] = dict(record)
            encounter["active_scan"]["current_report_index"] = 2

            with patch.object(state_store.os, "replace", side_effect=OSError("模擬原子替換失敗")):
                with self.assertRaises(OSError):
                    state_store.write_progress_state(state_path, state)

            self.assertEqual(state_path.read_bytes(), before_main)
            self.assertEqual(shard_path.read_bytes(), before_shard)
            self.assertEqual(state_store.load_state(state_path), before_state)
            self.assertEqual(list(state_path.parent.glob(".state.json.*.tmp")), [])
            state_store.write_progress_state(state_path, state)
            self.assertEqual(state_store.load_state(state_path), state)

    def test_failed_full_checkpoint_main_replace_keeps_legacy_and_new_shard_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state = {"encounters": {"savage_m1s": {
                "checked_reports": {"old_report": {"status": "saved", "processed_at": 100}},
                "processed_reports": {},
            }}}
            state_store.write_progress_state(state_path, state)
            old_main = state_path.read_bytes()
            state["encounters"]["savage_m1s"]["checked_reports"]["new_report"] = {
                "status": "skipped_no_clear", "processed_at": 200,
            }
            atomic_replace = state_store.os.replace

            def fail_main_replace(source: Path, destination: Path) -> None:
                if destination == state_path:
                    raise OSError("模擬分片已完成、主檔尚未完成的中斷")
                atomic_replace(source, destination)

            with patch.object(state_store.os, "replace", side_effect=fail_main_replace):
                with self.assertRaises(OSError):
                    state_store.write_state(state_path, state)

            self.assertEqual(state_path.read_bytes(), old_main)
            restored = state_store.load_state(state_path)
            self.assertEqual(restored, state)
            state_store.write_progress_state(state_path, restored)
            self.assertEqual(state_store.load_state(state_path), state)

    def test_full_checkpoint_serializes_each_written_file_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "data" / "state.json"
            state = {"encounters": {"savage_m1s": {
                "checked_reports": {"report": {"status": "saved", "processed_at": 100}},
            }}}
            with patch.object(state_store, "compact_json_bytes", wraps=state_store.compact_json_bytes) as serialize:
                sizes = state_store.write_state(state_path, state)

            self.assertEqual(serialize.call_count, len(sizes))
            self.assertEqual(sizes, {path: path.stat().st_size for path in sizes})


if __name__ == "__main__":
    unittest.main()
