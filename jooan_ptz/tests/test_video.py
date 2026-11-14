import io

import main
import probe
from camera import DeviceInfo


def test_low_resolution_video_remuxes_original_h264(monkeypatch):
    seen = {}
    def popen(command, **kwargs):
        seen.update(command=command, kwargs=kwargs)
        return object()
    monkeypatch.setattr(probe.subprocess, "Popen", popen)
    probe.start_substream_video("rtsp://fixture/live/ch00_1")
    command = seen["command"]
    assert command[command.index("-c:v") + 1] == "copy"
    assert "-vf" not in command and "-r" not in command and "-q:v" not in command
    assert command[command.index("-f") + 1] == "mp4"
    assert "-an" in command


def test_video_rejects_main_stream_and_unvalidated_session(monkeypatch):
    client = main.app.test_client()
    monkeypatch.setattr(main, "start_substream_video", lambda *a: (_ for _ in ()).throw(
        AssertionError("unexpected stream")))
    assert client.get("/api/video/ch00_0").status_code == 400
    main.update_state(online=False, authenticated=False)
    assert client.get("/api/video/ch00_1").status_code == 503


def test_video_releases_process_and_allows_ptz_io(monkeypatch):
    class Process:
        stdout = io.BytesIO(b"init-avcC\x01\x64\x00\x1f-fragment")
        stopped = False
        def terminate(self):
            self.stopped = True
        def wait(self, timeout):
            return 0
    process = Process()
    class Camera:
        def get_rtsp_credentials(self):
            return "user", "secret"
        def build_rtsp_url_path(self, path, user, password):
            assert path == "/live/ch00_1"
            return "rtsp://fixture/live/ch00_1"
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main, "start_substream_video", lambda *a: process)
    main.update_state(online=True, authenticated=True, validation_running=False)
    client = main.app.test_client()
    response = client.get("/api/video/ch00_1", buffered=False)
    try:
        assert response.status_code == 200
        assert response.headers["X-Video-Codec"] == "avc1.64001f"
        assert main._camera_io_lock.acquire(blocking=False)
        main._camera_io_lock.release()
        assert client.get("/api/video/ch01_1").status_code == 409
    finally:
        response.close()
    assert process.stopped
    assert not main._video_active.is_set()


def test_validation_only_reads_identity_and_authentication(monkeypatch):
    calls = []
    class Camera:
        onvif_port = 8899
        def check_auth(self):
            calls.append("authentication")
        def get_device_features(self):
            calls.append("identity")
            return DeviceInfo(model="JA-A12", firmware_version="84025202")
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main.time, "sleep", lambda *a: None)
    assert main.validate_camera() is True
    assert calls == ["authentication", "identity"]
    data = main.app.test_client().get("/api/status").get_json()
    assert set(data["device_info"]) == {"model", "firmware_version", "timezone", "channel_count"}
    assert not any(k in data for k in ["network_state", "lan_support", "stream_info", "camera_info"])


def test_video_does_not_open_another_rtsp_session_for_snapshot(monkeypatch):
    main._snapshot_cache.clear()
    monkeypatch.setattr(main, "_snapshot_cache_key", lambda stream: ("fixture", 554, stream))
    monkeypatch.setattr(main, "get_camera", lambda: (_ for _ in ()).throw(
        AssertionError("unexpected RTSP session")))
    main._video_active.set()
    try:
        response = main.app.test_client().get("/api/snapshot/ch00_1?ptz=1")
        assert response.status_code == 502
    finally:
        main._video_active.clear()


def test_video_failure_cleans_up_and_does_not_lock_next_viewer(monkeypatch):
    class Process:
        stdout = io.BytesIO(b"not-h264-init")
        stopped = False
        def terminate(self):
            self.stopped = True
        def wait(self, timeout):
            return 0
    process = Process()
    class Camera:
        def get_rtsp_credentials(self):
            return "fixture", "fixture"
        def build_rtsp_url_path(self, *args):
            return "rtsp://fixture/live/ch00_1"
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main, "start_substream_video", lambda *a: process)
    main.update_state(online=True, authenticated=True)
    response = main.app.test_client().get("/api/video/ch00_1")
    assert response.status_code == 502
    assert process.stopped and process.stdout.closed
    assert not main._video_active.is_set()


def test_video_setup_does_not_wait_on_busy_ptz_control(monkeypatch):
    monkeypatch.setattr(main, "get_camera", lambda: (_ for _ in ()).throw(
        AssertionError("must not touch the camera during PTZ I/O")))
    main.update_state(online=True, authenticated=True)
    with main._camera_io_lock:
        response = main.app.test_client().get("/api/video/ch00_1")
    assert response.status_code == 409
    assert not main._video_active.is_set()
