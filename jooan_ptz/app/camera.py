from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urljoin

import requests

from probe import capture_snapshot, icmp_probe, onvif_utc_time

_LOGGER = logging.getLogger("jooan_ptz.camera")

FEATURE_KEY_CODEC = "10007"
FEATURE_KEY_LENS_MODE = "10008"
FEATURE_KEY_PLAYBACK_SPEED = "10043"
FEATURE_VALUE_DOUBLE_LENS = "double"
RTSP_CREDENTIAL_TTL = 300.0
CLOCK_TOLERANCE_SECONDS = 5.0
CAMERA_UTC_OFFSETS = frozenset(
    [f"UTC-{hour:02}:00" for hour in range(1, 13)]
    + [f"UTC+{hour:02}:00" for hour in range(13)]
    + ["UTC-04:30", "UTC-03:30", "UTC+03:30", "UTC+04:30", "UTC+05:30",
       "UTC+05:45", "UTC+06:30", "UTC+09:30"]
)

_rtsp_credential_lock = threading.Lock()
_rtsp_credential_cache: dict[tuple[str, int, str, str], tuple[float, str, str]] = {}

# Only fields observed in local get_deviceFeatures captures and considered safe
# to expose in the read-only UI. Unknown properties are deliberately not returned.
SAFE_PROPERTY_KEYS = {
    "SupportFormatProg",
    "alarm_light_mode",
    "alarm_light_schedule",
    "alarm_light_switch",
    "alarmsoundselect",
    "audiosensitive",
    "autotrack",
    "buzzer",
    "definition",
    "device_id",
    "device_ip",
    "device_mac",
    "device_model",
    "device_version",
    "flipmirror",
    "floodlight",
    "from_type",
    "lastformattime",
    "led",
    "light_schedule",
    "md_enable",
    "mdarea",
    "mdsensitivity",
    "msgpush_enable",
    "msgpush_schedule",
    "newflood_light_schedule",
    "newmsg_push_schedule",
    "newrecord_schedule",
    "pdarea",
    "person_detect",
    "person_track_enable",
    "powerfrequency",
    "ptz_covre_status",
    "ptz_hide_mode",
    "ptz_hide_schedule",
    "qualitymode",
    "recloopnum",
    "record_enable",
    "record_schedule",
    "record_type",
    "recordechannel",
    "rectype",
    "resolution",
    "sdcard_excepreason",
    "sdcard_free",
    "sdcard_status",
    "sdcard_total",
    "solution",
    "sound_alarm_schedule",
    "sub_md_enable",
    "sub_mdarea",
    "sub_mdsensitivity",
    "timezone",
    "vehicle_detect",
    "video_standard_red",
    "week",
    "yellowlight",
}

RTSP_PATH_CANDIDATES = (
    # Main streams first. These two paths were previously confirmed manually
    # on the tested dual-lens JA-A12 and should not compete with substream
    # probes for the camera's limited RTSP session capacity.
    "/live/ch00_0",
    "/live/ch01_0",
    "/live/ch00_1",
    "/live/ch01_1",
)

RTSP_DISCOVERED_PATH_RE = re.compile(
    r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{1,160}$"
)

class JooanCameraError(Exception):
    """Base error for local JOOAN communication."""


class JooanAuthError(JooanCameraError):
    """Raised when the camera rejects the configured credentials."""


class JooanNetworkError(JooanCameraError):
    """Raised when a local camera request fails."""


@dataclass(slots=True)
class DeviceInfo:
    device_id: str | None = None
    model: str | None = None
    mac: str | None = None
    firmware_version: str | None = None
    timezone: str | None = None
    channel_count: int = 1
    sdcard_total_mb: int | None = None
    sdcard_free_mb: int | None = None
    safe_properties: dict | None = None
    device_features: dict | None = None
    local_state: dict | None = None
    capabilities: dict | None = None

    def as_dict(self) -> dict:
        return {
            "model": self.model,
            "firmware_version": self.firmware_version,
            "timezone": self.timezone,
            "channel_count": self.channel_count,
        }


def redact_secrets(value: object) -> str:
    """Remove camera/RTSP credentials from messages before logging or returning them."""
    text = str(value)
    text = re.sub(r"([?&]userkey=)[^&\s'\"]+", r"\1<redacted>", text, flags=re.I)
    text = re.sub(
        r"([?&](?:key|password|AuthKey|authcode)=)[^&\s'\"]+",
        r"\1<redacted>",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"(rtsp://[^:/@\s]+:)[^@\s]+(@)",
        r"\1<redacted>\2",
        text,
        flags=re.I,
    )
    text = re.sub(
        r'("(?:key|password|AuthKey|userkey|device_pwd|security_password|authcode)"\s*:\s*")[^"]*(")',
        r"\1<redacted>\2",
        text,
        flags=re.I,
    )
    return text

def _to_int(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_properties(properties: dict) -> dict:
    return {key: properties[key] for key in SAFE_PROPERTY_KEYS if key in properties}


def _state_from_properties(properties: dict) -> dict:
    keys = (
        "sdcard_status",
        "sdcard_excepreason",
        "record_enable",
        "record_type",
        "recordechannel",
        "md_enable",
        "mdsensitivity",
        "mdarea",
        "sub_md_enable",
        "sub_mdsensitivity",
        "sub_mdarea",
        "autotrack",
        "person_track_enable",
        "person_detect",
        "vehicle_detect",
        "pdarea",
        "led",
        "floodlight",
        "yellowlight",
        "video_standard_red",
        "flipmirror",
        "ptz_covre_status",
        "ptz_hide_mode",
        "msgpush_enable",
        "audiosensitive",
        "buzzer",
        "qualitymode",
        "powerfrequency",
    )
    return {key: properties.get(key) for key in keys if key in properties}


def _capabilities(properties: dict, features: dict) -> dict:
    return {
        "codec": features.get(FEATURE_KEY_CODEC),
        "lens_mode": features.get(FEATURE_KEY_LENS_MODE),
        "dual_lens": features.get(FEATURE_KEY_LENS_MODE) == FEATURE_VALUE_DOUBLE_LENS,
        "playback_fast_forward": features.get(FEATURE_KEY_PLAYBACK_SPEED),
        "motion_detection": "md_enable" in properties,
        "secondary_motion_detection": "sub_md_enable" in properties,
        "automatic_tracking": "autotrack" in properties,
        "person_tracking": "person_track_enable" in properties,
        "person_detection": "person_detect" in properties,
        "vehicle_detection": "vehicle_detect" in properties,
        "recording": "record_enable" in properties,
        "sdcard": "sdcard_status" in properties or "sdcard_total" in properties,
        "led": "led" in properties,
        "floodlight": "floodlight" in properties,
        "yellow_light": "yellowlight" in properties,
        "video_standard_red": "video_standard_red" in properties,
        "ptz_hide": "ptz_hide_mode" in properties,
        "schedules": any(
            key in properties
            for key in (
                "record_schedule",
                "newrecord_schedule",
                "light_schedule",
                "newflood_light_schedule",
                "ptz_hide_schedule",
                "msgpush_schedule",
                "newmsg_push_schedule",
                "sound_alarm_schedule",
            )
        ),
    }


class JooanCamera:
    """Local-only client for JOOAN HTTP/RTSP/ONVIF endpoints."""

    def __init__(
        self,
        ip: str,
        username: str,
        password: str,
        *,
        http_port: int = 80,
        features_port: int = 9898,
        rtsp_port: int = 554,
        onvif_port: int = 8899,
        timeout: float = 5.0,
        debug: bool = False,
    ):
        self.ip = self._validate_local_ip(ip)
        self.username = username.strip() or "admin"
        self.password = password
        self.http_port = int(http_port)
        self.features_port = int(features_port)
        self.rtsp_port = int(rtsp_port)
        self.onvif_port = int(onvif_port)
        self.timeout = timeout
        self.debug = debug
        self.userkey = hashlib.md5(password.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_local_ip(value: str) -> str:
        raw = (value or "").strip()
        if not raw:
            raise ValueError("Camera IP is not configured")
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise ValueError(
                "Camera address must be a literal private/local IP address; hostnames are not accepted"
            ) from exc

        if addr.is_unspecified or addr.is_loopback or addr.is_multicast:
            raise ValueError("Camera IP must point to a LAN device")

        if addr.version == 4:
            allowed = any(
                addr in ipaddress.ip_network(network)
                for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
            )
        else:
            allowed = any(
                addr in ipaddress.ip_network(network)
                for network in ("fc00::/7", "fe80::/10")
            )

        if not allowed:
            raise ValueError(
                "Camera IP is not RFC1918/ULA/link-local. This app intentionally blocks public Internet targets"
            )
        return raw

    @property
    def _url_host(self) -> str:
        return f"[{self.ip}]" if ":" in self.ip else self.ip

    @property
    def base_url(self) -> str:
        return f"http://{self._url_host}:{self.http_port}"

    def _debug_log(self, message: str, *args) -> None:
        if self.debug:
            _LOGGER.info(message, *args)

    @staticmethod
    def _safe_url(url: str) -> str:
        return redact_secrets(url)

    def _get(
        self,
        endpoint: str,
        params=None,
        *,
        authenticated: bool = True,
        port: int | None = None,
    ):
        # The OEM tunnel parser needs a query separator after singleCMD's JSON.
        query = dict(params or {})
        if authenticated:
            query.update({"userid": self.username, "userkey": self.userkey})

        base = self.base_url if port is None else f"http://{self._url_host}:{port}"
        url = urljoin(base + "/", endpoint.lstrip("/"))
        prepared = requests.Request("GET", url, params=query).prepare().url or url
        self._debug_log("REQUEST: GET %s", self._safe_url(prepared))

        try:
            # Use a short-lived Session so environment HTTP(S)_PROXY settings
            # can never route private camera traffic outside the LAN. The
            # response body is eagerly loaded before the Session is closed.
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(
                    url,
                    params=query,
                    timeout=self.timeout,
                    headers={"Connection": "close"},
                    allow_redirects=False,
                )
                _ = response.content
        except requests.RequestException as exc:
            raise JooanNetworkError(
                f"Request to {endpoint} failed: {redact_secrets(exc)}"
            ) from None

        self._debug_log("RESPONSE: HTTP %s %s", response.status_code, endpoint)
        if 300 <= response.status_code < 400:
            raise JooanNetworkError("Camera HTTP redirects are not allowed")
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise JooanNetworkError(
                f"Camera returned HTTP {response.status_code} for {endpoint}"
            ) from exc
        return response


    @staticmethod
    def _parse_camera_response(text: str) -> dict:
        raw = text.strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None

        if isinstance(data, dict):
            return data

        match = re.search(r"<h2>\s*(\{.*?\})\s*</h2>", raw, re.IGNORECASE | re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass

        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                pass

        raise JooanCameraError("Camera returned a response without recognizable JSON")

    @staticmethod
    def _check_auth(data: dict) -> dict:
        result = str(data.get("result") or "")
        if result in {"error_passwd", "error_no_user"}:
            raise JooanAuthError(
                "Camera rejected or did not accept the configured CGI authentication"
            )
        return data

    def _goform(self, endpoint: str, params=None) -> dict:
        response = self._get(endpoint, params=params, authenticated=True)
        return self._check_auth(self._parse_camera_response(response.text))

    def command(self, direction: str) -> dict:
        # Deliberate allowlist. Never turn this into a generic singleCMD proxy.
        allowed = {"up", "down", "left", "right", "stop"}
        if direction not in allowed:
            raise ValueError("Unsupported PTZ command")
        return self._goform("/goform/SingleHandlebyCommand", {"singleCMD": direction})

    def check_auth(self) -> dict:
        """Validate CGI credentials with the already-confirmed PTZ endpoint."""
        return self.command("stop")

    def _preset_request(self, command, **fields):
        payload = json.dumps({"cmd": command, **fields}, separators=(",", ":"))
        ack = self._goform("/goform/getOtherSetttings", {
            "singleCMD": "APModelByMqttProtocol|mqttData=" + payload,
        })
        if (ack.get("cmd") != command or type(ack.get("status")) is not int
                or ack["status"] != 0):
            raise JooanCameraError("A câmera recusou o pedido de preset. Confira as vagas e se a posição já existe.")
        return ack

    def _position(self):
        data = self._goform("/goform/SingleHandlebyCommand", {"singleCMD": "getptzposition"})
        if data.get("result") not in ("success", "successful", "ok") or any(
            type(data.get(k)) is not int for k in ("x", "y", "x_max", "y_max")
        ) or not (0 <= data["x"] <= data["x_max"] and 0 <= data["y"] <= data["y_max"]):
            raise JooanCameraError("Leitura de posição inválida.")
        return data["x"], data["y"]

    def _home_preset(self):
        slots = self._preset_request(66486).get("ptz_coordinate")
        if not isinstance(slots, list) or len(slots) > 6:
            raise JooanCameraError("Lista de presets inválida.")
        home = None
        seen = set()
        for slot in slots:
            number = slot.get("coordinateID") if isinstance(slot, dict) else None
            if type(number) is not int or not 0 <= number < 6 or number in seen:
                raise JooanCameraError("Identificador de preset inválido.")
            seen.add(number)
            if not isinstance(slot.get("name"), str):
                raise JooanCameraError("Nome de preset inválido.")
            match = re.fullmatch(r"HA-Home-(\d{1,6})-(\d{1,6})", slot["name"], re.ASCII)
            if match:
                if home is not None:
                    raise JooanCameraError("Há duas referências HA-Home. Revise os presets na câmera.")
                home = number, tuple(map(int, match.groups()))
        return home

    def home_position(self, action):
        info = self.get_device_features()
        if info.model != "JA-A12" or info.firmware_version != "84025202":
            raise JooanCameraError("A posição de referência exige JA-A12 com firmware .114.")
        home = self._home_preset()
        if action == "clear":
            if home:
                self._preset_request(66490, ptz_coordinate=[{"coordinateID": home[0]}])
                if self._home_preset() is not None:
                    raise JooanCameraError("A remoção da referência não foi confirmada.")
            return "empty"
        if home is None and action != "save":
            return "empty"
        position = self._position()
        if action == "save":
            if home is not None:
                if home[1] == position:
                    return "aligned"
                raise JooanCameraError("Remova a referência anterior antes de salvar a nova.")
            x, y = position
            ack = self._preset_request(66485, name=f"HA-Home-{x}-{y}")
            if (type(ack.get("coordinateID")) is not int
                    or self._home_preset() != (ack["coordinateID"], position)
                    or self._position() != position):
                raise JooanCameraError("Referência não confirmada. Confira a posição antes de ativar o retorno.")
            return "aligned"
        if position == home[1]:
            return "aligned"
        if action == "verify":
            return "missed"
        if action != "restore":
            raise ValueError("Unknown home action")
        self._preset_request(66491, coordinateID=home[0])
        return "returning"

    def synchronize_time(self, utc_offset: str = "camera") -> dict:
        """Correct UTC on the validated .114 firmware, then independently read back."""
        if not isinstance(utc_offset, str) or (utc_offset != "camera" and utc_offset not in CAMERA_UTC_OFFSETS):
            raise ValueError("Unsupported camera UTC offset")
        info = self.get_device_features()
        if info.model != "JA-A12" or info.firmware_version != "84025202":
            return {"status": "unsupported"}

        def drift() -> float:
            before = time.time()
            camera_utc = onvif_utc_time(self.ip, self.onvif_port, timeout=self.timeout)
            after = time.time()
            if not 0 <= after - before <= CLOCK_TOLERANCE_SECONDS:
                raise JooanCameraError("UTC clock read was too slow or system time changed")
            return camera_utc.timestamp() - (before + after) / 2

        difference = drift()
        epoch = int(time.time())
        if not 1514764800 <= epoch <= 2147483647:
            raise JooanCameraError("System UTC is outside the camera range (2018-2038)")
        if utc_offset != "camera":
            selected_zone = utc_offset.replace("UTC", "GMT", 1)
            if info.timezone != selected_zone:
                payload = json.dumps({"cmd": 66357, "value": selected_zone}, separators=(",", ":"))
                ack = self._goform("/goform/getOtherSetttings", {
                    "singleCMD": "APModelByMqttProtocol|mqttData=" + payload,
                })
                if any(type(ack.get(key)) is not int or ack[key] != value
                       for key, value in (("cmd", 66357), ("status", 0))):
                    raise JooanCameraError("Camera did not acknowledge the timezone request")
                info = self.get_device_features()
                if info.timezone != selected_zone:
                    raise JooanCameraError("Camera timezone adjustment was not confirmed by readback")
                difference = drift()
        if abs(difference) <= CLOCK_TOLERANCE_SECONDS:
            return {"status": "in_sync", "drift_seconds": round(difference, 2),
                    "timezone": info.timezone}
        epoch = int(time.time())
        if not 1514764800 <= epoch <= 2147483647:
            raise JooanCameraError("System UTC is outside the camera range (2018-2038)")
        # Epoch is already UTC. Never apply the camera's display timezone here.
        payload = json.dumps({"cmd": 66482, "value": epoch}, separators=(",", ":"))
        ack = self._goform("/goform/getOtherSetttings", {
            "singleCMD": "APModelByMqttProtocol|mqttData=" + payload,
        })
        if any(type(ack.get(key)) is not int or ack[key] != value
               for key, value in (("cmd", 66482), ("status", 0), ("value", epoch))):
            raise JooanCameraError("Camera did not acknowledge the UTC clock request")
        actual = drift()
        if abs(actual) > CLOCK_TOLERANCE_SECONDS:
            raise JooanCameraError("UTC clock adjustment was not confirmed by ONVIF readback")
        if utc_offset != "camera" and self.get_device_features().timezone != selected_zone:
            raise JooanCameraError("Configured timezone changed during UTC adjustment")
        return {"status": "synchronized", "drift_seconds": round(actual, 2),
                "previous_drift_seconds": round(difference, 2), "timezone": info.timezone}

    def get_device_features(self) -> DeviceInfo:
        response = self._get(
            "/get",
            {"singleCMD": "get_deviceFeatures"},
            authenticated=False,
            port=self.features_port,
        )
        data = self._parse_camera_response(response.text)
        properties = data.get("properties") or {}
        features = data.get("deviceFeatures") or {}
        if not isinstance(properties, dict):
            properties = {}
        if not isinstance(features, dict):
            features = {}

        lens_mode = features.get(FEATURE_KEY_LENS_MODE)
        channel_count = 2 if lens_mode == FEATURE_VALUE_DOUBLE_LENS else 1
        if lens_mode not in (FEATURE_VALUE_DOUBLE_LENS, "single", None):
            _LOGGER.warning(
                "Unknown deviceFeatures[%s]=%r; assuming one camera channel",
                FEATURE_KEY_LENS_MODE,
                lens_mode,
            )

        return DeviceInfo(
            model=properties.get("device_model"),
            firmware_version=(str(properties["device_version"])
                              if properties.get("device_version") is not None else None),
            timezone=properties.get("timezone"),
            channel_count=channel_count,
            safe_properties={}, device_features={}, local_state={}, capabilities={},
        )

    def get_rtsp_credentials(self, *, force: bool = False) -> tuple[str, str]:
        """Return RTSP credentials with a short in-memory cache.

        Snapshot refresh used to call RtspConf for every JPEG. On constrained
        firmware that creates unnecessary HTTP load. Cache is process-local,
        keyed by camera/config credentials and never exposed to the UI.
        """
        cache_key = (self.ip, self.http_port, self.username, self.userkey)
        now = time.monotonic()
        if not force:
            with _rtsp_credential_lock:
                cached = _rtsp_credential_cache.get(cache_key)
                if cached and now - cached[0] < RTSP_CREDENTIAL_TTL:
                    return cached[1], cached[2]

        data = self._goform("/goform/getOtherSetttings", {"singleCMD": "RtspConf"})
        credentials = (
            str(data.get("user") or self.username),
            str(data.get("key") or self.password),
        )
        with _rtsp_credential_lock:
            _rtsp_credential_cache[cache_key] = (now, *credentials)
        return credentials

    def build_rtsp_url_path(
        self,
        path: str,
        username: str,
        password: str,
        *,
        discovered: bool = False,
    ) -> str:
        if path not in RTSP_PATH_CANDIDATES:
            if (
                not discovered
                or not RTSP_DISCOVERED_PATH_RE.fullmatch(path)
                or ".." in path
            ):
                raise ValueError("Unsupported RTSP path")
        user = quote(username, safe="")
        key = quote(password, safe="")
        return f"rtsp://{user}:{key}@{self._url_host}:{self.rtsp_port}{path}"


    def heartbeat(self) -> dict:
        """Very cheap background liveness check using ICMP only."""
        probe = icmp_probe(self.ip, timeout=1.5)
        return {
            "online": probe.get("online"),
            "method": probe.get("method", "icmp"),
            "error": probe.get("error"),
        }

    def snapshot(self, stream: str) -> bytes:
        path = stream if stream.startswith("/") else f"/live/{stream}"
        if path not in RTSP_PATH_CANDIDATES:
            raise ValueError("Unsupported RTSP stream")
        username, password = self.get_rtsp_credentials()
        return capture_snapshot(self.build_rtsp_url_path(path, username, password))

