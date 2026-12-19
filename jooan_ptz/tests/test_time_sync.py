from datetime import datetime, timezone

import pytest

import camera as camera_module
from camera import DeviceInfo, JooanCamera, JooanCameraError
import main
import probe


def test_time_sync_sends_utc_epoch_without_timezone_offset(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202", timezone="GMT+02:00"))
    # A nonzero display offset must not change the UTC epoch.
    epoch = 1893456000
    monkeypatch.setattr(camera_module.time, "time", lambda: epoch)
    readings = iter([datetime(2020, 1, 1, tzinfo=timezone.utc),
                     datetime(2030, 1, 1, 0, tzinfo=timezone.utc)])
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k: next(readings))
    sent = []

    def goform(endpoint, params):
        sent.append((endpoint, params))
        return {"cmd": 66482, "status": 0, "value": epoch}

    monkeypatch.setattr(camera, "_goform", goform)
    result = camera.synchronize_time()
    assert result["status"] == "synchronized"
    assert result["drift_seconds"] == 0
    assert sent == [("/goform/getOtherSetttings", {
        "singleCMD": 'APModelByMqttProtocol|mqttData={"cmd":66482,"value":1893456000}'})]


def test_time_sync_does_not_write_when_utc_is_close(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202"))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2030, 1, 1, 0, 0, 3, tzinfo=timezone.utc))
    monkeypatch.setattr(camera, "_goform", lambda *a: pytest.fail("unexpected write"))
    assert camera.synchronize_time()["status"] == "in_sync"


@pytest.mark.parametrize("model,version", [("JA-A12", "84025199"),
                                           ("other", "84025202")])
def test_time_sync_blocks_unvalidated_firmware(monkeypatch, model, version):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda:
                        DeviceInfo(model=model, firmware_version=version))
    monkeypatch.setattr(camera, "_goform", lambda *a: pytest.fail("unexpected write"))
    assert camera.synchronize_time()["status"] == "unsupported"


def test_time_sync_does_not_accept_ack_without_correct_readback(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202"))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2020, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(camera, "_goform", lambda *a:
                        {"cmd": 66482, "status": 0, "value": 1893456000})
    with pytest.raises(JooanCameraError, match="not confirmed"):
        camera.synchronize_time()


def test_onvif_clock_uses_utc_instead_of_broken_local_fields(monkeypatch):
    response = b'''<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
      xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body><SystemDateAndTime>
      <tt:TimeZone><tt:TZ>PST8PDT</tt:TZ></tt:TimeZone>
      <tt:UTCDateTime><tt:Time><tt:Hour>0</tt:Hour><tt:Minute>0</tt:Minute>
      <tt:Second>0</tt:Second></tt:Time><tt:Date><tt:Year>2030</tt:Year>
      <tt:Month>1</tt:Month><tt:Day>1</tt:Day></tt:Date></tt:UTCDateTime>
      <tt:LocalDateTime><tt:Time><tt:Hour>0</tt:Hour></tt:Time></tt:LocalDateTime>
      </SystemDateAndTime></s:Body></s:Envelope>'''
    calls = []

    def soap(*args, **kwargs):
        calls.append((args, kwargs))
        return {"status": 200, "body": response}

    monkeypatch.setattr(probe, "_soap_post", soap)
    assert probe.onvif_utc_time("10.0.0.10") == datetime(2030, 1, 1, 0, tzinfo=timezone.utc)
    assert calls[0][1]["action"].endswith("/GetSystemDateAndTime")
    assert b"SetSystemDateAndTime" not in calls[0][0][3]


@pytest.mark.parametrize("body,status", [
    (b"not XML", 200), (b"<Envelope><LocalDateTime/></Envelope>", 200),
    (b"<Envelope/>", 401), (b"<Envelope><Fault/></Envelope>", 200),
])
def test_onvif_clock_rejects_invalid_or_local_only_reading(monkeypatch, body, status):
    monkeypatch.setattr(probe, "_soap_post", lambda *a, **k:
                        {"status": status, "body": body})
    with pytest.raises(ValueError):
        probe.onvif_utc_time("10.0.0.10")


def test_disabled_clock_option_makes_no_camera_requests(monkeypatch):
    monkeypatch.setattr(main, "load_config", lambda: {"auto_sync_time": False, "utc_offset": "UTC+02:00"})
    monkeypatch.setattr(main, "get_camera", lambda: pytest.fail("unexpected request"))
    main.check_camera_time()
    assert main._state["time_sync"]["status"] == "disabled"


def test_enabled_clock_option_runs_at_most_every_five_minutes(monkeypatch):
    calls = []

    class Camera:
        def synchronize_time(self, **kwargs):
            calls.append(True)
            return {"status": "in_sync", "drift_seconds": 1}

    monkeypatch.setattr(main, "load_config", lambda: {"auto_sync_time": True})
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main, "_last_time_check", None)
    ticks = iter([1000, 1100, 1300])
    monkeypatch.setattr(main.time, "monotonic", lambda: next(ticks))
    main.update_state(online=True, authenticated=True, ptz_moving=False)
    for _ in range(3):
        main.check_camera_time()
    assert len(calls) == 2
    assert main._state["time_sync"]["status"] == "in_sync"


def test_clock_failure_does_not_downgrade_auth_or_retry_each_heartbeat(monkeypatch):
    calls = []

    class Camera:
        def synchronize_time(self, **kwargs):
            calls.append(True)
            raise ValueError("unavailable")

    monkeypatch.setattr(main, "load_config", lambda: {"auto_sync_time": True})
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main, "_last_time_check", None)
    monkeypatch.setattr(main.time, "monotonic", lambda: 1000)
    main.update_state(online=True, authenticated=True, ptz_moving=False)
    main.check_camera_time()
    main.check_camera_time()
    assert calls == [True]
    assert main._state["authenticated"] is True
    assert main._state["time_sync"]["status"] == "error"


@pytest.mark.parametrize("online,authenticated,moving", [
    (False, True, False), (True, False, False), (True, True, True)])
def test_clock_skips_offline_unauthenticated_or_moving_camera(
        monkeypatch, online, authenticated, moving):
    monkeypatch.setattr(main, "load_config", lambda: {"auto_sync_time": True})
    monkeypatch.setattr(main, "_last_time_check", None)
    monkeypatch.setattr(main, "get_camera", lambda: pytest.fail("unexpected request"))
    main.update_state(online=online, authenticated=authenticated, ptz_moving=moving)
    main.check_camera_time()


@pytest.mark.parametrize("ack", [
    {"cmd": 66482, "status": False, "value": 1893456000},
    {"cmd": 66482, "status": 0}, {"cmd": 66482, "status": 0, "value": 1},
])
def test_clock_requires_valid_ack_before_readback(monkeypatch, ack):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202"))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2020, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(camera, "_goform", lambda *a: ack)
    with pytest.raises(JooanCameraError, match="acknowledge"):
        camera.synchronize_time()


def test_clock_read_failure_never_triggers_write(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202"))
    def unavailable(*args, **kwargs):
        raise ValueError("UTC unavailable")
    monkeypatch.setattr(camera_module, "onvif_utc_time", unavailable)
    monkeypatch.setattr(camera, "_goform", lambda *a: pytest.fail("unexpected write"))
    with pytest.raises(ValueError, match="UTC unavailable"):
        camera.synchronize_time()


def test_clock_skips_busy_camera_io(monkeypatch):
    monkeypatch.setattr(main, "load_config", lambda: {"auto_sync_time": True})
    monkeypatch.setattr(main, "_last_time_check", None)
    monkeypatch.setattr(main, "get_camera", lambda: pytest.fail("unexpected request"))
    main.update_state(online=True, authenticated=True, ptz_moving=False)
    with main._camera_io_lock:
        main.check_camera_time()
    assert main._last_time_check is None


def test_clock_transport_keeps_json_before_auth_and_blocks_redirects(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    calls = []
    class Response:
        status_code = 302
        content = b""
    class Session:
        trust_env = True
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def get(self, url, **kwargs):
            calls.append((self.trust_env, kwargs))
            return Response()
    monkeypatch.setattr(camera_module.requests, "Session", Session)
    with pytest.raises(camera_module.JooanNetworkError, match="redirects"):
        camera._goform("/goform/getOtherSetttings", {"singleCMD": "clock-fixture"})
    trust_env, request = calls[0]
    assert trust_env is False
    assert request["allow_redirects"] is False
    assert list(request["params"]) == ["singleCMD", "userid", "userkey"]


@pytest.mark.parametrize("times", [(2200000000, 2200000000),
                                  (1893456000, 1893456010)])
def test_invalid_system_date_or_slow_read_blocks_clock_write(monkeypatch, times):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202"))
    readings = iter([*times, times[-1]])
    monkeypatch.setattr(camera_module.time, "time", lambda: next(readings))
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2020, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(camera, "_goform", lambda *a: pytest.fail("unexpected write"))
    with pytest.raises(JooanCameraError):
        camera.synchronize_time()


def test_clock_defaults_to_enabled_and_passes_selected_offset(monkeypatch):
    calls = []
    class Camera:
        def synchronize_time(self, **kwargs):
            calls.append(kwargs)
            return {"status": "in_sync", "timezone": "GMT+05:45"}
    monkeypatch.setattr(main, "load_config", lambda: {"utc_offset": "UTC+05:45"})
    monkeypatch.setattr(main, "get_camera", lambda: Camera())
    monkeypatch.setattr(main, "_last_time_check", None)
    main.update_state(online=True, authenticated=True, ptz_moving=False,
                      device_info={"model": "JA-A12", "timezone": "GMT+00:00"})
    main.check_camera_time()
    assert calls == [{"utc_offset": "UTC+05:45"}]
    assert main._state["device_info"]["timezone"] == "GMT+05:45"


@pytest.mark.parametrize("offset", ["UTC+05:45", "UTC-03:30", "UTC+00:00"])
def test_selected_timezone_is_verified_and_epoch_stays_utc(monkeypatch, offset):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    zones = iter(["GMT+01:00", offset.replace("UTC", "GMT"), offset.replace("UTC", "GMT")])
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202", timezone=next(zones)))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    readings = iter([datetime(2020, 1, 1, tzinfo=timezone.utc),
                     datetime(2020, 1, 1, tzinfo=timezone.utc),
                     datetime(2030, 1, 1, 0, tzinfo=timezone.utc)])
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k: next(readings))
    sent = []
    def goform(endpoint, params):
        payload = camera_module.json.loads(params["singleCMD"].split("mqttData=", 1)[1])
        sent.append(payload)
        return {**payload, "status": 0}
    monkeypatch.setattr(camera, "_goform", goform)
    assert camera.synchronize_time(offset)["status"] == "synchronized"
    assert sent == [{"cmd": 66357, "value": offset.replace("UTC", "GMT")},
                    {"cmd": 66482, "value": 1893456000}]


@pytest.mark.parametrize("ack,readback", [
    ({"cmd": 66357, "status": False}, "GMT+02:00"),
    ({"cmd": 66357, "status": 0}, "GMT+01:00"),
])
def test_timezone_failure_blocks_clock_write(monkeypatch, ack, readback):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    zones = iter(["GMT+01:00", readback])
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202", timezone=next(zones)))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2030, 1, 1, 0, tzinfo=timezone.utc))
    def goform(endpoint, params):
        assert '"cmd":66357' in params["singleCMD"]
        return ack
    monkeypatch.setattr(camera, "_goform", goform)
    with pytest.raises(JooanCameraError):
        camera.synchronize_time("UTC+02:00")


def test_matching_timezone_does_not_write(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: DeviceInfo(
        model="JA-A12", firmware_version="84025202", timezone="GMT+02:00"))
    monkeypatch.setattr(camera_module.time, "time", lambda: 1893456000)
    monkeypatch.setattr(camera_module, "onvif_utc_time", lambda *a, **k:
                        datetime(2030, 1, 1, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(camera, "_goform", lambda *a: pytest.fail("unexpected write"))
    assert camera.synchronize_time("UTC+02:00")["status"] == "in_sync"


@pytest.mark.parametrize("offset", ["UTC+14:00", "GMT+02:00", "UTC+00:00;reboot", None])
def test_invalid_timezone_rejected_before_camera_requests(monkeypatch, offset):
    camera = JooanCamera("10.0.0.10", "admin", "test-password")
    monkeypatch.setattr(camera, "get_device_features", lambda: pytest.fail("unexpected request"))
    with pytest.raises(ValueError, match="UTC offset"):
        camera.synchronize_time(offset)
