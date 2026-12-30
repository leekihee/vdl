"""vdl GUI 메인 창.

화면은 상태를 그리기만 하고, 실제 작업은 전부 브리지 너머 asyncio 루프에서 돈다.
UI 스레드가 하는 일은 (1) 이벤트 큐를 주기적으로 비우고 (2) 화면을 다시 그리는 것뿐이다.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from ..errors import ConfigError
from .bridge import AsyncBridge, EventKind, TaskHandle, UiEvent
from .jobs import JobState, JobStore, new_job
from .runner import ASK_QUALITY, ChoiceBroker, run_job
from .settings_dialog import Settings, SettingsDialog

_PUMP_INTERVAL_MS = 120

# 화면에 보여줄 이름 -> 내부 값
_QUALITY_CHOICES = (
    ("고를게요 (탐지 후 선택)", ASK_QUALITY),
    ("최고 화질", "best"),
    ("최저 화질", "worst"),
    ("1080p", "1080p"),
    ("720p", "720p"),
    ("480p", "480p"),
    ("360p", "360p"),
)

_TREE_COLUMNS = (
    ("state", "상태", 110, "w"),
    ("name", "이름", 430, "w"),
    ("progress", "진행률", 70, "e"),
    ("detail", "상세", 210, "w"),
)


class VdlApp:
    """작업 큐를 가진 다운로드 창."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.store = JobStore()
        self.bridge = AsyncBridge()
        self.broker = ChoiceBroker()
        self.settings = Settings.default()
        self.handles: dict[str, TaskHandle] = {}
        self.auto_run = True

        self._build_window()
        self.bridge.start()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(_PUMP_INTERVAL_MS, self._pump)

    # ------------------------------------------------------------------
    # 화면 만들기
    # ------------------------------------------------------------------

    def _build_window(self) -> None:
        self.root.title("vdl — 스트리밍 동영상 다운로더")
        self.root.geometry("980x660")
        self.root.minsize(820, 540)

        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")

        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)
        outer.rowconfigure(1, weight=3)
        outer.rowconfigure(3, weight=2)
        outer.columnconfigure(0, weight=1)

        self._build_toolbar(outer)
        self._build_tree(outer)
        self._build_progress(outer)
        self._build_detail(outer)
        self._build_buttons(outer)

    def _build_toolbar(self, parent: ttk.Frame) -> None:
        bar = ttk.LabelFrame(parent, text="새 다운로드", padding=8)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        bar.columnconfigure(1, weight=1)

        ttk.Label(bar, text="주소").grid(row=0, column=0, padx=(0, 6))

        self.url_var = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.url_var)
        entry.grid(row=0, column=1, sticky="ew")
        entry.bind("<Return>", lambda _: self._add_job())
        entry.focus_set()

        ttk.Label(bar, text="화질").grid(row=0, column=2, padx=(10, 6))
        self.quality_var = tk.StringVar(value=_QUALITY_CHOICES[1][0])
        ttk.Combobox(
            bar,
            textvariable=self.quality_var,
            values=[label for label, _ in _QUALITY_CHOICES],
            state="readonly",
            width=20,
        ).grid(row=0, column=3)

        ttk.Button(bar, text="추가", command=self._add_job, width=10).grid(
            row=0, column=4, padx=(10, 0)
        )

    def _build_tree(self, parent: ttk.Frame) -> None:
        holder = ttk.Frame(parent)
        holder.grid(row=1, column=0, sticky="nsew")
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            holder,
            columns=[c[0] for c in _TREE_COLUMNS],
            show="headings",
            selectmode="browse",
        )
        for key, title, width, anchor in _TREE_COLUMNS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=anchor, stretch=(key == "name"))

        self.tree.tag_configure("done", foreground="#1a7f37")
        self.tree.tag_configure("failed", foreground="#c62828")
        self.tree.tag_configure("cancelled", foreground="#888888")
        self.tree.tag_configure("choosing", foreground="#b26a00")

        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")

        self.tree.bind("<<TreeviewSelect>>", lambda _: self._refresh_detail())

    def _build_progress(self, parent: ttk.Frame) -> None:
        box = ttk.Frame(parent)
        box.grid(row=2, column=0, sticky="ew", pady=(8, 8))
        box.columnconfigure(0, weight=1)

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(
            box, variable=self.progress_var, maximum=100.0
        )
        self.progress_bar.grid(row=0, column=0, sticky="ew")

        self.status_var = tk.StringVar(value="주소를 넣고 추가를 누르세요.")
        ttk.Label(box, textvariable=self.status_var).grid(
            row=1, column=0, sticky="w", pady=(4, 0)
        )

    def _build_detail(self, parent: ttk.Frame) -> None:
        notebook = ttk.Notebook(parent)
        notebook.grid(row=3, column=0, sticky="nsew")

        # --- 화질 선택 탭 ---
        chooser = ttk.Frame(notebook, padding=8)
        chooser.rowconfigure(0, weight=1)
        chooser.columnconfigure(0, weight=1)

        self.variant_tree = ttk.Treeview(
            chooser,
            columns=("no", "res", "rate", "fps", "codec"),
            show="headings",
            selectmode="browse",
            height=5,
        )
        for key, title, width, anchor in (
            ("no", "#", 40, "e"),
            ("res", "해상도", 90, "e"),
            ("rate", "비트레이트", 100, "e"),
            ("fps", "FPS", 60, "e"),
            ("codec", "코덱", 320, "w"),
        ):
            self.variant_tree.heading(key, text=title)
            self.variant_tree.column(key, width=width, anchor=anchor)
        self.variant_tree.grid(row=0, column=0, sticky="nsew")
        self.variant_tree.bind("<Double-1>", lambda _: self._confirm_choice())

        self.choose_button = ttk.Button(
            chooser, text="이 화질로 받기", command=self._confirm_choice, state="disabled"
        )
        self.choose_button.grid(row=1, column=0, sticky="e", pady=(8, 0))

        notebook.add(chooser, text="화질 선택")

        # --- 로그 탭 ---
        log_frame = ttk.Frame(notebook, padding=8)
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        self.log_text = tk.Text(log_frame, wrap="none", height=8, state="disabled")
        log_scroll = ttk.Scrollbar(
            log_frame, orient="vertical", command=self.log_text.yview
        )
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")

        notebook.add(log_frame, text="로그")

    def _build_buttons(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.grid(row=4, column=0, sticky="ew", pady=(10, 0))

        self.run_button = ttk.Button(bar, text="일시정지", command=self._toggle_run, width=11)
        self.run_button.pack(side="left")

        for text, command in (
            ("취소", self._cancel_selected),
            ("재시도", self._retry_selected),
            ("목록에서 제거", self._remove_selected),
            ("완료 정리", self._clear_finished),
        ):
            ttk.Button(bar, text=text, command=command, width=13).pack(
                side="left", padx=(6, 0)
            )

        ttk.Button(bar, text="설정", command=self._open_settings, width=10).pack(
            side="right"
        )
        ttk.Button(bar, text="폴더 열기", command=self._open_folder, width=11).pack(
            side="right", padx=(0, 6)
        )

    # ------------------------------------------------------------------
    # 작업 추가 / 제어
    # ------------------------------------------------------------------

    def _selected_quality(self) -> str:
        label = self.quality_var.get()
        for text, value in _QUALITY_CHOICES:
            if text == label:
                return value
        return "best"

    def _add_job(self) -> None:
        raw = self.url_var.get().strip()
        if not raw:
            return
        if not raw.lower().startswith(("http://", "https://")):
            messagebox.showwarning(
                "주소 확인", "http:// 또는 https:// 로 시작하는 주소를 넣어주세요."
            )
            return

        job = self.store.add(new_job(raw, quality=self._selected_quality()))
        self.url_var.set("")
        self._refresh_tree()
        self.tree.selection_set(job.id)
        self._maybe_start_next()

    def _toggle_run(self) -> None:
        self.auto_run = not self.auto_run
        self.run_button.configure(text="일시정지" if self.auto_run else "시작")
        if self.auto_run:
            self._maybe_start_next()
        else:
            self.status_var.set("일시정지했습니다. 진행 중인 작업은 끝까지 갑니다.")

    def _selected_job_id(self) -> str | None:
        selection = self.tree.selection()
        return selection[0] if selection else None

    def _cancel_selected(self) -> None:
        job_id = self._selected_job_id()
        if job_id is None:
            return
        job = self.store.get(job_id)
        if job is None or not job.can_cancel:
            return

        handle = self.handles.get(job_id)
        if handle is not None:
            self.broker.abandon(job_id)
            handle.cancel()
        self.store.update(job_id, state=JobState.CANCELLED, detail="사용자가 취소")
        self.handles.pop(job_id, None)
        self._refresh_tree()
        self._maybe_start_next()

    def _retry_selected(self) -> None:
        job_id = self._selected_job_id()
        if job_id is None:
            return
        job = self.store.get(job_id)
        if job is None or not job.can_retry:
            return
        self.store.update(
            job_id,
            state=JobState.QUEUED,
            progress=0.0,
            detail="다시 대기",
            message="",
        )
        self.store.append_log(job_id, "다시 시도합니다. 받아둔 조각은 건너뜁니다.")
        self._refresh_tree()
        self._maybe_start_next()

    def _remove_selected(self) -> None:
        job_id = self._selected_job_id()
        if job_id is None:
            return
        job = self.store.get(job_id)
        if job is not None and job.state.is_active:
            messagebox.showinfo("진행 중", "먼저 취소한 뒤에 제거해 주세요.")
            return
        self.store.remove(job_id)
        self._refresh_tree()

    def _clear_finished(self) -> None:
        removed = self.store.clear_finished()
        self._refresh_tree()
        self.status_var.set(f"끝난 작업 {removed}개를 목록에서 치웠습니다.")

    def _confirm_choice(self) -> None:
        job_id = self._selected_job_id()
        if job_id is None:
            return
        job = self.store.get(job_id)
        if job is None or job.state is not JobState.CHOOSING:
            return

        selection = self.variant_tree.selection()
        if not selection:
            messagebox.showinfo("화질 선택", "받을 화질을 목록에서 고르세요.")
            return

        index = int(self.variant_tree.set(selection[0], "no"))
        if self.broker.resolve(job_id, index):
            self.store.update(job_id, chosen_index=index, detail=f"{index}번 화질 선택")
            self.choose_button.configure(state="disabled")
            self._refresh_tree()

    def _open_folder(self) -> None:
        target = self.settings.output_dir
        job_id = self._selected_job_id()
        if job_id:
            job = self.store.get(job_id)
            if job and job.output_path:
                target = job.output_path.parent

        target.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(target)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.run(["open", str(target)], check=False)
            else:
                subprocess.run(["xdg-open", str(target)], check=False)
        except OSError as exc:
            messagebox.showerror("폴더 열기", f"열지 못했습니다.\n{exc}")

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.root, self.settings)
        self.root.wait_window(dialog)
        if dialog.result is not None:
            self.settings = dialog.result
            self.status_var.set(f"설정을 저장했습니다. 저장 폴더: {self.settings.output_dir}")

    # ------------------------------------------------------------------
    # 큐 진행
    # ------------------------------------------------------------------

    def _maybe_start_next(self) -> None:
        """대기 중인 작업을 하나씩 순서대로 실행한다."""
        if not self.auto_run or self.store.has_active():
            return
        job = self.store.next_runnable()
        if job is None:
            return

        try:
            config = self.settings.to_config()
        except ConfigError as exc:
            messagebox.showerror("설정 오류", str(exc))
            self.auto_run = False
            self.run_button.configure(text="시작")
            return

        self.store.update(job.id, state=JobState.DETECTING, detail="소스 탐지 중")
        self.handles[job.id] = self.bridge.submit(
            run_job(job, config=config, bridge=self.bridge, broker=self.broker)
        )
        self._refresh_tree()

    # ------------------------------------------------------------------
    # 이벤트 처리
    # ------------------------------------------------------------------

    def _pump(self) -> None:
        """브리지 큐를 비우고 화면을 갱신한다."""
        events = self.bridge.drain()
        if events:
            for event in events:
                self._apply(event)
            self._refresh_tree()
            self._refresh_detail()
            self._maybe_start_next()
        self.root.after(_PUMP_INTERVAL_MS, self._pump)

    def _apply(self, event: UiEvent) -> None:
        job = self.store.get(event.job_id)
        if job is None:
            return
        payload = event.payload

        if event.kind is EventKind.LOG:
            self.store.append_log(event.job_id, payload.get("line", ""))
            return

        if event.kind is EventKind.STATE:
            changes: dict[str, object] = {}
            if "state" in payload:
                changes["state"] = payload["state"]
            if "title" in payload:
                changes["title"] = payload["title"]
            if "message" in payload:
                changes["detail"] = payload["message"]
            if changes:
                self.store.update(event.job_id, **changes)
            return

        if event.kind is EventKind.PROGRESS:
            self.store.update(
                event.job_id,
                state=payload.get("state", job.state),
                progress=float(payload.get("progress", job.progress)),
                detail=payload.get("detail", job.detail),
            )
            return

        if event.kind is EventKind.VARIANTS:
            self.store.update(event.job_id, rows=payload.get("rows", ()))
            return

        if event.kind is EventKind.FINISHED:
            path = Path(payload["path"])
            size_mb = payload.get("size", 0) / (1024 * 1024)
            self.store.update(
                event.job_id,
                state=JobState.DONE,
                progress=1.0,
                output_path=path,
                detail=f"{size_mb:,.1f} MB",
            )
            self.store.append_log(event.job_id, f"저장 완료: {path}")
            self.handles.pop(event.job_id, None)
            self.status_var.set(f"완료: {path.name}")
            return

        if event.kind is EventKind.FAILED:
            message = payload.get("message", "알 수 없는 오류")
            self.store.update(
                event.job_id,
                state=JobState.FAILED,
                detail=message.splitlines()[0][:80],
                message=message,
            )
            self.store.append_log(event.job_id, f"실패: {message}")
            self.handles.pop(event.job_id, None)

    # ------------------------------------------------------------------
    # 화면 갱신
    # ------------------------------------------------------------------

    def _refresh_tree(self) -> None:
        selected = self._selected_job_id()
        existing = set(self.tree.get_children())
        wanted = []

        for job in self.store.all():
            wanted.append(job.id)
            values = (job.state.label, job.display_name, job.progress_text, job.detail)
            tag = job.state.value if job.state.value in {
                "done", "failed", "cancelled", "choosing"
            } else ""

            if job.id in existing:
                self.tree.item(job.id, values=values, tags=(tag,))
            else:
                self.tree.insert("", "end", iid=job.id, values=values, tags=(tag,))

        for stale in existing - set(wanted):
            self.tree.delete(stale)

        if selected and selected in wanted:
            self.tree.selection_set(selected)

        self._refresh_status()

    def _refresh_status(self) -> None:
        """진행률 막대와 상태줄을 지금 상황에 맞춘다."""
        jobs = self.store.all()

        active = next((j for j in jobs if j.state.is_active), None)
        if active is not None:
            self.progress_var.set(active.progress * 100)
            self.status_var.set(f"{active.display_name} — {active.detail}")
            return

        self.progress_var.set(0.0)

        # 사용자를 기다리는 작업이 있으면 그것을 알려준다
        choosing = [j for j in jobs if j.state is JobState.CHOOSING]
        if choosing:
            names = ", ".join(j.display_name[:30] for j in choosing[:2])
            self.status_var.set(
                f"화질을 고르고 '이 화질로 받기'를 누르세요 — {names}"
            )
            return

        queued = sum(1 for j in jobs if j.state is JobState.QUEUED)
        if queued:
            state = "대기 중" if self.auto_run else "일시정지됨"
            self.status_var.set(f"{state} — 남은 작업 {queued}개")
            return

        if jobs:
            done = sum(1 for j in jobs if j.state is JobState.DONE)
            failed = sum(1 for j in jobs if j.state is JobState.FAILED)
            summary = f"완료 {done}개"
            if failed:
                summary += f", 실패 {failed}개"
            self.status_var.set(f"할 일이 없습니다 — {summary}")
            return

        self.status_var.set("주소를 넣고 추가를 누르세요.")

    def _refresh_detail(self) -> None:
        job_id = self._selected_job_id()
        job = self.store.get(job_id) if job_id else None

        # 화질 목록
        self.variant_tree.delete(*self.variant_tree.get_children())
        if job is not None:
            for row in job.rows:
                self.variant_tree.insert(
                    "",
                    "end",
                    values=(row.index, row.resolution, row.bitrate, row.fps, row.codecs),
                )
        needs_choice = job is not None and job.state is JobState.CHOOSING
        self.choose_button.configure(state="normal" if needs_choice else "disabled")

        # 로그
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        if job is not None:
            self.log_text.insert("1.0", "\n".join(job.log))
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------
    # 종료
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if self.store.has_active():
            if not messagebox.askokcancel(
                "종료", "진행 중인 작업이 있습니다. 정말 종료할까요?\n"
                "받아둔 조각은 남으므로 다음에 이어받을 수 있습니다."
            ):
                return

        for handle in self.handles.values():
            handle.cancel()
        self.bridge.stop()
        self.root.destroy()


def main() -> int:
    """GUI 진입점."""
    root = tk.Tk()
    VdlApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
