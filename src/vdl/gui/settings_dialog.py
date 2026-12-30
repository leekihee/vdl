"""설정 대화상자."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..config import Config
from ..errors import ConfigError


@dataclass(frozen=True, slots=True)
class Settings:
    """GUI 가 들고 있는 설정. Config 로 변환해서 파이프라인에 넘긴다."""

    output_dir: Path
    concurrency: int = 8
    retries: int = 4
    timeout: float = 30.0
    browser_wait: float = 8.0
    headed: bool = False
    keep_temp: bool = False
    container: str = ".mp4"

    @classmethod
    def default(cls) -> "Settings":
        return cls(output_dir=Path.cwd() / "downloads")

    def to_config(self) -> Config:
        """검증까지 마친 Config 를 만든다."""
        return Config.create(
            output_dir=self.output_dir,
            concurrency=self.concurrency,
            retries=self.retries,
            timeout=self.timeout,
            browser_wait=self.browser_wait,
            headed=self.headed,
            keep_temp=self.keep_temp,
        )


class SettingsDialog(tk.Toplevel):
    """설정을 고치는 모달 창. 결과는 self.result 에 담긴다."""

    def __init__(self, parent: tk.Misc, settings: Settings) -> None:
        super().__init__(parent)
        self.title("설정")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.result: Settings | None = None
        self._settings = settings

        self._output = tk.StringVar(value=str(settings.output_dir))
        self._concurrency = tk.IntVar(value=settings.concurrency)
        self._retries = tk.IntVar(value=settings.retries)
        self._timeout = tk.DoubleVar(value=settings.timeout)
        self._wait = tk.DoubleVar(value=settings.browser_wait)
        self._headed = tk.BooleanVar(value=settings.headed)
        self._keep_temp = tk.BooleanVar(value=settings.keep_temp)
        self._container = tk.StringVar(value=settings.container)

        self._build()
        self.bind("<Return>", lambda _: self._save())
        self.bind("<Escape>", lambda _: self.destroy())

    def _build(self) -> None:
        frame = ttk.Frame(self, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(frame, text="저장 폴더").grid(row=row, column=0, sticky="w", pady=4)
        path_box = ttk.Frame(frame)
        path_box.grid(row=row, column=1, sticky="ew", pady=4)
        path_box.columnconfigure(0, weight=1)
        ttk.Entry(path_box, textvariable=self._output, width=42).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(path_box, text="찾아보기", command=self._browse, width=10).grid(
            row=0, column=1, padx=(6, 0)
        )

        row += 1
        self._spin(frame, row, "동시 다운로드 수", self._concurrency, 1, 64)
        row += 1
        self._spin(frame, row, "재시도 횟수", self._retries, 0, 20)
        row += 1
        self._spin(frame, row, "요청 제한시간(초)", self._timeout, 1, 600, decimal=True)
        row += 1
        self._spin(frame, row, "브라우저 대기(초)", self._wait, 0, 120, decimal=True)

        row += 1
        ttk.Label(frame, text="저장 형식").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Combobox(
            frame,
            textvariable=self._container,
            values=[".mp4", ".mkv"],
            state="readonly",
            width=10,
        ).grid(row=row, column=1, sticky="w", pady=4)

        row += 1
        ttk.Checkbutton(
            frame,
            text="브라우저 창을 띄워서 보여주기 (탐지가 안 될 때 확인용)",
            variable=self._headed,
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 2))

        row += 1
        ttk.Checkbutton(
            frame,
            text="임시 세그먼트 폴더 남기기",
            variable=self._keep_temp,
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)

        row += 1
        buttons = ttk.Frame(frame)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(buttons, text="취소", command=self.destroy, width=10).grid(
            row=0, column=0, padx=(0, 6)
        )
        ttk.Button(buttons, text="저장", command=self._save, width=10).grid(
            row=0, column=1
        )

    def _spin(
        self,
        parent: ttk.Frame,
        row: int,
        label: str,
        variable: tk.Variable,
        low: float,
        high: float,
        decimal: bool = False,
    ) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
        ttk.Spinbox(
            parent,
            from_=low,
            to=high,
            textvariable=variable,
            width=10,
            increment=0.5 if decimal else 1,
        ).grid(row=row, column=1, sticky="w", pady=4)

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self, initialdir=self._output.get(), title="저장 폴더 선택"
        )
        if chosen:
            self._output.set(chosen)

    def _save(self) -> None:
        try:
            candidate = replace(
                self._settings,
                output_dir=Path(self._output.get()).expanduser(),
                concurrency=int(self._concurrency.get()),
                retries=int(self._retries.get()),
                timeout=float(self._timeout.get()),
                browser_wait=float(self._wait.get()),
                headed=bool(self._headed.get()),
                keep_temp=bool(self._keep_temp.get()),
                container=self._container.get(),
            )
            candidate.to_config()  # 여기서 검증된다
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("설정 오류", f"숫자를 확인해 주세요.\n{exc}", parent=self)
            return
        except ConfigError as exc:
            messagebox.showerror("설정 오류", str(exc), parent=self)
            return

        self.result = candidate
        self.destroy()
