from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request

from camera import JooanAuthError, JooanCamera, JooanCameraError, redact_secrets
from probe import onvif_continuous_move, onvif_ptz_discovery, start_substream_video


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = Flask(__name__)
_LOGGER = logging.getLogger("jooan_ptz")


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=()",
    )
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response
CONFIG_PATH = Path("/data/options.json")
_state_lock = threading.Lock()
_camera_io_lock = threading.Lock()
_ptz_order_lock = threading.Lock()
_snapshot_lock = threading.Lock()
_video_active = threading.Event()
_snapshot_cache: dict[tuple[str, int, str], tuple[float, bytes]] = {}
SNAPSHOT_CACHE_TTL = 90.0
CAMERA_IO_LOCK_TIMEOUT = 2.0
DISCOVERY_GAP = 0.15
RECOVERY_GRACE = 10.0
RECOVERY_VALIDATION_INTERVAL = 300.0
TIME_SYNC_INTERVAL = 300.0
HEARTBEAT_FAILURE_THRESHOLD = 3
AUTH_FAILURE_THRESHOLD = 3
MAX_PTZ_CLIENTS = 64
PTZ_DIRECTIONS = {"up", "down", "left", "right", "stop"}
PTZ_CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ptz_sequences: dict[str, int] = {}
_ptz_onvif_disabled_until = 0.0
_ptz_onvif_discovery_attempted = False
_validation_started = False
_last_time_check = None
_next_home_check = 0.0
_verify_home = False
_state = {
    "configured": False,
    "online": False,
    "authenticated": False,
    "initial_scan_complete": False,
    "device_info": None,
    "services": None,
    "onvif_info": None,
    "last_error": None,
    "last_check": None,
    "last_seen": None,
    "last_heartbeat": None,
    "heartbeat_error": None,
    "heartbeat_failures": 0,
    "auth_failures": 0,
    "validation_running": False,
    "last_recovery_validation": None,
    "last_auth_success": None,
    "service_degraded": False,
    "ptz_moving": False,
    "ptz_channel": None,
    "ptz_channel_source": None,
    "ptz_onvif_available": False,
    "ptz_last_transport": None,
    "ptz_last_error": None,
    "time_sync": {"status": "disabled"},
    "home_position": "waiting",
}


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise RuntimeError("Home Assistant options file was not found")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def get_camera() -> JooanCamera:
    config = load_config()
    if not config.get("camera_user"):
        raise ValueError("Camera username is not configured")
    if not config.get("camera_password"):
        raise ValueError("Camera password is not configured")
    return JooanCamera(
        config.get("camera_ip", ""),
        config.get("camera_user", "admin"),
        config.get("camera_password", ""),
        http_port=config.get("http_port", 80),
        features_port=config.get("features_port", 9898),
        rtsp_port=config.get("rtsp_port", 554),
        onvif_port=config.get("onvif_port", 8899),
        debug=bool(config.get("debug", False)),
    )


def update_state(**values) -> None:
    with _state_lock:
        _state.update(values)


def _record_auth_success() -> None:
    """Refresh the known-good CGI authentication state."""
    now = time.time()
    update_state(
        online=True,
        authenticated=True,
        auth_failures=0,
        last_auth_success=now,
        service_degraded=False,
        last_error=None,
        last_seen=now,
    )


def _record_auth_rejection(error: str) -> bool:
    """Record one explicit CGI credential rejection.

    Once credentials were successfully validated, require consecutive explicit
    rejections before downgrading the session. The reference camera can return
    transient CGI failures while its embedded services are overloaded.
    """
    now = time.time()
    with _state_lock:
        previously_authenticated = bool(_state.get("authenticated"))
        previous_success = _state.get("last_auth_success")
        failures = int(_state.get("auth_failures") or 0) + 1
        previous_recovery = _state.get("last_recovery_validation")

    preserve = bool(previous_success) and previously_authenticated and failures < AUTH_FAILURE_THRESHOLD
    update_state(
        online=True,
        authenticated=preserve,
        auth_failures=failures,
        service_degraded=preserve,
        last_error=error,
        last_check=now,
        last_seen=now,
        last_recovery_validation=previous_recovery,
    )
    return preserve


def _infer_ptz_channel(onvif_info: dict | None) -> tuple[int | None, str | None]:
    """Map the ONVIF PTZ profile back to the RTSP channel it controls."""
    onvif_info = onvif_info or {}
    ptz_profile = (onvif_info.get("ptz") or {}).get("profile_token")
    if not ptz_profile:
        return None, None

    for profile in onvif_info.get("profiles", []):
        if profile.get("token") != ptz_profile:
            continue
        path = (profile.get("stream") or {}).get("path")
        if not isinstance(path, str):
            continue
        match = re.fullmatch(r"/live/ch(\d{2})_[01]", path)
        if match:
            channel = int(match.group(1))
            if channel in (0, 1):
                return channel, "onvif_profile_mapping"
    return None, None


def validate_camera() -> bool:
    # All camera service traffic is serialized. The stock JA-A12 has very
    # limited HTTP/RTSP/ONVIF workers and concurrent protocol operations can
    # make otherwise valid requests time out.
    with _camera_io_lock:
        return _validate_camera_locked()


def _validate_camera_locked() -> bool:
    _LOGGER.info("Validating JOOAN camera over the local network")
    try:
        camera = get_camera()
        update_state(configured=True, last_error=None, last_check=time.time())

        # Validate authentication against the PTZ endpoint. This is the same
        # endpoint already proven by the local integration and avoids treating
        # getPlatformID as the sole source of truth for authentication.
        camera.check_auth()
        _record_auth_success()
        update_state(ptz_moving=False)
        time.sleep(DISCOVERY_GAP)

        try:
            info = camera.get_device_features()
            device_info = info.as_dict()
        except Exception as exc:
            _LOGGER.warning("Could not read camera device features on port 9898: %s", redact_secrets(exc))
            device_info = None
        time.sleep(DISCOVERY_GAP)

        now = time.time()
        values = {
            "online": True,
            "authenticated": True,
            "device_info": device_info,
            "last_error": None,
            "last_check": now,
            "last_seen": now,
            "last_auth_success": now,
            "service_degraded": False,
            "heartbeat_failures": 0,
            "auth_failures": 0,
        }

        with _state_lock:
            previous_services = dict(_state.get("services") or {})

        services = {
            "onvif": dict(
                previous_services.get("onvif")
                or {
                    "port": camera.onvif_port,
                    "reachable": None,
                    "source": "not_probed",
                }
            ),
        }

        values["services"] = services

        values["initial_scan_complete"] = True
        update_state(**values)
        return True
    except JooanAuthError as exc:
        safe_error = redact_secrets(exc)
        _LOGGER.warning("JOOAN camera rejected configured credentials: %s", safe_error)
        _record_auth_rejection(safe_error)
        return False
    except Exception as exc:
        safe_error = redact_secrets(exc)
        _LOGGER.warning("JOOAN camera validation had a transient failure: %s", safe_error)

        heartbeat_state = None
        try:
            heartbeat = get_camera().heartbeat()
            heartbeat_state = heartbeat.get("online")
        except Exception:
            pass

        now = time.time()
        with _state_lock:
            previous_online = bool(_state.get("online"))
            previous_authenticated = bool(_state.get("authenticated"))
            previous_last_seen = _state.get("last_seen")

        # A validation hiccup must never bypass the regular heartbeat debounce.
        # Preserve a known-good session here and let heartbeat_camera() decide
        # offline state only after its consecutive-failure threshold.
        online = True if heartbeat_state is True else previous_online
        preserve_auth = previous_authenticated
        update_state(
            online=online,
            authenticated=preserve_auth,
            service_degraded=preserve_auth,
            initial_scan_complete=True,
            last_error=safe_error,
            last_check=now,
            last_seen=now if heartbeat_state is True else previous_last_seen,
        )
        return False

def _validation_interval() -> int:
    try:
        return max(10, int(load_config().get("validation_interval", 30)))
    except Exception:
        return 30


def heartbeat_camera() -> bool:
    """Update liveness without turning one missed ping into an auth failure."""
    try:
        heartbeat = get_camera().heartbeat()
        now = time.time()
        heartbeat_online = heartbeat.get("online")

        with _state_lock:
            previous_online = bool(_state.get("online"))
            previous_failures = int(_state.get("heartbeat_failures") or 0)

        values = {
            "configured": True,
            "last_heartbeat": now,
            "heartbeat_error": heartbeat.get("error"),
        }

        if heartbeat_online is None:
            # If ICMP is unavailable in the container, preserve the last known
            # camera/auth state instead of fabricating an outage.
            update_state(**values)
            return previous_online

        if bool(heartbeat_online):
            values.update(
                online=True,
                last_seen=now,
                heartbeat_error=None,
                heartbeat_failures=0,
            )
            # If the camera has just returned after a confirmed outage, allow
            # the recovery validator to run regardless of the previous cooldown.
            if not previous_online:
                values["last_recovery_validation"] = None
            update_state(**values)
            return True

        failures = previous_failures + 1
        values["heartbeat_failures"] = failures
        if failures < HEARTBEAT_FAILURE_THRESHOLD:
            values["heartbeat_error"] = (
                f"ICMP ping failed ({failures}/{HEARTBEAT_FAILURE_THRESHOLD})"
            )
            # Preserve a previously healthy/authenticated session until the
            # outage is confirmed by consecutive failures.
            values["online"] = previous_online
            update_state(**values)
            return previous_online

        values.update(
            online=False,
            authenticated=False,
            service_degraded=False,
            last_recovery_validation=None,
            last_error=heartbeat.get("error") or "Camera is offline",
        )
        update_state(**values)
        return False
    except Exception as exc:
        # An exception in the heartbeat implementation itself is not evidence
        # that credentials became invalid.
        with _state_lock:
            previous_online = bool(_state.get("online"))
        update_state(
            last_heartbeat=time.time(),
            heartbeat_error=redact_secrets(exc),
        )
        return previous_online

def check_camera_time() -> None:
    """Optional, throttled clock maintenance on the existing serialized camera loop."""
    global _last_time_check
    try:
        config = load_config()
        if config.get("auto_sync_time", True) is not True:
            _last_time_check = None
            update_state(time_sync={"status": "disabled"})
            return
        now = time.monotonic()
        if _last_time_check is not None and now - _last_time_check < TIME_SYNC_INTERVAL:
            return
        with _state_lock:
            ready = (_state.get("online") and _state.get("authenticated")
                     and not _state.get("ptz_moving"))
        if not ready or not _camera_io_lock.acquire(blocking=False):
            return
        try:
            _last_time_check = now
            result = get_camera().synchronize_time(utc_offset=config.get("utc_offset", "camera"))
            if result.get("timezone"):
                with _state_lock:
                    if _state.get("device_info"):
                        _state["device_info"] = {**_state["device_info"],
                                                 "timezone": result["timezone"]}
            update_state(time_sync={**result, "last_check": time.time()})
            if result["status"] == "synchronized":
                _LOGGER.info("Camera UTC synchronized and verified (previous drift %.2fs)",
                             result["previous_drift_seconds"])
            elif result["status"] == "unsupported":
                _LOGGER.warning("Automatic UTC sync requires JA-A12 firmware 05.02.31.114")
        finally:
            _camera_io_lock.release()
    except Exception as exc:
        update_state(time_sync={"status": "error", "last_check": time.time(),
                                "error": "UTC check/synchronization failed; see add-on log"})
        _LOGGER.warning("Camera UTC check/synchronization failed: %s", redact_secrets(exc))


def _home_ready():
    with _state_lock:
        return (_state["online"] and _state["authenticated"] and not _state["ptz_moving"]
                and not _state["validation_running"])


def check_home_position():
    global _next_home_check, _verify_home
    try:
        interval = load_config().get("home_interval", 0)
        if not interval and not _verify_home:
            return
        if not _camera_io_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if not _home_ready() or (not _verify_home and (not interval or now < _next_home_check)):
                return
            action = "verify" if _verify_home else "restore"
            _verify_home = False
            _next_home_check = now + interval
            result = get_camera().home_position(action)
            _verify_home = result == "returning"
            update_state(home_position=result)
        finally:
            _camera_io_lock.release()
    except Exception as exc:
        update_state(home_position="error")
        _LOGGER.warning("Home position check failed: %s", redact_secrets(exc))


@app.post("/api/home/<action>")
def home_control(action):
    global _verify_home, _next_home_check
    if action not in {"save", "clear", "restore"}:
        return jsonify(error="Ação desconhecida"), 400
    if not request.is_json:
        return jsonify(error="Requer JSON"), 415
    if not _camera_io_lock.acquire(blocking=False):
        return jsonify(error="Câmera ocupada. Tente novamente."), 503
    try:
        if not _home_ready():
            return jsonify(error="Aguarde a câmera ficar online e parada."), 409
        result = get_camera().home_position(action)
        _verify_home = result == "returning"
        _next_home_check = time.monotonic() + load_config().get("home_interval", 0)
        update_state(home_position=result)
        return jsonify(status=result)
    except JooanCameraError as exc:
        return jsonify(error=redact_secrets(exc)), 409
    except Exception as exc:
        _LOGGER.warning("Home position operation failed: %s", redact_secrets(exc))
        return jsonify(error="Falha ao consultar a posição."), 502
    finally:
        _camera_io_lock.release()


def validation_loop() -> None:
    # PTZ discovery stays lazy; optional clock maintenance uses one ONVIF read
    # without media discovery. RTSP opens only for requested snapshots.
    update_state(validation_running=True)
    try:
        validate_camera()
    finally:
        update_state(validation_running=False)
    check_camera_time()
    check_home_position()
    while True:
        time.sleep(_validation_interval())
        heartbeat_camera()
        now = time.time()
        with _state_lock:
            should_recover = (
                bool(_state.get("online"))
                and (
                    not bool(_state.get("authenticated"))
                    or bool(_state.get("service_degraded"))
                )
                and not bool(_state.get("validation_running"))
                and (
                    _state.get("last_recovery_validation") is None
                    or now - float(_state["last_recovery_validation"]) >= RECOVERY_VALIDATION_INTERVAL
                )
            )
        if should_recover:
            update_state(last_recovery_validation=now)
            time.sleep(RECOVERY_GRACE)
            validate_camera()
        check_camera_time()
        check_home_position()


def start_validation() -> None:
    global _validation_started
    if _validation_started:
        return
    _validation_started = True
    threading.Thread(target=validation_loop, name="camera-validation", daemon=True).start()


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def status():
    with _state_lock:
        return jsonify(dict(_state))


def _register_ptz_sequence() -> tuple[str | None, int | None, bool]:
    client_id = request.args.get("client")
    sequence_raw = request.args.get("seq")
    if client_id is None and sequence_raw is None:
        return None, None, True
    if (
        client_id is None
        or sequence_raw is None
        or not PTZ_CLIENT_RE.fullmatch(client_id)
    ):
        return None, None, False
    try:
        sequence = int(sequence_raw)
    except ValueError:
        return None, None, False
    if sequence < 0:
        return None, None, False

    with _ptz_order_lock:
        previous = _ptz_sequences.get(client_id)
        if previous is not None and sequence <= previous:
            return client_id, sequence, False
        if client_id not in _ptz_sequences and len(_ptz_sequences) >= MAX_PTZ_CLIENTS:
            _ptz_sequences.pop(next(iter(_ptz_sequences)))
        _ptz_sequences[client_id] = sequence
    return client_id, sequence, True


def _ptz_sequence_is_current(client_id: str | None, sequence: int | None) -> bool:
    if client_id is None or sequence is None:
        return True
    with _ptz_order_lock:
        return _ptz_sequences.get(client_id) == sequence


@app.post("/api/ptz/<direction>")
def ptz(direction: str):
    global _ptz_onvif_disabled_until, _ptz_onvif_discovery_attempted
    global _next_home_check, _verify_home

    if direction not in PTZ_DIRECTIONS:
        return jsonify({"error": "Unsupported PTZ command"}), 400

    client_id, sequence, accepted = _register_ptz_sequence()
    if not accepted:
        if client_id is not None and sequence is not None:
            return jsonify({"ok": True, "ignored": True, "reason": "stale PTZ request"})
        return jsonify({"error": "Invalid PTZ sequence"}), 400

    try:
        speed = max(0.1, min(float(request.args.get("speed", 0.4)), 1.0))
        duration_ms = max(120, min(int(request.args.get("duration_ms", 280)), 600))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid PTZ speed/duration"}), 400

    with _state_lock:
        if not _state["online"] or not _state["authenticated"]:
            return jsonify({"error": "Camera is not ready"}), 503
        onvif_info = dict(_state.get("onvif_info") or {})
        onvif_available = bool(_state.get("ptz_onvif_available"))
        previous_transport = _state.get("ptz_last_transport")

    if not _camera_io_lock.acquire(timeout=CAMERA_IO_LOCK_TIMEOUT):
        return jsonify({"error": "Camera is busy with another operation"}), 503
    try:
        # A newer STOP/direction may have arrived while this request waited for
        # the camera lock. Never execute an older direction after a newer STOP.
        if not _ptz_sequence_is_current(client_id, sequence):
            return jsonify({"ok": True, "ignored": True, "reason": "superseded PTZ request"})

        camera = get_camera()
        _verify_home = False
        _next_home_check = max(_next_home_check, time.monotonic() + 10)
        if direction != "stop":
            update_state(home_position="waiting")
        onvif_error = None

        # The first real PTZ movement performs one minimal capabilities/profiles
        # discovery. If the camera does not provide usable ONVIF PTZ, subsequent
        # movement stays on the already-proven CGI transport.
        if (
            direction != "stop"
            and not onvif_available
            and not _ptz_onvif_discovery_attempted
        ):
            _ptz_onvif_discovery_attempted = True
            try:
                discovered = onvif_ptz_discovery(
                    camera.ip,
                    camera.onvif_port,
                )
                onvif_info = discovered
                onvif_available = bool(
                    ((discovered.get("ptz") or {}).get("profile_token"))
                )
                with _state_lock:
                    services = dict(_state.get("services") or {})
                services["onvif"] = {
                    "port": camera.onvif_port,
                    "reachable": bool(discovered.get("reachable")),
                    "source": "ptz_lazy_discovery",
                }
                update_state(
                    onvif_info=discovered,
                    ptz_onvif_available=onvif_available,
                    services=services,
                )
            except Exception as exc:
                onvif_error = redact_secrets(exc)
                with _state_lock:
                    services = dict(_state.get("services") or {})
                services["onvif"] = {
                    "port": camera.onvif_port,
                    "reachable": False,
                    "source": "ptz_lazy_discovery",
                }
                update_state(
                    ptz_onvif_available=False,
                    ptz_last_error=str(onvif_error),
                    services=services,
                )

        # Prefer ONVIF only when the lazy discovery produced a usable PTZ
        # profile. A failed move is cooled down briefly and falls back to CGI.
        if (
            direction != "stop"
            and onvif_available
            and time.monotonic() >= _ptz_onvif_disabled_until
        ):
            try:
                onvif_result = onvif_continuous_move(
                    camera.ip,
                    camera.onvif_port,
                    onvif_info,
                    direction=direction,
                    speed=speed,
                    duration_ms=duration_ms,
                )
                if (onvif_result.get("start") or {}).get("accepted"):
                    update_state(
                        ptz_moving=False,
                        ptz_last_transport="onvif",
                        ptz_last_error=None,
                    )
                    return jsonify({
                        "ok": True,
                        "transport": "onvif",
                        "speed": speed,
                        "duration_ms": duration_ms,
                        "result": onvif_result,
                    })
                onvif_error = (
                    (onvif_result.get("start") or {}).get("fault")
                    or (onvif_result.get("start") or {}).get("error")
                    or "ONVIF ContinuousMove was not accepted"
                )
            except Exception as exc:
                onvif_error = redact_secrets(exc)

            _ptz_onvif_disabled_until = time.monotonic() + 60.0

        result = camera.command(direction)
        _record_auth_success()
        transport = (
            "cgi-fallback"
            if direction != "stop" and onvif_available
            else "cgi"
        )
        if direction == "stop" and previous_transport == "onvif":
            transport = "cgi-stop"
        update_state(
            ptz_moving=direction != "stop",
            ptz_last_transport=transport,
            ptz_last_error=str(onvif_error) if onvif_error else None,
        )
        return jsonify({
            "ok": True,
            "transport": transport,
            "speed": None,
            "result": result,
            "onvif_error": str(onvif_error) if onvif_error else None,
        })
    except JooanAuthError as exc:
        safe_error = redact_secrets(exc)
        preserved = _record_auth_rejection(safe_error)
        if preserved:
            return jsonify({
                "error": "Camera CGI temporarily rejected the request",
                "authentication_preserved": True,
            }), 503
        return jsonify({"error": safe_error, "authentication_preserved": False}), 401
    except Exception as exc:
        safe_error = redact_secrets(exc)
        update_state(last_error=safe_error)
        return jsonify({"error": safe_error}), 502
    finally:
        _camera_io_lock.release()


@app.get("/api/video/<stream>")
def video(stream: str):
    if stream not in {"ch00_1", "ch01_1"}:
        return jsonify({"error": "Only the camera substreams are allowed"}), 400
    with _state_lock:
        ready = _state.get("online") and _state.get("authenticated")
    if not ready:
        return jsonify({"error": "Camera session is not ready"}), 503
    if not _snapshot_lock.acquire(blocking=False):
        return jsonify({"error": "A snapshot is still running"}), 409
    try:
        if _video_active.is_set():
            return jsonify({"error": "Stop the current video before opening another lens"}), 409
        _video_active.set()
    finally:
        _snapshot_lock.release()

    process = None
    closed = False

    def close_video():
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            if process is not None:
                try:
                    process.terminate()
                except OSError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
                finally:
                    process.stdout.close()
        finally:
            _video_active.clear()

    try:
        if not _camera_io_lock.acquire(blocking=False):
            close_video()
            return jsonify({"error": "Camera control is busy; try again"}), 409
        try:
            camera = get_camera()
            username, password = camera.get_rtsp_credentials()
            url = camera.build_rtsp_url_path("/live/" + stream, username, password)
            process = start_substream_video(url)
        finally:
            _camera_io_lock.release()
        initial = b""
        codec = None
        while len(initial) < 65536:
            chunk = process.stdout.read(4096)
            if not chunk:
                break
            initial += chunk
            offset = initial.find(b"avcC")
            if offset >= 0 and len(initial) >= offset + 8 and initial[offset + 4] == 1:
                codec = "avc1." + initial[offset + 5:offset + 8].hex()
                break
        if codec is None:
            raise ValueError("Substream did not provide H.264 initialization")

        def chunks():
            try:
                yield initial
                while chunk := process.stdout.read(16384):
                    yield chunk
            finally:
                close_video()

        response = Response(chunks(), mimetype="video/mp4", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Video-Codec": codec,
        })
        response.call_on_close(close_video)
        return response
    except Exception:
        close_video()
        _LOGGER.warning("Could not open the original H.264 camera substream")
        return jsonify({"error": "Original H.264 substream unavailable; use snapshots"}), 502


def _snapshot_cache_key(stream: str) -> tuple[str, int, str]:
    config = load_config()
    return (
        str(config.get("camera_ip", "")),
        int(config.get("rtsp_port", 554)),
        stream,
    )


def _capture_snapshot_with_fallback(
    stream: str,
    *,
    ptz_preview: bool = False,
) -> tuple[bytes, bool]:
    """Capture one frame and keep a short-lived last-good image.

    Normal snapshots share the camera I/O lock with PTZ control.
    PTZ preview frames deliberately bypass that lock so a slow FFmpeg capture
    can never delay a STOP command. The snapshot lock still prevents multiple
    RTSP captures from being opened by this App at the same time.
    """
    key = _snapshot_cache_key(stream)
    with _snapshot_lock:
        now = time.monotonic()
        cached_entry = _snapshot_cache.get(key)
        cached = None
        if cached_entry is not None:
            cached_at, cached_image = cached_entry
            if now - cached_at <= SNAPSHOT_CACHE_TTL:
                cached = cached_image
            else:
                _snapshot_cache.pop(key, None)

        if _video_active.is_set():
            if cached is not None:
                return cached, True
            raise RuntimeError("Stop video before requesting a new snapshot")

        camera_lock_acquired = False
        if not ptz_preview:
            camera_lock_acquired = _camera_io_lock.acquire(timeout=CAMERA_IO_LOCK_TIMEOUT)
            if not camera_lock_acquired:
                if cached is not None:
                    return cached, True
                raise RuntimeError("Camera is busy with another operation")

        try:
            image = get_camera().snapshot(stream)
        except Exception:
            if cached is not None:
                return cached, True
            raise
        finally:
            if camera_lock_acquired:
                _camera_io_lock.release()

        _snapshot_cache[key] = (time.monotonic(), image)
        return image, False


@app.get("/api/snapshot/<stream>")
def snapshot(stream: str):
    try:
        ptz_preview = request.args.get("ptz") == "1"
        image, stale = _capture_snapshot_with_fallback(
            stream,
            ptz_preview=ptz_preview,
        )
        return Response(
            image,
            mimetype="image/jpeg",
            headers={
                "Cache-Control": "no-store, max-age=0",
                "X-JOOAN-Snapshot": "stale" if stale else "fresh",
            },
        )
    except Exception as exc:
        _LOGGER.warning("Snapshot failed for %s: %s", stream, redact_secrets(exc))
        return jsonify({"error": "Snapshot unavailable for this local stream"}), 502


if __name__ == "__main__":
    start_validation()
    app.run(host="0.0.0.0", port=8099)
