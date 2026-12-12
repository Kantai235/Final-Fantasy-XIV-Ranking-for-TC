from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import fetch_fflogs as fflogs


測試時間 = 1_780_876_800_000
原掃描時間 = 測試時間 - 3_600_000


def 建立副本(鍵: str, 區域: int) -> dict[str, Any]:
    return {
        "key": 鍵,
        "name": f"時間預算測試 {鍵}",
        "enabled": True,
        "zone_id": 區域,
        "encounter_id": 區域,
        "difficulty": 100,
        "scan_start_date": "2026-06-01T00:00:00Z",
    }


def 建立報告(代碼: str, 副本: dict[str, Any]) -> dict[str, Any]:
    return {
        "report_code": 代碼,
        "title": "時間預算離線測試",
        "report_start_time": 測試時間 - 60_000,
        "fights": [{
            "fight_id": 1,
            "encounter_id": 副本["encounter_id"],
            "difficulty": 100,
            "clear_time_ms": 60_000,
            "damage_time_ms": 60_000,
            "recorded_at_iso": "2026-06-08T00:00:00Z",
            "players": [{
                "name": f"測試角色 {代碼}",
                "server": "巴哈姆特",
                "job": "BlackMage",
                "rdps": 20_000,
                "dps": 21_000,
                "total_damage": 1_260_000,
                "fflogs_id": 7,
            }],
        }],
    }


class FetchFFLogsRuntimeTest(unittest.TestCase):
    def test_時間耗盡仍保存已完成批次且下輪接續未完成報告(self) -> None:
        # 三個不同 zone 分別代表已完成、執行中、尚未開始的副本。第二個副本
        # 只完成一份 report 就耗盡預算，刻意低於批次門檻，以驗證收尾不會遺失成果。
        副本清單 = [建立副本(鍵, 區域) for 鍵, 區域 in (
            ("completed", 901), ("interrupted", 902), ("unstarted", 903),
        )]
        副本清單[1]["scan_start_date"] = "2026-01-01T00:00:00Z"
        停用副本 = {**建立副本("disabled", 904), "enabled": False}
        全部副本 = [*副本清單, 停用副本]
        新報告 = {
            "completed": ["Completed"],
            "interrupted": ["Backlog", "Delayed", "Buffered", "Deferred"],
            "unstarted": ["Later"],
        }
        一天 = 24 * 60 * 60 * 1000
        原副本掃描時間 = {副本["key"]: 原掃描時間 for 副本 in 全部副本}
        原副本掃描時間["interrupted"] = 測試時間 - 30 * 一天
        淺層查詢起點: dict[str, list[int]] = {}
        延遲查詢區間: dict[str, list[tuple[int, int]]] = {}
        時鐘 = [0.0]
        目前時間 = [測試時間]
        首輪 = [True]
        已整理: list[str] = []
        舊報告: dict[str, dict[str, Any]] = {}

        def 模擬淺層掃描(
            _session: Any, _認證池: Any, 副本: dict[str, Any], 起始時間: int,
            結束時間: int,
            *_參數: Any, **_選項: Any,
        ) -> list[dict[str, Any]]:
            if _選項.get("階段名稱") == "延遲淺層掃描":
                延遲查詢區間.setdefault(副本["key"], []).append((起始時間, 結束時間))
            else:
                淺層查詢起點.setdefault(副本["key"], []).append(起始時間)
            報告起點 = {
                "Backlog": 測試時間 - 20 * 一天,
                "Delayed": 測試時間 - 2 * 一天,
                "Buffered": 測試時間 - 23 * 60 * 60 * 1000,
                "Deferred": 測試時間 - 22 * 60 * 60 * 1000,
                "Inserted": 目前時間[0] - 1_000,
            }
            候選 = [
                {
                    "code": 代碼,
                    "startTime": 報告起點.get(代碼, 測試時間 - 2_000 + 序號),
                }
                for 序號, 代碼 in enumerate(新報告[副本["key"]])
            ]
            return [報告 for 報告 in 候選 if 起始時間 <= 報告["startTime"] <= 結束時間]

        def 模擬報告成績(
            _session: Any, _認證池: Any, 副本: dict[str, Any], 報告: dict[str, Any], *_參數: Any,
        ) -> dict[str, Any]:
            代碼 = 報告["code"]
            已整理.append(代碼)
            if 首輪[0] and 代碼 == "Buffered":
                # 推進真實預算檢查使用的時鐘，讓下一份 report 在送出請求前停止。
                # 不替換預算判定或主流程的例外處理，避免測試自行製造成功收尾。
                時鐘[0] = 91.0
            return 建立報告(代碼, 副本)

        with (
            tempfile.TemporaryDirectory(prefix="fflogs-runtime-test-") as 暫存,
            contextlib.ExitStack() as 替換,
        ):
            根目錄 = Path(暫存)
            狀態路徑 = 根目錄 / "data" / "state.json"
            設定路徑 = 根目錄 / "config" / "encounters.json"
            設定路徑.parent.mkdir(parents=True)
            設定路徑.write_text(json.dumps(全部副本, ensure_ascii=False), encoding="utf-8")
            輸出 = io.StringIO()
            替換.enter_context(contextlib.redirect_stdout(輸出))
            替換.enter_context(contextlib.redirect_stderr(輸出))
            原始寫入 = fflogs.寫入_json

            def 寫入暫存JSON(路徑: Path, 內容: Any, **選項: Any) -> None:
                # module 級路徑不一定跟著專案根目錄替換，所有真實寫入都需核對，
                # 避免新增全域路徑後讓測試意外覆寫工作目錄中的衍生資料。
                self.assertTrue(Path(路徑).resolve().is_relative_to(根目錄.resolve()), 路徑)
                原始寫入(路徑, 內容, **選項)

            替換.enter_context(patch.object(fflogs, "寫入_json", side_effect=寫入暫存JSON))
            for 名稱, 值 in {
                "專案根目錄": 根目錄,
                "狀態檔案路徑": 狀態路徑,
                "副本設定檔路徑": 設定路徑,
                "公開副本清單路徑": 根目錄 / "public/data/encounters.json",
                "含隱藏公開副本清單路徑": 根目錄 / "public/data/all/encounters.json",
                "排除報告代碼": set(),
                "既有報告狀態巡檢已啟用": False,
                "最大執行秒數": 100,
                "執行收尾保留秒數": 10,
                "執行開始時間": 0.0,
                "排行榜批次寫入報告數": 25,
                "增量掃描回溯小時": 24,
                "延遲掃描已啟用": True,
                "延遲掃描最近避讓小時": 24,
                "延遲掃描回溯小時": 72,
                "全域歷史失準報告代碼": set(),
            }.items():
                替換.enter_context(patch.object(fflogs, 名稱, 值))
            替換.enter_context(patch.object(fflogs.time, "monotonic", side_effect=lambda: 時鐘[0]))
            替換.enter_context(patch.object(fflogs, "現在毫秒", side_effect=lambda: 目前時間[0]))
            for 名稱, 值 in {
                "讀取認證設定": [],
                "FFLogs認證池": SimpleNamespace(認證清單=[object()]),
                "讀取副本設定清單": 副本清單,
                "讀取全部有效副本設定清單": 全部副本,
                "讀取指定報告代碼": (set(), set()),
                "清單設定": [],
                "即時GCD覆蓋率計算器": SimpleNamespace(啟用=False, 建立統計=lambda: {}),
                "讀取戰鬥完整性檢核設定": SimpleNamespace(enabled=False),
                "建立歷史補查區間": ([], None),
                "取得本輪報告繁中服檢查結果": (True, []),
                "查詢報告完整戰鬥清單": {"fights": []},
            }.items():
                替換.enter_context(patch.object(fflogs, 名稱, return_value=值))
            替換.enter_context(patch.object(fflogs.integrity_cache.FightIntegrityMeasurementCache, "load"))
            替換.enter_context(patch.object(fflogs, "擷取最新報告", side_effect=模擬淺層掃描))
            替換.enter_context(patch.object(fflogs, "建立報告成績", side_effect=模擬報告成績))
            # 保留真實來源分片、state 分片及公開 JSON 寫入，只隔離外部 API。
            替換.enter_context(patch.object(
                fflogs.requests.sessions.Session, "request", side_effect=AssertionError("離線測試不得呼叫網路"),
            ))
            來源讀取 = 替換.enter_context(patch.object(
                fflogs, "讀取排行榜檔案", wraps=fflogs.讀取排行榜檔案,
            ))
            原始重建 = fflogs.重建公開排行榜檔案
            重建來源讀取: list[list[str]] = []

            def 記錄重建讀取(**選項: Any) -> None:
                開始次數 = 來源讀取.call_count
                原始重建(**選項)
                重建來源讀取.append([
                    呼叫.args[0]["key"]
                    for 呼叫 in 來源讀取.call_args_list[開始次數:]
                ])

            重建 = 替換.enter_context(patch.object(
                fflogs, "重建公開排行榜檔案", side_effect=記錄重建讀取,
            ))

            初始狀態: dict[str, Any] = {"last_scanned_at": 原掃描時間, "encounters": {}}
            for 副本 in 全部副本:
                鍵 = 副本["key"]
                舊代碼 = f"Old{鍵}"
                舊報告[鍵] = 建立報告(舊代碼, 副本)
                fflogs.寫入排行榜檔案(副本, {"reports": {舊代碼: copy.deepcopy(舊報告[鍵])}})
                舊報告[鍵] = fflogs.讀取排行榜檔案(副本)["reports"][舊代碼]
                初始狀態["encounters"][鍵] = {
                    "last_scanned_at": 原副本掃描時間[鍵],
                    "checked_reports": {舊代碼: {"status": "saved", "processed_at": 原掃描時間}},
                }
            fflogs.寫入狀態檔案(初始狀態)

            self.assertEqual(fflogs.main(), 0, 輸出.getvalue())
            # 啟用副本沿用已載入內容，沒有參與巡檢的停用副本由磁碟補讀一次。
            # 這項檢查會抓到收尾再次載入整份來源、產生雙份全量物件的回歸。
            self.assertEqual(重建來源讀取, [["disabled"]])
            狀態 = fflogs.讀取狀態檔案()
            self.assertEqual(已整理, ["Completed", "Buffered"])
            self.assertFalse(狀態["last_run_completed"])
            self.assertTrue(狀態["last_run_stats"]["time_budget_exhausted"])
            self.assertEqual(狀態["last_scanned_at"], 原掃描時間)
            self.assertEqual(狀態["encounters"]["completed"]["last_scanned_at"], 測試時間)
            for 鍵 in ("interrupted", "unstarted"):
                self.assertEqual(狀態["encounters"][鍵]["last_scanned_at"], 原副本掃描時間[鍵])
            中斷狀態 = 狀態["encounters"]["interrupted"]
            self.assertEqual(中斷狀態["active_scan"]["current_report_code"], "Deferred")
            self.assertTrue(中斷狀態["active_scan"]["time_budget_exhausted"])
            self.assertEqual(中斷狀態["checked_reports"]["Buffered"]["status"], "saved")
            self.assertNotIn("Deferred", 中斷狀態["checked_reports"])
            self.assertNotIn("Delayed", 中斷狀態["checked_reports"])
            self.assertNotIn("Backlog", 中斷狀態["checked_reports"])
            self.assertEqual(狀態["last_run_stats"]["encounters"]["interrupted"]["candidate_reports"], 4)
            重建.assert_called_once()
            self.assertEqual(
                set(重建.call_args.kwargs["既有排行榜索引"]),
                {副本["key"] for 副本 in 副本清單},
            )
            self.assertEqual(狀態["encounters"]["disabled"], 初始狀態["encounters"]["disabled"])
            self.assertEqual(狀態["last_run_stats"]["completed_encounters"], ["completed"])
            self.assertEqual(狀態["last_run_stats"]["deferred_encounters"], ["interrupted"])
            for 副本 in 全部副本:
                鍵 = 副本["key"]
                保存來源 = fflogs.讀取排行榜檔案(副本)
                self.assertEqual(保存來源["reports"][f"Old{鍵}"]["fights"], 舊報告[鍵]["fights"])
                公開 = json.loads(fflogs.排行榜檔案路徑(副本, public=True).read_text(encoding="utf-8"))
                公開代碼 = {列["report_code"] for 列 in 公開["ranking_entries"]}
                本輪已落地 = {
                    "completed": {"Completed"},
                    "interrupted": {"Buffered"},
                    "unstarted": set(),
                    "disabled": set(),
                }
                預期 = {f"Old{鍵}"} | 本輪已落地[鍵]
                self.assertEqual(公開代碼, 預期)

            # 第二輪新增近期報告，且 Deferred 已從 22 小時前滑到 25 小時前。
            # 舊 active_scan 仍指向 Deferred，不能跳過插入前方的新報告；兩份
            # 延遲報告也要先於歷史積欠，原掃描起點必須保留到全部候選完成。
            首輪[0] = False
            時鐘[0] = 0.0
            目前時間[0] += 3 * 60 * 60 * 1000
            新報告["interrupted"].append("Inserted")
            self.assertEqual(fflogs.main(), 0, 輸出.getvalue())
            self.assertEqual(重建來源讀取, [["disabled"], ["disabled"]])
            self.assertEqual(已整理, ["Completed", "Buffered", "Inserted", "Delayed", "Deferred", "Backlog", "Later"])
            self.assertEqual(淺層查詢起點["interrupted"], [原副本掃描時間["interrupted"] - 一天] * 2)
            self.assertEqual(延遲查詢區間["interrupted"], [
                (測試時間 - 3 * 一天, 測試時間 - 一天 - 1),
                (目前時間[0] - 3 * 一天, 目前時間[0] - 一天 - 1),
            ])
            最終狀態 = fflogs.讀取狀態檔案()
            self.assertTrue(最終狀態["last_run_completed"])
            self.assertFalse(最終狀態["last_run_stats"]["time_budget_exhausted"])
            self.assertEqual(最終狀態["last_run_stats"]["encounters"]["interrupted"]["candidate_reports"], 5)
            self.assertEqual(最終狀態["encounters"]["disabled"], 初始狀態["encounters"]["disabled"])
            for 副本 in 副本清單:
                副本狀態 = 最終狀態["encounters"][副本["key"]]
                self.assertEqual(副本狀態["last_scanned_at"], 目前時間[0])
                self.assertNotIn("active_scan", 副本狀態)
                self.assertTrue(set(新報告[副本["key"]]).issubset(副本狀態["checked_reports"]))
                公開 = json.loads(fflogs.排行榜檔案路徑(副本, public=True).read_text(encoding="utf-8"))
                self.assertEqual(
                    {列["report_code"] for 列 in 公開["ranking_entries"]},
                    {f"Old{副本['key']}", *新報告[副本["key"]]},
                )
            停用公開 = json.loads(fflogs.排行榜檔案路徑(停用副本, public=True).read_text(encoding="utf-8"))
            self.assertEqual({列["report_code"] for 列 in 停用公開["ranking_entries"]}, {"Olddisabled"})
            公開副本清單 = json.loads((根目錄 / "public/data/encounters.json").read_text(encoding="utf-8"))
            self.assertEqual({副本["key"] for 副本 in 公開副本清單}, {副本["key"] for 副本 in 全部副本})


if __name__ == "__main__":
    unittest.main()
