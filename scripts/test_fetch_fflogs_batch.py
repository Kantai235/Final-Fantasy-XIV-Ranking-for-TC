from __future__ import annotations

import copy
import contextlib
import gc
import io
import json
import tempfile
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import fetch_fflogs as fflogs


def 建立測試原始成績(總傷害: int) -> dict[str, Any]:
    return {
        "player_details": {
            "data": {
                "playerDetails": {
                    "DPS": [
                        {
                            "id": 1,
                            "guid": 1001,
                            "name": "測試角色",
                            "server": "巴哈姆特",
                            "type": "BlackMage",
                        }
                    ]
                }
            }
        },
        "damage_done": {
            "data": {
                "combatTime": 10000,
                "damageDowntime": 0,
                "totalTime": 10000,
                "entries": [
                    {
                        "id": 1,
                        "guid": 1001,
                        "name": "測試角色",
                        "type": "BlackMage",
                        "total": 總傷害,
                        "totalRDPS": 總傷害,
                        "totalADPS": 總傷害,
                        "totalNDPS": 總傷害,
                        "activeTime": 9500,
                    }
                ],
            }
        },
        "healing": {"data": {"combatTime": 10000, "entries": []}},
    }


def 建立測試排行榜戰鬥(*, 有GCD: bool = False) -> dict[str, Any]:
    玩家 = {
        "name": "測試角色",
        "server": "巴哈姆特",
        "job": "BlackMage",
        "dps": 21000,
        "rdps": 20000,
        "adps": 20500,
        "ndps": 19800,
        "total_damage": 12_000_000,
        "active_time_ms": 590_000,
        "fflogs_id": 7,
    }
    if 有GCD:
        玩家["gcd_coverage"] = {
            "percent": 99.5,
            "covered_time_ms": 597_000,
            "denominator_ms": 600_000,
            "downtime_ms": 10_000,
            "gcd_cast_count": 250,
            "calculation_version": 1,
            "source": "fflogs_casts_graph",
        }
        玩家["gcd_coverage_status"] = {
            "state": "ok",
            "calculation_version": 1,
            "checked_at_iso": "2026-06-08T00:00:00+00:00",
        }

    return {
        "fight_id": 4,
        "encounter_id": 96,
        "difficulty": 101,
        "clear_time_ms": 610_000,
        "clear_time_seconds": 610,
        "damage_downtime_ms": 10_000,
        "damage_time_ms": 600_000,
        "damage_time_seconds": 600,
        "recorded_at_iso": "2026-06-08T00:00:00+00:00",
        "players": [玩家],
    }


def 建立測試排行榜報告(報告代碼: str, *, 有GCD: bool = False) -> dict[str, Any]:
    return {
        "report_code": 報告代碼,
        "title": "測試報告",
        "url": f"https://www.fflogs.com/reports/{報告代碼}",
        "fights": [建立測試排行榜戰鬥(有GCD=有GCD)],
    }


class FetchFFLogsBatchTest(unittest.TestCase):
    def test_黑暗之雲持續有效且清除撤除規則的舊標記(self) -> None:
        設定路徑 = Path(__file__).resolve().parents[1] / "config/encounters.json"
        設定清單 = json.loads(設定路徑.read_text(encoding="utf-8"))
        副本 = next(項目 for 項目 in 設定清單 if 項目["key"] == "chaotic_cloud_of_darkness")
        self.assertIsNone(fflogs.取得副本版本截止設定(副本))
        舊排行榜 = {
            "encounter": {**副本, "version_cutoff": {"obsolete_after_iso": "2026-07-28T05:00:00Z"}},
            "ranking_entries": [],
            "reports": {},
        }
        正規化結果 = fflogs.正規化排行榜(舊排行榜, 副本)
        self.assertNotIn("version_cutoff", 正規化結果["encounter"])
        self.assertNotIn("version_cutoff", fflogs.建立公開排行榜(正規化結果))
        self.assertIn("version_cutoff", 舊排行榜["encounter"])
        for 時間 in [
            "2026-06-23T10:00:00Z", "2026-07-28T05:00:00Z",
            "2026-09-29T10:00:00Z", "2026-11-17T10:00:00Z",
        ]:
            with self.subTest(時間=時間):
                成績 = {
                    "recorded_at_iso": 時間,
                    "is_obsolete_record": True,
                    "version_status": "obsolete",
                    "version_cutoff_iso": "2026-07-28T05:00:00Z",
                }
                結果 = fflogs.標記成績版本狀態(成績, None)
                self.assertFalse(結果.get("is_obsolete_record"))
                self.assertNotIn("version_status", 結果)
                self.assertNotIn("version_cutoff_iso", 結果)
        # 其他副本仍按各自截止時間判定，避免修正擴及真正過版的內容。
        女王 = next(項目 for 項目 in 設定清單 if 項目["key"] == "extreme_queen_eternal")
        結果 = fflogs.標記成績版本狀態(
            {"recorded_at_iso": "2026-11-17T10:00:00Z"},
            fflogs.取得副本版本截止設定(女王),
        )
        self.assertTrue(結果["is_obsolete_record"])

    def test_physical_fight_hash_ignores_fflogs_metric_drift(self) -> None:
        原始戰鬥 = 建立測試排行榜戰鬥()
        漂移戰鬥 = copy.deepcopy(原始戰鬥)
        漂移戰鬥.update(
            {
                "clear_time_ms": 610_001,
                "clear_time_seconds": 610.001,
                "damage_downtime_ms": 9_999,
                "damage_time_ms": 600_002,
                "damage_time_seconds": 600.002,
            }
        )
        漂移玩家 = 漂移戰鬥["players"][0]
        漂移玩家.update(
            {
                "dps": 21_000.01,
                "rdps": 19_999.98,
                "adps": 20_500.02,
                "total_damage": 12_000_007,
                "active_time_ms": 589_999,
            }
        )

        原始簽章 = fflogs.建立戰鬥簽章(原始戰鬥)
        漂移簽章 = fflogs.建立戰鬥簽章(漂移戰鬥)

        self.assertEqual(原始簽章, 漂移簽章)
        self.assertEqual(
            原始簽章,
            "a150b4d498855002880c7dd0c9211377d52d708bae5141d3a2dfe8bd864b77ce",
            "Python 與 Node.js 必須對同一份 v2 輸入產生完全相同的簽章。",
        )

    def test_physical_fight_hash_keeps_distinct_time_and_roster_separate(self) -> None:
        原始戰鬥 = 建立測試排行榜戰鬥()
        不同時間戰鬥 = copy.deepcopy(原始戰鬥)
        不同時間戰鬥["recorded_at_iso"] = "2026-06-08T00:00:00.001+00:00"
        不同名單戰鬥 = copy.deepcopy(原始戰鬥)
        不同名單戰鬥["players"][0]["server"] = "鳳凰"

        原始簽章 = fflogs.建立戰鬥簽章(原始戰鬥)
        self.assertNotEqual(原始簽章, fflogs.建立戰鬥簽章(不同時間戰鬥))
        self.assertNotEqual(原始簽章, fflogs.建立戰鬥簽章(不同名單戰鬥))

        名單不完整戰鬥 = copy.deepcopy(原始戰鬥)
        名單不完整戰鬥["players"].append({"name": "缺欄角色", "job": "Monk"})
        self.assertIsNone(
            fflogs.建立戰鬥簽章(名單不完整戰鬥),
            "名單不完整時應保守退回，不得以玩家子集猜測同場。",
        )

    def test_applying_v2_fight_hash_preserves_legacy_identity(self) -> None:
        戰鬥 = 建立測試排行榜戰鬥()
        戰鬥["fight_hash"] = "legacy-v1-hash"

        新簽章 = fflogs.套用物理戰鬥簽章(戰鬥)
        fflogs.套用物理戰鬥簽章(戰鬥)

        self.assertEqual(戰鬥["fight_hash"], 新簽章)
        self.assertEqual(戰鬥["fight_hash_version"], 2)
        self.assertEqual(戰鬥["legacy_fight_hashes"], ["legacy-v1-hash"])

    def test_scheduled_encounter_waits_until_scan_start_time(self) -> None:
        副本設定 = {
            "key": "savage_m5s",
            "scan_start_date": "2026-07-28T13:00:00+08:00",
            "scan_end_date": "2026-10-01T10:00:00+08:00",
        }
        開放時間戳記 = fflogs.解析日期時間為毫秒(副本設定["scan_start_date"])
        if 開放時間戳記 is None:
            self.fail("測試用的 scan_start_date 必須可解析為時間戳記。")

        self.assertFalse(
            fflogs.副本已達掃描開放時間(副本設定, 目前時間戳記=開放時間戳記 - 1),
            "排程副本不得在繁中服開放前查詢 FFLogs。",
        )
        self.assertTrue(
            fflogs.副本已達掃描開放時間(副本設定, 目前時間戳記=開放時間戳記),
            "排程副本應在開放時間當下自動納入掃描。",
        )
        關閉時間戳記 = fflogs.解析日期時間為毫秒(副本設定["scan_end_date"])
        if 關閉時間戳記 is None:
            self.fail("測試用的 scan_end_date 必須可解析為時間戳記。")
        self.assertTrue(
            fflogs.副本已達掃描開放時間(副本設定, 目前時間戳記=關閉時間戳記 - 1),
            "輪替副本在關閉前仍應納入掃描。",
        )
        self.assertFalse(
            fflogs.副本已達掃描開放時間(副本設定, 目前時間戳記=關閉時間戳記),
            "輪替副本必須在關閉時間當下停止新增掃描。",
        )

    def test_public_ranking_keeps_same_name_cross_server_players_separate(self) -> None:
        排行榜 = {
            "encounter": {
                "key": "fixture_encounter",
                "name": "測試副本",
                "category": "零式",
            },
            "reports": {
                "OLD": {
                    "report_code": "OLD",
                    "report_start_time_iso": "2026-01-01T01:50:00.000Z",
                    "url": "https://www.fflogs.com/reports/OLD",
                    "fights": [
                        {
                            "fight_id": 1,
                            "fight_hash": "old-fight",
                            "clear_time_seconds": 600,
                            "recorded_at_iso": "2026-01-01T02:00:00.000Z",
                            "players": [
                                {
                                    "name": "同名角色",
                                    "server": "巴哈姆特",
                                    "job": "Paladin",
                                    "dps": 210,
                                    "rdps": 200,
                                    "adps": 205,
                                    "total_damage": 1000,
                                    "active_time_ms": 500000,
                                }
                            ],
                        }
                    ],
                },
                "NEW": {
                    "report_code": "NEW",
                    "report_start_time_iso": "2026-01-04T03:50:00.000Z",
                    "url": "https://www.fflogs.com/reports/NEW",
                    "fights": [
                        {
                            "fight_id": 2,
                            "fight_hash": "new-fight",
                            "clear_time_seconds": 610,
                            "recorded_at_iso": "2026-01-04T04:00:00.000Z",
                            "players": [
                                {
                                    "name": "同名角色",
                                    "server": "泰坦",
                                    "job": "Paladin",
                                    "dps": 190,
                                    "rdps": 180,
                                    "adps": 185,
                                    "total_damage": 900,
                                    "active_time_ms": 490000,
                                }
                            ],
                        }
                    ],
                },
            },
        }

        公開排行榜 = fflogs.建立公開排行榜(排行榜)

        self.assertEqual(len(公開排行榜["ranking_entries"]), 2)
        self.assertEqual(
            {f"{條目['character_name']}@{條目['server']}:{條目['job']}" for 條目 in 公開排行榜["ranking_entries"]},
            {"同名角色@巴哈姆特:Paladin", "同名角色@泰坦:Paladin"},
        )
        self.assertEqual(
            {條目["server"] for 條目 in 公開排行榜["ranking_entries"]},
            {"巴哈姆特", "泰坦"},
        )
        self.assertTrue(all("original_server" not in 條目 for 條目 in 公開排行榜["ranking_entries"]))

    def test_confirmed_integrity_anomaly_hides_all_same_fight_hash_variants(self) -> None:
        異常報告 = 建立測試排行榜報告("ANOMALOUS")
        鏡像報告 = 建立測試排行榜報告("MIRROR")
        異常報告["fights"][0]["data_integrity"] = {
            "calculation_version": 10,
            "status": "excluded",
            "hidden_from_public": True,
        }
        鏡像報告["fights"][0]["data_integrity"] = {
            "calculation_version": 10,
            "status": "valid",
            "hidden_from_public": False,
        }
        排行榜 = {
            "encounter": {"key": "savage_m6s", "name": "M6S", "category": "零式"},
            "reports": {
                "ANOMALOUS": 異常報告,
                "MIRROR": 鏡像報告,
            },
        }

        條目列表 = fflogs.建立排行榜條目(排行榜)

        self.assertEqual(條目列表, [])
        self.assertEqual(
            異常報告["fights"][0]["fight_hash"],
            鏡像報告["fights"][0]["fight_hash"],
        )

    def test_public_ranking_keeps_legacy_flat_character_key_server(self) -> None:
        排行榜 = {
            "encounter": {
                "key": "fixture_encounter",
                "name": "測試副本",
                "category": "零式",
            },
            "ranking_entries": [
                {
                    "id": "old-entry",
                    "character_key": "同名角色@巴哈姆特:Paladin",
                    "character_name": "同名角色",
                    "server": "巴哈姆特",
                    "job": "Paladin",
                    "dps": 210,
                    "rdps": 200,
                    "adps": 205,
                    "clear_time_seconds": 600,
                    "recorded_at_iso": "2026-01-01T02:00:00.000Z",
                },
                {
                    "id": "new-entry",
                    "character_key": "同名角色@泰坦:Paladin",
                    "character_name": "同名角色",
                    "server": "泰坦",
                    "job": "Paladin",
                    "dps": 190,
                    "rdps": 180,
                    "adps": 185,
                    "clear_time_seconds": 610,
                    "recorded_at_iso": "2026-01-04T04:00:00.000Z",
                },
            ],
        }

        排行榜條目 = fflogs.建立排行榜條目(排行榜)
        公開排行榜 = fflogs.建立公開排行榜(排行榜)

        self.assertEqual(len(排行榜條目), 2)
        self.assertEqual(
            {條目["character_key"] for 條目 in 排行榜條目},
            {"同名角色@巴哈姆特:Paladin", "同名角色@泰坦:Paladin"},
        )
        self.assertEqual(len(公開排行榜["ranking_entries"]), 2)
        self.assertEqual(
            {條目["server"] for 條目 in 公開排行榜["ranking_entries"]},
            {"巴哈姆特", "泰坦"},
        )
        self.assertTrue(all("original_server" not in 條目 for 條目 in 公開排行榜["ranking_entries"]))

    def test_public_ranking_entry_filters_internal_gcd_diagnostics(self) -> None:
        條目 = {
            "id": "entry-1",
            "character_name": "測試角色",
            "server": "巴哈姆特",
            "job": "Dancer",
            "gcd_coverage": {
                "percent": 98.7,
                "calculation_version": 1,
                "source": "fflogs_raw_events",
                "raw_events_percent": 98.7,
                "raw_events_denominator_ms": 500000,
                "raw_graph_downtime_percent": 98.6,
                "raw_graph_downtime_denominator_ms": 501000,
            },
        }

        公開條目 = fflogs.建立公開排行榜條目(條目)

        self.assertEqual(公開條目["gcd_coverage"]["percent"], 98.7)
        self.assertEqual(公開條目["gcd_coverage"]["raw_events_percent"], 98.7)
        self.assertNotIn("raw_graph_downtime_percent", 公開條目["gcd_coverage"])
        self.assertNotIn("raw_graph_downtime_denominator_ms", 公開條目["gcd_coverage"])
        self.assertIn("raw_graph_downtime_percent", 條目["gcd_coverage"])

    def test_reprocessed_report_preserves_existing_gcd_coverage(self) -> None:
        舊報告 = 建立測試排行榜報告("same-report", 有GCD=True)
        新報告 = 建立測試排行榜報告("same-report", 有GCD=False)
        排行榜 = {"reports": {"same-report": 舊報告}}

        fflogs.套用成績到排行榜(排行榜, [新報告])

        玩家 = 排行榜["reports"]["same-report"]["fights"][0]["players"][0]
        self.assertEqual(玩家["gcd_coverage"]["percent"], 99.5)
        self.assertEqual(玩家["gcd_coverage"]["calculation_version"], 1)
        self.assertEqual(玩家["gcd_coverage_status"]["state"], "ok")

    def test_duplicate_ranking_entry_uses_gcd_from_any_source_report(self) -> None:
        第一份報告 = 建立測試排行榜報告("first-upload", 有GCD=False)
        第二份報告 = 建立測試排行榜報告("second-upload", 有GCD=True)
        第二份戰鬥 = 第二份報告["fights"][0]
        第二份戰鬥.update(
            {
                "clear_time_ms": 610_001,
                "clear_time_seconds": 610.001,
                "damage_time_ms": 600_001,
                "damage_time_seconds": 600.001,
            }
        )
        第二份戰鬥["players"][0].update(
            {
                "dps": 21_000.01,
                "rdps": 20_000.01,
                "adps": 20_500.01,
                "total_damage": 12_000_007,
            }
        )
        排行榜 = {
            "encounter": {
                "key": "fixture_encounter",
                "name": "測試副本",
                "category": "零式",
            },
            "reports": {
                "first-upload": 第一份報告,
                "second-upload": 第二份報告,
            },
        }

        排行榜條目 = fflogs.建立排行榜條目(排行榜)

        self.assertEqual(len(排行榜條目), 1)
        self.assertEqual(排行榜條目[0]["duplicate_count"], 2)
        self.assertEqual(排行榜條目[0]["source_reports"], ["first-upload", "second-upload"])
        self.assertEqual(排行榜條目[0]["fight_hash_version"], 2)
        self.assertEqual(排行榜條目[0]["gcd_coverage"]["percent"], 99.5)
        self.assertEqual(排行榜條目[0]["gcd_coverage_status"]["calculation_version"], 1)

    def test_history_scan_deep_report_code_default_keeps_local_runs_conservative(self) -> None:
        self.assertEqual(fflogs.FFLogs執行設定預設值["history_max_deep_reports_per_run"], 200)
        self.assertEqual(fflogs.FFLogs執行設定預設值["history_max_deep_reports_per_group_per_run"], 0)

    def test_state_checkpoint_default_avoids_frequent_large_state_writes(self) -> None:
        self.assertEqual(fflogs.FFLogs執行設定預設值["state_checkpoint_flush_reports"], 2000)

    def test_fflogs_runtime_settings_can_be_overridden_by_environment(self) -> None:
        原始設定 = {
            "history_scan_enabled": False,
            "history_scan_windows_per_run": 0,
            "history_scan_window_hours": 24,
            "history_max_deep_reports_per_run": 0,
            "history_max_deep_reports_per_group_per_run": 0,
            "existing_report_status_check_enabled": False,
            "existing_report_status_check_limit": 0,
            "report_region_scope": "china",
            "fetch_gcd_coverage_enabled": False,
            "fetch_gcd_coverage_max_fights_per_run": 0,
            "request_timeout": 30,
            "incremental_lookback_hours": 24,
            "no_clear_retry_hours": 24,
            "delayed_scan_enabled": False,
            "delayed_scan_recent_gap_hours": 24,
            "delayed_scan_lookback_hours": 72,
            "delayed_max_deep_reports_per_run": 0,
            "state_checkpoint_flush_reports": 10,
            "max_runtime_seconds": 0,
            "runtime_grace_seconds": 600,
            "retry_report_codes": [],
        }

        with patch.dict(
            fflogs.os.environ,
            {
                "FFLOGS_HISTORY_SCAN_ENABLED": "true",
                "FFLOGS_HISTORY_SCAN_WINDOWS_PER_RUN": "2",
                "FFLOGS_HISTORY_SCAN_WINDOW_HOURS": "12",
                "FFLOGS_HISTORY_MAX_DEEP_REPORTS_PER_RUN": "10",
                "FFLOGS_HISTORY_MAX_DEEP_REPORTS_PER_GROUP_PER_RUN": "4",
                "FFLOGS_EXISTING_REPORT_STATUS_CHECK_ENABLED": "true",
                "FFLOGS_EXISTING_REPORT_STATUS_CHECK_LIMIT": "200",
                "FFLOGS_REPORT_REGION_SCOPE": "all",
                "FFLOGS_FETCH_GCD_COVERAGE_ENABLED": "true",
                "FFLOGS_FETCH_GCD_COVERAGE_MAX_FIGHTS_PER_RUN": "500",
                "FFLOGS_REQUEST_TIMEOUT": "12.5",
                "FFLOGS_INCREMENTAL_LOOKBACK_HOURS": "24",
                "FFLOGS_NO_CLEAR_RETRY_HOURS": "48",
                "FFLOGS_DELAYED_SCAN_ENABLED": "true",
                "FFLOGS_DELAYED_SCAN_RECENT_GAP_HOURS": "24",
                "FFLOGS_DELAYED_SCAN_LOOKBACK_HOURS": "72",
                "FFLOGS_DELAYED_MAX_DEEP_REPORTS_PER_RUN": "30",
                "FFLOGS_STATE_CHECKPOINT_FLUSH_REPORTS": "75",
                "FFLOGS_MAX_RUNTIME_SECONDS": "6000",
                "FFLOGS_RUNTIME_GRACE_SECONDS": "900",
                "FFLOGS_RETRY_REPORT_CODES": "abc123, def456",
            },
        ):
            覆寫後設定 = fflogs.套用環境變數覆寫設定(原始設定)

        self.assertTrue(覆寫後設定["history_scan_enabled"])
        self.assertEqual(覆寫後設定["history_scan_windows_per_run"], 2)
        self.assertEqual(覆寫後設定["history_scan_window_hours"], 12)
        self.assertEqual(覆寫後設定["history_max_deep_reports_per_run"], 10)
        self.assertEqual(覆寫後設定["history_max_deep_reports_per_group_per_run"], 4)
        self.assertTrue(覆寫後設定["existing_report_status_check_enabled"])
        self.assertEqual(覆寫後設定["existing_report_status_check_limit"], 200)
        self.assertEqual(覆寫後設定["report_region_scope"], "all")
        self.assertTrue(覆寫後設定["fetch_gcd_coverage_enabled"])
        self.assertEqual(覆寫後設定["fetch_gcd_coverage_max_fights_per_run"], 500)
        self.assertEqual(覆寫後設定["request_timeout"], 12.5)
        self.assertEqual(覆寫後設定["incremental_lookback_hours"], 24)
        self.assertEqual(覆寫後設定["no_clear_retry_hours"], 48)
        self.assertTrue(覆寫後設定["delayed_scan_enabled"])
        self.assertEqual(覆寫後設定["delayed_scan_recent_gap_hours"], 24)
        self.assertEqual(覆寫後設定["delayed_scan_lookback_hours"], 72)
        self.assertEqual(覆寫後設定["delayed_max_deep_reports_per_run"], 30)
        self.assertEqual(覆寫後設定["state_checkpoint_flush_reports"], 75)
        self.assertEqual(覆寫後設定["max_runtime_seconds"], 6000)
        self.assertEqual(覆寫後設定["runtime_grace_seconds"], 900)
        self.assertEqual(覆寫後設定["retry_report_codes"], ["abc123", "def456"])

    def test_runtime_budget_rejects_long_cooldown_when_grace_would_be_consumed(self) -> None:
        with (
            patch.object(fflogs, "最大執行秒數", 100),
            patch.object(fflogs, "執行收尾保留秒數", 30),
            patch.object(fflogs, "執行開始時間", 50.0),
            patch.object(fflogs.time, "monotonic", return_value=80.0),
        ):
            with self.assertRaises(fflogs.FFLogs時間預算耗盡):
                fflogs.檢查執行時間預算("測試冷卻等待", 額外需要秒數=41)

            fflogs.檢查執行時間預算("測試短等待", 額外需要秒數=39)

    def test_http_request_does_not_start_when_runtime_budget_is_exhausted(self) -> None:
        session = Mock(spec=["post"])
        速率限制器 = Mock(spec=["等待可送出"])
        with (
            patch.object(fflogs, "最大執行秒數", 100),
            patch.object(fflogs, "執行收尾保留秒數", 30),
            patch.object(fflogs, "執行開始時間", 50.0),
            patch.object(fflogs.time, "monotonic", return_value=121.0),
        ):
            with self.assertRaises(fflogs.FFLogs時間預算耗盡):
                fflogs.post_並重試(session, "https://example.invalid/api", 速率限制器=速率限制器)

        速率限制器.等待可送出.assert_not_called()
        session.post.assert_not_called()

    def test_http_request_rechecks_budget_after_waiting_for_rate_limiter(self) -> None:
        session = Mock(spec=["post"])
        速率限制器 = Mock(spec=["等待可送出"])
        時鐘 = [80.0]

        def 模擬限流等待() -> None:
            # 進入限流器時尚有預算，但等待結束後已侵入收尾時間，不能再發出請求。
            時鐘[0] = 121.0

        速率限制器.等待可送出.side_effect = 模擬限流等待
        with (
            patch.object(fflogs, "最大執行秒數", 100),
            patch.object(fflogs, "執行收尾保留秒數", 30),
            patch.object(fflogs, "執行開始時間", 50.0),
            patch.object(fflogs.time, "monotonic", side_effect=lambda: 時鐘[0]),
        ):
            with self.assertRaises(fflogs.FFLogs時間預算耗盡):
                fflogs.post_並重試(session, "https://example.invalid/api", 速率限制器=速率限制器)

        速率限制器.等待可送出.assert_called_once_with()
        session.post.assert_not_called()

    def test_shallow_window_budget_stop_preserves_only_completed_window_cache(self) -> None:
        副本設定 = {"key": "unreal_seiryu", "zone_id": 64}
        起始時間 = 1000
        第一窗終點 = 起始時間 + 60 * 60 * 1000 - 1
        目標終點 = 起始時間 + 2 * 60 * 60 * 1000
        第一窗報告 = {"code": "first-window-report", "startTime": 起始時間 + 100}
        時鐘 = [80.0]
        進度紀錄: list[dict[str, Any]] = []

        def 第一窗查詢(*args: Any) -> list[dict[str, Any]]:
            時鐘[0] = 121.0
            return [第一窗報告]

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(fflogs, "最大執行秒數", 100),
                patch.object(fflogs, "執行收尾保留秒數", 30),
                patch.object(fflogs, "執行開始時間", 50.0),
                patch.object(fflogs.time, "monotonic", side_effect=lambda: 時鐘[0]),
                patch.object(fflogs, "淺層掃描快取已啟用", True),
                patch.object(fflogs, "淺層掃描快取目錄", Path(directory)),
                patch.object(fflogs, "擷取可容納區間報告", side_effect=第一窗查詢) as 查詢,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(fflogs.FFLogs時間預算耗盡):
                    fflogs.擷取最新報告(
                        None, None, 副本設定, 起始時間, 目標終點, 進度紀錄.append, 掃描區間小時=1,
                    )
                快取路徑, 快取完成至, 快取報告 = fflogs.讀取淺層掃描快取(副本設定, 起始時間, 1)

            查詢.assert_called_once_with(None, None, 副本設定, 起始時間, 第一窗終點)
            self.assertIsNotNone(快取路徑)
            self.assertTrue(快取路徑.is_file())
            self.assertEqual(快取完成至, 第一窗終點)
            self.assertEqual(快取報告, [第一窗報告])
            self.assertEqual(len(list(Path(directory).glob("*.json"))), 1)

        self.assertEqual(len(進度紀錄), 2)
        self.assertEqual(進度紀錄[0]["current_window_start_at"], 起始時間)
        self.assertEqual(進度紀錄[0]["current_window_end_at"], 第一窗終點)
        self.assertEqual(進度紀錄[1]["last_completed_window_end_at"], 第一窗終點)
        self.assertEqual(進度紀錄[1]["shallow_reports_found_so_far"], 1)

    def test_shallow_pagination_does_not_query_second_page_after_budget_exhaustion(self) -> None:
        時鐘 = [80.0]

        def 第一頁查詢(*args: Any) -> dict[str, Any]:
            時鐘[0] = 121.0
            return {"reportData": {"reports": {
                "data": [{"code": "first-page-report"}],
                "has_more_pages": True,
            }}}

        with (
            patch.object(fflogs, "最大執行秒數", 100),
            patch.object(fflogs, "執行收尾保留秒數", 30),
            patch.object(fflogs, "執行開始時間", 50.0),
            patch.object(fflogs.time, "monotonic", side_effect=lambda: 時鐘[0]),
            patch.object(fflogs, "掃描全部地區報告", True),
            patch.object(fflogs, "報告查詢最大頁數", 3),
            patch.object(fflogs, "執行_graphql", side_effect=第一頁查詢) as 查詢,
        ):
            with self.assertRaises(fflogs.FFLogs時間預算耗盡):
                fflogs.擷取時間區間報告(None, None, {"zone_id": 64}, 1000, 2000)

        查詢.assert_called_once()
        self.assertEqual(查詢.call_args.args[3]["page"], 1)

    def test_report_fight_list_query_does_not_request_ranked_character_claimed(self) -> None:
        # claimed 是 FFLogs 帳號認領狀態，部分 report 會因這個欄位回傳權限錯誤；
        # 目前資料管線不使用它，避免查詢非必要欄位造成整份 report 整理失敗。
        self.assertIn("rankedCharacters", fflogs.戰鬥清單查詢)
        self.assertNotIn("claimed", fflogs.戰鬥清單查詢)

    def test_ucob_fight_list_does_not_depend_on_fflogs_kill_flag(self) -> None:
        副本設定 = {"encounter_id": 1073, "difficulty": 100}
        呼叫查詢: list[str] = []

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            呼叫查詢.append(查詢)
            return {
                "reportData": {
                    "report": {
                        "code": "ucob123",
                        "fights": [
                            {
                                "id": 21,
                                "encounterID": 1073,
                                "difficulty": 100,
                                "name": "Nael Deus Darnus / Bahamut Prime / Twintania",
                                "kill": False,
                                "startTime": 0,
                                "endTime": 619000,
                                "fightPercentage": 80,
                            },
                            {
                                "id": 22,
                                "encounterID": 1073,
                                "difficulty": 100,
                                "name": "Nael Deus Darnus / Bahamut Prime / Twintania",
                                "kill": False,
                                "startTime": 0,
                                "endTime": 957000,
                                "fightPercentage": 80,
                            },
                            {
                                "id": 23,
                                "encounterID": 1073,
                                "difficulty": 100,
                                "name": "Twintania",
                                "kill": False,
                                "startTime": 0,
                                "endTime": 900000,
                                "fightPercentage": 80,
                            },
                            {
                                "id": 24,
                                "encounterID": 1073,
                                "difficulty": 100,
                                "name": "Nael Deus Darnus / Bahamut Prime / Twintania",
                                "kill": True,
                                "startTime": 0,
                                "endTime": 1000,
                                "fightPercentage": 0,
                            },
                        ],
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql):
            報告 = fflogs.查詢通關戰鬥(None, None, 副本設定, "ucob123")

        self.assertEqual(呼叫查詢, [fflogs.戰鬥清單全部查詢])
        self.assertNotIn("killType: Kills", 呼叫查詢[0])
        self.assertIsNotNone(報告)
        self.assertEqual([戰鬥["id"] for 戰鬥 in 報告["fights"]], [22, 24])

    def test_top_fight_list_still_uses_native_kill_filter(self) -> None:
        # TOP（絕歐）P3/P4 的 enemy preload 會影響未來 Phase 判斷，但 FFLogs kill 旗標目前可用。
        # 這個測試鎖住 UCoB workaround 的範圍，避免把所有絕本都改成全 fight 查詢而增加誤收風險。
        副本設定 = {"encounter_id": 1077, "difficulty": 100}
        呼叫查詢: list[str] = []

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            呼叫查詢.append(查詢)
            return {
                "reportData": {
                    "report": {
                        "code": "top123",
                        "fights": [
                            {
                                "id": 88,
                                "encounterID": 1077,
                                "difficulty": 100,
                                "name": "The Omega Protocol",
                                "kill": True,
                                "startTime": 0,
                                "endTime": 1120000,
                            }
                        ],
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql):
            報告 = fflogs.查詢通關戰鬥(None, None, 副本設定, "top123")

        self.assertEqual(呼叫查詢, [fflogs.戰鬥清單查詢])
        self.assertIn("killType: Kills", 呼叫查詢[0])
        self.assertIsNotNone(報告)
        self.assertEqual([戰鬥["id"] for 戰鬥 in 報告["fights"]], [88])

    def test_full_fight_list_query_omits_encounter_and_kill_filters(self) -> None:
        self.assertIn("query ReportFullFightList($code: String!)", fflogs.報告完整戰鬥清單查詢)
        self.assertIn("      fights {", fflogs.報告完整戰鬥清單查詢)
        self.assertNotIn("fights(encounterID:", fflogs.報告完整戰鬥清單查詢)
        self.assertNotIn("killType: Kills", fflogs.報告完整戰鬥清單查詢)

    def test_mixed_report_filter_uses_fight_level_encounter_and_kill(self) -> None:
        副本設定 = {"key": "savage_m2s", "encounter_id": 94, "difficulty": 101}
        預查報告 = {
            "code": "mixed",
            "zone": {"id": 64, "name": "Trials (Unreal)"},
            "fights": [
                {"id": 4, "encounterID": 3009, "difficulty": 100, "kill": True},
                {"id": 7, "encounterID": 94, "difficulty": 101, "kill": False},
                {"id": 12, "encounterID": 94, "difficulty": 101, "kill": True},
            ],
        }

        篩選後 = fflogs.篩選報告通關戰鬥(副本設定, 預查報告)

        self.assertIsNotNone(篩選後)
        self.assertEqual([戰鬥["id"] for 戰鬥 in 篩選後["fights"]], [12])

    def test_mixed_report_related_encounters_include_cross_zone_clear_only(self) -> None:
        幻白虎 = {
            "key": "unreal_byakko",
            "zone_id": 64,
            "encounter_id": 3009,
            "difficulty": 100,
        }
        零式_m1s = {
            "key": "savage_m1s",
            "zone_id": 62,
            "encounter_id": 93,
            "difficulty": 101,
        }
        零式_m2s = {
            "key": "savage_m2s",
            "zone_id": 62,
            "encounter_id": 94,
            "difficulty": 101,
        }
        預查報告 = {
            "code": "mixed",
            "zone": {"id": 64},
            "fights": [
                {"id": 4, "encounterID": 3009, "difficulty": 100, "kill": True},
                {"id": 7, "encounterID": 94, "difficulty": 101, "kill": False},
                {"id": 12, "encounterID": 94, "difficulty": 101, "kill": True},
            ],
        }

        相關副本 = fflogs.取得報告相關副本清單(
            幻白虎,
            [零式_m1s, 零式_m2s, 幻白虎],
            預查報告,
        )

        self.assertEqual([副本["key"] for 副本 in 相關副本], ["unreal_byakko", "savage_m2s"])

    def test_delayed_scan_window_targets_24_to_72_hours_before_scan_end(self) -> None:
        一小時 = 60 * 60 * 1000
        掃描結束 = 100 * 一小時

        with (
            patch.object(fflogs, "延遲掃描已啟用", True),
            patch.object(fflogs, "延遲掃描最近避讓小時", 24),
            patch.object(fflogs, "延遲掃描回溯小時", 72),
        ):
            區間, 狀態 = fflogs.建立延遲掃描區間({"key": "savage_m1s"}, 掃描結束)

        self.assertEqual(區間, {"start_at": 28 * 一小時, "end_at": 76 * 一小時 - 1})
        self.assertIsNotNone(狀態)
        self.assertEqual(狀態["recent_gap_hours"], 24)
        self.assertEqual(狀態["lookback_hours"], 72)

    def test_history_scan_cursor_stays_at_last_selected_report_when_limit_is_full(self) -> None:
        歷史補查狀態 = {
            "current_cursor_at": 1000,
            "current_cursor_at_iso": fflogs.毫秒轉_iso(1000),
            "next_cursor_at": 8000,
            "next_cursor_at_iso": fflogs.毫秒轉_iso(8000),
            "windows": [
                {
                    "start_at": 1000,
                    "start_at_iso": fflogs.毫秒轉_iso(1000),
                    "end_at": 7999,
                    "end_at_iso": fflogs.毫秒轉_iso(7999),
                }
            ],
        }
        候選列表 = [
            {"code": "first", "startTime": 2000},
            {"code": "last-selected", "startTime": 5000},
        ]

        fflogs.套用歷史補查深查上限游標(
            歷史補查狀態,
            候選列表,
            {"selected": 2, "skipped_known": 0, "deferred": 3},
        )

        self.assertEqual(歷史補查狀態["next_cursor_at"], 5000)
        self.assertEqual(歷史補查狀態["cursor_resume_source"], "last_selected_report_start_time")
        self.assertEqual(歷史補查狀態["cursor_resume_report_code"], "last-selected")
        self.assertTrue(歷史補查狀態["cursor_limited_by_deep_report_limit"])

    def test_history_scan_cursor_stays_at_window_start_when_limit_was_used_by_previous_encounter(self) -> None:
        歷史補查狀態 = {
            "current_cursor_at": 1000,
            "next_cursor_at": 8000,
            "windows": [
                {
                    "start_at": 1000,
                    "end_at": 7999,
                }
            ],
        }

        fflogs.套用歷史補查深查上限游標(
            歷史補查狀態,
            [],
            {"selected": 0, "skipped_known": 5, "deferred": 20},
        )

        self.assertEqual(歷史補查狀態["next_cursor_at"], 1000)
        self.assertEqual(歷史補查狀態["cursor_resume_source"], "current_window_start")
        self.assertIsNone(歷史補查狀態["cursor_resume_report_code"])

    def test_history_deep_candidate_budget_limits_each_zone_group(self) -> None:
        額度 = fflogs.歷史補查深層候選額度(總上限=10, 群組上限=2)
        舊絕本 = {"zone_id": 59, "difficulty": 100}
        伊甸絕 = {"zone_id": 65, "difficulty": 100}

        self.assertTrue(額度.可加入(舊絕本, "old-1"))
        額度.加入(舊絕本, "old-1")
        self.assertTrue(額度.可加入(舊絕本, "old-2"))
        額度.加入(舊絕本, "old-2")

        self.assertFalse(額度.可加入(舊絕本, "old-3"))
        self.assertTrue(額度.可加入(舊絕本, "old-1"))
        self.assertTrue(額度.可加入(伊甸絕, "fru-1"))

    def test_history_deep_candidate_budget_still_honors_global_limit(self) -> None:
        額度 = fflogs.歷史補查深層候選額度(總上限=2, 群組上限=0)
        第一組 = {"zone_id": 59, "difficulty": 100}
        第二組 = {"zone_id": 65, "difficulty": 100}

        額度.加入(第一組, "first")
        額度.加入(第二組, "second")

        self.assertFalse(額度.可加入(第二組, "third"))
        self.assertTrue(額度.可加入(第一組, "first"))

    def test_graphql_private_report_error_is_report_access_error(self) -> None:
        self.assertTrue(
            fflogs.GraphQL錯誤是否為報告存取錯誤(
                [
                    {
                        "message": "This report is private.",
                        "path": ["reportData", "report"],
                    }
                ]
            )
        )
        self.assertFalse(
            fflogs.GraphQL錯誤是否為報告存取錯誤(
                [
                    {
                        "message": "You do not have permission to view the claimed characters for this user.",
                        "path": ["reportData", "report", "rankedCharacters", 0, "claimed"],
                    }
                ]
            )
        )

    def test_report_tc_player_check_accepts_ramuh_server(self) -> None:
        # FFLogs 的繁中服判定直接依 masterData.actors[].server 精確比對。拉姆是繁中服世界，
        # 若遺漏它，整份只有拉姆玩家的 report 會在進入 fight 查詢前被錯誤排除。
        with patch.object(
            fflogs,
            "執行_graphql",
            return_value={
                "reportData": {
                    "report": {
                        "masterData": {
                            "actors": [
                                {"id": 4, "name": "拉姆測試角色", "server": "拉姆", "type": "Player"},
                                {"id": 99, "name": "Omega", "server": None, "type": "NPC"},
                            ]
                        }
                    }
                }
            },
        ) as 執行查詢:
            有繁中服玩家, 玩家 = fflogs.報告是否包含繁中服玩家(None, None, "ramuh-only-report")

        self.assertTrue(有繁中服玩家)
        self.assertEqual(玩家, [{"id": 4, "name": "拉姆測試角色", "server": "拉姆", "type": "Player"}])
        執行查詢.assert_called_once_with(None, None, fflogs.深層過濾查詢, {"code": "ramuh-only-report"})

    def test_report_tc_player_check_is_cached_per_run(self) -> None:
        呼叫報告代碼: list[str] = []

        def 假繁中服檢查(session: Any, 認證池: Any, 報告代碼: str) -> tuple[bool, list[dict[str, Any]]]:
            呼叫報告代碼.append(報告代碼)
            return True, [{"name": "測試角色", "server": "巴哈姆特"}]

        快取: dict[str, dict[str, Any]] = {}

        with patch.object(fflogs, "報告是否包含繁中服玩家", 假繁中服檢查):
            第一次 = fflogs.取得本輪報告繁中服檢查結果(快取, None, None, "same-report")
            第二次 = fflogs.取得本輪報告繁中服檢查結果(快取, None, None, "same-report")

        self.assertEqual(呼叫報告代碼, ["same-report"])
        self.assertEqual(第一次, 第二次)
        self.assertTrue(第二次[0])

    def test_report_tc_player_check_cached_error_is_reused(self) -> None:
        呼叫次數 = 0

        def 假繁中服檢查(session: Any, 認證池: Any, 報告代碼: str) -> tuple[bool, list[dict[str, Any]]]:
            nonlocal 呼叫次數
            呼叫次數 += 1
            raise fflogs.FFLogs報告存取錯誤("private")

        快取: dict[str, dict[str, Any]] = {}

        with patch.object(fflogs, "報告是否包含繁中服玩家", 假繁中服檢查):
            with self.assertRaises(fflogs.FFLogs報告存取錯誤):
                fflogs.取得本輪報告繁中服檢查結果(快取, None, None, "same-report")
            with self.assertRaises(fflogs.FFLogs報告存取錯誤):
                fflogs.取得本輪報告繁中服檢查結果(快取, None, None, "same-report")

        self.assertEqual(呼叫次數, 1)

    def test_existing_report_status_check_candidates_prioritize_unchecked_newest_then_lru(self) -> None:
        副本清單 = [
            {"key": "encounter_a", "name": "副本 A"},
            {"key": "encounter_b", "name": "副本 B"},
        ]
        排行榜索引 = {
            "encounter_a": {
                "reports": {
                    "new": {"report_start_time": 3000, "fights": []},
                    "hidden": {
                        "report_start_time": 1000,
                        "report_hidden": True,
                        "fights": [],
                    },
                }
            },
            "encounter_b": {
                "reports": {
                    "old": {
                        "report_start_time": 1000,
                        "report_status_checked_at": 100,
                        "fights": [],
                    },
                    "middle": {
                        "fights": [
                            {
                                "recorded_at": 2000,
                            }
                        ]
                    },
                }
            },
        }

        候選列表 = fflogs.建立既有報告狀態巡檢候選(副本清單, 排行榜索引)

        self.assertEqual([候選["report_code"] for 候選 in 候選列表], ["new", "middle", "old"])
        self.assertIsNone(候選列表[0]["report_status_checked_at"])
        self.assertEqual(候選列表[-1]["report_status_checked_at"], 100)
        self.assertNotIn("hidden", [候選["report_code"] for 候選 in 候選列表])

    def test_existing_report_status_check_batch_uses_priority_order_without_global_cursor(self) -> None:
        候選列表 = [
            {"report_code": "unseen-new", "sort_key": [0, -3000, "a", "unseen-new"]},
            {"report_code": "unseen-middle", "sort_key": [0, -2000, "a", "unseen-middle"]},
            {"report_code": "checked-old", "sort_key": [100, -1000, "a", "checked-old"]},
        ]
        狀態 = {
            "existing_report_status_check": {
                "last_sort_key": [2000, "a", "legacy-cursor"],
            }
        }

        選取列表, 選取狀態 = fflogs.選取既有報告狀態巡檢批次(候選列表, 狀態, 2)

        self.assertEqual([候選["report_code"] for 候選 in 選取列表], ["unseen-new", "unseen-middle"])
        self.assertFalse(選取狀態["wrapped"])
        self.assertEqual(選取狀態["selection_strategy"], fflogs.既有報告狀態巡檢策略版本)

    def test_report_status_query_marks_inaccessible_archive_status(self) -> None:
        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "reportData": {
                    "report": {
                        "code": 變數["code"] if 變數 else "unknown",
                        "archiveStatus": {"isAccessible": False},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql):
            with self.assertRaises(fflogs.FFLogs報告狀態不可存取錯誤):
                fflogs.查詢報告目前狀態(None, None, "hidden-code")

    def test_report_status_query_marks_private_visibility(self) -> None:
        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "reportData": {
                    "report": {
                        "code": 變數["code"] if 變數 else "unknown",
                        "visibility": "Private",
                        "archiveStatus": {"isAccessible": True},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql):
            with self.assertRaisesRegex(fflogs.FFLogs報告狀態不可存取錯誤, "visibility=Private"):
                fflogs.查詢報告目前狀態(None, None, "private-code")

    def test_report_status_query_treats_explicit_null_as_inaccessible(self) -> None:
        with patch.object(fflogs, "執行_graphql", return_value={"reportData": {"report": None}}):
            with self.assertRaises(fflogs.FFLogs報告狀態不可存取錯誤):
                fflogs.查詢報告目前狀態(None, None, "deleted-code")

    def test_report_status_query_treats_incomplete_payload_as_transient(self) -> None:
        # FFLogs 暫時缺少資料時必須保留重試資格，不能把 payload 缺欄位當成報告下架。
        for 回應 in (
            {},
            {"reportData": None},
            {"reportData": {}},
            {"reportData": {"report": []}},
            {"reportData": {"report": "invalid"}},
        ):
            with self.subTest(回應=回應), patch.object(fflogs, "執行_graphql", return_value=回應):
                with self.assertRaises(fflogs.FFLogs暫時性API錯誤):
                    fflogs.查詢報告目前狀態(None, None, "temporary-code")

    def test_shallow_report_scan_filters_to_china_scope_when_configured(self) -> None:
        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "reportData": {
                    "reports": {
                        "data": [
                            {"code": "china", "region": {"id": fflogs.中國區域_ID, "name": "China"}},
                            {"code": "global", "region": {"id": 1, "name": "North America"}},
                        ],
                        "has_more_pages": False,
                    }
                }
            }

        with (
            patch.object(fflogs, "執行_graphql", 假_graphql),
            patch.object(fflogs, "掃描全部地區報告", False),
            patch.object(fflogs, "報告地區範圍", "china"),
        ):
            報告列表 = fflogs.擷取時間區間報告(None, None, {"zone_id": 62}, 1, 2)

        self.assertEqual([報告["code"] for 報告 in 報告列表], ["china"])

    def test_shallow_report_scan_can_keep_all_regions_for_workflow(self) -> None:
        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "reportData": {
                    "reports": {
                        "data": [
                            {"code": "china", "region": {"id": fflogs.中國區域_ID, "name": "China"}},
                            {"code": "global", "region": {"id": 1, "name": "North America"}},
                        ],
                        "has_more_pages": False,
                    }
                }
            }

        with (
            patch.object(fflogs, "執行_graphql", 假_graphql),
            patch.object(fflogs, "掃描全部地區報告", True),
            patch.object(fflogs, "報告地區範圍", "all"),
        ):
            報告列表 = fflogs.擷取時間區間報告(None, None, {"zone_id": 62}, 1, 2)

        self.assertEqual([報告["code"] for 報告 in 報告列表], ["china", "global"])

    def test_graphql_503_is_treated_as_transient_api_error(self) -> None:
        class 假回應:
            status_code = 503
            ok = False
            text = "Service Unavailable" * 80

            def json(self) -> dict[str, Any]:
                return {}

        class 假認證池:
            認證 = {"limiter": None}

            def 取得目前認證(self) -> dict[str, Any]:
                return self.認證

            def 取得_token(self, 認證: dict[str, Any]) -> tuple[dict[str, Any], str]:
                return 認證, "token"

            def 切換下一組(self) -> None:
                return None

        with patch.object(fflogs, "post_並重試", return_value=假回應()):
            with self.assertRaises(fflogs.FFLogs暫時性API錯誤) as 錯誤內容:
                fflogs.執行_graphql(
                    None,
                    假認證池(),
                    "query Test { reportData { reports { data { code } } } }",
                )

        self.assertEqual(錯誤內容.exception.status_code, 503)
        self.assertIn("已截短", str(錯誤內容.exception))

    def test_partial_state_update_keeps_failed_encounter_scan_cursor(self) -> None:
        原始狀態 = {
            "last_scanned_at": 1000,
            "last_scanned_at_iso": "1970-01-01T00:00:01+00:00",
            "encounters": {
                "done": {
                    "last_scanned_at": 1000,
                    "active_scan": {"stage": "深層過濾與成績整理"},
                    "processed_reports": {"old": {"status": "saved"}},
                },
                "deferred": {
                    "last_scanned_at": 1000,
                    "active_scan": {"stage": "淺層掃描", "current_window_start_at": 900},
                    "processed_reports": {"keep": {"status": "saved"}},
                },
            },
        }
        寫入結果: list[dict[str, Any]] = []

        def 假寫入_json(path: Any, content: dict[str, Any], **kwargs: Any) -> None:
            寫入結果.append(content)

        with (
            patch.object(fflogs, "寫入_json", 假寫入_json),
            patch.object(fflogs, "現在毫秒", return_value=3000),
        ):
            fflogs.更新狀態(
                原始狀態,
                2000,
                {"deferred_encounters": ["deferred"]},
                [{"key": "done"}],
                完整成功=False,
            )

        self.assertEqual(len(寫入結果), 1)
        新狀態 = 寫入結果[0]
        self.assertEqual(新狀態["last_scanned_at"], 1000)
        self.assertFalse(新狀態["last_run_completed"])
        self.assertEqual(新狀態["encounters"]["done"]["last_scanned_at"], 2000)
        self.assertEqual(新狀態["encounters"]["done"]["processed_reports"], {})
        self.assertNotIn("active_scan", 新狀態["encounters"]["done"])
        self.assertEqual(新狀態["encounters"]["deferred"]["last_scanned_at"], 1000)
        self.assertEqual(
            新狀態["encounters"]["deferred"]["processed_reports"],
            {"keep": {"status": "saved"}},
        )
        self.assertEqual(新狀態["encounters"]["deferred"]["active_scan"]["stage"], "淺層掃描")

    def test_deep_scan_resume_skips_checked_prefix(self) -> None:
        狀態 = {
            "encounters": {
                "ultimate": {
                    "active_scan": {
                        "stage": fflogs.深層掃描階段名稱,
                        "scan_start_at": 1000,
                        "current_report_index": 3,
                        "current_report_code": "r3",
                    }
                }
            }
        }
        報告列表 = [
            {"code": "r1"},
            {"code": "r2"},
            {"code": "r3"},
            {"code": "r4"},
        ]

        起始索引, 說明 = fflogs.取得深層掃描恢復起始索引(
            狀態,
            {"key": "ultimate"},
            報告列表,
            [{"key": "ultimate"}],
            {"ultimate": {"r1", "r2", "r3"}},
            1000,
        )

        self.assertEqual(起始索引, 3)
        self.assertIsNotNone(說明)
        self.assertIn("r4", 說明 or "")

    def test_deep_scan_resume_starts_at_first_unchecked_prefix_report(self) -> None:
        狀態 = {
            "encounters": {
                "ultimate": {
                    "active_scan": {
                        "stage": fflogs.深層掃描階段名稱,
                        "scan_start_at": 1000,
                        "current_report_code": "r4",
                    }
                }
            }
        }
        報告列表 = [
            {"code": "r1"},
            {"code": "r2"},
            {"code": "r3"},
            {"code": "r4"},
        ]

        起始索引, 說明 = fflogs.取得深層掃描恢復起始索引(
            狀態,
            {"key": "ultimate"},
            報告列表,
            [{"key": "ultimate"}],
            {"ultimate": {"r1", "r3", "r4"}},
            1000,
        )

        self.assertEqual(起始索引, 1)
        self.assertIsNotNone(說明)
        self.assertIn("r2", 說明 or "")

    def test_deep_scan_resume_does_not_skip_forced_report(self) -> None:
        狀態 = {
            "encounters": {
                "ultimate": {
                    "active_scan": {
                        "stage": fflogs.深層掃描階段名稱,
                        "scan_start_at": 1000,
                        "current_report_code": "r3",
                    }
                }
            }
        }
        報告列表 = [{"code": "r1"}, {"code": "r2"}, {"code": "r3"}]

        起始索引, 說明 = fflogs.取得深層掃描恢復起始索引(
            狀態,
            {"key": "ultimate"},
            報告列表,
            [{"key": "ultimate"}],
            {"ultimate": {"r1", "r2", "r3"}},
            1000,
            強制處理報告代碼={"r2"},
        )

        self.assertEqual(起始索引, 1)
        self.assertIsNotNone(說明)
        self.assertIn("r2", 說明 or "")

    def test_deep_scan_resume_can_use_previous_progress_snapshot(self) -> None:
        狀態 = {
            "encounters": {
                "ultimate": {
                    "active_scan": {
                        "stage": "準備掃描",
                        "scan_start_at": 1000,
                    }
                }
            }
        }
        前次即時進度 = {
            "stage": fflogs.深層掃描階段名稱,
            "scan_start_at": 1000,
            "current_report_code": "r2",
        }

        起始索引, 說明 = fflogs.取得深層掃描恢復起始索引(
            狀態,
            {"key": "ultimate"},
            [{"code": "r1"}, {"code": "r2"}, {"code": "r3"}],
            [{"key": "ultimate"}],
            {"ultimate": {"r1", "r2"}},
            1000,
            前次即時進度=前次即時進度,
        )

        self.assertEqual(起始索引, 2)
        self.assertIsNotNone(說明)
        self.assertIn("r3", 說明 or "")

    def test_processed_prefix_fast_forward_stops_at_first_unprocessed_report(self) -> None:
        起始索引 = fflogs.取得已處理報告前綴快轉索引(
            [{"code": "r1"}, {"code": "r2"}, {"code": "r3"}],
            [{"key": "ultimate"}],
            {"ultimate": {"r1"}},
        )

        self.assertEqual(起始索引, 1)

    def test_深層排序優先人工及真正近期且完整保留原候選(self) -> None:
        結束時間 = 1_000_000_000
        一天 = 24 * 60 * 60 * 1000
        報告列表 = [
            {"code": "old-a", "startTime": 結束時間 - 90 * 一天, "_scan_source": "recent"},
            {"code": "old-b", "startTime": 結束時間 - 30 * 一天},
            {"code": "recent-boundary", "startTime": 結束時間 - 一天},
            {"code": "recent-now", "startTime": 結束時間},
            {"code": "manual-old", "startTime": 結束時間 - 60 * 一天},
            {"code": "missing-time"},
            {"code": "future", "startTime": 結束時間 + 1},
            {"code": "history", "startTime": 結束時間 - 120 * 一天, "_scan_source": "history"},
            {"code": "manual-recent", "startTime": 結束時間 - 1},
        ]
        原始內容 = copy.deepcopy(報告列表)
        with patch.object(fflogs, "增量掃描回溯小時", 24):
            結果 = fflogs.排定深層報告優先序(
                報告列表, {"manual-old", "manual-recent"}, 結束時間,
            )
        self.assertEqual([報告["code"] for 報告 in 結果], [
            "manual-old", "manual-recent", "recent-boundary", "recent-now",
            "old-a", "old-b", "missing-time", "future", "history",
        ])
        self.assertEqual(報告列表, 原始內容)
        self.assertCountEqual([id(報告) for 報告 in 結果], [id(報告) for 報告 in 報告列表])

    def test_延遲優先沿用啟用設定及毫秒邊界且保留全部候選(self) -> None:
        一小時 = 60 * 60 * 1000
        結束時間 = 100 * 一小時
        報告列表 = [
            {"code": "backlog", "startTime": 1},
            {"code": "outside-delayed", "startTime": 結束時間 - 72 * 一小時 - 1},
            {"code": "delayed-oldest", "startTime": 結束時間 - 72 * 一小時},
            # 延遲報告可能已包含在積欠的 recent 查詢內，合併去重後仍應優先。
            {"code": "delayed-newest", "startTime": 結束時間 - 24 * 一小時 - 1, "_scan_source": "recent"},
            {"code": "recent-boundary", "startTime": 結束時間 - 24 * 一小時},
            {"code": "recent-now", "startTime": 結束時間},
            {"code": "manual", "startTime": 結束時間 - 48 * 一小時},
            {"code": "missing-time", "_scan_source": "delayed"},
            {"code": "future", "startTime": 結束時間 + 1},
        ]
        原始內容 = copy.deepcopy(報告列表)
        for 啟用, 預期其餘 in [
            (False, ["backlog", "outside-delayed", "delayed-oldest", "delayed-newest"]),
            (True, ["delayed-oldest", "delayed-newest", "backlog", "outside-delayed"]),
        ]:
            with (
                self.subTest(延遲掃描已啟用=啟用),
                patch.object(fflogs, "增量掃描回溯小時", 24),
                patch.object(fflogs, "延遲掃描已啟用", 啟用),
                patch.object(fflogs, "延遲掃描最近避讓小時", 24),
                patch.object(fflogs, "延遲掃描回溯小時", 72),
            ):
                區間, _狀態 = fflogs.建立延遲掃描區間({"key": "ultimate"}, 結束時間)
                結果 = fflogs.排定深層報告優先序(
                    報告列表, {"manual"}, 結束時間, 延遲掃描區間=區間,
                )
                self.assertEqual([報告["code"] for 報告 in 結果], [
                    "manual", "recent-boundary", "recent-now", *預期其餘, "missing-time", "future",
                ])
                self.assertEqual(報告列表, 原始內容)
                self.assertCountEqual([id(報告) for 報告 in 結果], [id(報告) for 報告 in 報告列表])

    def test_延遲優先尊重自訂避讓回溯及副本起掃下限(self) -> None:
        一小時 = 60 * 60 * 1000
        結束時間 = 100 * 一小時
        報告列表 = [
            {"code": "backlog", "startTime": 1},
            *[{"code": str(小時), "startTime": 結束時間 - 小時 * 一小時}
              for 小時 in (60, 48, 37, 36, 30, 24, 20, 12)],
        ]
        # 用明確期待的候選順序驗證設定效果。重疊區間仍歸近期；區間空白時
        # 不得自行擴張到預設 72 小時或把避讓範圍中的舊報告升到延遲優先。
        for 避讓, 回溯, 起掃小時, 預期其餘 in [
            (36, 48, None, ["48", "37", "backlog", "60", "36", "30"]),
            (12, 48, None, ["48", "37", "36", "30", "backlog", "60"]),
            (24, 72, 40, ["37", "36", "30", "backlog", "60", "48"]),
            (72, 72, None, ["backlog", "60", "48", "37", "36", "30"]),
            (24, 72, 12, ["backlog", "60", "48", "37", "36", "30"]),
        ]:
            with (
                self.subTest(避讓=避讓, 回溯=回溯, 起掃小時=起掃小時),
                patch.object(fflogs, "增量掃描回溯小時", 24),
                patch.object(fflogs, "延遲掃描已啟用", True),
                patch.object(fflogs, "延遲掃描最近避讓小時", 避讓),
                patch.object(fflogs, "延遲掃描回溯小時", 回溯),
            ):
                副本 = {"key": "ultimate"}
                if 起掃小時 is not None:
                    副本["scan_start_date"] = fflogs.毫秒轉_iso(結束時間 - 起掃小時 * 一小時)
                區間, _狀態 = fflogs.建立延遲掃描區間(副本, 結束時間)
                結果 = fflogs.排定深層報告優先序(報告列表, set(), 結束時間, 延遲掃描區間=區間)
                self.assertEqual([報告["code"] for 報告 in 結果], ["24", "20", "12", *預期其餘])
                self.assertCountEqual([id(報告) for 報告 in 結果], [id(報告) for 報告 in 報告列表])

    def test_重排後恢復不得略過新近期報告或已知人工重抓(self) -> None:
        結束時間 = 1_000_000_000
        副本 = {"key": "ultimate_futures_rewritten"}
        原掃描起點 = 1_000
        前次進度 = {
            "stage": fflogs.深層掃描階段名稱,
            "scan_start_at": 原掃描起點,
            "current_report_code": "old-b",
            "current_report_index": 2,
            "total_reports": 3,
        }
        原始報告 = [
            {"code": "old-a", "startTime": 10_000},
            {"code": "old-b", "startTime": 20_000},
            {"code": "old-c", "startTime": 30_000},
            {"code": "recent-known", "startTime": 結束時間 - 1_000},
            {"code": "recent-new", "startTime": 結束時間},
            {"code": "delayed-known", "startTime": 結束時間 - 48 * 60 * 60 * 1000},
            {"code": "delayed-new", "startTime": 結束時間 - 25 * 60 * 60 * 1000},
        ]
        for 強制代碼, 近期已完成, 預期索引, 預期代碼 in [
            (set(), False, 1, "recent-new"),
            (set(), True, 3, "delayed-new"),
            ({"old-b"}, True, 0, "old-b"),
            ({"delayed-known"}, True, 0, "delayed-known"),
        ]:
            已知 = {副本["key"]: {"old-a", "old-b", "recent-known", "delayed-known"}}
            if 近期已完成:
                已知[副本["key"]].add("recent-new")
            with (
                self.subTest(強制代碼=強制代碼, 近期已完成=近期已完成),
                patch.object(fflogs, "增量掃描回溯小時", 24),
                patch.object(fflogs, "延遲掃描已啟用", True),
                patch.object(fflogs, "延遲掃描最近避讓小時", 24),
                patch.object(fflogs, "延遲掃描回溯小時", 72),
            ):
                區間, _狀態 = fflogs.建立延遲掃描區間(副本, 結束時間)
                報告列表 = fflogs.排定深層報告優先序(原始報告, 強制代碼, 結束時間, 延遲掃描區間=區間)
                前綴 = fflogs.取得已處理報告前綴快轉索引(
                    報告列表, [副本], 已知, 強制處理報告代碼=強制代碼,
                )
                恢復, _說明 = fflogs.取得深層掃描恢復起始索引(
                    {}, 副本, 報告列表, [副本], 已知, 原掃描起點,
                    強制處理報告代碼=強制代碼, 前次即時進度=前次進度,
                )
                self.assertEqual(max(前綴, 恢復), 預期索引)
                self.assertEqual(報告列表[預期索引]["code"], 預期代碼)
                self.assertEqual(前次進度["scan_start_at"], 原掃描起點)

    def test_processed_prefix_fast_forward_does_not_skip_forced_report(self) -> None:
        起始索引 = fflogs.取得已處理報告前綴快轉索引(
            [{"code": "r1"}, {"code": "r2"}, {"code": "r3"}],
            [{"key": "ultimate"}],
            {"ultimate": {"r1", "r2", "r3"}},
            強制處理報告代碼={"r2"},
        )

        self.assertEqual(起始索引, 1)

    def test_processed_prefix_fast_forward_requires_all_same_zone_encounters_checked(self) -> None:
        起始索引 = fflogs.取得已處理報告前綴快轉索引(
            [{"code": "r1"}, {"code": "r2"}],
            [{"key": "ultimate_a"}, {"key": "ultimate_b"}],
            {
                "ultimate_a": {"r1", "r2"},
                "ultimate_b": {"r2"},
            },
        )

        self.assertEqual(起始索引, 0)

    def test_batch_query_keeps_each_fight_as_separate_alias(self) -> None:
        副本設定 = {"encounter_id": 93, "difficulty": 101}
        呼叫紀錄: list[tuple[str, dict[str, Any]]] = []

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            呼叫紀錄.append((查詢, 變數 or {}))
            self.assertIn("fightIDs: [11]", 查詢)
            self.assertIn("fightIDs: [22]", 查詢)
            self.assertIn("killType: Kills", 查詢)
            self.assertIn("dataType: Healing", 查詢)
            self.assertNotIn("rankings_0: rankings", 查詢)
            return {
                "reportData": {
                    "report": {
                        "playerDetails_0": {"fight": 11},
                        "damageDone_0": {"fight": 11},
                        "healing_0": {"fight": 11},
                        "playerDetails_1": {"fight": 22},
                        "damageDone_1": {"fight": 22},
                        "healing_1": {"fight": 22},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql), contextlib.redirect_stderr(io.StringIO()):
            結果 = fflogs.查詢多場玩家成績(None, None, 副本設定, "abc123", [11, 22])

        self.assertEqual(len(呼叫紀錄), 1)
        self.assertEqual(呼叫紀錄[0][1], {"code": "abc123", "encounterID": 93, "difficulty": 101})
        self.assertEqual(結果[11]["player_details"], {"fight": 11})
        self.assertEqual(結果[22]["damage_done"], {"fight": 22})
        self.assertEqual(結果[11]["healing"], {"fight": 11})

    def test_ucob_batch_player_stats_omits_native_kill_filter(self) -> None:
        副本設定 = {"encounter_id": 1073, "difficulty": 100}
        呼叫查詢: list[str] = []

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            呼叫查詢.append(查詢)
            return {
                "reportData": {
                    "report": {
                        "playerDetails_0": {"fight": 42},
                        "damageDone_0": {"fight": 42},
                        "healing_0": {"fight": 42},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql), contextlib.redirect_stderr(io.StringIO()):
            結果 = fflogs.查詢多場玩家成績(None, None, 副本設定, "ucob123", [42])

        self.assertEqual(len(呼叫查詢), 1)
        self.assertIn("fightIDs: [42]", 呼叫查詢[0])
        self.assertNotIn("killType: Kills", 呼叫查詢[0])
        self.assertEqual(結果[42]["damage_done"], {"fight": 42})

    def test_batch_query_can_pin_each_fight_to_explicit_time_window(self) -> None:
        副本設定 = {"encounter_id": 94, "difficulty": 101}

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            self.assertIn("fightIDs: [31]", 查詢)
            self.assertIn("startTime: 12012597.0", 查詢)
            self.assertIn("endTime: 12604496.0", 查詢)
            return {
                "reportData": {
                    "report": {
                        "playerDetails_0": {"fight": 31},
                        "damageDone_0": {"fight": 31},
                        "healing_0": {"fight": 31},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql), contextlib.redirect_stderr(io.StringIO()):
            結果 = fflogs.查詢多場玩家成績(
                None,
                None,
                副本設定,
                "abc123",
                [31],
                {31: {"start_time": 12012597, "end_time": 12604496}},
            )

        self.assertEqual(結果[31]["damage_done"], {"fight": 31})

    def test_batch_query_splits_when_fflogs_rejects_alias_size(self) -> None:
        副本設定 = {"encounter_id": 93, "difficulty": 101}
        呼叫戰鬥_id: list[list[int]] = []

        def 假_graphql(
            session: Any,
            認證池: Any,
            查詢: str,
            變數: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            本次戰鬥_id = []
            if "fightIDs: [11]" in 查詢:
                本次戰鬥_id.append(11)
            if "fightIDs: [22]" in 查詢:
                本次戰鬥_id.append(22)
            呼叫戰鬥_id.append(本次戰鬥_id)
            if len(本次戰鬥_id) > 1:
                raise fflogs.FFLogsGraphQL錯誤([{"message": "query is too complex"}])

            戰鬥_id = 本次戰鬥_id[0]
            return {
                "reportData": {
                    "report": {
                        "playerDetails_0": {"fight": 戰鬥_id},
                        "damageDone_0": {"fight": 戰鬥_id},
                        "healing_0": {"fight": 戰鬥_id},
                    }
                }
            }

        with patch.object(fflogs, "執行_graphql", 假_graphql), contextlib.redirect_stderr(io.StringIO()):
            結果 = fflogs.查詢多場玩家成績(None, None, 副本設定, "abc123", [11, 22])

        self.assertEqual(呼叫戰鬥_id, [[11, 22], [11], [22]])
        self.assertEqual(結果[11]["healing"], {"fight": 11})
        self.assertEqual(結果[22]["player_details"], {"fight": 22})

    def test_report_score_uses_one_stats_batch_for_multiple_fights(self) -> None:
        副本設定 = {
            "key": "savage_m1s",
            "name": "零式 M1S / 黑貓",
            "category": "零式",
            "zone_id": 62,
            "encounter_id": 93,
            "difficulty": 101,
        }
        淺層報告 = {"code": "abc123", "title": "測試報告", "startTime": 100000, "endTime": 130000}
        批次呼叫: list[list[int]] = []

        def 假通關戰鬥(
            session: Any,
            認證池: Any,
            目標副本: dict[str, Any],
            報告代碼: str,
        ) -> dict[str, Any]:
            return {
                "code": 報告代碼,
                "title": "測試報告",
                "startTime": 100000,
                "endTime": 130000,
                "fights": [
                    {
                        "id": 1,
                        "encounterID": 93,
                        "difficulty": 101,
                        "kill": True,
                        "startTime": 0,
                        "endTime": 10000,
                        "combatTime": 10000,
                    },
                    {
                        "id": 2,
                        "encounterID": 93,
                        "difficulty": 101,
                        "kill": True,
                        "startTime": 20000,
                        "endTime": 30000,
                        "combatTime": 10000,
                    },
                ],
            }

        def 假多場玩家成績(
            session: Any,
            認證池: Any,
            目標副本: dict[str, Any],
            報告代碼: str,
            戰鬥_id清單: list[int],
            戰鬥時間範圍索引: dict[int, dict[str, int | float]] | None = None,
        ) -> dict[int, dict[str, Any]]:
            批次呼叫.append(list(戰鬥_id清單))
            return {戰鬥_id: 建立測試原始成績(戰鬥_id * 10000) for 戰鬥_id in 戰鬥_id清單}

        def 不應呼叫單場玩家成績(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError("建立報告成績應使用批次玩家成績查詢，避免每場 fight 各打一個 API request。")

        gcd呼叫: list[tuple[str, int, int]] = []

        class 假即時Gcd計算器:
            def 補齊戰鬥玩家GCD覆蓋率(
                self,
                session: Any,
                認證池: Any,
                報告代碼: str,
                副本設定: dict[str, Any],
                戰鬥: dict[str, Any],
                玩家列表: list[dict[str, Any]],
            ) -> None:
                gcd呼叫.append((報告代碼, 戰鬥["fight_id"], len(玩家列表)))
                for 玩家 in 玩家列表:
                    玩家["gcd_coverage"] = {"percent": 97.5, "calculation_version": 1}
                    玩家["gcd_coverage_status"] = {"state": "ok"}

        with (
            patch.object(fflogs, "查詢通關戰鬥", 假通關戰鬥),
            patch.object(fflogs, "查詢多場玩家成績", 假多場玩家成績),
            patch.object(fflogs, "查詢玩家成績", 不應呼叫單場玩家成績),
        ):
            成績 = fflogs.建立報告成績(
                None,
                None,
                副本設定,
                淺層報告,
                [{"server": "巴哈姆特"}],
                假即時Gcd計算器(),
            )

        self.assertEqual(批次呼叫, [[1, 2]])
        self.assertEqual(gcd呼叫, [("abc123", 1, 1), ("abc123", 2, 1)])
        self.assertIsNotNone(成績)
        self.assertEqual(len(成績["fights"]), 2)
        self.assertEqual(成績["fights"][0]["players"][0]["dps"], 1000)
        self.assertEqual(成績["fights"][1]["players"][0]["dps"], 2000)
        self.assertEqual(成績["fights"][0]["players"][0]["gcd_coverage"]["percent"], 97.5)

    def test_report_score_can_use_preloaded_mixed_report_for_cross_zone_fight(self) -> None:
        副本設定 = {
            "key": "savage_m2s",
            "name": "零式 M2S / 蜂蜂",
            "category": "零式",
            "zone_id": 62,
            "encounter_id": 94,
            "difficulty": 101,
        }
        淺層報告 = {"code": "mixed123", "title": "主 zone 是幻白虎", "startTime": 100000, "endTime": 800000}
        預查報告 = {
            "code": "mixed123",
            "title": "主 zone 是幻白虎",
            "startTime": 100000,
            "endTime": 800000,
            "zone": {"id": 64, "name": "Trials (Unreal)"},
            "fights": [
                {
                    "id": 4,
                    "encounterID": 3009,
                    "difficulty": 100,
                    "kill": True,
                    "startTime": 0,
                    "endTime": 600000,
                    "combatTime": 600000,
                },
                {
                    "id": 12,
                    "encounterID": 94,
                    "difficulty": 101,
                    "kill": True,
                    "startTime": 620000,
                    "endTime": 700000,
                    "combatTime": 80000,
                },
            ],
        }
        批次呼叫: list[list[int]] = []

        def 不應查通關戰鬥(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise AssertionError("已有完整 fight list 時，不應再查一次通關戰鬥清單。")

        def 假多場玩家成績(
            session: Any,
            認證池: Any,
            目標副本: dict[str, Any],
            報告代碼: str,
            戰鬥_id清單: list[int],
            戰鬥時間範圍索引: dict[int, dict[str, int | float]] | None = None,
        ) -> dict[int, dict[str, Any]]:
            批次呼叫.append(list(戰鬥_id清單))
            原始成績 = 建立測試原始成績(80000)
            原始成績["damage_done"]["data"]["combatTime"] = 80000
            原始成績["damage_done"]["data"]["totalTime"] = 80000
            原始成績["damage_done"]["data"]["entries"][0]["activeTime"] = 76000
            return {12: 原始成績}

        with (
            patch.object(fflogs, "查詢通關戰鬥", 不應查通關戰鬥),
            patch.object(fflogs, "查詢多場玩家成績", 假多場玩家成績),
        ):
            成績 = fflogs.建立報告成績(
                None,
                None,
                副本設定,
                淺層報告,
                [{"server": "巴哈姆特"}],
                預查報告=預查報告,
            )

        self.assertEqual(批次呼叫, [[12]])
        self.assertIsNotNone(成績)
        self.assertEqual(成績["zone"], {"id": 64, "name": "Trials (Unreal)"})
        self.assertEqual([戰鬥["fight_id"] for 戰鬥 in 成績["fights"]], [12])
        self.assertEqual(成績["fights"][0]["encounter_id"], 94)
        self.assertEqual(成績["fights"][0]["players"][0]["name"], "測試角色")

    def test_report_score_defers_when_damage_table_is_still_partial(self) -> None:
        副本設定 = {
            "key": "savage_m2s",
            "name": "零式 M2S / 蜂蜂",
            "category": "零式",
            "zone_id": 62,
            "encounter_id": 94,
            "difficulty": 101,
        }
        淺層報告 = {"code": "partial123", "title": "測試報告", "startTime": 100000, "endTime": 105000}

        def 假通關戰鬥(
            session: Any,
            認證池: Any,
            目標副本: dict[str, Any],
            報告代碼: str,
        ) -> dict[str, Any]:
            return {
                "code": 報告代碼,
                "title": "測試報告",
                "startTime": 100000,
                # report.endTime 只到 fight 開始後 5 秒，但 fight.endTime 是 10 秒。
                # 這代表 FFLogs 尚未完整匯出 damageDone table，不能落地成排行榜資料。
                "endTime": 105000,
                "fights": [
                    {
                        "id": 31,
                        "encounterID": 94,
                        "difficulty": 101,
                        "kill": True,
                        "startTime": 0,
                        "endTime": 10000,
                        "combatTime": 10000,
                    }
                ],
            }

        def 假多場玩家成績(
            session: Any,
            認證池: Any,
            目標副本: dict[str, Any],
            報告代碼: str,
            戰鬥_id清單: list[int],
            戰鬥時間範圍索引: dict[int, dict[str, int | float]] | None = None,
        ) -> dict[int, dict[str, Any]]:
            原始成績 = 建立測試原始成績(10000)
            原始成績["damage_done"]["data"]["totalTime"] = 1000
            原始成績["damage_done"]["data"]["combatTime"] = 1000
            原始成績["damage_done"]["data"]["entries"][0]["activeTime"] = 900
            return {31: 原始成績}

        with (
            patch.object(fflogs, "查詢通關戰鬥", 假通關戰鬥),
            patch.object(fflogs, "查詢多場玩家成績", 假多場玩家成績),
        ):
            with self.assertRaises(fflogs.FFLogs報告尚未完整匯出錯誤) as 錯誤內容:
                fflogs.建立報告成績(None, None, 副本設定, 淺層報告, [{"server": "巴哈姆特"}])

        self.assertEqual(錯誤內容.exception.報告代碼, "partial123")
        self.assertEqual(錯誤內容.exception.戰鬥_id, 31)
        self.assertEqual(錯誤內容.exception.報告結束時間戳記, 105000)
        self.assertEqual(錯誤內容.exception.戰鬥結束時間戳記, 110000)

    def test_retryable_incomplete_export_status_is_not_treated_as_processed(self) -> None:
        副本設定 = {"key": "savage_m2s"}
        狀態 = {
            "encounters": {
                "savage_m2s": {
                    "processed_reports": {
                        "retry-me": {"status": fflogs.報告尚未完整匯出狀態},
                    },
                    "checked_reports": {
                        "retry-me-too": {"status": fflogs.報告尚未完整匯出狀態},
                        "done": {"status": "saved"},
                    },
                }
            }
        }

        with patch.object(fflogs, "讀取排行榜檔案", return_value={"reports": {}}):
            已處理 = fflogs.讀取已處理報告代碼(狀態, 副本設定)

        self.assertNotIn("retry-me", 已處理)
        self.assertNotIn("retry-me-too", 已處理)
        self.assertIn("done", 已處理)

    def test_recent_no_clear_status_is_retried_only_inside_retry_window(self) -> None:
        副本設定 = {"key": "savage_m3s"}
        現在 = 1_000_000_000
        一小時 = 60 * 60 * 1000
        狀態 = {
            "encounters": {
                "savage_m3s": {
                    "processed_reports": {
                        "recent-no-clear": {
                            "status": fflogs.無通關報告狀態,
                            "processed_at": 現在 - 一小時,
                        },
                    },
                    "checked_reports": {
                        "old-no-clear": {
                            "status": fflogs.無通關報告狀態,
                            "processed_at": 現在 - 25 * 一小時,
                        },
                        "done": {"status": "saved"},
                    },
                }
            }
        }

        with (
            patch.object(fflogs, "讀取排行榜檔案", return_value={"reports": {}}),
            patch.object(fflogs, "現在毫秒", return_value=現在),
            patch.object(fflogs, "無通關報告重試毫秒", 24 * 一小時),
        ):
            已處理 = fflogs.讀取已處理報告代碼(狀態, 副本設定)
            嚴格已知 = fflogs.讀取已處理報告代碼(
                狀態,
                副本設定,
                可重試報告視為未處理=False,
            )

        self.assertNotIn("recent-no-clear", 已處理)
        self.assertIn("old-no-clear", 已處理)
        self.assertIn("done", 已處理)
        self.assertIn("recent-no-clear", 嚴格已知)
        self.assertIn("old-no-clear", 嚴格已知)
        self.assertIn("done", 嚴格已知)

    def test_無通關重試窗口固定且分片還原後不延長(self) -> None:
        副本 = {"key": "runtime"}
        起點 = 1_000_000_000
        一小時 = 60 * 60 * 1000
        狀態: dict[str, Any] = {}
        with tempfile.TemporaryDirectory(prefix="fflogs-no-clear-") as 暫存:
            with (
                patch.object(fflogs, "狀態檔案路徑", Path(暫存) / "state.json"),
                patch.object(fflogs, "現在毫秒", return_value=起點) as 時鐘,
                patch.object(fflogs, "無通關報告重試毫秒", 24 * 一小時),
            ):
                for 小時 in (0, 3, 23, 24, 25):
                    時鐘.return_value = 起點 + 小時 * 一小時
                    fflogs.標記報告處理狀態(狀態, 副本, "NoClear", fflogs.無通關報告狀態)
                    狀態 = fflogs.讀取狀態檔案()
                    紀錄 = 狀態["encounters"]["runtime"]["checked_reports"]["NoClear"]
                    self.assertEqual(紀錄["first_no_clear_at"], 起點)
                    self.assertEqual(紀錄["processed_at"], 時鐘.return_value)
                    self.assertEqual(fflogs.報告處理記錄可重試(紀錄), 小時 <= 24)

                # 25 小時後的人工重抓仍允許執行，只是不替相同 no-clear 重開自動窗口。
                with patch.object(fflogs, "讀取排行榜檔案", return_value={"reports": {}}):
                    已知 = fflogs.讀取已處理報告代碼(狀態, 副本)
                self.assertIn("NoClear", 已知)
                self.assertEqual(fflogs.取得已處理報告前綴快轉索引(
                    [{"code": "NoClear"}], [副本], {"runtime": 已知},
                    強制處理報告代碼={"NoClear"},
                ), 0)

    def test_舊無通關checkpoint沿用原處理時間且不影響未完整匯出(self) -> None:
        副本 = {"key": "runtime"}
        起點 = 1_000_000_000
        一小時 = 60 * 60 * 1000
        舊紀錄 = {"status": fflogs.無通關報告狀態, "processed_at": 起點}
        狀態 = {"encounters": {"runtime": {"checked_reports": {"Legacy": 舊紀錄}}}}
        with (
            patch.object(fflogs, "現在毫秒", return_value=起點 + 25 * 一小時),
            patch.object(fflogs, "無通關報告重試毫秒", 24 * 一小時),
        ):
            fflogs.標記報告處理狀態(
                狀態, 副本, "Legacy", fflogs.無通關報告狀態, 立即寫入=False,
            )
            紀錄 = 狀態["encounters"]["runtime"]["checked_reports"]["Legacy"]
            self.assertEqual(紀錄["first_no_clear_at"], 起點)
            self.assertFalse(fflogs.報告處理記錄可重試(紀錄))
            fflogs.標記報告處理狀態(
                狀態, 副本, "Legacy", fflogs.報告尚未完整匯出狀態, 立即寫入=False,
            )
            紀錄 = 狀態["encounters"]["runtime"]["checked_reports"]["Legacy"]
            self.assertNotIn("first_no_clear_at", 紀錄)
            self.assertTrue(fflogs.報告處理記錄可重試(紀錄))

    def test_新舊state合併保留首次無通關時間(self) -> None:
        起點 = 1_000_000_000
        一小時 = 60 * 60 * 1000
        固定窗口紀錄 = {
            "status": fflogs.無通關報告狀態,
            "first_no_clear_at": 起點,
            "processed_at": 起點 + 23 * 一小時,
        }
        舊格式較新紀錄 = {
            "status": fflogs.無通關報告狀態,
            "processed_at": 起點 + 25 * 一小時,
        }
        for 內嵌, 分片 in (
            (固定窗口紀錄, 舊格式較新紀錄),
            (舊格式較新紀錄, 固定窗口紀錄),
        ):
            with self.subTest(內嵌有固定窗口="first_no_clear_at" in 內嵌):
                合併 = fflogs.state_store.merge_checked_reports({"Report": 內嵌}, {"Report": 分片})
                self.assertEqual(合併["Report"]["first_no_clear_at"], 起點)
                self.assertEqual(合併["Report"]["processed_at"], 起點 + 25 * 一小時)
                with (
                    patch.object(fflogs, "現在毫秒", return_value=起點 + 25 * 一小時),
                    patch.object(fflogs, "無通關報告重試毫秒", 24 * 一小時),
                ):
                    self.assertFalse(fflogs.報告處理記錄可重試(合併["Report"]))

    def test_已存成績不因無通關重查checkpoint消失(self) -> None:
        副本 = {"key": "runtime"}
        狀態 = {"encounters": {"runtime": {"checked_reports": {
            "Saved": {"status": "saved", "processed_at": 1_000},
        }}}}
        排行榜 = {"reports": {"Saved": 建立測試排行榜報告("Saved")}}
        原始排行榜 = copy.deepcopy(排行榜)
        with (
            patch.object(fflogs, "現在毫秒", return_value=10_000),
            patch.object(fflogs, "讀取排行榜檔案", return_value=排行榜),
        ):
            fflogs.標記報告處理狀態(
                狀態, 副本, "Saved", fflogs.無通關報告狀態, 立即寫入=False,
            )
            self.assertIn("Saved", fflogs.讀取已處理報告代碼(狀態, 副本))
        self.assertEqual(排行榜, 原始排行榜)
        self.assertEqual(
            狀態["encounters"]["runtime"]["checked_reports"]["Saved"]["first_no_clear_at"],
            10_000,
        )

    def test_ultimate_known_report_without_clear_rule_revision_needs_history_recheck(self) -> None:
        副本設定 = {"key": "ultimate_bahamut", "category": "絕", "encounter_id": 1073}
        副本狀態 = {
            "checked_reports": {
                "old-no-clear": {"status": fflogs.無通關報告狀態},
                "old-no-tc": {"status": fflogs.無繁中服玩家報告狀態},
                "already-rechecked": {
                    "status": fflogs.無通關報告狀態,
                    "clear_rule_revision": fflogs.絕本通關規則版本,
                },
            }
        }

        self.assertTrue(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "old-no-clear",
                副本狀態,
                {"old-no-clear", "old-no-tc", "already-rechecked"},
            )
        )
        self.assertFalse(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "old-no-tc",
                副本狀態,
                {"old-no-clear", "old-no-tc", "already-rechecked"},
            )
        )
        self.assertFalse(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "already-rechecked",
                副本狀態,
                {"old-no-clear", "old-no-tc", "already-rechecked"},
            )
        )
        self.assertFalse(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "unknown",
                副本狀態,
                {"old-no-clear", "old-no-tc", "already-rechecked"},
            )
        )

    def test_unaffected_ultimate_report_never_needs_clear_rule_recheck(self) -> None:
        副本設定 = {"key": "ultimate_omega", "category": "絕", "encounter_id": 1077}
        副本狀態 = {"checked_reports": {"known": {"status": fflogs.無通關報告狀態}}}

        self.assertFalse(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "known",
                副本狀態,
                {"known"},
            )
        )

    def test_non_ultimate_report_never_needs_ultimate_clear_rule_recheck(self) -> None:
        副本設定 = {"key": "savage_m3s", "category": "零式"}
        副本狀態 = {"checked_reports": {"known": {"status": fflogs.無通關報告狀態}}}

        self.assertFalse(
            fflogs.報告需要絕本通關規則重判(
                副本設定,
                "known",
                副本狀態,
                {"known"},
            )
        )
        self.assertEqual(
            fflogs.建立報告處理額外內容({"key": "ultimate_omega", "category": "絕"}, {"has_clear": True}),
            {
                "has_clear": True,
                "mixed_report_dispatch_revision": fflogs.混合Report分派版本,
                "clear_rule_revision": fflogs.絕本通關規則版本,
            },
        )
        self.assertEqual(
            fflogs.建立報告處理額外內容(副本設定, {"has_clear": True}),
            {
                "has_clear": True,
                "mixed_report_dispatch_revision": fflogs.混合Report分派版本,
            },
        )

    def test_known_report_without_mixed_dispatch_revision_needs_recheck(self) -> None:
        副本狀態 = {
            "checked_reports": {
                "old-saved": {"status": "saved"},
                "new-saved": {
                    "status": "saved",
                    "mixed_report_dispatch_revision": fflogs.混合Report分派版本,
                },
                "no-tc": {"status": fflogs.無繁中服玩家報告狀態},
            }
        }

        self.assertTrue(
            fflogs.報告需要混合Report分派重查(
                "old-saved",
                副本狀態,
                {"old-saved", "new-saved", "no-tc", "ranking-only"},
            )
        )
        self.assertTrue(
            fflogs.報告需要混合Report分派重查(
                "ranking-only",
                副本狀態,
                {"old-saved", "new-saved", "no-tc", "ranking-only"},
            )
        )
        self.assertFalse(
            fflogs.報告需要混合Report分派重查(
                "new-saved",
                副本狀態,
                {"old-saved", "new-saved", "no-tc", "ranking-only"},
            )
        )
        self.assertFalse(
            fflogs.報告需要混合Report分派重查(
                "no-tc",
                副本狀態,
                {"old-saved", "new-saved", "no-tc", "ranking-only"},
            )
        )
        self.assertFalse(
            fflogs.報告需要混合Report分派重查(
                "unknown",
                副本狀態,
                {"old-saved", "new-saved", "no-tc", "ranking-only"},
            )
        )

    def test_ranking_rebuild_prefers_reports_over_stale_flat_entries(self) -> None:
        排行榜 = {
            "encounter": {"key": "savage_m2s", "name": "零式 M2S / 蜂蜂"},
            "ranking_entries": [
                {
                    "character_name": "測試角色",
                    "server": "巴哈姆特",
                    "job": "Dancer",
                    "dps": 99999,
                    "rdps": 99999,
                    "adps": 99999,
                    "report_code": "abc123",
                    "fight_id": 1,
                }
            ],
            "reports": {
                "abc123": {
                    "title": "測試報告",
                    "url": "https://www.fflogs.com/reports/abc123",
                    "fights": [
                        {
                            "fight_id": 1,
                            "clear_time_ms": 10000,
                            "clear_time_seconds": 10,
                            "fflogs_total_time_ms": 10000,
                            "damage_time_ms": 10000,
                            "damage_time_seconds": 10,
                            "recorded_at": 100000,
                            "recorded_at_iso": "1970-01-01T00:01:40+00:00",
                            "players": [
                                {
                                    "name": "測試角色",
                                    "server": "巴哈姆特",
                                    "job": "Dancer",
                                    "dps": 20000,
                                    "rdps": 21000,
                                    "adps": 20000,
                                    "total_damage": 200000,
                                    "active_time_ms": 9900,
                                    "gcd_coverage": {"percent": 98.76},
                                    "gcd_coverage_status": {"state": "ok"},
                                }
                            ],
                        }
                    ],
                }
            },
        }

        條目 = fflogs.建立排行榜條目(排行榜)

        self.assertEqual(len(條目), 1)
        self.assertEqual(條目[0]["rdps"], 21000)
        self.assertEqual(條目[0]["dps"], 20000)
        self.assertEqual(條目[0]["gcd_coverage"]["percent"], 98.76)
        self.assertEqual(條目[0]["gcd_coverage_status"]["state"], "ok")

    def test_hidden_reports_are_excluded_from_default_public_rankings(self) -> None:
        排行榜 = {
            "encounter": {"key": "savage_m1s", "name": "零式 M1S / 黑貓"},
            "reports": {
                "visible": {
                    "title": "公開報告",
                    "url": "https://www.fflogs.com/reports/visible",
                    "fights": [
                        {
                            "fight_id": 1,
                            "clear_time_seconds": 600,
                            "damage_time_ms": 600000,
                            "recorded_at_iso": "2026-01-01T00:00:00+00:00",
                            "players": [
                                {
                                    "name": "公開角色",
                                    "server": "巴哈姆特",
                                    "job": "Paladin",
                                    "dps": 100,
                                    "rdps": 100,
                                    "adps": 100,
                                }
                            ],
                        }
                    ],
                },
                "hidden": {
                    "report_hidden": True,
                    "hidden_reason": fflogs.報告無法存取隱藏原因,
                    "hidden_detected_at_iso": "2026-05-19T00:00:00+00:00",
                    "hidden_source": "test",
                    "title": "隱藏報告",
                    "url": "https://www.fflogs.com/reports/hidden",
                    "fights": [
                        {
                            "fight_id": 2,
                            "clear_time_seconds": 500,
                            "damage_time_ms": 500000,
                            "recorded_at_iso": "2026-01-02T00:00:00+00:00",
                            "players": [
                                {
                                    "name": "隱藏角色",
                                    "server": "巴哈姆特",
                                    "job": "Paladin",
                                    "dps": 999,
                                    "rdps": 999,
                                    "adps": 999,
                                }
                            ],
                        }
                    ],
                },
            },
        }

        預設公開 = fflogs.建立公開排行榜(排行榜)
        含隱藏公開 = fflogs.建立公開排行榜(排行榜, 包含隱藏報告=True)

        self.assertEqual([條目["character_name"] for 條目 in 預設公開["ranking_entries"]], ["公開角色"])
        self.assertFalse(預設公開["hidden_reports_included"])
        self.assertEqual(
            sorted(條目["character_name"] for 條目 in 含隱藏公開["ranking_entries"]),
            ["公開角色", "隱藏角色"],
        )
        隱藏條目 = next(條目 for 條目 in 含隱藏公開["ranking_entries"] if 條目["character_name"] == "隱藏角色")
        self.assertTrue(隱藏條目["report_hidden"])
        self.assertEqual(隱藏條目["hidden_reason"], fflogs.報告無法存取隱藏原因)

    def test_excluded_report_codes_are_not_reintroduced_by_manual_settings(self) -> None:
        執行設定 = {
            "excluded_report_codes": ["blocked"],
            "retry_report_codes": ["retry", "blocked"],
            "only_report_codes": ["only", "blocked"],
        }
        with (
            patch.object(fflogs, "排除報告代碼", {"blocked"}),
            patch.object(fflogs, "FFLogs執行設定", 執行設定),
        ):
            重抓報告代碼, 只處理報告代碼 = fflogs.讀取指定報告代碼()
            補入後 = fflogs.補入指定報告([], {"allowed", "blocked"}, 1000, 2000)
            合併後 = fflogs.合併淺層報告列表(
                [{"code": "blocked"}, {"code": "allowed"}],
                [{"code": "allowed"}, {"code": "blocked"}],
            )

        self.assertEqual(重抓報告代碼, {"retry"})
        self.assertEqual(只處理報告代碼, {"only"})
        self.assertEqual([報告["code"] for 報告 in 補入後], ["allowed"])
        self.assertEqual([報告["code"] for 報告 in 合併後], ["allowed"])

    def test_excluded_report_codes_are_removed_from_public_ranking_sources(self) -> None:
        排行榜 = {
            "encounter": {"key": "savage_m1s", "name": "零式 M1S / 黑貓"},
            "ranking_entries": [
                {
                    "character_name": "排除角色",
                    "server": "巴哈姆特",
                    "job": "Paladin",
                    "dps": 999,
                    "rdps": 999,
                    "adps": 999,
                    "report_code": "blocked",
                    "fight_id": 1,
                },
                {
                    "character_name": "保留角色",
                    "server": "巴哈姆特",
                    "job": "Paladin",
                    "dps": 100,
                    "rdps": 100,
                    "adps": 100,
                    "report_code": "allowed",
                    "source_reports": ["allowed", "blocked"],
                    "duplicate_count": 2,
                    "fight_id": 2,
                },
            ],
        }

        with patch.object(fflogs, "排除報告代碼", {"blocked"}):
            條目 = fflogs.建立排行榜條目(排行榜)

        self.assertEqual([項目["character_name"] for 項目 in 條目], ["保留角色"])
        self.assertEqual(條目[0]["source_reports"], ["allowed"])
        self.assertEqual(條目[0]["duplicate_count"], 1)

    def test_excluded_report_codes_are_removed_from_report_sources(self) -> None:
        排行榜 = {
            "encounter": {"key": "savage_m1s", "name": "零式 M1S / 黑貓"},
            "reports": {
                "blocked": {
                    "title": "封鎖報告",
                    "url": "https://www.fflogs.com/reports/blocked",
                    "fights": [
                        {
                            "fight_id": 1,
                            "clear_time_seconds": 500,
                            "damage_time_ms": 500000,
                            "recorded_at_iso": "2026-01-01T00:00:00+00:00",
                            "players": [
                                {
                                    "name": "排除角色",
                                    "server": "巴哈姆特",
                                    "job": "Paladin",
                                    "dps": 999,
                                    "rdps": 999,
                                    "adps": 999,
                                }
                            ],
                        }
                    ],
                },
                "allowed": {
                    "title": "保留報告",
                    "url": "https://www.fflogs.com/reports/allowed",
                    "fights": [
                        {
                            "fight_id": 2,
                            "clear_time_seconds": 600,
                            "damage_time_ms": 600000,
                            "recorded_at_iso": "2026-01-02T00:00:00+00:00",
                            "players": [
                                {
                                    "name": "保留角色",
                                    "server": "巴哈姆特",
                                    "job": "Paladin",
                                    "dps": 100,
                                    "rdps": 100,
                                    "adps": 100,
                                }
                            ],
                        }
                    ],
                },
            },
        }

        with patch.object(fflogs, "排除報告代碼", {"blocked"}):
            公開排行榜 = fflogs.建立公開排行榜(排行榜)

        self.assertEqual(
            [條目["character_name"] for 條目 in 公開排行榜["ranking_entries"]],
            ["保留角色"],
        )

    def test_existing_report_status_check_candidates_ignore_excluded_reports(self) -> None:
        副本清單 = [{"key": "savage_m1s", "name": "零式 M1S / 黑貓"}]
        排行榜索引 = {
            "savage_m1s": {
                "reports": {
                    "blocked": {"report_start_time": 1000, "fights": []},
                    "allowed": {"report_start_time": 2000, "fights": []},
                }
            }
        }

        with patch.object(fflogs, "排除報告代碼", {"blocked"}):
            候選列表 = fflogs.建立既有報告狀態巡檢候選(副本清單, 排行榜索引)

        self.assertEqual([候選["report_code"] for 候選 in 候選列表], ["allowed"])

    def test_mark_ranking_report_hidden_preserves_report_context(self) -> None:
        排行榜 = {
            "reports": {
                "abc123": {
                    "report_code": "abc123",
                    "title": "既有報告",
                    "fights": [],
                }
            }
        }

        with patch.object(fflogs, "現在毫秒", return_value=1779123456789):
            已變更 = fflogs.標記排行榜報告隱藏(
                排行榜,
                "abc123",
                來源="test",
                詳細原因="permission to view this report",
            )

        self.assertTrue(已變更)
        報告 = 排行榜["reports"]["abc123"]
        self.assertTrue(報告["report_hidden"])
        self.assertEqual(報告["hidden_reason"], fflogs.報告無法存取隱藏原因)
        self.assertEqual(報告["hidden_source"], "test")
        self.assertEqual(報告["hidden_detected_at"], 1779123456789)
        self.assertIn("permission to view this report", 報告["hidden_detail"])

    def test_basic_attack_query_treats_empty_report_as_inaccessible(self) -> None:
        戰鬥 = {
            "fight_id": 7,
            "start_time": 1_000,
            "end_time": 2_000,
        }

        with patch.object(
            fflogs,
            "執行_graphql",
            return_value={"reportData": {"report": None}},
        ):
            with self.assertRaises(fflogs.FFLogs報告存取錯誤):
                fflogs.查詢戰鬥完整性普攻事件(None, None, "private-code", 戰鬥)

    def test_mark_ranking_report_status_checked_keeps_public_report_eligible(self) -> None:
        排行榜 = {
            "reports": {
                "abc123": {
                    "report_code": "abc123",
                    "visibility": "public",
                    "fights": [],
                }
            }
        }

        已變更 = fflogs.標記排行榜報告已巡檢狀態(
            排行榜,
            "abc123",
            巡檢時間=1779123456789,
        )

        self.assertTrue(已變更)
        報告 = 排行榜["reports"]["abc123"]
        self.assertEqual(報告["report_status_checked_at"], 1779123456789)
        self.assertNotIn("report_hidden", 報告)

    def test_manual_report_status_check_marks_private_source_hidden(self) -> None:
        副本設定 = {"key": "unreal_byakko", "name": "幻 白虎"}
        排行榜 = {
            "reports": {
                "private-code": {
                    "report_code": "private-code",
                    "visibility": "public",
                    "fights": [],
                }
            }
        }
        寫入結果: list[tuple[dict[str, Any], dict[str, Any]]] = []

        with (
            patch.object(fflogs, "讀取全部有效副本設定清單", return_value=[副本設定]),
            patch.object(fflogs, "讀取排行榜檔案", return_value=排行榜),
            patch.object(fflogs, "讀取認證設定", return_value=[]),
            patch.object(fflogs, "FFLogs認證池", return_value=object()),
            patch.object(
                fflogs,
                "查詢報告目前狀態",
                side_effect=fflogs.FFLogs報告狀態不可存取錯誤("visibility=Private"),
            ),
            patch.object(
                fflogs,
                "寫入排行榜檔案",
                side_effect=lambda 設定, 內容: 寫入結果.append((設定, 內容)),
            ),
        ):
            結果 = fflogs.巡檢指定既有報告狀態("private-code")

        self.assertEqual(結果, 0)
        self.assertEqual(len(寫入結果), 1)
        報告 = 排行榜["reports"]["private-code"]
        self.assertTrue(報告["report_hidden"])
        self.assertEqual(報告["hidden_source"], "manual_report_status_check")

    def test_integrity_hidden_fight_is_excluded_without_deleting_report(self) -> None:
        report = 建立測試排行榜報告("INTEGRITY")
        report["fights"][0]["data_integrity"] = {
            "calculation_version": 1,
            "status": "excluded",
            "hidden_from_public": True,
            "reasons": ["enemy_damage_exceeds_hp_ratio_threshold"],
        }
        ranking = {
            "encounter": {"key": "fixture_encounter", "name": "測試副本", "category": "零式"},
            "reports": {"INTEGRITY": report},
        }

        entries = fflogs.建立排行榜條目(ranking)

        self.assertEqual(entries, [])
        self.assertIn("data_integrity", ranking["reports"]["INTEGRITY"]["fights"][0])
        self.assertFalse(ranking["reports"]["INTEGRITY"].get("report_hidden", False))

    def test_report_with_historical_integrity_failure_excludes_other_fights(self) -> None:
        report = 建立測試排行榜報告("INTEGRITY-MIXED")
        valid_fight = dict(report["fights"][0])
        valid_fight["fight_id"] = 5
        report["fights"][0]["data_integrity"] = {
            "calculation_version": 13,
            "status": "suspected",
            "hidden_from_public": True,
            "reasons": ["historical_damage_screen"],
        }
        report["fights"].append(valid_fight)
        ranking = {
            "encounter": {"key": "fixture_encounter", "name": "測試副本", "category": "零式"},
            "reports": {"INTEGRITY-MIXED": report},
        }

        self.assertEqual(fflogs.建立排行榜條目(ranking), [])

    def test_report_marked_bad_in_another_encounter_is_excluded_globally(self) -> None:
        report = 建立測試排行榜報告("GLOBAL-INTEGRITY")
        ranking = {
            "encounter": {"key": "fixture_encounter", "name": "測試副本", "category": "零式"},
            "reports": {"GLOBAL-INTEGRITY": report},
        }
        fflogs.全域歷史失準報告代碼.add("GLOBAL-INTEGRITY")
        try:
            self.assertEqual(fflogs.建立排行榜條目(ranking), [])
        finally:
            fflogs.全域歷史失準報告代碼.discard("GLOBAL-INTEGRITY")

    def test_new_fight_without_integrity_result_is_directly_ranked(self) -> None:
        report = 建立測試排行榜報告("INTEGRITY-PENDING")
        report["fights"][0]["recorded_at"] = fflogs.integrity.parse_iso_to_epoch_ms(
            "2026-07-28T18:00:00+08:00"
        )
        ranking = {
            "encounter": {"key": "fixture_encounter", "name": "測試副本", "category": "零式"},
            "reports": {"INTEGRITY-PENDING": report},
        }

        self.assertEqual(len(fflogs.建立排行榜條目(ranking)), 1)
        self.assertNotIn("data_integrity", ranking["reports"]["INTEGRITY-PENDING"]["fights"][0])

    def test_new_fight_integrity_check_hides_abnormal_rdps_before_ranking(self) -> None:
        """新收錄 fight 必須先取得敵方承傷／生命池，再交由排行榜索引處理。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            source_report = {
                "startTime": 1_785_000_000_000,
                "endTime": 1_785_000_012_000,
                "revision": 1,
                "fights": [
                    {
                        "id": 8,
                        "encounterID": 96,
                        "difficulty": 101,
                        "startTime": 1_000,
                        "endTime": 11_000,
                        "combatTime": 10_000,
                        "kill": True,
                    }
                ],
            }
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
            )
            graphql_results = [
                {
                    "reportData": {
                        "report": {
                            "targetDamage": {"data": {"entries": [{"id": 10, "total": 120_000}]}},
                            "fights": [{"enemyNPCs": [{"id": 10, "instanceCount": 1}]}],
                        }
                    }
                },
                {
                    "reportData": {
                        "report": {
                            "target_0": {"data": [{"targetResources": {"maxHitPoints": 100_000}}]}
                        }
                    }
                },
            ]
            with (
                patch.object(fflogs, "篩選報告通關戰鬥", return_value=source_report),
                patch.object(
                    fflogs,
                    "查詢多場玩家成績",
                    return_value={8: 建立測試原始成績(120_000)},
                ),
                patch.object(fflogs, "執行_graphql", side_effect=graphql_results) as execute_graphql,
            ):
                report = fflogs.建立報告成績(
                    object(),
                    object(),
                    {"key": "fixture_encounter", "encounter_id": 96, "difficulty": 101},
                    {"code": "NEW-INTEGRITY", "startTime": source_report["startTime"]},
                    [{"server": "巴哈姆特"}],
                    預查報告=source_report,
                    完整性檢核設定=config,
                    完整性測量快取=cache,
                )

        self.assertEqual(execute_graphql.call_count, 2)
        self.assertIsNotNone(report)
        fight = report["fights"][0]
        self.assertEqual(fight["data_integrity"]["status"], "excluded")
        self.assertTrue(fight["data_integrity"]["hidden_from_public"])
        ranking = {
            "encounter": {"key": "fixture_encounter", "name": "測試副本", "category": "零式"},
            "reports": {"NEW-INTEGRITY": report},
        }
        self.assertEqual(fflogs.建立排行榜條目(ranking), [])

    def test_new_m6s_fight_uses_team_basic_attack_distribution_before_hp_query(self) -> None:
        """同場多人普攻每擊與占比皆異常時，不必等生命池倍率超標才隱藏。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            policy = fflogs.integrity.BasicAttackDistributionPolicy.from_mapping({
                "enabled": True,
                "reference_version": "fixture",
                "encounter_keys": ["savage_m6s"],
            })
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                basic_attack_distribution=policy,
            )
            fight = {
                "fight_id": 28,
                "encounter_id": 98,
                "difficulty": 101,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_785_000_000_000,
                "kill": True,
                "has_echo": False,
                "size": 8,
                "standard_composition": True,
                "players": [
                    {"fflogs_id": source_id, "job": job, "total_damage": 20_000_000}
                    for source_id, job in enumerate(
                        ("Warrior", "Paladin", "Samurai", "Reaper", "Dancer"),
                        start=1,
                    )
                ],
                "damage_done_summary": {"exploitDetails": []},
            }
            measurement = {
                "actual_event_count": 900,
                "mapped_event_count": 900,
                "players": [
                    {
                        "source_id": source_id,
                        "job": job,
                        "attack_event_count": 180,
                        "pure_normal_count": 80,
                        "pure_normal_median": 17_000,
                        "attack_damage": 4_600_000,
                        "attack_share": 0.23,
                    }
                    for source_id, job in enumerate(
                        ("Warrior", "Paladin", "Samurai", "Reaper", "Dancer"),
                        start=1,
                    )
                ],
            }
            with (
                patch.object(
                    fflogs,
                    "查詢戰鬥完整性普攻事件",
                    return_value=[{"type": "damage"}],
                ) as query_basic,
                patch.object(
                    fflogs.integrity,
                    "summarize_basic_attack_events",
                    return_value=measurement,
                ),
                patch.object(fflogs, "執行_graphql") as execute_graphql,
            ):
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="savage_m6s",
                    報告代碼="M6S-ATTACK-DISTRIBUTION",
                    報告脈絡={
                        "revision": 1,
                        "start_time": 1_700_000_000_000,
                        "end_time": 1_700_001_000_000,
                    },
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertEqual(result["status"], "excluded")
        self.assertTrue(result["hidden_from_public"])
        self.assertIn("team_basic_attack_damage_distribution_abnormal", result["reasons"])
        self.assertEqual(
            result["metrics"]["basic_attack_distribution"]["flagged_player_count"],
            5,
        )
        query_basic.assert_called_once()
        execute_graphql.assert_not_called()

    def test_basic_attack_integrity_query_follows_event_pagination(self) -> None:
        pages = [
            {
                "reportData": {
                    "report": {
                        "basicAttacks": {
                            "data": [{"timestamp": 100, "type": "damage"}],
                            "nextPageTimestamp": 500,
                        }
                    }
                }
            },
            {
                "reportData": {
                    "report": {
                        "basicAttacks": {
                            "data": [{"timestamp": 600, "type": "damage"}],
                            "nextPageTimestamp": None,
                        }
                    }
                }
            },
        ]
        with patch.object(fflogs, "執行_graphql", side_effect=pages) as execute_graphql:
            events = fflogs.查詢戰鬥完整性普攻事件(
                object(),
                object(),
                "PAGINATED",
                {"fight_id": 2, "start_time": 10, "end_time": 1_000},
            )

        self.assertEqual([event["timestamp"] for event in events], [100, 600])
        self.assertEqual(execute_graphql.call_count, 2)
        self.assertEqual(execute_graphql.call_args_list[0].args[3]["startTime"], 10)
        self.assertEqual(execute_graphql.call_args_list[1].args[3]["startTime"], 500)
        self.assertEqual(execute_graphql.call_args_list[0].args[3]["abilityID"], 7)

    def test_basic_attack_integrity_query_reads_attack_and_shot_abilities(self) -> None:
        pages = [
            {
                "reportData": {
                    "report": {
                        "basicAttacks": {
                            "data": [{"timestamp": 100, "type": "damage"}],
                            "nextPageTimestamp": None,
                        }
                    }
                }
            },
            {
                "reportData": {
                    "report": {
                        "basicAttacks": {
                            "data": [{"timestamp": 200, "type": "damage"}],
                            "nextPageTimestamp": None,
                        }
                    }
                }
            },
        ]
        with patch.object(fflogs, "執行_graphql", side_effect=pages) as execute_graphql:
            events = fflogs.查詢戰鬥完整性普攻事件(
                object(),
                object(),
                "ATTACK-AND-SHOT",
                {"fight_id": 2, "start_time": 10, "end_time": 1_000},
                ability_ids=(7, 8),
            )

        self.assertEqual(
            [event["abilityGameID"] for event in events],
            [7, 8],
        )
        self.assertEqual(
            [call.args[3]["abilityID"] for call in execute_graphql.call_args_list],
            [7, 8],
        )

    def test_new_fight_integrity_historical_normal_screen_skips_hp_query(self) -> None:
        """舊副本完整隊伍落在歷史高端內時，必須不讀取 FFLogs 生命池。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            fight = {
                "fight_id": 8,
                "encounter_id": 96,
                "difficulty": 101,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_759_000_000_000,
                "size": 8,
                "players": [{"total_damage": 125} for _ in range(8)],
                "damage_done_summary": {"exploitDetails": []},
            }
            historical_policy = fflogs.historical_baselines.HistoricalDamageBaselinePolicy(
                enabled=True,
                reference_cutoff_iso="2026-07-28T18:00:00+08:00",
                screening_multiplier=1.05,
                baselines={
                    "fixture_encounter": fflogs.historical_baselines.HistoricalDamageBaseline(
                        upper_reference_damage=1_000,
                        sample_count=500,
                        unique_fight_count=300,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                historical_damage_baselines=historical_policy,
            )
            with patch.object(fflogs, "執行_graphql") as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="fixture_encounter",
                    報告代碼="BASELINE-NORMAL",
                    報告脈絡={"revision": 1, "start_time": 1_700_000_000_000, "end_time": 1_700_001_000_000},
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "valid")
        self.assertFalse(result["metrics"]["historical_team_damage"]["exceeds_threshold"])
        execute_graphql.assert_not_called()

    def test_new_zelenia_known_capacity_screen_hides_before_hp_query(self) -> None:
        """固定生命池下，完整隊伍傷害下限超標必須直接保守隱藏。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            known_policy = fflogs.known_capacity.KnownEnemyCapacityPolicy(
                enabled=True,
                rules={
                    "extreme_zelenia": fflogs.known_capacity.KnownEnemyCapacityRule(
                        enemy_hp_capacity=100_000,
                        suspected_team_damage_ratio_threshold=1.005,
                        required_full_party_damage_min=99_900,
                        required_full_party_damage_max=100_100,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                known_enemy_capacity=known_policy,
            )
            fight = {
                "fight_id": 8,
                "encounter_id": 1080,
                "difficulty": 100,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_759_000_000_000,
                "size": 8,
                "players": [{"total_damage": 13_425} for _ in range(8)],
                "damage_done_summary": {"exploitDetails": [{"exploit": 6, "abilities": []}]},
            }
            with patch.object(fflogs, "執行_graphql") as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="extreme_zelenia",
                    報告代碼="KNOWN-CAPACITY",
                    報告脈絡={"revision": 1, "start_time": 1_700_000_000_000, "end_time": 1_700_001_000_000},
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "suspected")
        self.assertTrue(result["hidden_from_public"])
        execute_graphql.assert_not_called()

    def test_new_zelenia_partial_party_uses_measured_enemy_damage_range(self) -> None:
        """新 report 缺少隊員時仍須以敵方承傷攔截固定生命池以外的數值。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            known_policy = fflogs.known_capacity.KnownEnemyCapacityPolicy(
                enabled=True,
                rules={
                    "extreme_zelenia": fflogs.known_capacity.KnownEnemyCapacityRule(
                        enemy_hp_capacity=100_000,
                        suspected_team_damage_ratio_threshold=1.005,
                        required_full_party_damage_min=99_900,
                        required_full_party_damage_max=100_100,
                        required_enemy_damage_min=99_900,
                        required_enemy_damage_max=100_100,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                known_enemy_capacity=known_policy,
            )
            fight = {
                "fight_id": 8,
                "encounter_id": 1080,
                "difficulty": 100,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_759_000_000_000,
                "size": 8,
                # 報告只保留七位繁中服玩家時，這個合計不能作為全隊固定生命池判定。
                "players": [{"total_damage": 13_000} for _ in range(7)],
                "damage_done_summary": {"exploitDetails": []},
            }
            graphql_results = [
                {
                    "reportData": {
                        "report": {
                            "targetDamage": {"data": {"entries": [{"id": 10, "total": 103_000}]}},
                            "fights": [{"enemyNPCs": [{"id": 10, "instanceCount": 1}]}],
                        }
                    }
                },
                {
                    "reportData": {
                        "report": {
                            "target_0": {"data": [{"targetResources": {"maxHitPoints": 100_000}}]}
                        }
                    }
                },
            ]
            with patch.object(fflogs, "執行_graphql", side_effect=graphql_results) as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="extreme_zelenia",
                    報告代碼="PARTIAL-ZELENIA",
                    報告脈絡={
                        "revision": 1,
                        "start_time": 1_700_000_000_000,
                        "end_time": 1_700_001_000_000,
                    },
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertEqual(execute_graphql.call_count, 2)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "suspected")
        self.assertTrue(result["hidden_from_public"])
        self.assertIn(
            "enemy_damage_outside_required_confirmed_total_range",
            result["reasons"],
        )
        known_metrics = result["metrics"]["known_full_party_damage"]
        self.assertEqual(known_metrics["damage_source"], "enemy_damage")
        self.assertEqual(known_metrics["enemy_damage"], 103_000)

    def test_suzaku_low_player_total_including_limit_break_is_valid(self) -> None:
        """玩家合計漏掉 LB 時，必須用 Target Damage 還原正常的固定總傷害。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            known_policy = fflogs.known_capacity.KnownEnemyCapacityPolicy(
                enabled=True,
                rules={
                    "unreal_suzaku": fflogs.known_capacity.KnownEnemyCapacityRule(
                        enemy_hp_capacity=127_613_543,
                        suspected_team_damage_ratio_threshold=1.005,
                        required_full_party_damage_min=71_280_000,
                        required_full_party_damage_max=72_720_000,
                        required_enemy_damage_min=71_280_000,
                        required_enemy_damage_max=72_720_000,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                known_enemy_capacity=known_policy,
            )
            fight = {
                "fight_id": 8,
                "encounter_id": 3010,
                "difficulty": 100,
                "start_time": 1_000,
                "end_time": 690_000,
                "recorded_at": 1_759_000_000_000,
                "size": 8,
                "players": [
                    {"total_damage": 8_856_012} for _ in range(5)
                ] + [
                    {"total_damage": 8_856_011} for _ in range(3)
                ],
                "damage_done_summary": {"exploitDetails": []},
            }
            graphql_results = [
                {
                    "reportData": {
                        "report": {
                            "targetDamage": {
                                "data": {"entries": [{"id": 10, "total": 71_943_449}]}
                            },
                            "fights": [{"enemyNPCs": [{"id": 10, "instanceCount": 1}]}],
                        }
                    }
                },
                {
                    "reportData": {
                        "report": {
                            "target_0": {
                                "data": [{"targetResources": {"maxHitPoints": 127_613_543}}]
                            }
                        }
                    }
                },
            ]
            with patch.object(fflogs, "執行_graphql", side_effect=graphql_results) as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="unreal_suzaku",
                    報告代碼="YgF4W63bQqnVGRkX",
                    報告脈絡={
                        "revision": 1,
                        "start_time": 1_700_000_000_000,
                        "end_time": 1_700_001_000_000,
                    },
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertEqual(execute_graphql.call_count, 2)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "valid")
        self.assertFalse(result["hidden_from_public"])
        known_metrics = result["metrics"]["known_full_party_damage"]
        self.assertEqual(known_metrics["damage_source"], "enemy_damage")
        self.assertEqual(known_metrics["enemy_damage"], 71_943_449)

    def test_new_eden_queries_enemy_damage_upper_limit_before_historical_valid(self) -> None:
        """絕伊甸的玩家傷害未超標時，仍要量測敵方承傷攔截異常 rDPS 來源。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            known_policy = fflogs.known_capacity.KnownEnemyCapacityPolicy(
                enabled=True,
                rules={
                    "ultimate_futures_rewritten": fflogs.known_capacity.KnownEnemyCapacityRule(
                        maximum_full_party_damage=100_100,
                        maximum_enemy_damage=100_100,
                    )
                },
            )
            historical_policy = fflogs.historical_baselines.HistoricalDamageBaselinePolicy(
                enabled=True,
                reference_cutoff_iso="2026-07-28T18:00:00+08:00",
                screening_multiplier=1.05,
                baselines={
                    "ultimate_futures_rewritten": fflogs.historical_baselines.HistoricalDamageBaseline(
                        upper_reference_damage=100_100,
                        sample_count=500,
                        unique_fight_count=300,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys=set(),
                known_enemy_capacity=known_policy,
                historical_damage_baselines=historical_policy,
            )
            fight = {
                "fight_id": 8,
                "encounter_id": 1079,
                "difficulty": 100,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_759_000_000_000,
                # 角色傷害仍在上限內，先前規則會在這裡寫成 valid。
                "size": 8,
                "players": [{"total_damage": 12_500} for _ in range(8)],
                "damage_done_summary": {"exploitDetails": [{"exploit": 6, "abilities": []}]},
            }
            report_context = {
                "revision": 1,
                "start_time": 1_700_000_000_000,
                "end_time": 1_700_001_000_000,
            }
            graphql_results = [
                {
                    "reportData": {
                        "report": {
                            "targetDamage": {"data": {"entries": [{"id": 10, "total": 101_500}]}},
                            "fights": [{"enemyNPCs": [{"id": 10, "instanceCount": 1}]}],
                        }
                    }
                },
                {
                    "reportData": {
                        "report": {
                            "target_0": {"data": [{"targetResources": {"maxHitPoints": 110_000}}]}
                        }
                    }
                },
            ]
            with patch.object(fflogs, "執行_graphql", side_effect=graphql_results) as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="ultimate_futures_rewritten",
                    報告代碼="EDEN-ENEMY-UPPER-LIMIT",
                    報告脈絡=report_context,
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "suspected")
        self.assertTrue(result["hidden_from_public"])
        self.assertIn(
            "enemy_damage_exceeds_confirmed_total_damage_upper_limit",
            result["reasons"],
        )
        self.assertEqual(execute_graphql.call_count, 2)

    def test_multiphase_total_damage_upper_limit_precedes_not_applicable(self) -> None:
        """多階段副本仍須以完整隊伍傷害硬上限攔截明確異常。"""

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache = fflogs.integrity_cache.FightIntegrityMeasurementCache.load(
                Path(temporary_directory) / "measurements.json"
            )
            known_policy = fflogs.known_capacity.KnownEnemyCapacityPolicy(
                enabled=True,
                rules={
                    "ultimate_bahamut": fflogs.known_capacity.KnownEnemyCapacityRule(
                        maximum_full_party_damage=13_230_230,
                    )
                },
            )
            config = fflogs.戰鬥完整性檢核設定(
                enabled=True,
                cutoff_ms=0,
                cutoff_iso="2026-07-28T18:00:00+08:00",
                hp_ratio_threshold=1.15,
                suspected_hp_ratio_threshold=1.14,
                excluded_encounter_keys={"ultimate_bahamut"},
                known_enemy_capacity=known_policy,
            )
            fight = {
                "fight_id": 2,
                "encounter_id": 1073,
                "difficulty": 100,
                "start_time": 1_000,
                "end_time": 601_000,
                "recorded_at": 1_759_000_000_000,
                "size": 8,
                "players": [{"total_damage": 30_000_000} for _ in range(8)],
                "damage_done_summary": {"exploitDetails": []},
            }
            with patch.object(fflogs, "執行_graphql") as execute_graphql:
                result = fflogs.檢核戰鬥完整性(
                    object(),
                    object(),
                    副本鍵值="ultimate_bahamut",
                    報告代碼="UCOB-HARD-LIMIT",
                    報告脈絡={"revision": 1, "start_time": 1_700_000_000_000, "end_time": 1_700_001_000_000},
                    戰鬥=fight,
                    設定=config,
                    測量快取=cache,
                )

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "suspected")
        self.assertTrue(result["hidden_from_public"])
        self.assertIn(
            "full_party_damage_exceeds_confirmed_total_damage_upper_limit",
            result["reasons"],
        )
        execute_graphql.assert_not_called()

    def test_refetch_preserves_existing_fight_integrity_result(self) -> None:
        existing_report = 建立測試排行榜報告("INTEGRITY-REFETCH")
        existing_report["fights"][0]["data_integrity"] = {
            "calculation_version": 1,
            "status": "suspected",
            "hidden_from_public": True,
            "reasons": ["basic_attack_anomaly_marker"],
        }
        refreshed_report = 建立測試排行榜報告("INTEGRITY-REFETCH")

        updated = fflogs.保留既有報告戰鬥完整性(existing_report, refreshed_report)

        self.assertTrue(updated)
        self.assertEqual(
            refreshed_report["fights"][0]["data_integrity"],
            existing_report["fights"][0]["data_integrity"],
        )


class 公開排行榜重用測試(unittest.TestCase):
    def setUp(self) -> None:
        暫存目錄 = tempfile.TemporaryDirectory()
        self.addCleanup(暫存目錄.cleanup)
        self.根目錄 = Path(暫存目錄.name)
        self.副本清單 = [
            {
                "key": 副本鍵, "name": 副本鍵, "category": "零式",
                "zone_id": 1, "encounter_id": 編號, "difficulty": 101,
                "enabled": 編號 == 1,
            }
            for 編號, 副本鍵 in enumerate(("active", "disabled"), start=1)
        ]
        self.排行榜索引: dict[str, dict[str, Any]] = {}
        for 副本 in self.副本清單:
            報告索引 = {}
            for 代碼 in ("shared", f"{副本['key']}-public", f"{副本['key']}-private"):
                報告 = 建立測試排行榜報告(代碼)
                戰鬥 = 報告["fights"][0]
                戰鬥["encounter_id"] = 副本["encounter_id"]
                戰鬥["players"][0]["name"] = 代碼
                fflogs.套用物理戰鬥簽章(戰鬥)
                if 代碼.endswith("-private"):
                    報告["report_hidden"] = True
                報告索引[代碼] = 報告
            self.排行榜索引[副本["key"]] = {
                "encounter": fflogs.建立副本摘要(副本),
                "reports": 報告索引,
                "updated_at": 1234,
            }

        原本全域失準 = set(fflogs.全域歷史失準報告代碼)

        def 還原全域失準() -> None:
            fflogs.全域歷史失準報告代碼.clear()
            fflogs.全域歷史失準報告代碼.update(原本全域失準)

        self.addCleanup(還原全域失準)
        替身範圍 = contextlib.ExitStack()
        self.addCleanup(替身範圍.close)
        替身範圍.enter_context(patch.object(fflogs, "專案根目錄", self.根目錄))
        替身範圍.enter_context(patch.object(fflogs, "讀取全部有效副本設定清單", return_value=self.副本清單))
        替身範圍.enter_context(patch.object(fflogs, "寫入公開副本清單"))
        替身範圍.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def 寫入測試來源(self) -> None:
        for 副本 in self.副本清單:
            fflogs.寫入_json(fflogs.排行榜檔案路徑(副本), self.排行榜索引[副本["key"]])

    def 讀取公開產物(self) -> dict[str, Any]:
        return {
            路徑.relative_to(self.根目錄).as_posix(): json.loads(路徑.read_text(encoding="utf-8"))
            for 路徑 in sorted((self.根目錄 / "public").rglob("*.json"))
        }

    def test_重用全部來源與獨立重建產物相同且不重讀或複製報告(self) -> None:
        self.寫入測試來源()
        fflogs.重建公開排行榜檔案()
        獨立產物 = self.讀取公開產物()
        原本來源 = copy.deepcopy(self.排行榜索引)
        建置公開資料 = fflogs.建立公開排行榜

        def 核對共用來源(排行榜: dict[str, Any], **選項: Any) -> dict[str, Any]:
            原始排行榜 = self.排行榜索引[排行榜["encounter"]["key"]]
            for 報告代碼, 報告 in 排行榜["reports"].items():
                self.assertIs(報告, 原始排行榜["reports"][報告代碼])
            return 建置公開資料(排行榜, **選項)

        with (
            patch.object(fflogs, "讀取排行榜檔案", side_effect=AssertionError("不可重新載入")),
            patch.object(fflogs, "建立公開排行榜", 核對共用來源),
        ):
            fflogs.重建公開排行榜檔案(既有排行榜索引=self.排行榜索引)
        self.assertEqual(self.讀取公開產物(), 獨立產物)
        self.assertEqual(self.排行榜索引, 原本來源)

    def test_補讀停用副本仍維持跨副本失準隱藏與Private差量(self) -> None:
        # 同一 report 的異常證據可出現在重用或磁碟補讀任一側，必須先掃完整
        # 來源再建公開資料，避免讀取順序讓另一個副本的該 report 重新曝光。
        for 異常副本 in ("active", "disabled"):
            with self.subTest(異常副本=異常副本):
                for 排行榜 in self.排行榜索引.values():
                    排行榜["reports"]["shared"]["fights"][0].pop("data_integrity", None)
                self.排行榜索引[異常副本]["reports"]["shared"]["fights"][0]["data_integrity"] = {
                    "calculation_version": 13, "status": "excluded", "hidden_from_public": True,
                }
                self.寫入測試來源()
                fflogs.重建公開排行榜檔案()
                獨立產物 = self.讀取公開產物()
                with patch.object(fflogs, "讀取排行榜檔案", wraps=fflogs.讀取排行榜檔案) as 讀取:
                    fflogs.重建公開排行榜檔案(
                        既有排行榜索引={"active": self.排行榜索引["active"]},
                    )
                self.assertEqual([呼叫.args[0]["key"] for 呼叫 in 讀取.call_args_list], ["disabled"])
                self.assertEqual(self.讀取公開產物(), 獨立產物)
                for 副本鍵 in ("active", "disabled"):
                    公開 = 獨立產物[f"public/data/rankings/{副本鍵}.json"]
                    隱藏 = 獨立產物[f"public/data/all/rankings/{副本鍵}.json"]
                    self.assertEqual([列["report_code"] for 列 in 公開["ranking_entries"]], [f"{副本鍵}-public"])
                    self.assertEqual([列["report_code"] for 列 in 隱藏["ranking_entries"]], [f"{副本鍵}-private"])

    def test_未落地副本不因記憶體物件出現在公開產物(self) -> None:
        副本 = self.副本清單[0]
        fflogs.寫入_json(fflogs.排行榜檔案路徑(副本), self.排行榜索引[副本["key"]])
        with patch.object(fflogs, "讀取排行榜檔案", side_effect=AssertionError("不可讀未落地來源")):
            fflogs.重建公開排行榜檔案(既有排行榜索引=self.排行榜索引)
        self.assertEqual(len(self.讀取公開產物()), 2)
        self.assertFalse(fflogs.排行榜檔案路徑(self.副本清單[1], public=True).exists())


class 即時GCD記憶體測試(unittest.TestCase):
    def setUp(self) -> None:
        self.計算器 = fflogs.即時GCD覆蓋率計算器()
        self.計算器.啟用 = True
        self.計算器.戰鬥上限 = 2
        self.計算器._metadata_已載入 = True
        self.計算器._status_metadata_已載入 = True
        技能 = fflogs.gcd_core.ActionMetadata(
            action_id=100,
            name="測試 GCD",
            action_category_id=3,
            cast_ms=0,
            recast_ms=2500,
            recast_speed_adjusted=False,
        )
        self.計算器._metadata_store = SimpleNamespace(get=lambda 技能ID: 技能 if 技能ID == 100 else None)
        self.計算器._status_store = SimpleNamespace(unable_to_act_status_ids=lambda: set())
        self.原始資料參照: list[Any] = []
        self.查詢次數 = {"graph": 0, "damage": 0, "raw": 0}

        # 用弱參照檢查生命週期，不靠私有快取名稱判斷。查詢替身只保存弱參照，
        # 避免 Mock 的呼叫歷史自己持有 raw events，掩蓋正式計算器的洩漏。
        class 可追蹤字典(dict):
            pass

        class 可追蹤列表(list):
            pass

        def 取得Graph(*_參數: Any) -> dict[str, Any]:
            self.查詢次數["graph"] += 1
            資料 = 可追蹤字典(combatTime=10_000)
            self.原始資料參照.append(weakref.ref(資料))
            return 資料

        def 取得承傷事件(*_參數: Any) -> list[dict[str, Any]]:
            self.查詢次數["damage"] += 1
            資料 = 可追蹤列表()
            self.原始資料參照.append(weakref.ref(資料))
            return 資料

        def 取得原始事件(*_參數: Any) -> list[dict[str, Any]]:
            self.查詢次數["raw"] += 1
            資料 = 可追蹤列表([
                {"type": "cast", "timestamp": 1000, "sourceID": 1, "abilityGameID": 100},
                {"type": "cast", "timestamp": 1000, "sourceID": 2, "abilityGameID": 100},
                {"type": "cast", "timestamp": 4000, "sourceID": 2, "abilityGameID": 100},
            ])
            self.原始資料參照.append(weakref.ref(資料))
            return 資料

        替身範圍 = contextlib.ExitStack()
        self.addCleanup(替身範圍.close)
        for 名稱, 替身 in (
            ("query_fight_casts_graph", 取得Graph),
            ("query_fight_damage_done_events", 取得承傷事件),
            ("query_fight_raw_events", 取得原始事件),
        ):
            替身範圍.enter_context(patch.object(fflogs.gcd_core, 名稱, 替身))
        替身範圍.enter_context(contextlib.redirect_stdout(io.StringIO()))
        替身範圍.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def 補齊測試戰鬥(self, 場次: int) -> list[dict[str, Any]]:
        玩家列表 = [{"fflogs_id": 1, "job": "Dragoon"}, {"fflogs_id": 2, "job": "Dragoon"}]
        self.計算器.補齊戰鬥玩家GCD覆蓋率(
            object(), object(), "測試報告", {"key": "unreal_byakko"},
            {"fight_id": 場次, "start_time": 0, "end_time": 10_000}, 玩家列表,
        )
        return 玩家列表

    def 確認原始資料已釋放(self) -> None:
        gc.collect()
        self.assertTrue(self.原始資料參照)
        self.assertTrue(all(參照() is None for 參照 in self.原始資料參照))

    def test_同場玩家共用查詢且兩場結束釋放原始資料(self) -> None:
        for 場次 in (1, 2):
            玩家列表 = self.補齊測試戰鬥(場次)
            # 實際走純計算函式，確認 sourceID 隔離與既有 2.5 秒 GCD 數值。
            self.assertEqual([玩家["gcd_coverage"]["percent"] for 玩家 in 玩家列表], [25.0, 50.0])
            self.assertEqual(self.查詢次數, {"graph": 場次, "damage": 場次, "raw": 場次})
            self.確認原始資料已釋放()

        self.assertEqual(self.計算器.建立統計()["players_updated"], 4)
        self.assertEqual(self.計算器.建立統計()["fights_queried"], 2)
        上限後玩家 = self.補齊測試戰鬥(3)
        self.assertTrue(all("gcd_coverage" not in 玩家 for 玩家 in 上限後玩家))
        self.assertEqual(self.查詢次數, {"graph": 2, "damage": 2, "raw": 2})

    def test_查詢失敗釋放已取得Graph且下一場能重試(self) -> None:
        def 查詢失敗(*_參數: Any) -> None:
            raise RuntimeError("模擬暫時性查詢失敗")

        with patch.object(fflogs.gcd_core, "query_fight_damage_done_events", 查詢失敗):
            玩家列表 = self.補齊測試戰鬥(1)
        self.assertTrue(all("gcd_coverage" not in 玩家 for 玩家 in 玩家列表))
        self.assertEqual(self.計算器.建立統計()["fights_failed"], 1)
        self.確認原始資料已釋放()
        self.assertEqual(self.補齊測試戰鬥(2)[0]["gcd_coverage"]["percent"], 25.0)
        self.確認原始資料已釋放()

    def test_計算例外不讓長存計算器保留原始事件(self) -> None:
        def 計算失敗(*_參數: Any, **_選項: Any) -> None:
            raise RuntimeError("模擬計算例外")

        with patch.object(fflogs.gcd_core, "calculate_gcd_coverage_from_raw_events", 計算失敗):
            with self.assertRaisesRegex(RuntimeError, "模擬計算例外"):
                self.補齊測試戰鬥(1)
        self.確認原始資料已釋放()

    def test_空事件同場只查一次(self) -> None:
        查詢次數 = 0

        def 空事件(*_參數: Any) -> list[dict[str, Any]]:
            nonlocal 查詢次數
            查詢次數 += 1
            return []

        with patch.object(fflogs.gcd_core, "query_fight_raw_events", 空事件):
            self.補齊測試戰鬥(1)
        self.assertEqual(查詢次數, 1)
        self.確認原始資料已釋放()


if __name__ == "__main__":
    unittest.main()
