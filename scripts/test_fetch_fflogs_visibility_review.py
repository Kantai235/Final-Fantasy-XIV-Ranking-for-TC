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
from unittest.mock import MagicMock, patch

import fetch_fflogs as fflogs


測試時間 = 1_796_688_000_000


def 建立副本(鍵: str, *, 啟用: bool = True) -> dict[str, Any]:
    return {
        "key": 鍵,
        "name": f"測試副本 {鍵}",
        "enabled": 啟用,
        "zone_id": 63,
        "encounter_id": 96,
        "difficulty": 101,
        "scan_start_date": "2026-06-01T00:00:00Z",
    }


def 建立報告(代碼: str) -> dict[str, Any]:
    return {
        "report_code": 代碼,
        "title": "公開狀態重查測試",
        "report_start_time": 測試時間 - 60_000,
        "fights": [{
            "fight_id": 4,
            "encounter_id": 96,
            "difficulty": 101,
            "clear_time_ms": 610_000,
            "recorded_at_iso": "2026-06-08T00:00:00Z",
            "players": [{
                "name": "測試角色",
                "server": "巴哈姆特",
                "job": "BlackMage",
                "rdps": 20_000,
                "fflogs_id": 7,
            }],
        }],
    }


class VisibilityReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self.暫存 = tempfile.TemporaryDirectory(prefix="fflogs-visibility-test-")
        self.addCleanup(self.暫存.cleanup)
        self.根目錄 = Path(self.暫存.name)
        self.狀態路徑 = self.根目錄 / "state.json"
        self.替換 = contextlib.ExitStack()
        self.addCleanup(self.替換.close)
        self.事件: list[tuple[str, str]] = []
        self.輸出 = io.StringIO()
        self.替換.enter_context(contextlib.redirect_stdout(self.輸出))
        self.替換.enter_context(contextlib.redirect_stderr(self.輸出))
        self.替換.enter_context(patch.object(fflogs, "現在毫秒", return_value=測試時間))
        self.替換.enter_context(patch.object(fflogs, "排除報告代碼", set()))
        self.預算檢查 = self.替換.enter_context(patch.object(fflogs, "檢查執行時間預算"))
        self.替換.enter_context(patch.object(fflogs, "狀態檔案路徑", self.狀態路徑))
        self.排行榜寫入 = self.替換.enter_context(patch.object(
            fflogs, "寫入排行榜檔案", side_effect=self.寫入排行榜,
        ))
        # 所有 GraphQL 都由測試提供；漏掉任何 HTTP mock 時直接失敗，不能碰真實 API。
        self.替換.enter_context(patch.object(
            fflogs.requests.sessions.Session, "request",
            side_effect=AssertionError("測試不得呼叫網路"),
        ))
        self.查詢結果: dict[str, Any] = {}
        self.GraphQL = self.替換.enter_context(patch.object(
            fflogs, "執行_graphql", side_effect=self.回傳狀態,
        ))

    def 排行榜路徑(self, 鍵: str) -> Path:
        return self.根目錄 / f"{鍵}.json"

    def 寫入排行榜(self, 副本: dict[str, Any], 排行榜: dict[str, Any]) -> None:
        self.事件.append(("write", 副本["key"]))
        self.排行榜路徑(副本["key"]).write_text(
            json.dumps(排行榜, ensure_ascii=False), encoding="utf-8",
        )

    def 讀取排行榜(self, 副本: dict[str, Any]) -> dict[str, Any]:
        # 每次讀檔都產生不同物件，才能抓到主流程拿舊快照覆蓋 hidden 的回歸。
        return json.loads(self.排行榜路徑(副本["key"]).read_text(encoding="utf-8"))

    def 回傳狀態(self, _session: Any, _認證: Any, _query: str, 參數: dict[str, Any]) -> Any:
        代碼 = 參數["code"]
        self.事件.append(("status", 代碼))
        結果 = self.查詢結果[代碼]
        if isinstance(結果, Exception):
            raise 結果
        return copy.deepcopy(結果)

    def 建立來源(self, 副本: dict[str, Any], *代碼: str) -> dict[str, Any]:
        排行榜 = {"reports": {碼: 建立報告(碼) for 碼 in 代碼}, "ranking_entries": []}
        self.寫入排行榜(副本, 排行榜)
        return {"副本設定": 副本, "排行榜": 排行榜}

    def 執行申請(
        self,
        來源: dict[str, dict[str, Any]],
        代碼: list[str],
        狀態: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        狀態 = {} if 狀態 is None else 狀態
        統計 = fflogs.處理指定報告公開狀態申請(MagicMock(), MagicMock(), 狀態, 來源, 代碼)
        return 狀態, 統計

    def test_跨副本與停掃副本同代碼只查一次且保留戰鬥玩家(self) -> None:
        來源 = {
            鍵: self.建立來源(建立副本(鍵, 啟用=鍵 != "stopped"), "Shared")
            for 鍵 in ("active_a", "active_b", "stopped")
        }
        原始戰鬥 = copy.deepcopy(來源["active_a"]["排行榜"]["reports"]["Shared"]["fights"])
        self.查詢結果["Shared"] = {"reportData": {"report": None}}
        self.排行榜寫入.reset_mock()

        狀態, 統計 = self.執行申請(來源, ["Shared", "Shared"])

        self.GraphQL.assert_called_once()
        self.assertEqual(統計["checked_reports"], 1)
        self.assertEqual(統計["hidden_reports_changed"], 3)
        self.assertEqual(self.排行榜寫入.call_count, 3)
        for 內容 in 來源.values():
            保存報告 = self.讀取排行榜(內容["副本設定"])["reports"]["Shared"]
            self.assertTrue(保存報告["report_hidden"])
            self.assertEqual(保存報告["fights"], 原始戰鬥)
        self.assertEqual(狀態["report_visibility_checks"]["Shared"]["status"], "hidden")

    def test_公開與不可公開回應只在明確結果留下證據(self) -> None:
        案例 = [
            ("公開", {"visibility": " Public "}, "public"),
            ("不公開列出", {"visibility": "Unlisted"}, "hidden"),
            ("私人", {"visibility": "private"}, "hidden"),
            ("明確不存在", None, "hidden"),
            ("封存不可讀", {"visibility": "Public", "archiveStatus": {"isAccessible": False}}, "hidden"),
            ("未知可見度", {"visibility": "Unknown"}, None),
            ("缺少可見度", {}, None),
            ("格式不正確", [], None),
        ]
        for 名稱, 報告, 預期 in 案例:
            with self.subTest(名稱=名稱):
                來源 = {"active": self.建立來源(建立副本("active"), "Checked")}
                self.查詢結果["Checked"] = {"reportData": {"report": 報告}}
                狀態, 統計 = self.執行申請(來源, ["Checked"])
                實際報告 = self.讀取排行榜(建立副本("active"))["reports"]["Checked"]
                if 預期 is None:
                    self.assertNotIn("report_visibility_checks", 狀態)
                    self.assertTrue(統計["deferred"])
                    self.assertNotIn("report_status_checked_at", 實際報告)
                    self.assertNotIn("report_hidden", 實際報告)
                else:
                    證據 = 狀態["report_visibility_checks"]["Checked"]
                    self.assertEqual(證據["status"], 預期)
                    self.assertEqual(證據["checked_at"], 測試時間)
                    self.assertEqual(證據["checked_at_iso"], fflogs.毫秒轉_iso(測試時間))
                    self.assertEqual(bool(實際報告.get("report_hidden")), 預期 == "hidden")
                    if 預期 == "public":
                        self.assertEqual(實際報告["report_status_checked_at"], 測試時間)
                    self.assertFalse(統計["deferred"])

    def test_不完整payload不當成刪除(self) -> None:
        for 結果 in ({}, {"reportData": {}}, {"reportData": None}):
            with self.subTest(結果=結果):
                來源 = {"active": self.建立來源(建立副本("active"), "Incomplete")}
                self.查詢結果["Incomplete"] = 結果
                狀態, 統計 = self.執行申請(來源, ["Incomplete"])
                self.assertTrue(統計["deferred"])
                self.assertNotIn("report_visibility_checks", 狀態)
                self.assertNotIn("report_hidden", 來源["active"]["排行榜"]["reports"]["Incomplete"])

    def test_報告存取錯誤會隱藏但一般錯誤不會(self) -> None:
        for 錯誤, 預期隱藏 in [
            (fflogs.FFLogs報告存取錯誤([{"message": "You do not have permission"}]), True),
            (ValueError("無法解析回應"), False),
        ]:
            with self.subTest(錯誤=type(錯誤).__name__):
                來源 = {"active": self.建立來源(建立副本("active"), "Error")}
                self.查詢結果["Error"] = 錯誤
                狀態, 統計 = self.執行申請(來源, ["Error"])
                self.assertEqual("Error" in 狀態.get("report_visibility_checks", {}), 預期隱藏)
                self.assertEqual(統計["failed_reports"], 0 if 預期隱藏 else 1)

    def test_找不到來源不建立成功證據也不查API(self) -> None:
        狀態, 統計 = self.執行申請({}, ["Missing"])
        self.GraphQL.assert_not_called()
        self.assertEqual(統計["missing_reports"], 1)
        self.assertNotIn("report_visibility_checks", 狀態)

    def test_公開確認保留既有站務隱藏(self) -> None:
        來源 = {"active": self.建立來源(建立副本("active"), "Moderated")}
        報告 = 來源["active"]["排行榜"]["reports"]["Moderated"]
        報告.update({"report_hidden": True, "hidden_reason": "站務檢查", "hidden_source": "manual"})
        原始報告 = copy.deepcopy(報告)
        self.寫入排行榜(來源["active"]["副本設定"], 來源["active"]["排行榜"])
        self.查詢結果["Moderated"] = {"reportData": {"report": {"visibility": "Public"}}}
        self.排行榜寫入.reset_mock()
        狀態, _統計 = self.執行申請(來源, ["Moderated"])
        self.assertEqual(報告, 原始報告)
        self.排行榜寫入.assert_not_called()
        self.assertEqual(狀態["report_visibility_checks"]["Moderated"]["status"], "public")

    def test_證據時間採API開始時間(self) -> None:
        來源 = {"active": self.建立來源(建立副本("active"), "Public")}
        self.查詢結果["Public"] = {"reportData": {"report": {"visibility": "Public"}}}
        with patch.object(fflogs, "現在毫秒", return_value=測試時間) as 時鐘:
            def 查詢完成後時間增加(*參數: Any) -> Any:
                結果 = self.回傳狀態(*參數)
                時鐘.return_value = 測試時間 + 5_000
                return 結果

            self.GraphQL.side_effect = 查詢完成後時間增加
            狀態, _統計 = self.執行申請(來源, ["Public"])
        self.assertEqual(狀態["report_visibility_checks"]["Public"]["checked_at"], 測試時間)

    def test_部分完成後時間不足或暫時錯誤仍保存已完成證據(self) -> None:
        for 預算不足 in (False, True):
            with self.subTest(預算不足=預算不足):
                來源 = {"active": self.建立來源(建立副本("active"), "First", "Second", "Third")}
                self.查詢結果 = {
                    "First": {"reportData": {"report": None}},
                    "Second": fflogs.FFLogs暫時性API錯誤("暫時無法連線"),
                }
                self.預算檢查.side_effect = (
                    [None, fflogs.FFLogs時間預算耗盡("第二份申請", 0, 900)]
                    if 預算不足 else None
                )
                既有證據 = {"Earlier": {"status": "public", "checked_at": 1}}
                狀態, 統計 = self.執行申請(來源, ["First", "Second", "Third"], {
                    "report_visibility_checks": copy.deepcopy(既有證據),
                })
                保存狀態 = json.loads(self.狀態路徑.read_text(encoding="utf-8"))
                self.assertEqual(保存狀態["report_visibility_checks"], 狀態["report_visibility_checks"])
                self.assertEqual(set(保存狀態["report_visibility_checks"]), {"Earlier", "First"})
                self.assertEqual(保存狀態["report_visibility_checks"]["Earlier"], 既有證據["Earlier"])
                self.assertTrue(self.讀取排行榜(建立副本("active"))["reports"]["First"]["report_hidden"])
                self.assertEqual(統計["checked_report_codes"], ["First"])
                self.assertTrue(統計["deferred"])
                self.assertEqual(統計["time_budget_exhausted"], 預算不足)

    def test_來源寫入失敗不得先保存成功證據(self) -> None:
        來源 = {"active": self.建立來源(建立副本("active"), "Hidden")}
        self.查詢結果["Hidden"] = {"reportData": {"report": None}}
        狀態: dict[str, Any] = {}
        self.排行榜寫入.side_effect = OSError("測試磁碟寫入失敗")
        with self.assertRaises(OSError):
            self.執行申請(來源, ["Hidden"], 狀態)
        self.assertNotIn("report_visibility_checks", 狀態)
        self.assertFalse(self.狀態路徑.exists())

    def 執行主流程(
        self,
        副本清單: list[dict[str, Any]],
        *,
        申請代碼: list[str],
        重抓代碼: set[str] | None = None,
        新報告代碼: list[str] | None = None,
        只處理代碼: set[str] | None = None,
        初始狀態: dict[str, Any] | None = None,
        預期結束碼: int = 0,
    ) -> dict[str, Any]:
        所有副本 = 副本清單
        啟用副本 = [副本 for 副本 in 所有副本 if 副本["enabled"]]
        設定替換: dict[str, Any] = {
            "讀取認證設定": [],
            "FFLogs認證池": SimpleNamespace(認證清單=[object()]),
            "讀取副本設定清單": 啟用副本,
            "讀取全部有效副本設定清單": 所有副本,
            "讀取指定報告代碼": (重抓代碼 or set(), 只處理代碼 or set()),
            "清單設定": 申請代碼,
            "寫入公開副本清單": None,
            "讀取狀態檔案": copy.deepcopy(初始狀態) if 初始狀態 is not None else {
                "last_scanned_at": 測試時間 - 3_600_000, "encounters": {},
            },
            "即時GCD覆蓋率計算器": SimpleNamespace(啟用=False, 建立統計=lambda: {}),
            "讀取戰鬥完整性檢核設定": SimpleNamespace(enabled=False),
            "建立延遲掃描區間": (None, None),
            "建立歷史補查區間": ([], None),
            "重建公開排行榜檔案": None,
            "取得本輪報告繁中服檢查結果": (True, []),
            "查詢報告完整戰鬥清單": {"fights": []},
        }
        for 名稱, 結果 in 設定替換.items():
            self.替換.enter_context(patch.object(fflogs, 名稱, return_value=結果))
        self.替換.enter_context(patch.object(fflogs, "既有報告狀態巡檢已啟用", True))
        self.替換.enter_context(patch.object(fflogs, "既有報告狀態巡檢上限", 25))
        self.替換.enter_context(patch.object(fflogs, "讀取排行榜檔案", side_effect=self.讀取排行榜))
        self.替換.enter_context(patch.object(fflogs.integrity_cache.FightIntegrityMeasurementCache, "load"))

        def 模擬淺層掃描(*_參數: Any, **_關鍵參數: Any) -> list[dict[str, Any]]:
            self.事件.append(("scan", "recent"))
            return [{"code": 碼, "startTime": 測試時間 - 1_000} for 碼 in 新報告代碼 or []]

        def 模擬報告成績(_session: Any, _認證: Any, _副本: Any, 報告: dict[str, Any], *_參數: Any) -> dict[str, Any]:
            self.事件.append(("process", 報告["code"]))
            return 建立報告(報告["code"])

        self.替換.enter_context(patch.object(fflogs, "擷取最新報告", side_effect=模擬淺層掃描))
        self.替換.enter_context(patch.object(fflogs, "建立報告成績", side_effect=模擬報告成績))
        self.assertEqual(fflogs.main(), 預期結束碼, self.輸出.getvalue())
        return json.loads(self.狀態路徑.read_text(encoding="utf-8"))

    def test_main先申請再例行巡檢最後掃描且不重複巡檢申請(self) -> None:
        副本 = 建立副本("active")
        self.建立來源(副本, "Review", "Regular")
        self.查詢結果 = {碼: {"reportData": {"report": {"visibility": "Public"}}} for 碼 in ("Review", "Regular")}
        狀態 = self.執行主流程([副本], 申請代碼=["Review"], 新報告代碼=["New"])
        查詢與掃描 = [事件 for 事件 in self.事件 if 事件[0] in {"status", "scan", "process"}]
        self.assertEqual(查詢與掃描, [
            ("status", "Review"), ("status", "Regular"),
            ("scan", "recent"), ("process", "New"),
        ])
        self.assertEqual(狀態["last_run_stats"]["visibility_review"]["checked_reports"], 1)
        self.assertEqual(狀態["last_run_stats"]["existing_report_status_check"]["checked_reports"], 1)

    def test_main一般巡檢錯誤不改成功時間(self) -> None:
        副本 = 建立副本("active")
        來源 = self.建立來源(副本, "Failure")
        來源["排行榜"]["reports"]["Failure"]["report_status_checked_at"] = 123
        self.寫入排行榜(副本, 來源["排行榜"])
        self.查詢結果["Failure"] = ValueError("一般解析錯誤")
        狀態 = self.執行主流程([副本], 申請代碼=[])
        self.assertEqual(self.讀取排行榜(副本)["reports"]["Failure"]["report_status_checked_at"], 123)
        統計 = 狀態["last_run_stats"]["existing_report_status_check"]
        self.assertEqual(統計["failed_reports"], 1)
        self.assertEqual(統計["checked_reports"], 0)
        self.assertEqual(統計["status_check_timestamps_updated"], 0)

    def 驗證主流程隱藏不被覆蓋(self, *, 使用申請: bool) -> None:
        副本清單 = [建立副本("active"), 建立副本("stopped", 啟用=False)]
        副本清單[1]["scan_end_date"] = "2026-07-28T05:00:00Z"
        for 副本 in 副本清單:
            self.建立來源(副本, "Hidden")
        self.查詢結果["Hidden"] = {"reportData": {"report": {"visibility": "Private"}}}
        狀態 = self.執行主流程(
            副本清單, 申請代碼=["Hidden"] if 使用申請 else [],
            重抓代碼={"Hidden"}, 新報告代碼=["New"],
        )
        self.GraphQL.assert_called_once()
        self.assertEqual([事件 for 事件 in self.事件 if 事件[0] == "process"], [("process", "New")])
        for 副本 in 副本清單:
            報告 = self.讀取排行榜(副本)["reports"]["Hidden"]
            self.assertTrue(報告["report_hidden"])
            self.assertEqual(報告["fights"], 建立報告("Hidden")["fights"])
        self.assertIn("New", self.讀取排行榜(副本清單[0])["reports"])
        self.assertNotIn("New", self.讀取排行榜(副本清單[1])["reports"])
        self.assertEqual(狀態["last_run_stats"]["completed_encounters"], ["active"])
        # active 的第二次來源寫入來自 New 批次，須仍保存優先巡檢寫入的 hidden。
        self.assertGreaterEqual(self.事件.count(("write", "active")), 3)

    def test_main申請隱藏涵蓋停掃副本且同輪重抓及其他寫入不沖掉隱藏(self) -> None:
        self.驗證主流程隱藏不被覆蓋(使用申請=True)

    def test_main例行巡檢隱藏也不被同輪重抓及其他寫入沖掉(self) -> None:
        self.驗證主流程隱藏不被覆蓋(使用申請=False)

    def 驗證優先申請耗盡時間後保留游標(self, *, 只處理模式: bool) -> None:
        副本 = 建立副本("active")
        self.建立來源(副本, "Reviewed", "Pending")
        self.查詢結果["Reviewed"] = {"reportData": {"report": None}}
        上輪游標 = {
            "stage": fflogs.深層掃描階段名稱,
            "current_report_index": 7,
            "current_report_code": "Resume",
            "total_reports": 9,
            "current_report_start_at": 測試時間 - 2_000,
        }
        上輪掃描時間 = 測試時間 - 3_600_000
        初始狀態 = {
            "last_scanned_at": 上輪掃描時間,
            "encounters": {"active": {
                "last_scanned_at": 上輪掃描時間,
                "active_scan": 上輪游標,
            }},
        }

        def 首份完成後耗盡時間(動作: str) -> None:
            if self.GraphQL.call_count:
                raise fflogs.FFLogs時間預算耗盡(動作, 0, 900)

        self.預算檢查.side_effect = 首份完成後耗盡時間
        狀態 = self.執行主流程(
            [副本], 申請代碼=["Reviewed", "Pending"], 初始狀態=初始狀態,
            只處理代碼={"Only"} if 只處理模式 else None,
            預期結束碼=1 if 只處理模式 else 0,
        )
        self.GraphQL.assert_called_once()
        self.assertFalse(any(事件[0] in {"scan", "process"} for 事件 in self.事件))
        self.assertEqual(狀態["last_scanned_at"], 上輪掃描時間)
        副本狀態 = 狀態["encounters"]["active"]
        self.assertEqual(副本狀態["last_scanned_at"], 上輪掃描時間)
        for 欄位, 值 in 上輪游標.items():
            self.assertEqual(副本狀態["active_scan"][欄位], 值)
        self.assertTrue(狀態["last_run_stats"]["time_budget_exhausted"])
        self.assertTrue(狀態["last_run_stats"]["visibility_review"]["deferred"])
        self.assertEqual(狀態["last_run_stats"]["completed_encounters"], [])
        self.assertEqual(set(狀態["report_visibility_checks"]), {"Reviewed"})

    def test_main優先申請耗盡時間保留上輪深層游標及掃描點(self) -> None:
        self.驗證優先申請耗盡時間後保留游標(只處理模式=False)

    def test_main指定模式耗盡時間不能清除游標或回報成功(self) -> None:
        self.驗證優先申請耗盡時間後保留游標(只處理模式=True)


if __name__ == "__main__":
    unittest.main()
