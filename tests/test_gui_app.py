"""메인 창을 실제 Tk 로 띄워(숨긴 채) 확인하는 테스트."""

from __future__ import annotations

import time
import tkinter as tk
from dataclasses import replace

import pytest

from vdl.gui.app import VdlApp
from vdl.gui.bridge import EventKind, UiEvent
from vdl.gui.jobs import JobState, extract_urls, new_job
from vdl.gui.settings import Settings, load_state, save_state
from vdl.gui.settings_dialog import SettingsDialog
from vdl.manifest.select import describe_variants
from vdl.models import Variant

from .local_server import serve

ROWS = describe_variants([Variant("a", height=720), Variant("b", height=360)])
HTML = "text/html; charset=utf-8"


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    opened: list[VdlApp] = []
    monkeypatch.chdir(tmp_path)

    def build() -> VdlApp:
        root = tk.Tk()
        root.withdraw()
        app = VdlApp(root)
        opened.append(app)
        return app

    yield build
    for app in opened:
        try:
            app.close()
        except tk.TclError:
            pass  # 테스트가 이미 닫았다


def pump_until(app: VdlApp, done, seconds: float = 25) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, [(j.state, j.detail) for j in app.store.all()]
        app.root.update()
        time.sleep(0.01)


def add(app: VdlApp, text: str, quality: str = "최고 화질", fmt: str = "영상") -> None:
    app.ui.quality.set(quality)
    app.ui.fmt.set(fmt)
    app.ui.url.set(text)
    app._add_from_entry()


def test_variant_selection_survives_other_jobs_events(make_app):
    app = make_app()
    job = app.store.add(replace(new_job("https://x/1"), state=JobState.CHOOSING, rows=ROWS))
    app._refresh()
    app.ui.tree.selection_set(job.id)
    app.root.update()
    app.ui.variants.selection_set(app.ui.variants.get_children()[1])
    app._refresh()
    assert len(app.ui.variants.selection()) == 1


def test_container_and_media_settings_reach_the_request(tmp_path):
    settings = Settings(
        output_dir=tmp_path, container=".mkv", subtitles="embed",
        subtitle_languages="ko, en", live_minutes=2, limit_mb=1,
    )
    request = settings.to_request(new_job("https://x/1", audio_format=".mp3"))
    assert request.container == ".mkv"
    assert request.audio_format == ".mp3"
    assert request.subtitle_languages == ("ko", "en")
    assert request.live_seconds == 120
    assert settings.to_config().max_rate == 1024 * 1024


def test_settings_dialog_round_trip(make_app, tmp_path):
    app = make_app()
    settings = Settings(output_dir=tmp_path, subtitles="file", parallel=3, limit_mb=1.5)
    dialog = SettingsDialog(app.root, settings)
    assert dialog.collect() == settings
    dialog._vars["parallel"].set("99")
    with pytest.raises(Exception):
        dialog.collect()
    dialog.destroy()


def test_extract_urls_from_mixed_text():
    text = "1) https://a.com/v?x=1\n설명 http://b.com/2 <https://a.com/v?x=1>"
    assert extract_urls(text) == ("https://a.com/v?x=1", "http://b.com/2")


def test_state_round_trip_skips_finished_jobs(tmp_path):
    settings = Settings(output_dir=tmp_path, parallel=2)
    jobs = [
        replace(new_job("https://x/1", "720p", audio_format=".m4a"), state=JobState.DOWNLOADING),
        replace(new_job("https://x/2"), state=JobState.DONE),
        replace(new_job("https://x/3"), state=JobState.FAILED),
    ]
    save_state(settings, jobs)
    loaded, restored = load_state()
    assert loaded == settings
    assert [(j.url, j.state) for j in restored] == [
        ("https://x/1", JobState.QUEUED), ("https://x/3", JobState.CANCELLED),
    ]
    assert (restored[0].quality, restored[0].audio_format) == ("720p", ".m4a")


def test_restored_queue_waits_for_the_user(make_app, tmp_path):
    save_state(Settings(output_dir=tmp_path), [new_job("https://x.invalid/1")])
    app = make_app()
    assert app.auto_run is False
    assert app.store.all()[0].state is JobState.QUEUED


def test_late_event_of_a_cancelled_run_is_ignored(make_app):
    app = make_app()
    with serve({"/slow": lambda _h: (time.sleep(1), (200, HTML, b""))[1]}) as (base, _):
        add(app, f"{base}/slow")
        job = app.store.all()[0]
        run_id = app.runs[job.id].id
        app._cancel_selected()
        app._apply(UiEvent(run_id, EventKind.PROGRESS, {"state": JobState.DOWNLOADING}))
        assert app.store.get(job.id).state is JobState.CANCELLED


def test_same_url_is_not_queued_twice(make_app, monkeypatch):
    monkeypatch.setattr("vdl.gui.app.messagebox.showinfo", lambda *a, **k: None)
    app = make_app()
    app._set_auto_run(False)
    add(app, "https://x/1 https://x/2 https://x/1")
    add(app, "https://x/1")
    assert [j.url for j in app.store.all()] == ["https://x/1", "https://x/2"]


def test_parallel_downloads(make_app, tmp_path):
    routes = {
        f"/{n}.mp4": lambda _h, n=n: (time.sleep(0.4), (200, "video/mp4", bytes([n]) * 99))[1]
        for n in range(4)
    }
    app = make_app()
    app.settings = replace(app.settings, output_dir=tmp_path / "out", parallel=2)
    peak = 0
    with serve(routes) as (base, _):
        add(app, "\n".join(f"{base}/{n}.mp4" for n in range(4)))

        def finished() -> bool:
            nonlocal peak
            peak = max(peak, app.store.active_count())
            return all(j.state is JobState.DONE for j in app.store.all())

        pump_until(app, finished)
    assert peak == 2
    assert {p.read_bytes()[0] for p in (tmp_path / "out").glob("*.mp4")} == {0, 1, 2, 3}


def test_choosing_another_source_then_removing_ends_the_worker(make_app, tmp_path):
    master = (
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x{h}\nv.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=1280x{k}\nw.m3u8\n"
    )
    kind = "application/vnd.apple.mpegurl"
    routes = {
        "/p": (200, HTML, b"<title>T</title><video src='/a.m3u8'></video>"
                          b"<video src='/b.m3u8'></video>"),
        "/a.m3u8": (200, kind, master.format(h=360, k=720).encode()),
        "/b.m3u8": (200, kind, master.format(h=480, k=1080).encode()),
    }
    app = make_app()
    app.settings = replace(app.settings, output_dir=tmp_path)
    with serve(routes) as (base, _):
        add(app, f"{base}/p", quality="고를게요 (탐지 후 선택)")
        job_id = app.store.all()[0].id

        def rows() -> list[str]:
            job = app.store.get(job_id)
            ready = job.state is JobState.CHOOSING
            return [r.resolution for r in job.rows] if ready else []

        pump_until(app, lambda: rows() == ["720p", "360p"])
        assert len(app.store.get(job_id).sources) == 2
        app.ui.source.current(1)
        app._change_source()
        pump_until(app, lambda: rows() == ["1080p", "480p"])

        handle = app.runs[job_id].handle
        app._remove_selected()
        pump_until(app, lambda: handle.done)
    assert len(app.store) == 0
    assert app.runs == {}


def test_stop_button_saves_a_live_recording(make_app, tmp_path):
    from vdl.errors import FFmpegError
    from vdl.ffmpeg_setup import find_ffmpeg

    try:
        ffmpeg = find_ffmpeg(None)
    except FFmpegError:
        pytest.skip("ffmpeg 이 필요한 테스트")

    import subprocess

    site = tmp_path / "site"
    site.mkdir()
    subprocess.run(
        [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=2:r=25:s=160x90",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "s.ts"],
        cwd=site, check=True, timeout=60,
    )
    live = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:9\n#EXTINF:2,\ns.ts\n"
    app = make_app()
    app.settings = replace(app.settings, output_dir=tmp_path / "out")
    with serve({"/live.m3u8": (200, "application/vnd.apple.mpegurl", live)}, root=site) as (
        base, _,
    ):
        add(app, f"{base}/live.m3u8")
        job_id = app.store.all()[0].id
        pump_until(app, lambda: "MB" in app.store.get(job_id).detail
                   and app.store.get(job_id).state is JobState.RECORDING)
        assert str(app.ui.stop["state"]) == "normal"
        app._stop_recording()
        pump_until(app, lambda: app.store.get(job_id).state.is_finished)
    job = app.store.get(job_id)
    assert job.state is JobState.DONE, job.message
    assert job.output_path.stat().st_size > 1000


def test_mouse_wheel_does_not_change_the_quality(make_app):
    app = make_app()
    app.root.update()
    app.ui.quality.event_generate("<MouseWheel>", delta=-120)
    app.root.update()
    assert app.ui.quality.get() == "최고 화질"
