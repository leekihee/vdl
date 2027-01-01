"""메인 창의 위젯 배치. 동작은 없고 만들어서 돌려주기만 한다."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Mapping

TREE_COLUMNS = (
    ("state", "상태", 110, "w"),
    ("name", "이름", 400, "w"),
    ("progress", "진행률", 70, "e"),
    ("detail", "상세", 330, "w"),
)
_VARIANT_COLUMNS = (
    ("no", "#", 40, "e"),
    ("res", "해상도", 90, "e"),
    ("rate", "비트레이트", 100, "e"),
    ("fps", "FPS", 60, "e"),
    ("codec", "코덱", 320, "w"),
)
_TAG_COLORS = {
    "done": "#1a7f37",
    "failed": "#c62828",
    "cancelled": "#888888",
    "choosing": "#b26a00",
    "recording": "#b3261e",
}
COLORED_STATES = frozenset(_TAG_COLORS)

Commands = Mapping[str, Callable[[], None]]


@dataclass(frozen=True, slots=True)
class Widgets:
    """제어 코드가 건드리는 위젯들."""

    url: tk.StringVar
    quality: ttk.Combobox
    fmt: ttk.Combobox
    tree: ttk.Treeview
    progress: tk.DoubleVar
    status: tk.StringVar
    source: ttk.Combobox
    variants: ttk.Treeview
    choose: ttk.Button
    log: tk.Text
    run: ttk.Button
    stop: ttk.Button


def _with_scrollbar(parent: ttk.Frame, widget: tk.Widget) -> None:
    scroll = ttk.Scrollbar(parent, orient="vertical", command=widget.yview)
    widget.configure(yscrollcommand=scroll.set)
    widget.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    parent.rowconfigure(0, weight=1)
    parent.columnconfigure(0, weight=1)


def _table(parent: ttk.Frame, columns, height: int) -> ttk.Treeview:
    table = ttk.Treeview(
        parent,
        columns=[c[0] for c in columns],
        show="headings",
        selectmode="browse",
        height=height,
    )
    for key, title, width, anchor in columns:
        table.heading(key, text=title)
        table.column(key, width=width, anchor=anchor, stretch=key in {"name", "codec"})
    return table


def _picker(parent: ttk.Frame, values: tuple[str, ...], width: int) -> ttk.Combobox:
    box = ttk.Combobox(parent, values=values, state="readonly", width=width)
    box.current(0)
    # 마우스 휠이 스치기만 해도 값이 바뀌어 모르는 새 최저 화질이 되곤 한다
    box.bind("<MouseWheel>", lambda _: "break")
    return box


def build(
    root: tk.Tk,
    commands: Commands,
    qualities: tuple[str, ...],
    formats: tuple[str, ...],
) -> Widgets:
    """창 전체를 만든다."""
    root.title("vdl — 스트리밍 동영상 다운로더")
    root.geometry("1040x700")
    root.minsize(900, 560)
    style = ttk.Style(root)
    if "vista" in style.theme_names():
        style.theme_use("vista")

    outer = ttk.Frame(root, padding=10)
    outer.pack(fill="both", expand=True)
    outer.rowconfigure(1, weight=3)
    outer.rowconfigure(3, weight=2)
    outer.columnconfigure(0, weight=1)

    url, quality, fmt = _toolbar(outer, commands, qualities, formats)
    tree = _job_table(outer, commands)
    progress, status = _progress(outer)
    source, variants, choose, log = _details(outer, commands)
    run, stop = _buttons(outer, commands)
    return Widgets(
        url, quality, fmt, tree, progress, status, source, variants, choose, log, run, stop
    )


def _toolbar(parent, commands: Commands, qualities, formats):
    bar = ttk.LabelFrame(parent, text="새 다운로드", padding=8)
    bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    bar.columnconfigure(1, weight=1)

    url = tk.StringVar(parent)
    ttk.Label(bar, text="주소").grid(row=0, column=0, padx=(0, 6))
    entry = ttk.Entry(bar, textvariable=url)
    entry.grid(row=0, column=1, sticky="ew")
    entry.bind("<Return>", lambda _: commands["add"]())
    entry.focus_set()

    quality = _picker(bar, qualities, 22)
    fmt = _picker(bar, formats, 11)
    quality.grid(row=0, column=2, padx=(10, 0))
    fmt.grid(row=0, column=3, padx=(6, 0))
    ttk.Button(bar, text="추가", command=commands["add"], width=8).grid(
        row=0, column=4, padx=(10, 0)
    )
    ttk.Button(bar, text="여러 개…", command=commands["add_many"], width=9).grid(
        row=0, column=5, padx=(6, 0)
    )
    return url, quality, fmt


def _job_table(parent, commands: Commands) -> ttk.Treeview:
    holder = ttk.Frame(parent)
    holder.grid(row=1, column=0, sticky="nsew")
    tree = _table(holder, TREE_COLUMNS, height=8)
    for tag, color in _TAG_COLORS.items():
        tree.tag_configure(tag, foreground=color)
    _with_scrollbar(holder, tree)
    tree.bind("<<TreeviewSelect>>", lambda _: commands["select"]())
    return tree


def _progress(parent) -> tuple[tk.DoubleVar, tk.StringVar]:
    box = ttk.Frame(parent)
    box.grid(row=2, column=0, sticky="ew", pady=8)
    box.columnconfigure(0, weight=1)
    progress = tk.DoubleVar(parent, value=0.0)
    ttk.Progressbar(box, variable=progress, maximum=100.0).grid(
        row=0, column=0, sticky="ew"
    )
    status = tk.StringVar(parent)
    ttk.Label(box, textvariable=status).grid(row=1, column=0, sticky="w", pady=(4, 0))
    return progress, status


def _details(parent, commands: Commands):
    notebook = ttk.Notebook(parent)
    notebook.grid(row=3, column=0, sticky="nsew")

    chooser = ttk.Frame(notebook, padding=8)
    chooser.rowconfigure(1, weight=1)
    chooser.columnconfigure(1, weight=1)
    ttk.Label(chooser, text="소스").grid(row=0, column=0, padx=(0, 6), pady=(0, 6))
    source = ttk.Combobox(chooser, state="disabled")
    source.grid(row=0, column=1, sticky="ew", pady=(0, 6))
    source.bind("<<ComboboxSelected>>", lambda _: commands["change_source"]())
    variants = _table(chooser, _VARIANT_COLUMNS, height=5)
    variants.grid(row=1, column=0, columnspan=2, sticky="nsew")
    variants.bind("<Double-1>", lambda _: commands["choose"]())
    choose = ttk.Button(
        chooser, text="이 화질로 받기", command=commands["choose"], state="disabled"
    )
    choose.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
    notebook.add(chooser, text="화질 선택")

    log_frame = ttk.Frame(notebook, padding=8)
    log = tk.Text(log_frame, wrap="none", height=8, state="disabled")
    _with_scrollbar(log_frame, log)
    notebook.add(log_frame, text="로그")
    return source, variants, choose, log


def _buttons(parent, commands: Commands) -> tuple[ttk.Button, ttk.Button]:
    bar = ttk.Frame(parent)
    bar.grid(row=4, column=0, sticky="ew", pady=(10, 0))

    def add(text: str, name: str, side: str = "left") -> ttk.Button:
        button = ttk.Button(bar, text=text, command=commands[name])
        gap = (0, 6) if side == "left" else (6, 0)
        button.pack(side=side, padx=gap)
        return button

    run = add("일시정지", "toggle_run")
    stop = add("녹화 저장", "stop_recording")
    stop.configure(state="disabled")
    add("취소", "cancel")
    add("재시도", "retry")
    add("목록에서 제거", "remove")
    add("완료 정리", "clear")
    add("설정", "settings", "right")
    add("폴더 열기", "open_folder", "right")
    add("로그인…", "login", "right")
    return run, stop


class UrlListDialog(tk.Toplevel):
    """주소 여러 개를 한꺼번에 붙여넣는 창. 결과는 self.text 에 담긴다."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.title("여러 주소 추가")
        self.transient(parent)
        self.grab_set()
        self.text = ""

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="주소를 붙여넣으세요. 다른 글이 섞여 있어도 주소만 골라냅니다.").pack(
            anchor="w"
        )
        self._box = tk.Text(frame, width=80, height=14)
        self._box.pack(fill="both", expand=True, pady=8)
        self._box.focus_set()
        ttk.Button(frame, text="파일에서 불러오기", command=self._load).pack(side="left")
        ttk.Button(frame, text="추가", command=self._accept).pack(side="right")
        ttk.Button(frame, text="취소", command=self.destroy).pack(side="right", padx=6)
        self.bind("<Escape>", lambda _: self.destroy())

    def _load(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self, filetypes=[("텍스트", "*.txt"), ("모든 파일", "*.*")]
        )
        if not chosen:
            return
        try:
            self._box.insert("end", Path(chosen).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError) as exc:
            messagebox.showerror("파일 열기", f"읽지 못했습니다.\n{exc}", parent=self)

    def _accept(self) -> None:
        self.text = self._box.get("1.0", "end")
        self.destroy()
