"""설정 대화상자."""

from __future__ import annotations

import tkinter as tk
from dataclasses import fields, replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..errors import ConfigError
from .settings import MAX_PARALLEL, Settings

_SUBTITLE_CHOICES = (
    ("받지 않음", "none"),
    (".srt 파일로 저장", "file"),
    ("영상에 포함", "embed"),
)

# (이름, 설정 항목, 최소, 최대, 증가폭)
_NUMBERS = (
    ("동시 작업 수", "parallel", 1, MAX_PARALLEL, 1),
    ("작업당 동시 연결 수", "concurrency", 1, 64, 1),
    ("속도 제한 (MB/s, 0=없음)", "limit_mb", 0, 1000, 0.5),
    ("라이브 녹화 시간 (분, 0=끝까지)", "live_minutes", 0, 1440, 5),
    ("재시도 횟수", "retries", 0, 20, 1),
    ("요청 제한시간 (초)", "timeout", 1, 600, 5),
    ("브라우저 대기 (초)", "browser_wait", 0, 120, 1),
)

_CHECKS = (
    ("저장한 로그인 세션 사용 (메인 창의 '로그인'으로 저장)", "use_login"),
    ("브라우저 창을 띄워서 보여주기 (탐지가 안 될 때 확인용)", "headed"),
    ("임시 세그먼트 폴더 남기기", "keep_temp"),
)

_INTEGERS = frozenset({"parallel", "concurrency", "retries"})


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
        self._vars: dict[str, tk.Variable] = {}
        for field in fields(settings):
            value = getattr(settings, field.name)
            if isinstance(value, bool):
                self._vars[field.name] = tk.BooleanVar(self, value=value)
            else:
                text = f"{value:g}" if isinstance(value, float) else str(value)
                self._vars[field.name] = tk.StringVar(self, value=text)
        labels = {mode: label for label, mode in _SUBTITLE_CHOICES}
        self._vars["subtitles"].set(labels[settings.subtitles])

        self._build()
        self.bind("<Return>", lambda _: self._save())
        self.bind("<Escape>", lambda _: self.destroy())

    def _build(self) -> None:
        frame = ttk.Frame(self, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        self._path_row(frame, "저장 폴더", "output_dir", self._browse_folder)
        self._combo_row(frame, "저장 형식", "container", (".mp4", ".mkv"))
        self._combo_row(
            frame, "자막", "subtitles", tuple(label for label, _ in _SUBTITLE_CHOICES)
        )
        self._label(frame, "자막 언어 (예: ko,en / 비우면 전부)")
        ttk.Entry(frame, textvariable=self._vars["subtitle_languages"], width=16).grid(
            row=self._row(frame), column=1, sticky="w", pady=4
        )
        for label, name, low, high, step in _NUMBERS:
            self._label(frame, label)
            ttk.Spinbox(
                frame, from_=low, to=high, increment=step,
                textvariable=self._vars[name], width=10,
            ).grid(row=self._row(frame), column=1, sticky="w", pady=4)
        self._path_row(frame, "쿠키 파일 (cookies.txt)", "cookies_file", self._browse_cookies)

        for label, name in _CHECKS:
            row = frame.grid_size()[1]
            ttk.Checkbutton(frame, text=label, variable=self._vars[name]).grid(
                row=row, column=0, columnspan=2, sticky="w", pady=2
            )

        buttons = ttk.Frame(frame)
        buttons.grid(
            row=frame.grid_size()[1], column=0, columnspan=2, sticky="e", pady=(16, 0)
        )
        ttk.Button(buttons, text="취소", command=self.destroy, width=10).pack(side="left")
        ttk.Button(buttons, text="저장", command=self._save, width=10).pack(
            side="left", padx=(6, 0)
        )

    @staticmethod
    def _label(frame: ttk.Frame, text: str) -> None:
        """새 줄을 시작한다."""
        ttk.Label(frame, text=text).grid(
            row=frame.grid_size()[1], column=0, sticky="w", pady=4, padx=(0, 12)
        )

    @staticmethod
    def _row(frame: ttk.Frame) -> int:
        """방금 시작한 줄의 번호."""
        return frame.grid_size()[1] - 1

    def _combo_row(
        self, frame: ttk.Frame, label: str, name: str, values: tuple[str, ...]
    ) -> None:
        self._label(frame, label)
        ttk.Combobox(
            frame, textvariable=self._vars[name], values=values,
            state="readonly", width=16,
        ).grid(row=self._row(frame), column=1, sticky="w", pady=4)

    def _path_row(self, frame: ttk.Frame, label: str, name: str, browse) -> None:
        self._label(frame, label)
        box = ttk.Frame(frame)
        box.grid(row=self._row(frame), column=1, sticky="ew", pady=4)
        ttk.Entry(box, textvariable=self._vars[name], width=42).pack(side="left")
        ttk.Button(box, text="찾아보기", command=browse, width=10).pack(
            side="left", padx=(6, 0)
        )

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self, initialdir=self._vars["output_dir"].get(), title="저장 폴더 선택"
        )
        if chosen:
            self._vars["output_dir"].set(chosen)

    def _browse_cookies(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self, title="쿠키 파일 선택", filetypes=[("cookies.txt", "*.txt")]
        )
        if chosen:
            self._vars["cookies_file"].set(chosen)

    def collect(self) -> Settings:
        """입력값을 모아 검증한다. 문제가 있으면 ValueError/ConfigError."""
        values: dict[str, object] = {
            name: variable.get() for name, variable in self._vars.items()
        }
        for _, name, *_ in _NUMBERS:
            number = float(str(values[name]))
            if name in _INTEGERS and not number.is_integer():
                raise ValueError(f"정수여야 합니다: {values[name]}")
            values[name] = int(number) if name in _INTEGERS else number
        values["output_dir"] = Path(str(values["output_dir"])).expanduser()
        values["subtitles"] = dict(_SUBTITLE_CHOICES)[str(values["subtitles"])]
        values["cookies_file"] = str(values["cookies_file"]).strip()
        candidate = replace(self._settings, **values)
        candidate.validate()
        return candidate

    def _save(self) -> None:
        try:
            self.result = self.collect()
        except ValueError as exc:
            messagebox.showerror("설정 오류", f"숫자를 확인해 주세요.\n{exc}", parent=self)
            return
        except ConfigError as exc:
            messagebox.showerror("설정 오류", str(exc), parent=self)
            return
        self.destroy()
