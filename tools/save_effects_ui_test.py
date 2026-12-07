"""效果器存檔／還原整合測試：QTest 模擬真實點擊。在專案根目錄執行：
    python tools/save_effects_ui_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

涵蓋 1176壓縮器 / De-Esser / 修飾EQ / LA-2A / Reverb（外加既有的刪減EQ）的「存專案→重新開啟」：
- 用範例音檔走完整流程進 Step2，用真實點擊／旋鈕／模式改參數，按「儲存專案」
- 存檔 JSON 含 vocal.compressor / deesser / modify_eq / la2a / reverb，且數值＝改的值
- 全新 MixPage 呼叫 open_project() → 自動前進 Step2 → 各面板 UI 狀態與 engine 內部參數
  都還原（電源鈕、旋鈕、Ratio／模式、旁通文字、「使用中」判斷）
- 舊格式存檔（沒有新欄位）照樣能開，維持預設值
- 壞掉的欄位（型別錯／NaN／不認得的模式）只丟掉該欄位，不 crash
專案存檔寫進暫存資料夾（monkeypatch PROJECTS_DIR），不污染 `projects/`。
"""
import json
import shutil
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import project_store  # noqa: E402
from ui.effects import (  # noqa: E402
    Compressor1176Params,
    DeEsserParams,
    LA2AParams,
    ModifyEQParams,
    ReverbParams,
)
from ui.pages.mix_page import MixPage  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def wait_until(pred, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        QTest.qWait(100)
        waited += 100
    return pred()


def new_page_in_step2() -> MixPage:
    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._on_pick_example()
    ok = wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal")))
    check(ok, "範例音訊載入完成")
    page._on_start_mixing()
    QTest.qWait(100)
    return page


def open_saved(project_id: str) -> MixPage:
    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page.open_project(project_id)
    ok = wait_until(lambda: page._stack.currentIndex() == 1)
    check(ok, f"open_project({project_id}) 自動前進到 Step2")
    QTest.qWait(100)
    return page


def vocal_track(page: MixPage):
    return page._workspace._engine._tracks["vocal"]


def approx(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol


def run() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_save_test_"))
    project_store.PROJECTS_DIR = tmp
    try:
        # ── 1. 改參數＋儲存 ───────────────────────────────────────────
        print("\n[1] 用真實點擊改參數 → 儲存專案")
        page = new_page_in_step2()
        ws = page._workspace
        tabs = page._stage_tabs

        # 壓縮器
        QTest.mouseClick(tabs._compressor_btn, Qt.MouseButton.LeftButton)
        comp = ws._compressor_panel
        comp._input_knob.set_value(18.0)
        comp._output_knob.set_value(-3.5)
        comp._attack_knob.set_value(0.1)
        comp._release_knob.set_value(220.0)
        QTest.mouseClick(comp._ratio_buttons._buttons["12"], Qt.MouseButton.LeftButton)
        QTest.mouseClick(comp._power_btn, Qt.MouseButton.LeftButton)  # 關閉電源
        QTest.qWait(20)

        # 去齒音
        QTest.mouseClick(tabs._deesser_btn, Qt.MouseButton.LeftButton)
        dees = ws._deesser_panel
        dees._knob.set_value(0.8)
        QTest.mouseClick(dees._mode._buttons["split"], Qt.MouseButton.LeftButton)  # 預設是 wide，改成 split
        QTest.mouseClick(dees._power_btn, Qt.MouseButton.LeftButton)  # 旁通
        QTest.qWait(20)

        # 修飾EQ
        QTest.mouseClick(tabs._modify_eq_btn, Qt.MouseButton.LeftButton)
        meq = ws._modify_eq_panel  # 2026-10-26 起沒有拉桿：用曲線編輯器的拖曳／滾輪入口改值
        meq._on_curve_dragged("chest", meq.current_params().chest_hz, 3.5)
        meq._on_curve_dragged("boxy", 450.0, -2.5)
        meq._on_curve_q("boxy", 2.2)
        meq._on_curve_dragged("air", meq.current_params().air_hz, 4.0)
        QTest.qWait(20)

        # LA-2A
        QTest.mouseClick(tabs._la2a_btn, Qt.MouseButton.LeftButton)
        la = ws._la2a_panel
        la._pr_knob.set_value(25.0)
        la._gain_knob.set_value(3.5)
        QTest.mouseClick(la._mode._buttons["limit"], Qt.MouseButton.LeftButton)
        QTest.mouseClick(la._power_btn, Qt.MouseButton.LeftButton)  # 旁通
        QTest.qWait(20)

        # Reverb（流程4）：點 HALL、旋鈕改混響量／Pre-delay
        QTest.mouseClick(tabs._reverb_btn, Qt.MouseButton.LeftButton)
        rv = ws._reverb_panel
        QTest.mouseClick(rv._type._buttons["hall"], Qt.MouseButton.LeftButton)
        rv._amount_knob.set_value(42.0)
        rv._pre_delay_knob.set_value(55.0)
        QTest.qWait(20)

        # 刪減EQ（既有存檔項目，順便回歸確認沒被弄壞）
        ws._eq_panel._on_curve_dragged("mud", ws._eq_panel.current_params().mud_hz, -3.0)

        expected = {
            "compressor": asdict(comp.current_params()),
            "deesser": asdict(dees.current_params()),
            "modify_eq": asdict(meq.current_params()),
            "la2a": asdict(la.current_params()),
            "reverb": asdict(rv.current_params()),
            "eq": asdict(ws._eq_panel.current_params()),
        }
        check(expected["compressor"]["enabled"] is False and expected["compressor"]["ratio"] == "12",
              f"壓縮器改成 off／12:1：{expected['compressor']}")
        check(expected["deesser"]["mode"] == "split" and expected["deesser"]["enabled"] is False
              and approx(expected["deesser"]["amount"], 0.8), f"去齒音改成 split／0.8／旁通：{expected['deesser']}")
        check(approx(expected["la2a"]["peak_reduction"], 0.25) and expected["la2a"]["mode"] == "limit",
              f"LA-2A 改成 PR 0.25／limit：{expected['la2a']}")
        check(expected["reverb"] == {"reverb_type": "hall", "amount": 0.42, "pre_delay_ms": 55.0, "enabled": True},
              f"Reverb 改成 HALL／混響量 42／Pre-delay 55ms：{expected['reverb']}")

        QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        pid = page._current_project_id
        check(pid is not None and (tmp / f"{pid}.json").is_file(), f"存檔檔案存在（id={pid}）")

        record = json.loads((tmp / f"{pid}.json").read_text(encoding="utf-8"))
        vocal = record["tracks"]["vocal"]
        for key in ("compressor", "deesser", "modify_eq", "la2a", "reverb", "eq"):
            check(vocal.get(key) == expected[key], f"JSON vocal.{key} 與面板當下參數一致")
        page._workspace.shutdown()
        page.close()

        # ── 2. 重新開啟 ───────────────────────────────────────────────
        print("\n[2] 全新 MixPage 開啟已存專案 → 各面板與 engine 還原")
        page2 = open_saved(pid)
        ws2 = page2._workspace
        track = vocal_track(page2)

        for key, params_cls, panel, engine_params in (
            ("compressor", Compressor1176Params, ws2._compressor_panel, track.compressor._params),
            ("deesser", DeEsserParams, ws2._deesser_panel, track.deesser._params),
            ("modify_eq", ModifyEQParams, ws2._modify_eq_panel, track.modify_eq._params),
            ("la2a", LA2AParams, ws2._la2a_panel, track.la2a._params),
            ("reverb", ReverbParams, ws2._reverb_panel, track.reverb._params),
        ):
            want = params_cls(**expected[key])
            check(panel.current_params() == want, f"{key}：面板 UI 還原")
            check(engine_params == want, f"{key}：engine 內部參數還原")

        comp2, dees2, la2 = ws2._compressor_panel, ws2._deesser_panel, ws2._la2a_panel
        check(not comp2._power_btn.isChecked(), "壓縮器電源鈕還原為 OFF")
        check(comp2._ratio_buttons.current_ratio() == "12", "壓縮器 Ratio 還原為 12:1")
        check(not dees2._power_btn.isChecked() and dees2._bypass_label.text() == "旁通",
              "去齒音電源 OFF＋文字『旁通』")
        check(dees2._mode.current_mode() == "split", "去齒音模式還原為 split")
        check(not la2._power_btn.isChecked(), "LA-2A 電源鈕還原為 OFF")
        check(la2._mode.current_mode() == "limit", "LA-2A 模式還原為 limit")
        check(approx(la2._pr_knob.value(), 25.0), f"LA-2A Peak Reduction 旋鈕＝25（{la2._pr_knob.value()}）")
        rv2 = ws2._reverb_panel
        check(rv2._type.current_type() == "hall" and rv2._type._buttons["hall"].isChecked(),
              "Reverb 空間類型選項還原為 HALL")
        check(approx(rv2._amount_knob.value(), 42.0) and approx(rv2._pre_delay_knob.value(), 55.0),
              f"Reverb 混響量／Pre-delay 旋鈕還原＝42／55（{rv2._amount_knob.value()}／{rv2._pre_delay_knob.value()}）")
        check(track.reverb._desired[0] == "hall", "Reverb 卷積器還原成 hall（不只是參數）")
        meq2 = ws2._modify_eq_panel.current_params()
        check(approx(meq2.boxy_hz, 450.0) and approx(meq2.boxy_q, 2.2), "修飾EQ boxy 頻率／Q 還原")
        check(ws2._eq_panel.current_params() == type(ws2._eq_panel.current_params())(**expected["eq"]),
              "刪減EQ 仍然正確還原（回歸）")
        # 還原不動展開/收合：開啟後面板都是收合的
        check(not any(p.isVisible() for p in (comp2, dees2, la2, ws2._modify_eq_panel, rv2)),
              "還原後各效果器面板維持收合（不動展開狀態）")
        active = ws2.active_effect_keys()
        check(not {"compressor", "la2a", "deesser"} & set(active) and "modify_eq" in active,
              f"已關閉的壓縮器/去齒音/LA-2A 不算使用中，修飾EQ 算：{active}")
        check("reverb" in active, "混響量 42 → Reverb 算使用中")

        # 再存一次（覆蓋）→ 內容一樣，確認 round-trip 穩定
        QTest.mouseClick(page2._save_button, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        record2 = json.loads((tmp / f"{pid}.json").read_text(encoding="utf-8"))
        check(record2["tracks"]["vocal"] == vocal, "開啟後立刻再存一次，JSON 內容完全相同（round-trip 穩定）")
        page2._workspace.shutdown()
        page2.close()

        # ── 3. 舊格式存檔（沒有新欄位）─────────────────────────────────
        print("\n[3] 舊格式存檔（沒有 compressor/deesser/modify_eq/la2a/reverb）")
        legacy = json.loads(json.dumps(record))
        legacy["id"] = "legacy000001"
        for key in ("compressor", "deesser", "modify_eq", "la2a", "reverb"):
            legacy["tracks"]["vocal"].pop(key)
        (tmp / "legacy000001.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        page3 = open_saved("legacy000001")
        w3 = page3._workspace
        check(w3._compressor_panel.current_params() == Compressor1176Params(), "壓縮器維持預設")
        check(w3._deesser_panel.current_params() == DeEsserParams(), "去齒音維持預設")
        check(w3._modify_eq_panel.current_params() == ModifyEQParams(), "修飾EQ維持預設")
        check(w3._la2a_panel.current_params() == LA2AParams(), "LA-2A 維持預設")
        check(w3._reverb_panel.current_params() == ReverbParams(), "Reverb 維持預設（PLATE／混響量 0）")
        page3._workspace.shutdown()
        page3.close()

        # ── 4. 壞掉的欄位 ─────────────────────────────────────────────
        print("\n[4] 壞掉的欄位（型別錯／NaN／不認得的模式／整段不是 dict）")
        broken = json.loads(json.dumps(record))
        broken["id"] = "broken000001"
        v = broken["tracks"]["vocal"]
        v["compressor"] = {"enabled": False, "ratio": "99", "input_gain_db": "abc",
                           "output_gain_db": 999, "attack_ms": None, "release_ms": 300.0}
        v["deesser"] = {"enabled": True, "mode": "bogus", "amount": float("nan")}
        v["modify_eq"] = "garbage"
        v["la2a"] = {"mode": "limit", "peak_reduction": 7.0, "gain_db": -99}
        v["reverb"] = {"reverb_type": "bogus", "amount": float("nan"), "pre_delay_ms": 999}
        (tmp / "broken000001.json").write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
        page4 = open_saved("broken000001")
        w4 = page4._workspace
        cp = w4._compressor_panel.current_params()
        check(cp.enabled is False and cp.ratio == Compressor1176Params().ratio
              and cp.input_gain_db == Compressor1176Params().input_gain_db and approx(cp.release_ms, 300.0),
              f"壓縮器：壞欄位回預設、好欄位照還原：{cp}")
        check(cp.output_gain_db <= 20.0, f"壓縮器 output_gain_db 999 被夾進旋鈕範圍（{cp.output_gain_db}）")
        dp = w4._deesser_panel.current_params()
        check(dp.mode == DeEsserParams().mode and approx(dp.amount, DeEsserParams().amount),
              f"去齒音：未知模式／NaN 回預設：{dp}")
        check(w4._modify_eq_panel.current_params() == ModifyEQParams(), "修飾EQ：整段不是 dict → 預設")
        lp = w4._la2a_panel.current_params()
        check(lp.mode == "limit" and approx(lp.peak_reduction, 1.0) and approx(lp.gain_db, -12.0),
              f"LA-2A：超出範圍被夾進旋鈕範圍（PR={lp.peak_reduction}, gain={lp.gain_db}）")
        rp = w4._reverb_panel.current_params()
        check(rp.reverb_type == ReverbParams().reverb_type and approx(rp.amount, ReverbParams().amount)
              and approx(rp.pre_delay_ms, 100.0),
              f"Reverb：未知類型／NaN 回預設、Pre-delay 999 被夾進 100ms（{rp}）")
        page4._workspace.shutdown()
        page4.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    run()
    print()
    if _fails:
        print(f"FAILED: {len(_fails)} 項")
        for m in _fails:
            print("  -", m)
        sys.exit(1)
    print("ALL PASSED")
