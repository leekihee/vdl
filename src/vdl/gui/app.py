"""vdl GUI 메인 창의 제어.

화면은 상태를 그리기만 하고, 실제 작업은 전부 브리지 너머 asyncio 루프에서 돈다.
UI 스레드가 하는 일은 (1) 이벤트 큐를 주기적으로 비우고 (2) 화면을 다시 그리는 것뿐이다.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, simpledialog

from ..detect.browser_session import login
from ..errors import ConfigError
from . import layout
from .bridge import AsyncBridge, EventKind, TaskHandle, UiEvent
from .jobs import ASK_QUALITY, Job, JobState, JobStore, extract_urls, new_job
from .runner import Choice, ChoiceBroker, ChoiceKind, StopSwitch, Workspace, run_job
from .settings import Settings, load_state, save_state
from .settings_dialog import SettingsDialog

_PUMP_INTERVAL_MS = 120
_NAME_LIMIT = 30

# 화면에 보여줄 이름 -> 내부 값
_QUALITIES = {
    "최고 화질": "best",
    "고를게요 (탐지 후 선택)": ASK_QUALITY,
    "1080p": "1080p",
    "720p": "720p",
    "480p": "480p",
    "360p": "360p",
    "최저 화질": "worst",
}
_FORMATS = {"영상": None, "소리 m4a": ".m4a", "소리 mp3": ".mp3"}


@dataclass(frozen=True, slots=True)
class _Run:
    """작업의 실행 한 번. 재시도하면 새 실행이 된다."""

    id: str
    handle: TaskHandle


class VdlApp:
    """작업 큐를 가진 다운로드 창."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.store = JobStore()
        self.tools = Workspace(AsyncBridge(), ChoiceBroker(), StopSwitch())
        self.runs: dict[str, _Run] = {}  # 작업 id -> 지금 실행
        self.auto_run = True
        self._run_numbers = itertools.count(1)
        self._login: TaskHandle | None = None
        self._shown_choices: object = None
        self._shown_log: object = None

        self.ui = layout.build(
            root, self._commands(), tuple(_QUALITIES), tuple(_FORMATS)
        )
        self.settings = self._restore()
        self.tools.bridge.start()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh()
        self._pump_id = self.root.after(_PUMP_INTERVAL_MS, self._pump)

    def _commands(self) -> layout.Commands:
        return {
            "add": self._add_from_entry,
            "add_many": self._add_many,
            "select": self._refresh_detail,
            "change_source": self._change_source,
            "choose": self._confirm_choice,
            "toggle_run": self._toggle_run,
            "stop_recording": self._stop_recording,
            "cancel": self._cancel_selected,
            "retry": self._retry_selected,
            "remove": self._remove_selected,
            "clear": self._clear_finished,
            "settings": self._open_settings,
            "open_folder": self._open_folder,
            "login": self._start_login,
        }

    # ------------------------------------------------------------------
    # 저장과 복원
    # ------------------------------------------------------------------

    def _restore(self) -> Settings:
        """지난 설정과 남은 작업을 되살린다. 대기 작업은 자동으로 시작하지 않는다."""
        try:
            settings, jobs = load_state()
        except ConfigError as exc:
            messagebox.showwarning(
                "설정 불러오기", f"{exc}\n\n기본 설정으로 시작합니다.", parent=self.root
            )
            return Settings.default()
        for job in jobs:
            self.store.add(job)
        if self.store.next_runnable() is not None:
            self._set_auto_run(False)
        return settings

    def _save(self) -> None:
        try:
            save_state(self.settings, self.store.all())
        except OSError as exc:
            self.ui.status.set(f"설정을 저장하지 못했습니다: {exc}")

    # ------------------------------------------------------------------
    # 작업 추가 / 제어
    # ------------------------------------------------------------------

    def _add_from_entry(self) -> None:
        text = self.ui.url.get()
        if not text.strip():
            return
        if self._add_urls(text):
            self.ui.url.set("")

    def _add_many(self) -> None:
        dialog = layout.UrlListDialog(self.root)
        self.root.wait_window(dialog)
        if dialog.text.strip():
            self._add_urls(dialog.text)

    def _add_urls(self, text: str) -> int:
        """글에서 주소를 뽑아 대기 목록에 넣는다. 넣은 개수를 돌려준다."""
        urls = extract_urls(text)
        if not urls:
            messagebox.showwarning(
                "주소 확인",
                "http:// 또는 https:// 로 시작하는 주소를 넣어주세요.",
                parent=self.root,
            )
            return 0

        quality = _QUALITIES[self.ui.quality.get()]
        audio_format = _FORMATS[self.ui.fmt.get()]
        added: list[Job] = []
        for url in urls:
            # 같은 것을 동시에 받으면 임시 폴더를 서로 덮어쓴다
            if not self.store.has_pending(url, audio_format):
                added.append(
                    self.store.add(new_job(url, quality, audio_format=audio_format))
                )
        if not added:
            messagebox.showinfo(
                "이미 있는 주소", "이미 대기 중이거나 받고 있는 주소입니다.", parent=self.root
            )
            return 0
        self._refresh()
        self.ui.tree.selection_set(added[-1].id)
        self._save()
        self._start_waiting()
        return len(added)

    def _set_auto_run(self, enabled: bool) -> None:
        self.auto_run = enabled
        self.ui.run.configure(text="일시정지" if enabled else "시작")

    def _toggle_run(self) -> None:
        self._set_auto_run(not self.auto_run)
        self._start_waiting()
        self._refresh()

    def _selected(self) -> Job | None:
        selection = self.ui.tree.selection()
        return self.store.get(selection[0]) if selection else None

    def _end_run(self, job_id: str) -> None:
        """실행을 끊는다. 이후 도착하는 그 실행의 소식은 버려진다."""
        run = self.runs.pop(job_id, None)
        if run is not None:
            run.handle.cancel()

    def _cancel_selected(self) -> None:
        job = self._selected()
        if job is None or not job.can_cancel:
            return
        self._end_run(job.id)
        self.store.update(job.id, state=JobState.CANCELLED, detail="사용자가 취소")
        self._after_change()

    def _stop_recording(self) -> None:
        job = self._selected()
        if job is None or job.state is not JobState.RECORDING:
            return
        run = self.runs.get(job.id)
        if run is not None and self.tools.stops.press(run.id):
            self.store.update(job.id, detail="녹화를 멈추고 저장하는 중")
            self._refresh()

    def _retry_selected(self) -> None:
        job = self._selected()
        if job is None or not job.can_retry:
            return
        if self.store.has_pending(job.url, job.audio_format):
            messagebox.showinfo(
                "이미 있는 주소", "같은 주소를 이미 받고 있습니다.", parent=self.root
            )
            return
        self.store.update(
            job.id, state=JobState.QUEUED, progress=0.0, detail="다시 대기", message=""
        )
        self.store.append_log(job.id, "다시 시도합니다. 받아둔 조각은 건너뜁니다.")
        self._after_change()

    def _remove_selected(self) -> None:
        job = self._selected()
        if job is None:
            return
        if job.state.is_active:
            messagebox.showinfo(
                "진행 중", "먼저 취소한 뒤에 제거해 주세요.", parent=self.root
            )
            return
        self._end_run(job.id)  # 화질 선택을 기다리던 실행도 함께 끝낸다
        self.store.remove(job.id)
        self._after_change()

    def _clear_finished(self) -> None:
        removed = self.store.clear_finished()
        self._after_change()
        self.ui.status.set(f"끝난 작업 {removed}개를 목록에서 치웠습니다.")

    def _after_change(self) -> None:
        self._save()
        self._start_waiting()
        self._refresh()

    # ------------------------------------------------------------------
    # 소스와 화질 선택
    # ------------------------------------------------------------------

    def _answer(self, job: Job, choice: Choice) -> bool:
        run = self.runs.get(job.id)
        return run is not None and self.tools.broker.resolve(run.id, choice)

    def _change_source(self) -> None:
        job = self._selected()
        if job is None or job.state is not JobState.CHOOSING:
            return
        index = self.ui.source.current() + 1
        if index != job.source_index and self._answer(
            job, Choice(ChoiceKind.SOURCE, index)
        ):
            self.store.update(job.id, source_index=index, rows=(), detail="소스 확인 중")
            self._refresh()

    def _confirm_choice(self) -> None:
        job = self._selected()
        if job is None or job.state is not JobState.CHOOSING:
            return
        selection = self.ui.variants.selection()
        if not selection:
            messagebox.showinfo(
                "화질 선택", "받을 화질을 목록에서 고르세요.", parent=self.root
            )
            return
        index = int(self.ui.variants.set(selection[0], "no"))
        if self._answer(job, Choice(ChoiceKind.VARIANT, index)):
            self.store.update(job.id, chosen_index=index, detail=f"{index}번 화질 선택")
            self._refresh()

    # ------------------------------------------------------------------
    # 폴더 / 설정 / 로그인
    # ------------------------------------------------------------------

    def _open_folder(self) -> None:
        job = self._selected()
        target = (
            job.output_path.parent
            if job is not None and job.output_path
            else self.settings.output_dir
        )
        try:
            target.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(target)  # noqa: S606
            else:
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.run([opener, str(target)], check=False)
        except OSError as exc:
            messagebox.showerror("폴더 열기", f"열지 못했습니다.\n{exc}", parent=self.root)

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.root, self.settings)
        self.root.wait_window(dialog)
        if dialog.result is not None:
            self.settings = dialog.result
            self._after_change()

    def _start_login(self) -> None:
        if self._login is not None:
            return
        url = simpledialog.askstring(
            "로그인",
            "로그인할 사이트 주소를 넣으세요.\n"
            "열리는 창에서 직접 로그인한 뒤 그 창을 닫으면 저장됩니다.",
            parent=self.root,
            initialvalue=self.ui.url.get().strip(),
        )
        urls = extract_urls(url or "")
        if not urls:
            return
        try:
            config = self.settings.to_config()
        except ConfigError as exc:
            messagebox.showerror("설정 오류", str(exc), parent=self.root)
            return
        self._login = self.tools.bridge.submit(login(urls[0], config))
        self.ui.status.set("로그인 창을 기다리는 중입니다. 로그인한 뒤 창을 닫으세요.")

    def _check_login(self) -> None:
        if self._login is None or not self._login.done:
            return
        error = self._login.exception()
        self._login = None
        if error is not None:
            messagebox.showerror("로그인", str(error), parent=self.root)
            return
        self.settings = self.settings.with_login()
        self._save()
        self.ui.status.set("로그인 세션을 저장했습니다. 이제부터 이 세션으로 받습니다.")

    # ------------------------------------------------------------------
    # 큐 진행
    # ------------------------------------------------------------------

    def _start_waiting(self) -> None:
        """빈자리가 있는 만큼 대기 작업을 시작한다."""
        while self.auto_run and self.store.active_count() < self.settings.parallel:
            job = self.store.next_runnable()
            if job is None:
                return
            try:
                config = self.settings.to_config()
                request = self.settings.to_request(job)
            except ConfigError as exc:
                self._set_auto_run(False)
                messagebox.showerror("설정 오류", str(exc), parent=self.root)
                return
            run_id = f"{job.id}#{next(self._run_numbers)}"
            handle = self.tools.bridge.submit(
                run_job(run_id, request, job.asks_quality, config, self.tools)
            )
            self.runs[job.id] = _Run(run_id, handle)
            self.store.update(job.id, state=JobState.DETECTING, detail="소스 탐지 중")
            self._refresh_tree()

    def _pump(self) -> None:
        """브리지 큐를 비우고 화면을 갱신한다."""
        events = self.tools.bridge.drain()
        finished = [self._apply(event) for event in events]
        if any(finished):
            self._save()
        if events:
            self._start_waiting()
            self._refresh()
        self._check_login()
        self._pump_id = self.root.after(_PUMP_INTERVAL_MS, self._pump)

    def _apply(self, event: UiEvent) -> bool:
        """소식 하나를 상태에 반영한다. 작업이 끝났으면 True."""
        job_id = event.job_id.partition("#")[0]
        run = self.runs.get(job_id)
        if run is None or run.id != event.job_id or job_id not in self.store:
            return False  # 이미 취소되었거나 이전 실행이 보낸 소식
        payload = event.payload

        if event.kind is EventKind.LOG:
            self.store.append_log(job_id, payload["line"])
        elif event.kind is EventKind.SOURCES:
            title = payload["title"]
            self.store.update(
                job_id,
                sources=payload["labels"],
                source_index=1,
                **({"title": title} if title else {}),
            )
        elif event.kind is EventKind.VARIANTS:
            self.store.update(job_id, rows=payload["rows"])
        elif event.kind is EventKind.FINISHED:
            self._finish(job_id, Path(payload["path"]), payload["size"])
            return True
        elif event.kind is EventKind.FAILED:
            self._fail(job_id, payload["message"])
            return True
        else:  # STATE, PROGRESS
            names = {"message": "detail"}
            self.store.update(
                job_id, **{names.get(key, key): value for key, value in payload.items()}
            )
        return False

    def _finish(self, job_id: str, path: Path, size: int) -> None:
        self.store.update(
            job_id,
            state=JobState.DONE,
            progress=1.0,
            output_path=path,
            detail=f"{size / (1024 * 1024):,.1f} MB",
        )
        self.store.append_log(job_id, f"저장 완료: {path}")
        self.runs.pop(job_id, None)

    def _fail(self, job_id: str, message: str) -> None:
        self.store.update(
            job_id,
            state=JobState.FAILED,
            detail=message.splitlines()[0][:80],
            message=message,
        )
        self.store.append_log(job_id, f"실패: {message}")
        self.runs.pop(job_id, None)

    # ------------------------------------------------------------------
    # 화면 갱신
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        self._refresh_tree()
        self._refresh_status()
        self._refresh_detail()

    def _refresh_tree(self) -> None:
        tree = self.ui.tree
        existing = set(tree.get_children())
        jobs = self.store.all()
        for stale in existing - {job.id for job in jobs}:
            tree.delete(stale)
        for job in jobs:
            state = job.state.value
            row = {
                "values": (
                    job.state.label, job.display_name, job.progress_text, job.detail
                ),
                "tags": (state,) if state in layout.COLORED_STATES else (),
            }
            if job.id in existing:
                tree.item(job.id, **row)
            else:
                tree.insert("", "end", iid=job.id, **row)

    def _refresh_status(self) -> None:
        """진행률 막대와 상태줄을 지금 상황에 맞춘다."""
        jobs = self.store.all()
        active = [job for job in jobs if job.state.is_active]
        mean = sum(job.progress for job in active) / len(active) if active else 0.0
        self.ui.progress.set(mean * 100)
        self.ui.status.set(self._status_text(jobs, active))

    def _status_text(self, jobs: tuple[Job, ...], active: list[Job]) -> str:
        choosing = [job for job in jobs if job.state is JobState.CHOOSING]
        if len(active) == 1:
            return f"{active[0].display_name} — {active[0].detail}"
        if active:
            return f"{len(active)}개를 동시에 받는 중 — 자세한 내용은 목록을 보세요."
        if choosing:
            names = ", ".join(j.display_name[:_NAME_LIMIT] for j in choosing[:2])
            return f"화질을 고르고 '이 화질로 받기'를 누르세요 — {names}"

        queued = sum(1 for job in jobs if job.state is JobState.QUEUED)
        if queued:
            state = "대기 중" if self.auto_run else "멈춰 있습니다. '시작'을 누르세요"
            return f"{state} — 남은 작업 {queued}개"
        if not jobs:
            return "주소를 넣고 추가를 누르세요."
        done = sum(1 for job in jobs if job.state is JobState.DONE)
        failed = sum(1 for job in jobs if job.state is JobState.FAILED)
        return f"할 일이 없습니다 — 완료 {done}개" + (f", 실패 {failed}개" if failed else "")

    def _refresh_detail(self) -> None:
        job = self._selected()
        self._show_choices(job)
        self._show_log(job)
        recording = job is not None and job.state is JobState.RECORDING
        self.ui.stop.configure(state="normal" if recording else "disabled")

    def _show_choices(self, job: Job | None) -> None:
        """소스와 화질 목록. 내용이 그대로면 건드리지 않아 선택이 유지된다."""
        choosing = job is not None and job.state is JobState.CHOOSING
        self.ui.choose.configure(state="normal" if choosing and job.rows else "disabled")
        many = choosing and len(job.sources) > 1
        self.ui.source.configure(state="readonly" if many else "disabled")

        content = (job.id, job.rows, job.sources, job.source_index) if job else None
        if content == self._shown_choices:
            return
        self._shown_choices = content
        table, source = self.ui.variants, self.ui.source
        table.delete(*table.get_children())
        source.configure(values=job.sources if job else ())
        source.set(job.sources[job.source_index - 1] if job and job.sources else "")
        for row in job.rows if job else ():
            table.insert(
                "",
                "end",
                values=(row.index, row.resolution, row.bitrate, row.fps, row.codecs),
            )

    def _show_log(self, job: Job | None) -> None:
        content = (job.id, job.log) if job else None
        if content == self._shown_log:
            return
        self._shown_log = content
        box = self.ui.log
        box.configure(state="normal")
        box.delete("1.0", "end")
        if job is not None:
            box.insert("1.0", "\n".join(job.log))
            box.see("end")
        box.configure(state="disabled")

    # ------------------------------------------------------------------
    # 종료
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if self.store.has_active() and not messagebox.askokcancel(
            "종료",
            "진행 중인 작업이 있습니다. 정말 종료할까요?\n"
            "받아둔 조각은 남으므로 다음에 이어받을 수 있습니다.\n"
            "녹화 중인 라이브는 '녹화 저장'을 먼저 눌러야 파일로 남습니다.",
            parent=self.root,
        ):
            return
        self.close()

    def close(self) -> None:
        """작업을 멈추고 창을 닫는다. 남은 작업은 다음 실행 때 되살아난다."""
        self._save()
        self.root.after_cancel(self._pump_id)
        for job_id in tuple(self.runs):
            self._end_run(job_id)
        if self._login is not None:
            self._login.cancel()
        self.tools.bridge.stop()
        self.root.destroy()


def main() -> int:
    """GUI 진입점."""
    root = tk.Tk()
    VdlApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
