"""
App 主視窗：常駐側邊欄 + 可切換的分頁內容區。
導覽邏輯：Sidebar.navigate(key) 或任一頁面的 navigate_requested(key) → go_to(key)。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSettings, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QWidget

from . import theme, widgets
from .developer_window import DeveloperWindow
from .pages.about_page import AboutPage
from .pages.analysis_page import AnalysisPage
from .pages.home_page import HomePage
from .pages.mix_page import MixPage
from .pages.placeholder_page import PlaceholderPage
from .pages.projects_page import ProjectsPage
from .pages.settings_page import SettingsPage
from .pages.tutorial_page import TutorialPage
from .pages.vst_page import VstPage
from .sidebar import Sidebar
from .tutorial import tutorial_mode
from .tutorial_content import (
    CONDITION_AUDIO_READY,
    CONDITION_GUIDED_TUTORIAL,
    CONDITION_IN_STEP2,
    GOTO_AI,
    GOTO_EFFECT,
    GOTO_NEEDS_STEP2_NOTE,
    GOTO_PAGE,
)
from .tutorial_hints import TutorialHints
from .tutorial_practice import PracticeCoordinator
from .tutorial_tour import TourCoordinator

# 還是空白頁的分頁（目前沒有；「混音教學」2026-11-17 換成真正的 TutorialPage）
PLACEHOLDER_TITLES: dict[str, str] = {}


class MainWindow(QWidget):
    page_changed = Signal(str)  # 切到哪一頁（新手引導用）

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MixMentor")
        self.resize(1440, 900)
        self.setStyleSheet(f"font-family: '{theme.FONT_FAMILY}';")

        self._settings = QSettings("MixMentor", "MixMentor")
        self._current_page_key: str | None = None
        self._previous_page_key = "home"
        self._developer_window: DeveloperWindow | None = None

        self.sidebar = Sidebar()
        self.stack = QStackedWidget()
        self._pages: dict[str, QWidget] = {}

        home_page = HomePage()
        home_page.navigate_requested.connect(self.go_to)
        self._register_page("home", home_page)

        settings_page = SettingsPage()
        settings_page.display_apply_requested.connect(self._apply_display_settings)
        settings_page.back_requested.connect(self._go_back)
        settings_page.developer_mode_toggled.connect(self._on_developer_mode_toggled)
        self._register_page("settings", settings_page)

        mix_page = MixPage()
        mix_page.navigate_requested.connect(self.go_to)
        self._register_page("mix", mix_page)

        projects_page = ProjectsPage()
        projects_page.navigate_requested.connect(self.go_to)
        projects_page.open_project_requested.connect(self._on_open_project_requested)
        self._register_page("projects", projects_page)

        # 偵測VST插件：勾選 → 混音頁加／移除 VST；混音裡的 VST 變了（開專案、面板上移除…）→ 同步勾選
        vst_page = VstPage()
        vst_page.vst_toggled.connect(self._on_vst_toggled)
        mix_page.vst_chain_changed.connect(self._sync_vst_selection)
        self._register_page("vst", vst_page)

        # 混音分析（2026-10-30）：最近一次分析的詳細結果。分析在混音頁做，結果跟著 `analysis_changed` 過來
        analysis_page = AnalysisPage(source=mix_page)
        analysis_page.navigate_requested.connect(self.go_to)
        analysis_page.reanalyze_requested.connect(self._on_reanalyze_requested)
        analysis_page.advice_requested.connect(self._on_advice_requested)
        analysis_page.open_project_requested.connect(self._on_open_project_requested)  # 看別的專案的分析時「開啟這個專案」
        mix_page.analysis_changed.connect(lambda record: analysis_page.set_record(record, mix_page.project_name()))
        self._register_page("analysis", analysis_page)

        # 關於我們：App 版本＋開源授權聲明（pedalboard 是 GPLv3）
        self._register_page("about", AboutPage())

        # 混音教學（2026-11-17，新手引導第 3 階段）：新手導覽入口＋單項主題；首頁的四個標籤直接開對應的主題
        tutorial_page = TutorialPage(goto_checker=self.tutorial_goto_unavailable,
                                     tour_done=lambda: self._onboarding.controller.is_completed(),
                                     practice_done=lambda: self._practice.is_completed())
        tutorial_page.start_tour_requested.connect(self.start_onboarding)
        tutorial_page.start_practice_requested.connect(self.start_practice)  # 2026-11-30 混音實戰教學的入口
        tutorial_page.goto_requested.connect(self._on_tutorial_goto)
        home_page.topic_requested.connect(self.open_tutorial_topic)
        self._register_page("tutorial", tutorial_page)

        for key, title in PLACEHOLDER_TITLES.items():
            self._register_page(key, PlaceholderPage(title))

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.sidebar)
        root.addWidget(self.stack, stretch=1)

        self.sidebar.navigate.connect(self.go_to)
        self.sidebar.exit_requested.connect(self._on_exit_requested)

        # 新手引導（2026-11-17）：第一次使用的完整導覽。歡迎提示由 main.py 叫 `maybe_prompt_onboarding()`，
        # 這裡只建好（測試、自我檢查也會建 MainWindow，不能自己跳對話框）
        self._onboarding = TourCoordinator(self, settings=self._settings)
        # 混音實戰教學（2026-11-30）：導覽最後一步的「開始混音實戰教學」、「混音教學」頁的入口。
        # 跟新手導覽同一時間只會有一個在跑（開始一個就把另一個收起來，不記成完成）
        self._practice = PracticeCoordinator(self, settings=self._settings)
        self._onboarding.practice_requested.connect(self.start_practice)
        self._onboarding.controller.started.connect(self._practice.abort)
        self._practice.controller.started.connect(self._onboarding.controller.abort)
        # 引導教學模式的常駐提示氣泡（跟側邊欄的核取方塊走；導覽、實戰教學進行中不畫）
        self._hints = TutorialHints(
            self, tour_running=lambda: self._onboarding.is_running() or self._practice.is_running())
        for controller in (self._onboarding.controller, self._practice.controller):
            controller.started.connect(self._hints.refresh)
            controller.completed.connect(lambda _reason: self._hints.refresh())
            controller.cancelled.connect(self._hints.refresh)
        self.page_changed.connect(lambda _key: self._hints.refresh())

        # 回復上次關閉時所在的頁面（找不到就回首頁）
        last_page = self._settings.value("last_page", "home")
        self.go_to(last_page if last_page in self._pages else "home")

        # 上次關閉時若「開發者模式」是開的，啟動就重新開常駐視窗（設定頁的核選
        # 方塊已在 SettingsPage._load() 依同一個 QSettings 值還原勾選狀態）。
        if self._settings.value("developer_mode", False, type=bool):
            self._open_developer_window()

    def _register_page(self, key: str, widget: QWidget) -> None:
        self._pages[key] = widget
        self.stack.addWidget(widget)

    def go_to(self, key: str) -> None:
        if key not in self._pages or key == self._current_page_key:
            return
        if self._current_page_key is not None:
            self._previous_page_key = self._current_page_key
        self._current_page_key = key
        page = self._pages[key]
        self.stack.setCurrentWidget(page)
        self.sidebar.set_active(key)
        if hasattr(page, "on_activated"):
            # 頁面有需要每次導覽進來都重新整理的動態內容（例如 HomePage／ProjectsPage
            # 要重讀最新的已存專案清單），統一用這個慣例掛勾，不用個別加訊號接線。
            page.on_activated()
        self.page_changed.emit(key)

    def _go_back(self) -> None:
        self.go_to(self._previous_page_key)

    # ── 新手引導（2026-11-17） ──────────────────────────

    def current_page(self) -> str | None:
        return self._current_page_key

    def page(self, key: str) -> QWidget | None:
        return self._pages.get(key)

    def onboarding(self) -> TourCoordinator:
        return self._onboarding

    def maybe_prompt_onboarding(self) -> bool:
        """啟動時（main.py）：還沒看完導覽、也沒按過「不再自動顯示」就跳出歡迎提示。"""
        return self._onboarding.maybe_prompt()

    def start_onboarding(self) -> bool:
        return self._onboarding.start()

    def practice(self) -> PracticeCoordinator:
        return self._practice

    def _onboarding_status_text(self) -> str:
        """開發者視窗那一行：新手導覽＋混音實戰教學的狀態。"""
        practice = self._practice.controller
        if practice.is_running():
            practice_text = f"進行中（第 {practice.index() + 1}／{practice.step_count()} 步）"
        else:
            practice_text = "做過了" if practice.is_completed() else "還沒做過"
        return f"{self._onboarding.controller.status_text()}；實戰教學：{practice_text}"

    def _reset_onboarding(self) -> bool:
        """開發者視窗的「重置新手教學」：實戰教學收起來、清掉「做過了」，再重置新手導覽（馬上跳出歡迎提示）。"""
        self._practice.abort()
        self._practice.controller.reset_progress()
        return self._onboarding.reset()

    def start_practice(self) -> bool:
        """開始（或重新開始）混音實戰教學：切到混音頁、從第 1 步開始。"""
        return self._practice.start()

    def tutorial_target(self, name: str) -> QWidget | None:
        """新手引導的目標名稱（`頁面.名稱`，例如 "mix.start_button"）→ 那個頁面裡的元件；`sidebar.名稱`＝側邊欄。"""
        page_key, _, target = name.partition(".")
        if page_key == "sidebar":
            return self.sidebar.tutorial_target(target)
        page = self._pages.get(page_key)
        finder = getattr(page, "tutorial_target", None)
        return finder(target) if finder is not None else None

    def tutorial_condition(self, condition: str) -> bool:
        mix = self._pages["mix"]
        if condition == CONDITION_AUDIO_READY:
            return mix.is_audio_ready()
        if condition == CONDITION_IN_STEP2:
            return mix.current_step() == 1
        if condition == CONDITION_GUIDED_TUTORIAL:
            return tutorial_mode().is_enabled()
        page_key, dot, name = condition.partition(".")  # 常駐提示的條件："mix.vocal_loaded" → MixPage
        checker = getattr(self._pages.get(page_key), "tutorial_condition", None) if dot else None
        return bool(checker(name)) if checker is not None else False

    def tutorial_occluders(self) -> list[QRect]:
        """常駐提示的氣泡要讓開的範圍（主視窗座標）：目前頁面的 AI 對話視窗、「帶我去調」的框。"""
        finder = getattr(self._pages.get(self._current_page_key), "tutorial_occluders", None)
        return finder(self) if finder is not None else []

    def tutorial_on_top(self) -> list[QRect]:
        """要蓋在新手導覽／實戰教學的框、氣泡上面的視窗（主視窗座標）：目前頁面開著的 AI 助理。"""
        finder = getattr(self._pages.get(self._current_page_key), "tutorial_on_top", None)
        return finder(self) if finder is not None else []

    def hints(self) -> TutorialHints:
        return self._hints

    def open_tutorial_topic(self, topic_id: str) -> None:
        """首頁「混音教學」卡片的標籤：到「混音教學」頁、打開那個主題。"""
        self.go_to("tutorial")
        self._pages["tutorial"].show_topic(topic_id)

    def tutorial_goto_unavailable(self, kind: str, arg: str) -> str:
        """「混音教學」頁的「前往…」現在能不能去：可以回傳 ""，不行回傳原因（按鈕停用、顯示這段）。"""
        if kind == GOTO_PAGE:
            return "" if arg in self._pages else "找不到這個頁面。"
        if kind in (GOTO_EFFECT, GOTO_AI):
            return "" if self._pages["mix"].current_step() == 1 else GOTO_NEEDS_STEP2_NOTE
        return "找不到這個功能。"

    def _on_tutorial_goto(self, kind: str, arg: str) -> None:
        if self.tutorial_goto_unavailable(kind, arg):
            return
        if kind == GOTO_PAGE:
            self.go_to(arg)
        elif kind == GOTO_EFFECT:
            self.go_to("mix")
            self._pages["mix"].open_effect(arg)
        elif kind == GOTO_AI:
            self.go_to("mix")
            self._pages["mix"].show_ai_panel()

    def _on_open_project_requested(self, project_id: str) -> None:
        """「我的專案」頁面點了某個專案的「開啟」：先切到「開始混音」分頁，
        再請 MixPage 重新匯入該專案記錄的音訊＋還原參數。"""
        self.go_to("mix")
        mix_page = self._pages.get("mix")
        if mix_page is not None and hasattr(mix_page, "open_project"):
            mix_page.open_project(project_id)

    # ── 混音分析頁 → 混音頁 ─────────────────────────────

    def _on_reanalyze_requested(self) -> None:
        """「混音分析」頁的「重新分析」：回到混音頁、照現在的設定再分析一次（AI 助理報告）。"""
        self.go_to("mix")
        self._pages["mix"].start_mix_analysis()

    def _on_advice_requested(self) -> None:
        """「混音分析」頁的「AI 建議」：回到混音頁、打開 AI 助理。"""
        self.go_to("mix")
        self._pages["mix"].show_ai_panel()

    # ── VST：偵測頁 ↔ 混音頁 ────────────────────────────

    def _on_vst_toggled(self, info, checked: bool) -> None:
        mix_page, vst_page = self._pages["mix"], self._pages["vst"]
        if checked:
            error = mix_page.add_vst(info)
            if error:
                vst_page.show_row_error(info.key, error)
        else:
            mix_page.remove_vst_plugin(info.key)
        self._sync_vst_selection()

    def _sync_vst_selection(self) -> None:
        self._pages["vst"].set_selected_keys(self._pages["mix"].vst_plugin_keys())

    # ── 開發者模式常駐視窗 ──────────────────────────────

    def _on_developer_mode_toggled(self, enabled: bool) -> None:
        if enabled:
            self._open_developer_window()
        else:
            self._close_developer_window()

    def _open_developer_window(self) -> None:
        if self._developer_window is None:
            self._developer_window = DeveloperWindow(
                self,
                state_provider=self._collect_developer_state,
                deesser_provider=self._collect_deesser_state,
                plugin_counter=self._pages["mix"].plugin_switch_counts,
                plugin_toggler=self._pages["mix"].toggle_all_plugins,
                onboarding_status=self._onboarding_status_text,
                onboarding_resetter=self._reset_onboarding,
            )
            self._developer_window.closed.connect(self._on_developer_window_closed)
            self._position_developer_window(self._developer_window)
        self._developer_window.show()
        self._developer_window.raise_()
        self._developer_window.activateWindow()

    def _close_developer_window(self) -> None:
        if self._developer_window is None:
            return
        window, self._developer_window = self._developer_window, None
        window.closed.disconnect(self._on_developer_window_closed)
        window.close()
        window.deleteLater()

    def _on_developer_window_closed(self) -> None:
        """使用者直接按 X 關掉開發者視窗 → 取消設定頁的「開發者模式」勾選，
        兩邊狀態才不會不同步（也會把 developer_mode 存回 False）。"""
        self._developer_window = None
        settings_page = self._pages.get("settings")
        if settings_page is not None and hasattr(settings_page, "set_developer_mode"):
            settings_page.set_developer_mode(False)

    def _position_developer_window(self, window: QWidget) -> None:
        """開在螢幕右上角，盡量不擋到主視窗內容。"""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = window.frameGeometry()
        x = max(avail.left(), avail.right() - frame.width() - 24)
        y = avail.top() + 24
        window.move(x, y)

    def _collect_developer_state(self) -> dict[str, str]:
        """開發者視窗每秒刷新時呼叫，回傳要顯示的即時 App 狀態。"""
        page_key = self._current_page_key or "-"
        page_names = {
            "home": "首頁", "mix": "開始混音", "projects": "我的專案", "settings": "設定",
            "vst": "偵測VST插件", "about": "關於我們", "analysis": "混音分析", "tutorial": "混音教學",
        }
        page_name = PLACEHOLDER_TITLES.get(page_key) or page_names.get(page_key, page_key)

        geo = self.geometry()
        state: dict[str, str] = {
            "目前頁面": f"{page_key}（{page_name}）",
            "上一頁": self._previous_page_key,
            "主視窗尺寸": f"{geo.width()} × {geo.height()}",
            "主視窗位置": f"({geo.x()}, {geo.y()})",
            "視窗狀態": (
                "全螢幕" if self.isFullScreen()
                else "最大化" if self.isMaximized()
                else "一般"
            ),
            "無邊框": "是" if bool(self.windowFlags() & Qt.WindowType.FramelessWindowHint) else "否",
        }

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            state["螢幕"] = screen.name()
            state["DPI 縮放"] = f"{screen.devicePixelRatio():.2f}×"
            state["可用桌面範圍"] = f"{avail.width()} × {avail.height()} @ ({avail.x()}, {avail.y()})"

        try:
            mix_page = self._pages.get("mix")
            engine = getattr(getattr(mix_page, "_workspace", None), "_engine", None)
            if engine is None:
                state["播放引擎"] = "未初始化（尚未進入 Step2）"
            else:
                state["播放引擎"] = "播放中" if engine.is_playing() else "已停止"
                state["播放位置"] = (
                    f"{engine.position_seconds():.1f} / {engine.total_seconds():.1f} s"
                )
                state["引擎取樣率"] = f"{engine.sample_rate} Hz"
                # 錶／播放頭依這個延遲對齊聲音（見 playback_engine.py「顯示跟聲音同步」）
                state["輸出延遲（算好→出聲）"] = f"{engine.output_latency_seconds() * 1000:.0f} ms"
                state["VST 延遲補償"] = f"{engine.plugin_latency_seconds() * 1000:.1f} ms"
                state["斷音（underflow）"] = f"{engine.underflow_count()} 次"
        except Exception as exc:  # 播放引擎是盡力而為的資訊，讀不到就標示、不要壞掉
            state["播放引擎"] = f"讀取失敗：{exc!r}"

        return state

    def _collect_deesser_state(self) -> list[tuple[str, dict[str, str]]]:
        """開發者視窗切到「只看 De-Esser」模式時，每 250ms 呼叫一次。回傳一串
        「(區塊標題, 欄位)」，內容對照 DEESSER_TUNING.md 的調參流程。

        會讀 `ui/effects.py` 的內部係數（`_DEESS_*`）——這是刻意的：這個檢視就是
        給調聽感用的儀表板，把「現在生效的係數值」直接攤出來，不用去翻原始碼。"""
        from . import effects  # 局部 import：只有這個診斷檢視需要直接碰 effects 常數

        workspace = getattr(self._pages.get("mix"), "_workspace", None)
        panel = getattr(workspace, "_deesser_panel", None)
        engine = getattr(workspace, "_engine", None)

        sections: list[tuple[str, dict[str, str]]] = []

        # ── 目前參數（即時，讀 De-Esser 面板的旋鈕/開關）──
        amount = effects.DEFAULT_DEESS_AMOUNT
        params_rows: dict[str, str] = {}
        if panel is not None and hasattr(panel, "current_params"):
            try:
                p = panel.current_params()
                amount = float(p.amount)
                params_rows["enabled（旁通開關）"] = "啟用" if p.enabled else "旁通"
                params_rows["amount（去齒強度）"] = f"{p.amount:.3f}  → UI 顯示 {round(p.amount * 100)}"
                params_rows["mode（處理模式）"] = p.mode
            except Exception as exc:
                params_rows["（讀取失敗）"] = repr(exc)
        else:
            params_rows["狀態"] = "尚未進入 Step2（下方推導用預設 amount=0.5）"
        sections.append(("目前參數", params_rows))

        # ── 即時偵測 / meter（要播放中、且沒旁通才有數字）──
        if engine is None:
            sections.append((
                "即時偵測",
                {"狀態": "尚未進入 Step2 播放（匯入人聲並播放後即時跳）"},
            ))
        else:
            try:
                emphasis = engine.get_deesser_emphasis_db("vocal")
                sc_level = engine.get_deesser_sc_level_db("vocal")
                idle = emphasis <= effects.DEESS_NA_DB + 1.0
                gate = (
                    "  ⚠ 低於門檻不觸發"
                    if not idle and sc_level < effects._DEESS_SC_ABS_FLOOR_DB
                    else ""
                )
                sections.append((
                    "即時偵測（每次刷新的 block 內 peak）",
                    {
                        "emphasis_db（齒音相對電平）": "—（旁通／未播放）" if idle else f"{emphasis:+.1f} dB",
                        "齒音側鏈絕對電平": "—" if idle else f"{sc_level:+.1f} dB{gate}",
                        "目前衰減量": f"{engine.get_deesser_reduction_db('vocal'):.2f} dB",
                        "輸出電平": f"{engine.get_deesser_output_level_db('vocal'):+.1f} dBFS",
                    },
                ))
            except Exception as exc:
                sections.append(("即時偵測", {"（讀取失敗）": repr(exc)}))

        # ── 目前 amount 的推導值（公式見 _deess_target_reduction_db）──
        threshold_db = -10.0 - 12.0 * amount
        slope = 0.32 + 0.30 * amount
        sections.append((
            f"amount = {amount:.2f} 推導值",
            {
                "threshold_db": f"{threshold_db:+.1f} dB   (= -10 - 12·amount)",
                "slope": f"{slope:.3f}   (= 0.32 + 0.30·amount)",
            },
        ))

        # ── 這個 amount 下的映射參考：emphasis → 目標衰減 ──
        ref: dict[str, str] = {}
        for label, emph in (("大聲母音", -35.0), ("一般 s", -13.0), ("偏刺耳 s", -8.0), ("很刺耳 sss", -3.0)):
            reduction = effects._deess_target_reduction_db(emph, 0.0, amount)
            ref[f"{label}  (emphasis {emph:+.0f})"] = f"→ 衰減 {reduction:.1f} dB"
        sections.append(("映射參考（目前 amount）", ref))

        # ── 現行係數（改這裡調聽感，全部在 ui/effects.py）──
        sections.append((
            "偵測係數  ui/effects.py",
            {
                "_DEESS_SC_BAND_HZ": f"{effects._DEESS_SC_BAND_HZ} Hz",
                "_DEESS_SPLIT_CROSSOVER_HZ": f"{effects._DEESS_SPLIT_CROSSOVER_HZ:.0f} Hz",
                "_DEESS_MAX_REDUCTION_DB": f"{effects._DEESS_MAX_REDUCTION_DB:.1f} dB",
                "_DEESS_SC_ABS_FLOOR_DB": f"{effects._DEESS_SC_ABS_FLOOR_DB:.1f} dB",
            },
        ))
        sections.append((
            "時間常數  ui/effects.py",
            {
                "_DEESS_ATTACK_MS": f"{effects._DEESS_ATTACK_MS} ms",
                "_DEESS_RELEASE_MS": f"{effects._DEESS_RELEASE_MS} ms",
                "_DEESS_ENV_MS": f"{effects._DEESS_ENV_MS} ms",
                "_DEESS_OVERSAMPLE": f"{effects._DEESS_OVERSAMPLE}x",
            },
        ))

        return sections

    # ── 結束程式：自動保存進度後關閉 ─────────────────────

    def _on_exit_requested(self) -> None:
        if widgets.confirm_dialog(self, "即將關閉程式", confirm_text="確認", cancel_text="取消", icon="🚪"):
            self.close()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._onboarding.shutdown()  # 導覽中途關 App：不記成完成
        self._practice.shutdown()    # 實戰教學也一樣（不記成做過了）
        self._hints.shutdown()
        mix_page = self._pages.get("mix")
        if mix_page is not None and hasattr(mix_page, "shutdown"):
            mix_page.shutdown()  # 確保播放引擎的 sounddevice stream 乾淨關閉，不留殘留（也會關掉 VST 原廠介面）
        vst_page = self._pages.get("vst")
        if vst_page is not None:
            vst_page.shutdown()  # 掃描中的話停掉（子行程一起結束）
        self._pages["settings"].shutdown()  # AI「測試連線」還在跑的話取消
        if self._developer_window is not None:
            # 跟著主視窗一起關，但先斷開 closed 訊號——不要把 developer_mode
            # 存回 False，這樣下次啟動才能自動還原開發者視窗。
            self._developer_window.closed.disconnect(self._on_developer_window_closed)
            self._developer_window.close()
            self._developer_window = None
        self._save_progress()
        event.accept()

    def _save_progress(self) -> None:
        """
        目前還沒有真正的混音專案資料可存，先保存「上次所在頁面」，
        之後接上真正的專案模型後，這裡會一併存目前混音中的專案狀態。
        """
        self._settings.setValue("last_page", self._current_page_key)
        self._settings.sync()

    # ── 設定頁「套用」→ 真的切換視窗顯示模式 ─────────────

    def _apply_display_settings(self, mode_key: str, resolution: str) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()  # 扣掉工作列的可用範圍

        self.hide()
        if mode_key == "borderless":
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            self.show()
            self.showNormal()
            # 等無邊框樣式真正生效後再設定尺寸，避免舊的視窗邊框寬度被算進去。
            self.setGeometry(screen.geometry())
        else:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
            if mode_key == "fullscreen":
                self.show()
                self.showFullScreen()
            else:  # windowed
                width, height = self._parse_resolution(resolution)
                self.show()
                self.showNormal()
                self.resize(width, height)
                self._move_within_screen(avail)

        # 主視窗 hide()/show() 過後，子工具視窗可能跟著被藏起來，補開回來。
        if self._developer_window is not None:
            self._developer_window.show()
            self._developer_window.raise_()

    def _move_within_screen(self, avail) -> None:
        """置中顯示，但夾在可用桌面範圍內，避免標題列跑到螢幕外面拖不到、關不掉。"""
        frame = self.frameGeometry()
        x = avail.x() + max(0, (avail.width() - frame.width()) // 2)
        y = avail.y() + max(0, (avail.height() - frame.height()) // 2)
        x = min(x, avail.right() - frame.width() + 1)
        y = min(y, avail.bottom() - frame.height() + 1)
        x = max(x, avail.x())
        y = max(y, avail.y())
        self.move(x, y)

    @staticmethod
    def _parse_resolution(resolution: str) -> tuple[int, int]:
        try:
            w_str, h_str = resolution.lower().split("x")
            return int(w_str.strip()), int(h_str.strip())
        except (ValueError, AttributeError):
            return 1920, 1080
