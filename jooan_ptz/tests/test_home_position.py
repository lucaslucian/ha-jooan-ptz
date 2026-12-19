import json

import pytest

from camera import DeviceInfo, JooanCamera, JooanCameraError
import main


def test_home_lifecycle_preserves_other_presets_and_verifies_arrival(monkeypatch):
    camera = JooanCamera("10.0.0.10", "admin", "test")
    info = DeviceInfo(model="JA-A12", firmware_version="84025202")
    monkeypatch.setattr(camera, "get_device_features", lambda: info)
    slots = [{"coordinateID": 0, "name": "Portao"}]
    position = dict(result="success", x=100, y=50, x_max=4080, y_max=1200)
    moves = []

    def goform(path, params):
        if path == "/goform/SingleHandlebyCommand":
            assert params == {"singleCMD": "getptzposition"}
            return position
        assert path == "/goform/getOtherSetttings"
        payload = json.loads(params["singleCMD"].split("mqttData=")[1])
        command = payload["cmd"]
        ack = {"cmd": command, "status": 0}
        if command == 66486:
            ack["ptz_coordinate"] = slots.copy()
        elif command == 66485:
            slots.append({"coordinateID": 2, "name": payload["name"]})
            ack["coordinateID"] = 2
        elif command == 66491:
            moves.append(payload["coordinateID"])
        elif command == 66490:
            assert payload["ptz_coordinate"] == [{"coordinateID": 2}]
            slots.pop()
        else:
            pytest.fail("Unexpected camera command")
        return ack

    monkeypatch.setattr(camera, "_goform", goform)
    assert camera.home_position("restore") == "empty"
    assert camera.home_position("save") == "aligned"
    assert camera.home_position("restore") == "aligned"
    assert not moves
    position["x"] -= 10
    assert camera.home_position("restore") == "returning"
    assert camera.home_position("verify") == "missed"
    position["x"] += 10
    assert camera.home_position("verify") == "aligned"
    assert moves == [2]
    assert camera.home_position("clear") == "empty"
    assert slots == [{"coordinateID": 0, "name": "Portao"}]
    info.firmware_version = "other"
    monkeypatch.setattr(camera, "_goform", lambda *args: pytest.fail("Unexpected request"))
    with pytest.raises(JooanCameraError, match="firmware"):
        camera.home_position("save")


def test_periodic_home_skips_busy_then_verifies_without_repeating_move(monkeypatch):
    actions = []

    class Camera:
        def home_position(self, action):
            actions.append(action)
            return "returning" if action == "restore" else "aligned"

    config = {"home_interval": 0}
    monkeypatch.setattr(main, "load_config", lambda: config)
    monkeypatch.setattr(main, "get_camera", Camera)
    monkeypatch.setattr(main, "_verify_home", False)
    monkeypatch.setattr(main, "_next_home_check", 0)
    monkeypatch.setattr(main, "_state", dict(online=True, authenticated=True,
                                            validation_running=False, ptz_moving=False))
    main.check_home_position()
    config["home_interval"] = 300
    with main._camera_io_lock:
        main.check_home_position()
    assert not actions
    main.check_home_position()
    main.check_home_position()
    main.check_home_position()
    assert actions == ["restore", "verify"]
    assert main._state["home_position"] == "aligned"
