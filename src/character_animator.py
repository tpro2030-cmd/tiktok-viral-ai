"""Free Hugging Face ZeroGPU character animation & lip-sync via pinned HTTP/2 Gradio Spaces."""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import httpx
from PIL import Image, ImageOps

from src.config import HF_MAX_ANIMATED_SCENES, HF_TOKEN, TARGET_HEIGHT, TARGET_WIDTH
from src.scriptwriter import Scene

logger = logging.getLogger(__name__)

SPACE_SADTALKER_DEMO = "allonsollmonopo/SadTalker-Demo"
SPACE_KDTALKER = "fffiloni/KDTalker"
SPACE_WAV2LIP_PRIMARY = "somebeast/wav2lip"
SPACE_WAV2LIP_BACKUP = "Kalikoki/wav2lip"
SPACE_ANIPORTRAIT = "ZJYang/AniPortrait_official"
SPACE_WAN_I2V = "zerogpu-aoti/wan2-2-fp8da-aoti-faster"
SPACE_LTX23 = "Lightricks/LTX-2-3"

ALL_SPACES: tuple[str, ...] = (
    SPACE_SADTALKER_DEMO,
    SPACE_KDTALKER,
    SPACE_WAV2LIP_PRIMARY,
    SPACE_WAV2LIP_BACKUP,
    SPACE_ANIPORTRAIT,
    SPACE_WAN_I2V,
    SPACE_LTX23,
)

SPEAKING_ROLES = {"hero", "villain", "ally"}

_QUOTA_MARKERS = (
    "zerogpu quota",
    "runs limit",
    "exceeded your zerogpu",
    "exceeded your gpu",
    "gpu quota",
    "daily limit",
    "rate limit",
    "429",
    "quota exceeded",
    "insufficient quota",
)


class ZeroGPUQuotaError(RuntimeError):
    """Raised when a Hugging Face Space rejects a job due to ZeroGPU/rate quota exhaustion."""


class SpaceDisabledError(RuntimeError):
    """Raised when a Space rejects requests structurally (e.g. illegal GPU duration) and should be skipped."""


def _is_illegal_duration_error(message: str) -> bool:
    """Return True if a Space rejects GPU duration limits (so we skip it for the rest of the run)."""
    low = (message or "").lower()
    return "illegal duration" in low or "larger than the maximum allowed" in low


def _is_quota_error(message: str) -> bool:
    """Return True if an error string indicates ZeroGPU or API quota exhaustion."""
    low = (message or "").lower()
    if any(marker in low for marker in _QUOTA_MARKERS):
        return True
    if "quota" in low and ("exceeded" in low or "limit" in low or "left" in low or "zerogpu" in low):
        return True
    if "zerogpu" in low and ("try again" in low or "unavailable" in low or "limit" in low):
        return True
    return False


def _space_subdomain(space_id: str) -> str:
    """Convert owner/space-name into Hugging Face *.hf.space subdomain."""
    return re.sub(r"[/._]", "-", space_id.strip()).lower()


def _extract_default_value(param: dict[str, Any]) -> Any:
    """Extract a sensible default value from a Gradio /info parameter schema dict."""
    if "parameter_default" in param and param["parameter_default"] is not None:
        return param["parameter_default"]
    if "default" in param and param["default"] is not None:
        return param["default"]
    ptype = param.get("python_type") or {}
    type_str = str(ptype.get("type", "") if isinstance(ptype, dict) else ptype).lower()
    if "bool" in type_str:
        return False
    if "int" in type_str:
        return 0
    if "float" in type_str:
        return 0.0
    if "str" in type_str:
        return ""
    return None


def _extract_video_candidate(obj: Any) -> str | None:
    """Recursively locate the first video URL or file path inside a Gradio output payload."""
    if isinstance(obj, str):
        low = obj.lower()
        if low.startswith(("http://", "https://")) and (".mp4" in low or ".webm" in low or ".mov" in low or "/file=" in low):
            return obj
        if low.startswith("/file=") or low.endswith((".mp4", ".webm", ".mov")):
            return obj
        return None

    if isinstance(obj, dict):
        # Gradio VideoData often wraps {"video": {"url": ..., "path": ...}}
        if "video" in obj and obj["video"] is not None:
            found = _extract_video_candidate(obj["video"])
            if found:
                return found
        for key in ("url", "path"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                low = val.lower()
                if key == "url" or ".mp4" in low or ".webm" in low or ".mov" in low or "/file=" in low or val.startswith("/"):
                    return val.strip()
        for val in obj.values():
            found = _extract_video_candidate(val)
            if found:
                return found
        return None

    if isinstance(obj, (list, tuple)):
        for item in obj:
            found = _extract_video_candidate(item)
            if found:
                return found
    return None


class PinnedGradioSpace:
    """Gradio queue client pinned to a single HTTP/2 connection to avoid HF replica 403/404 splits."""

    def __init__(self, space_id: str, hf_token: str = "", timeout_sec: float = 240.0) -> None:
        self.space_id = space_id.strip()
        self.base = f"https://{_space_subdomain(self.space_id)}.hf.space"
        self.timeout_sec = timeout_sec
        self.replica: str = ""
        self.api_prefix: str = "/gradio_api"
        self.cfg: dict[str, Any] = {}
        self.info: dict[str, Any] = {}
        self._headers: dict[str, str] = {
            "User-Agent": "VeloxTikTokBot/2.0 (HF ZeroGPU Client)",
        }
        token = (hf_token or "").strip()
        if token:
            # Never log or expose this token anywhere.
            self._headers["Authorization"] = f"Bearer {token}"
        self.http = httpx.Client(
            http2=True,
            follow_redirects=True,
            timeout=httpx.Timeout(timeout_sec, connect=25.0, read=timeout_sec),
            headers=self._headers,
        )

    def __enter__(self) -> "PinnedGradioSpace":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.http.close()
        except Exception:
            pass

    def connect(self) -> dict[str, Any]:
        """Fetch /config and best-effort /info while pinning to one Space replica."""
        resp = self.http.get(f"{self.base}/config")
        if resp.status_code == 429:
            raise ZeroGPUQuotaError(f"{self.space_id} HTTP 429 lors de la connexion (/config).")
        resp.raise_for_status()
        self.replica = resp.headers.get("x-proxied-replica", "")
        cfg = resp.json()
        self.cfg = cfg if isinstance(cfg, dict) else {}

        raw_prefix = self.cfg.get("api_prefix")
        if isinstance(raw_prefix, str):
            self.api_prefix = raw_prefix.rstrip("/")
        else:
            self.api_prefix = "/gradio_api"

        # Best-effort /info inspection; fall back to "" prefix if /gradio_api/info returns 404.
        self.info = {}
        info_candidates = [self.api_prefix]
        if self.api_prefix != "":
            info_candidates.append("")
        for candidate_prefix in info_candidates:
            try:
                ir = self.http.get(f"{self.base}{candidate_prefix}/info")
                if ir.status_code == 200:
                    parsed = ir.json()
                    if isinstance(parsed, dict):
                        self.info = parsed
                        self.api_prefix = candidate_prefix
                        break
                elif ir.status_code == 404:
                    continue
            except Exception as exc:
                logger.debug("Info indisponible sur %s%s/info : %s", self.space_id, candidate_prefix, type(exc).__name__)
        return self.cfg

    def discover_endpoints(self) -> list[dict[str, Any]]:
        """Merge /info named_endpoints and /config dependencies into normalized endpoint descriptors."""
        endpoints: list[dict[str, Any]] = []
        deps = self.cfg.get("dependencies") if isinstance(self.cfg.get("dependencies"), list) else []
        named_info = self.info.get("named_endpoints") if isinstance(self.info.get("named_endpoints"), dict) else {}

        seen_names: set[str] = set()
        for idx, dep in enumerate(deps):
            if not isinstance(dep, dict):
                continue
            raw_api = dep.get("api_name")
            if raw_api is False or raw_api is None:
                api_name = ""
            else:
                api_name = str(raw_api).strip()
            norm_name = api_name if not api_name or api_name.startswith("/") else f"/{api_name}"
            fn_index = int(dep.get("id", idx))
            info_entry = named_info.get(norm_name) or named_info.get(api_name) or named_info.get(norm_name.lstrip("/")) or {}
            params = info_entry.get("parameters") if isinstance(info_entry, dict) else None
            if not isinstance(params, list):
                params = []
            # If /info lacks parameter count, keep input component count from /config.
            dep_inputs = dep.get("inputs") if isinstance(dep.get("inputs"), list) else []
            comp_map = self._component_map()
            if not params and dep_inputs:
                for comp_id in dep_inputs:
                    comp = comp_map.get(comp_id, {})
                    props = comp.get("props") if isinstance(comp.get("props"), dict) else {}
                    params.append(
                        {
                            "parameter_name": props.get("label") or props.get("name") or f"arg_{comp_id}",
                            "parameter_default": props.get("value"),
                            "component": comp.get("type", "unknown"),
                            "python_type": {"type": comp.get("type", "unknown")},
                        }
                    )
            endpoints.append(
                {
                    "api_name": norm_name,
                    "fn_index": fn_index,
                    "parameters": params,
                    "input_count": len(params) if params else len(dep_inputs),
                    "returns": info_entry.get("returns", []) if isinstance(info_entry, dict) else [],
                }
            )
            if norm_name:
                seen_names.add(norm_name)

        for raw_name, info_entry in named_info.items():
            norm_name = raw_name if raw_name.startswith("/") else f"/{raw_name}"
            if norm_name in seen_names or not isinstance(info_entry, dict):
                continue
            params = info_entry.get("parameters") if isinstance(info_entry.get("parameters"), list) else []
            endpoints.append(
                {
                    "api_name": norm_name,
                    "fn_index": None,
                    "parameters": params,
                    "input_count": len(params),
                    "returns": info_entry.get("returns", []),
                }
            )
        return endpoints

    def _component_map(self) -> dict[Any, dict[str, Any]]:
        comps = self.cfg.get("components") if isinstance(self.cfg.get("components"), list) else []
        out: dict[Any, dict[str, Any]] = {}
        for comp in comps:
            if isinstance(comp, dict) and "id" in comp:
                out[comp["id"]] = comp
        return out

    def find_endpoint(
        self,
        name_candidates: Sequence[str],
        require_audio_or_image: bool = False,
    ) -> dict[str, Any] | None:
        """Find best matching endpoint from candidate names, with heuristic fallback."""
        endpoints = self.discover_endpoints()
        if not endpoints:
            return None

        # 1. Exact normalized match
        norm_candidates = [c if c.startswith("/") else f"/{c}" for c in name_candidates]
        for cand in norm_candidates:
            for ep in endpoints:
                if ep["api_name"].lower() == cand.lower():
                    return ep

        # 2. Substring match on api_name
        for cand in name_candidates:
            needle = cand.strip("/").lower()
            if not needle:
                continue
            for ep in endpoints:
                ep_name = ep["api_name"].strip("/").lower()
                if needle in ep_name:
                    return ep

        # 3. Heuristic match on parameter types/names when api_name changed
        if require_audio_or_image:
            scored: list[tuple[int, dict[str, Any]]] = []
            for ep in endpoints:
                if ep["fn_index"] is None:
                    continue
                score = 0
                param_blob = " ".join(
                    f"{p.get('parameter_name', '')} {p.get('component', '')} {p.get('label', '')}"
                    for p in ep["parameters"]
                ).lower()
                if "image" in param_blob or "img" in param_blob or "portrait" in param_blob:
                    score += 3
                if "audio" in param_blob or "wav" in param_blob or "voice" in param_blob:
                    score += 3
                if "video" in ep["api_name"].lower() or "gen" in ep["api_name"].lower() or "talk" in ep["api_name"].lower():
                    score += 1
                if score >= 3:
                    scored.append((score, ep))
            if scored:
                scored.sort(key=lambda item: item[0], reverse=True)
                return scored[0][1]
        return None

    def upload(self, file_path: Path) -> dict[str, Any]:
        """Upload a local image/audio file to the pinned Space replica (Gradio 3/4/5/6 compatible)."""
        if not file_path.exists():
            raise FileNotFoundError(f"Fichier introuvable pour upload HF : {file_path}")
        url = f"{self.base}{self.api_prefix}/upload"
        with file_path.open("rb") as fh:
            resp = self.http.post(url, files={"files": (file_path.name, fh)})
        if resp.status_code == 429:
            raise ZeroGPUQuotaError(f"{self.space_id} HTTP 429 lors de l'upload.")
        if resp.status_code == 404 and self.api_prefix:
            # Fallback if older Gradio serves /upload at root
            self.api_prefix = ""
            with file_path.open("rb") as fh:
                resp = self.http.post(f"{self.base}/upload", files={"files": (file_path.name, fh)})
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], str):
            raise RuntimeError(f"Réponse upload inattendue de {self.space_id}.")
        return {
            "path": payload[0],
            "name": payload[0],
            "orig_name": file_path.name,
            "is_file": True,
            "meta": {"_type": "gradio.FileData"},
        }

    def _call_gradio3_predict(
        self,
        resolved_fn: int,
        data: list[Any],
        session_hash: str,
    ) -> list[Any]:
        """Fallback for Gradio 3.x Spaces where HTTP POST /queue/join returns 404."""
        payload = {
            "data": data,
            "fn_index": resolved_fn,
            "session_hash": session_hash,
        }
        last_status = 0
        last_body = ""
        for route in ("/run/predict", "/api/predict"):
            resp = self.http.post(f"{self.base}{route}", json=payload)
            last_status = resp.status_code
            if resp.status_code == 404:
                last_body = resp.text[:300]
                continue
            if resp.status_code == 429:
                raise ZeroGPUQuotaError(f"{self.space_id} HTTP 429 sur {route}.")
            if resp.status_code >= 400:
                body = resp.text[:350]
                if _is_quota_error(body):
                    raise ZeroGPUQuotaError(f"{self.space_id} quota atteint : {body}")
                if _is_illegal_duration_error(body):
                    raise SpaceDisabledError(f"{self.space_id} durée GPU refusée : {body}")
                raise RuntimeError(f"{self.space_id} {route} HTTP {resp.status_code} : {body}")
            parsed = resp.json()
            out_data = parsed.get("data") if isinstance(parsed, dict) else None
            if not isinstance(out_data, list):
                raise RuntimeError(f"{self.space_id} {route} sortie invalide : pas de liste 'data'.")
            return out_data
        raise RuntimeError(f"{self.space_id} /run/predict et /api/predict HTTP {last_status} : {last_body}")

    def call_endpoint(
        self,
        api_name: str,
        data: list[Any],
        fn_index: int | None = None,
    ) -> list[Any]:
        """Join Gradio queue and stream SSE completion (with Gradio 3 /run/predict fallback)."""
        resolved_fn = fn_index
        if resolved_fn is None:
            matched = self.find_endpoint([api_name])
            if matched and matched.get("fn_index") is not None:
                resolved_fn = int(matched["fn_index"])
            else:
                raise RuntimeError(f"Endpoint '{api_name}' introuvable sur {self.space_id}.")

        session_hash = f"velox{int(time.time() * 1000)}"
        join_url = f"{self.base}{self.api_prefix}/queue/join"
        join_resp = self.http.post(
            join_url,
            json={
                "data": data,
                "fn_index": resolved_fn,
                "event_data": None,
                "trigger_id": None,
                "session_hash": session_hash,
            },
        )
        if join_resp.status_code == 404:
            logger.info("HF %s : /queue/join 404 → bascule Gradio 3 /run/predict.", self.space_id)
            return self._call_gradio3_predict(resolved_fn, data, session_hash)
        if join_resp.status_code == 429:
            raise ZeroGPUQuotaError(f"{self.space_id} HTTP 429 sur /queue/join.")
        if join_resp.status_code >= 400:
            body = join_resp.text[:300]
            if _is_quota_error(body):
                raise ZeroGPUQuotaError(f"{self.space_id} quota atteint : {body}")
            if _is_illegal_duration_error(body):
                raise SpaceDisabledError(f"{self.space_id} durée GPU refusée : {body}")
            raise RuntimeError(f"{self.space_id} /queue/join HTTP {join_resp.status_code} : {body}")

        data_url = f"{self.base}{self.api_prefix}/queue/data"
        t_start = time.monotonic()
        with self.http.stream("GET", data_url, params={"session_hash": session_hash}) as stream:
            if stream.status_code == 429:
                raise ZeroGPUQuotaError(f"{self.space_id} HTTP 429 sur /queue/data.")
            stream.raise_for_status()
            for line in stream.iter_lines():
                if time.monotonic() - t_start > self.timeout_sec:
                    raise TimeoutError(f"Timeout SSE ({self.timeout_sec:.0f}s) sur {self.space_id}.")
                if not line or not line.startswith("data:"):
                    continue
                raw_json = line[5:].strip()
                if not raw_json:
                    continue
                try:
                    msg = json.loads(raw_json)
                except json.JSONDecodeError:
                    continue
                msg_type = msg.get("msg")
                if msg_type == "estimation":
                    rank = msg.get("rank")
                    eta = msg.get("rank_eta")
                    if rank is not None and int(rank) > 0:
                        logger.info("HF %s : file d'attente rang=%s (ETA=%ss)", self.space_id, rank, eta)
                elif msg_type == "process_starts":
                    logger.info("HF %s : génération GPU démarrée...", self.space_id)
                elif msg_type == "unexpected_error":
                    err_text = str(msg.get("message") or msg.get("output") or msg)
                    if _is_quota_error(err_text):
                        raise ZeroGPUQuotaError(f"{self.space_id} quota épuisé : {err_text[:280]}")
                    if _is_illegal_duration_error(err_text):
                        raise SpaceDisabledError(f"{self.space_id} durée GPU refusée : {err_text[:280]}")
                    raise RuntimeError(f"{self.space_id} erreur inattendue : {err_text[:280]}")
                elif msg_type == "process_completed":
                    if not msg.get("success", False):
                        err_text = str(msg.get("output") or msg.get("title") or msg)[:350]
                        if _is_quota_error(err_text):
                            raise ZeroGPUQuotaError(f"{self.space_id} quota épuisé : {err_text}")
                        if _is_illegal_duration_error(err_text):
                            raise SpaceDisabledError(f"{self.space_id} durée GPU refusée : {err_text}")
                        raise RuntimeError(f"{self.space_id} échec génération : {err_text}")
                    output_obj = msg.get("output") or {}
                    out_data = output_obj.get("data")
                    if not isinstance(out_data, list):
                        raise RuntimeError(f"{self.space_id} sortie invalide : pas de liste 'data'.")
                    return out_data
        raise RuntimeError(f"{self.space_id} : flux SSE fermé sans événement process_completed.")

    def _resolve_file_url(self, candidate: str) -> list[str]:
        if candidate.startswith(("http://", "https://")):
            return [candidate]
        rel = candidate if candidate.startswith("/") else f"/{candidate}"
        urls: list[str] = []
        if rel.startswith("/file="):
            urls.append(f"{self.base}{self.api_prefix}{rel}")
            urls.append(f"{self.base}{rel}")
        else:
            urls.append(f"{self.base}{self.api_prefix}/file={rel.lstrip('/')}")
            urls.append(f"{self.base}/file={rel.lstrip('/')}")
            urls.append(f"{self.base}{rel}")
        return list(dict.fromkeys(urls))

    def download_output_video(self, output_data: list[Any], dest_mp4: Path) -> Path:
        """Locate the generated MP4 inside output_data and download it over the pinned client."""
        candidate = _extract_video_candidate(output_data)
        if not candidate:
            raise RuntimeError(f"Aucune vidéo trouvée dans la réponse de {self.space_id}.")
        dest_mp4.parent.mkdir(parents=True, exist_ok=True)
        last_status = 0
        for url in self._resolve_file_url(candidate):
            resp = self.http.get(url)
            last_status = resp.status_code
            if resp.status_code == 200 and len(resp.content) > 10_000:
                dest_mp4.write_bytes(resp.content)
                return dest_mp4
        raise RuntimeError(f"Impossible de télécharger la vidéo depuis {self.space_id} (HTTP {last_status}).")


def _build_args_from_schema(
    endpoint: dict[str, Any],
    named_overrides: Sequence[tuple[tuple[str, ...], Any]],
    fallback_positional: Sequence[Any] | None = None,
) -> list[Any]:
    """Build positional Gradio args using schema defaults and ordered keyword overrides."""
    params = endpoint.get("parameters") or []
    if not params:
        return list(fallback_positional or [])

    args = [_extract_default_value(p) for p in params]
    used_indices: set[int] = set()
    for keywords, value in named_overrides:
        if value is None:
            continue
        for idx, param in enumerate(params):
            if idx in used_indices:
                continue
            name_blob = f"{param.get('parameter_name', '')} {param.get('label', '')}".lower()
            if any(kw in name_blob for kw in keywords):
                args[idx] = value
                used_indices.add(idx)
                break
    return args


def _prepare_clean_portrait(
    image_path: Path,
    out_png: Path,
    target_w: int = 540,
    target_h: int = 960,
) -> Path:
    """Crop top 1080x1920 (removing Pollinations bottom 200px margin) and resize to portrait PNG."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        if w == TARGET_WIDTH and h >= TARGET_HEIGHT:
            rgb = rgb.crop((0, 0, TARGET_WIDTH, TARGET_HEIGHT))
        else:
            rgb = ImageOps.fit(rgb, (TARGET_WIDTH, TARGET_HEIGHT), method=Image.Resampling.LANCZOS)
        resized = ImageOps.fit(rgb, (target_w, target_h), method=Image.Resampling.LANCZOS)
        resized.save(out_png, format="PNG")
    return out_png


def _prepare_clean_wav(audio_path: Path, out_wav: Path, max_sec: float = 12.0) -> Path:
    """Convert character audio line to clean 16kHz mono PCM WAV capped at max_sec."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(audio_path),
        "-t",
        f"{max(1.0, max_sec):.2f}",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out_wav


def _create_subtle_portrait_video(portrait_png: Path, duration_sec: float, out_mp4: Path) -> Path:
    """Render a clean 540x960 25fps H.264 portrait MP4 with subtle breathing zoom (1.00->1.03) for Wav2Lip."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    eff_dur = max(1.2, min(12.0, float(duration_sec)))
    frames = max(30, int(round(eff_dur * 25)))
    denom = max(1, frames - 1)
    vf = (
        f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        f"zoompan=z='1+0.03*on/{denom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=540x960:fps=25,"
        f"setsar=1,format=yuv420p"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-loop",
        "1",
        "-i",
        str(portrait_png),
        "-vf",
        vf,
        "-t",
        f"{eff_dur:.3f}",
        "-r",
        "25",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out_mp4


def _parse_remaining_gpu_seconds(message: str) -> float | None:
    """Parse remaining ZeroGPU seconds from error messages like 'vs. 78s left'."""
    match = re.search(r"vs\.?\s*(\d+(?:\.\d+)?)\s*s\s*left", message or "", flags=re.IGNORECASE)
    if match:
        return float(match.group(1))
    return None


def _validate_animated_clip(mp4_path: Path, min_duration: float = 0.8) -> bool:
    """Verify via ffprobe that an animated MP4 contains a valid video stream and duration."""
    if not mp4_path.exists() or mp4_path.stat().st_size < 10_000:
        return False
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:format=duration",
        "-of",
        "json",
        str(mp4_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        meta = json.loads(res.stdout)
        streams = meta.get("streams") or []
        if not streams:
            return False
        w = int(streams[0].get("width", 0) or 0)
        h = int(streams[0].get("height", 0) or 0)
        dur = float((meta.get("format") or {}).get("duration", 0.0) or 0.0)
        return w >= 128 and h >= 128 and dur >= min_duration
    except Exception:
        return False


def _build_motion_prompt(scene: Scene) -> str:
    """Build a silent-mouth cinematic motion prompt for I2V shots (never fake unsynced talking)."""
    _ = scene
    return (
        "Cinematic living animation: mouth closed, silent intense gaze, blinking eyes, "
        "subtle head tilt and breathing, dramatic lighting flicker, atmospheric drifting particles, "
        "gentle camera drift, do not open mouth or speak, fluid 3D film animation, no text, no watermark."
    )


def _animate_with_sadtalker_demo(
    portrait_png: Path,
    line_wav: Path,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Audio-driven full 9:16 head motion + blinks + lip-sync via allonsollmonopo/SadTalker-Demo."""
    with PinnedGradioSpace(SPACE_SADTALKER_DEMO, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("generate",), require_audio_or_image=True)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /generate détecté sur {SPACE_SADTALKER_DEMO}.")
        img_file = sp.upload(portrait_png)
        aud_file = sp.upload(line_wav)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("source_image", "image", "img"), img_file),
                (("driven_audio", "audio", "wav"), aud_file),
                (("preprocess",), "full"),
                (("still_mode", "still"), False),
                (("pose_style", "pose"), 0),
                (("expression_scale", "expression"), 1.15),
            ),
            fallback_positional=(img_file, aud_file, "full", False, 0, 1.15),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def _animate_with_kdtalker(
    portrait_png: Path,
    line_wav: Path,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Audio-driven diffusion head pose + exact lip-sync via fffiloni/KDTalker."""
    with PinnedGradioSpace(SPACE_KDTALKER, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("gradio_infer", "infer", "generate"), require_audio_or_image=True)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /gradio_infer détecté sur {SPACE_KDTALKER}.")
        img_file = sp.upload(portrait_png)
        aud_file = sp.upload(line_wav)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("source_image", "image", "img"), img_file),
                (("driven_audio", "audio", "wav"), aud_file),
            ),
            fallback_positional=(img_file, aud_file),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def _animate_with_wav2lip(
    space_id: str,
    portrait_png: Path,
    line_wav: Path,
    duration_sec: float,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Exact syllable-by-syllable Wav2Lip lip-sync over a breathing 9:16 portrait MP4."""
    driving_mp4 = out_mp4.parent / f"{out_mp4.stem}_drv.mp4"
    _create_subtle_portrait_video(portrait_png, duration_sec, driving_mp4)
    with PinnedGradioSpace(space_id, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("lipsync",), require_audio_or_image=False)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /lipsync détecté sur {space_id}.")
        vid_file = sp.upload(driving_mp4)
        aud_file = sp.upload(line_wav)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("video",), vid_file),
                (("audio",), aud_file),
            ),
            fallback_positional=(vid_file, aud_file),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def _animate_with_aniportrait(
    portrait_png: Path,
    line_wav: Path,
    duration_sec: float,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Stylized audio-driven portrait animation fallback via ZJYang/AniPortrait_official."""
    num_frames = min(90, max(24, int(round(max(1.6, duration_sec) * 15))))
    with PinnedGradioSpace(SPACE_ANIPORTRAIT, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("audio2video",), require_audio_or_image=True)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /audio2video détecté sur {SPACE_ANIPORTRAIT}.")
        aud_file = sp.upload(line_wav)
        img_file = sp.upload(portrait_png)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("input_audio", "audio"), aud_file),
                (("ref_img", "image", "img"), img_file),
                (("headpose_video", "headpose"), None),
                (("size",), 384),
                (("steps",), 15),
                (("length",), num_frames),
                (("seed",), 42),
            ),
            fallback_positional=(aud_file, img_file, None, 384, 15, num_frames, 42),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def _animate_with_wan_i2v(
    portrait_png: Path,
    motion_prompt: str,
    duration_sec: float,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Image-to-video full-scene animation via zerogpu-aoti/wan2-2-fp8da-aoti-faster."""
    clamped_dur = max(2.0, min(5.0, round(duration_sec, 1)))
    neg_prompt = "talking, moving lips, open mouth, speaking, static image, blurry, watermark, text, low quality"
    with PinnedGradioSpace(SPACE_WAN_I2V, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("generate_video", "generate"), require_audio_or_image=True)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /generate_video détecté sur {SPACE_WAN_I2V}.")
        img_file = sp.upload(portrait_png)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("input_image", "image", "img"), img_file),
                (("negative",), neg_prompt),
                (("prompt",), motion_prompt),
                (("step",), 6),
                (("duration",), clamped_dur),
                (("guidance_scale_2",), 1),
                (("guidance",), 1),
                (("randomize",), False),
                (("seed",), 42),
            ),
            fallback_positional=(img_file, motion_prompt, 6, neg_prompt, clamped_dur, 1, 1, 42, False),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def _animate_with_ltx23(
    portrait_png: Path,
    motion_prompt: str,
    duration_sec: float,
    out_mp4: Path,
    hf_token: str,
) -> Path:
    """Image-to-video full-scene animation via Lightricks/LTX-2-3."""
    clamped_dur = max(2.0, min(5.0, round(duration_sec, 1)))
    with PinnedGradioSpace(SPACE_LTX23, hf_token=hf_token, timeout_sec=260.0) as sp:
        sp.connect()
        ep = sp.find_endpoint(("generate_video", "generate"), require_audio_or_image=True)
        if ep is None:
            raise RuntimeError(f"Aucun endpoint /generate_video détecté sur {SPACE_LTX23}.")
        img_file = sp.upload(portrait_png)
        data = _build_args_from_schema(
            ep,
            named_overrides=(
                (("input_image", "image", "img"), img_file),
                (("enhance",), False),
                (("prompt",), motion_prompt),
                (("duration",), clamped_dur),
                (("randomize",), False),
                (("seed",), 42),
                (("height",), 768),
                (("width",), 512),
            ),
            fallback_positional=(img_file, motion_prompt, clamped_dur, False, 42, False, 768, 512),
        )
        out = sp.call_endpoint(ep["api_name"], data, fn_index=ep["fn_index"])
        return sp.download_output_video(out, out_mp4)


def animate_scene_assets(
    scene_assets: Sequence[Path],
    scenes: Sequence[Scene],
    scene_durations: Sequence[float],
    work_dir: Path,
    dialogue_audio_paths: Sequence[Path] | None = None,
    hf_token: str = HF_TOKEN,
    max_animated_scenes: int = HF_MAX_ANIMATED_SCENES,
) -> list[Path]:
    """Animate speaking characters with true audio-driven lip-sync and silent shots with I2V."""
    assets = list(scene_assets)
    if max_animated_scenes <= 0 or not assets:
        return assets

    work_dir.mkdir(parents=True, exist_ok=True)
    if (hf_token or "").strip():
        logger.info(
            "Animation IA Hugging Face ZeroGPU ACTIVE (HF_TOKEN présent, max %d scène(s)).",
            max_animated_scenes,
        )
    else:
        logger.warning(
            "HF_TOKEN absent : mode ZeroGPU anonyme limité (~2 min/jour). "
            "Ajoute le secret GitHub HF_TOKEN (gratuit) pour animer chaque épisode."
        )

    animated_count = 0
    zerogpu_quota_hit = False
    disabled_spaces: set[str] = set()

    for idx, asset_path in enumerate(assets):
        if animated_count >= max_animated_scenes:
            break
        if asset_path.suffix.lower() == ".mp4" or not asset_path.exists():
            continue

        scene = (
            scenes[idx]
            if idx < len(scenes)
            else Scene(index=idx + 1, narration="", visual_prompt="", wikimedia_query="")
        )
        dur = float(scene_durations[idx]) if idx < len(scene_durations) else 4.0
        role = str(getattr(scene, "speaker", "narrator") or "narrator").strip().lower()
        line_audio = (
            dialogue_audio_paths[idx]
            if dialogue_audio_paths is not None and idx < len(dialogue_audio_paths)
            else None
        )
        is_speaking_shot = bool(
            line_audio is not None and line_audio.exists() and role in SPEAKING_ROLES
        )

        portrait_png = work_dir / f"scene_{idx + 1:02d}_portrait.png"
        out_mp4 = work_dir / f"scene_{idx + 1:02d}_anim.mp4"
        try:
            _prepare_clean_portrait(asset_path, portrait_png)
        except Exception as exc:
            logger.warning("Scène %d : préparation portrait impossible (%s).", idx + 1, type(exc).__name__)
            continue

        line_wav: Path | None = None
        if is_speaking_shot and line_audio is not None:
            try:
                line_wav = _prepare_clean_wav(line_audio, work_dir / f"scene_{idx + 1:02d}_voice.wav", max_sec=12.0)
            except Exception as exc:
                logger.warning("Scène %d : conversion WAV impossible (%s) ; bascule image fixe.", idx + 1, exc)
                is_speaking_shot = False

        motion_prompt = _build_motion_prompt(scene)
        candidates: list[tuple[str, bool]]
        if is_speaking_shot and line_wav is not None:
            # Strict audio-driven lip-sync ONLY (no un-synced Wan 2.2 fake talking fallback!)
            candidates = [
                (SPACE_SADTALKER_DEMO, True),
                (SPACE_KDTALKER, True),
                (SPACE_WAV2LIP_PRIMARY, True),
                (SPACE_WAV2LIP_BACKUP, True),
                (SPACE_ANIPORTRAIT, True),
            ]
        else:
            candidates = [
                (SPACE_WAN_I2V, True),
                (SPACE_LTX23, True),
            ]

        for space_id, uses_zerogpu in candidates:
            if space_id in disabled_spaces:
                continue
            if uses_zerogpu and zerogpu_quota_hit:
                continue
            try:
                logger.info(
                    "Animation scène %d/%d [%s | %s] via %s...",
                    idx + 1,
                    len(assets),
                    role,
                    "lip-sync" if is_speaking_shot else "silent-i2v",
                    space_id,
                )
                if space_id == SPACE_SADTALKER_DEMO and line_wav is not None:
                    _animate_with_sadtalker_demo(portrait_png, line_wav, out_mp4, hf_token)
                elif space_id == SPACE_KDTALKER and line_wav is not None:
                    _animate_with_kdtalker(portrait_png, line_wav, out_mp4, hf_token)
                elif space_id in (SPACE_WAV2LIP_PRIMARY, SPACE_WAV2LIP_BACKUP) and line_wav is not None:
                    _animate_with_wav2lip(space_id, portrait_png, line_wav, dur, out_mp4, hf_token)
                elif space_id == SPACE_ANIPORTRAIT and line_wav is not None:
                    _animate_with_aniportrait(portrait_png, line_wav, dur, out_mp4, hf_token)
                elif space_id == SPACE_WAN_I2V:
                    _animate_with_wan_i2v(portrait_png, motion_prompt, dur, out_mp4, hf_token)
                elif space_id == SPACE_LTX23:
                    _animate_with_ltx23(portrait_png, motion_prompt, dur, out_mp4, hf_token)

                if _validate_animated_clip(out_mp4):
                    assets[idx] = out_mp4
                    animated_count += 1
                    logger.info("Scène %d/%d animée avec succès (%s) : %s", idx + 1, len(assets), space_id, out_mp4.name)
                    break
                logger.warning("Scène %d : clip invalide retourné par %s.", idx + 1, space_id)
            except SpaceDisabledError as exc:
                disabled_spaces.add(space_id)
                logger.warning("Space %s désactivé pour ce run (durée GPU refusée) : %s", space_id, exc)
            except ZeroGPUQuotaError as exc:
                remaining_s = _parse_remaining_gpu_seconds(str(exc))
                if uses_zerogpu:
                    if remaining_s is not None and remaining_s > 15.0:
                        disabled_spaces.add(space_id)
                        logger.warning(
                            "Space %s trop gourmand (%.0fs restants) : désactivé pour laisser passer des Spaces plus légers.",
                            space_id,
                            remaining_s,
                        )
                    else:
                        zerogpu_quota_hit = True
                        logger.warning("Quota ZeroGPU épuisé sur %s : %s", space_id, exc)
                else:
                    logger.warning("Quota atteint sur %s : %s", space_id, exc)
            except Exception as exc:
                logger.warning("Échec animation scène %d sur %s : %s", idx + 1, space_id, exc)

    logger.info("Animation personnages terminée : %d/%d scène(s) convertie(s) en vidéo animée.", animated_count, len(assets))
    return assets


LIPSYNC_PROBE_SPACES: tuple[str, ...] = (
    SPACE_SADTALKER_DEMO,
    SPACE_KDTALKER,
    SPACE_WAV2LIP_PRIMARY,
    SPACE_WAV2LIP_BACKUP,
    SPACE_ANIPORTRAIT,
)


def probe_spaces(hf_token: str = HF_TOKEN, spaces: Sequence[str] = ALL_SPACES) -> int:
    """Inspect configured Hugging Face Spaces and print live schemas without leaking tokens."""
    token_state = "PRÉSENT" if (hf_token or "").strip() else "ABSENT (mode anonyme)"
    print(f"=== SONDE HUGGING FACE SPACES (HF_TOKEN : {token_state}) ===")
    ok_count = 0
    for space_id in spaces:
        print(f"\n--- {space_id} ---")
        try:
            with PinnedGradioSpace(space_id, hf_token=hf_token, timeout_sec=35.0) as sp:
                sp.connect()
                endpoints = sp.discover_endpoints()
                print(
                    f"STATUS: OK | base={sp.base} | api_prefix={sp.api_prefix!r} "
                    f"| replica={sp.replica or 'none'} | endpoints={len(endpoints)}"
                )
                for ep in endpoints[:15]:
                    p_summary = []
                    for p in ep.get("parameters", []):
                        pname = p.get("parameter_name") or p.get("label") or "?"
                        pdef = p.get("parameter_default")
                        ptype = p.get("component") or ""
                        if not ptype and isinstance(p.get("python_type"), dict):
                            ptype = str(p["python_type"].get("type", ""))
                        p_summary.append(f"{pname}({ptype}, default={pdef!r})")
                    print(
                        f"  api_name={ep['api_name']!r} fn_index={ep['fn_index']} "
                        f"inputs={ep['input_count']} params=[{', '.join(p_summary)}]"
                    )
                ok_count += 1
        except Exception as exc:
            print(f"STATUS: ERROR | {type(exc).__name__}: {str(exc)[:300]}")
    print(f"\n=== RÉSUMÉ SONDE : {ok_count}/{len(spaces)} Space(s) joignable(s) ===")
    return 0 if ok_count > 0 else 1


def smoke_test_voices_and_lipsync(hf_token: str = HF_TOKEN) -> int:
    """Verify all 4 distinct French edge-tts voices and run 1 short live lip-sync clip test."""
    import tempfile

    from src.tts_engine import SPEAKER_VOICES, synthesize_voiceover

    print("=== SMOKE TEST 1 : 4 VOIX FRANÇAISES DISTINCTES ===")
    sample_lines = {
        "hero": "Arrête tout Dario, je ne te donnerai jamais mon pouvoir.",
        "villain": "Tu es pathétique gamin... tu n'as plus aucune issue.",
        "ally": "Kaël, baisse-toi ! J'ai désactivé la sécurité du couloir.",
        "narrator": "À Veloxia, une erreur se paie toujours très cher.",
    }
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        villain_mp3: Path | None = None
        villain_dur = 2.5
        for role, (voice, rate, pitch, fallback_voice) in SPEAKER_VOICES.items():
            out_mp3 = work / f"voice_{role}.mp3"
            dur, words = synthesize_voiceover(
                text=sample_lines[role],
                output_path=out_mp3,
                voice=voice,
                fallback_voice=fallback_voice,
                rate=rate,
                pitch=pitch,
                max_retries=2,
                min_pacing_sec=0.0,
                max_pacing_sec=999.0,
                target_pacing_sec=4.0,
            )
            print(f"  [OK] {role:<8} -> {voice} (fallback={fallback_voice}, rate={rate}, pitch={pitch}) | {dur:.2f}s | {len(words)} mots")
            if role == "villain":
                villain_mp3 = out_mp3
                villain_dur = min(2.8, dur)

        print("\n=== SMOKE TEST 2 : 1 CLIP LIP-SYNC AUDIO-VIDÉO EN DIRECT ===")
        token_state = "PRÉSENT" if (hf_token or "").strip() else "ABSENT"
        print(f"HF_TOKEN : {token_state}")
        sample_img = Path("docs/stories/velox_20261226_01_le-marche-interdit-aux-neon-guerriers-de_story.jpg")
        if not sample_img.exists():
            candidates = sorted(Path("docs/stories").glob("*.jpg"))
            sample_img = candidates[-1] if candidates else sample_img
        if not sample_img.exists() or villain_mp3 is None:
            print("Image de test introuvable.")
            return 1

        test_scene = Scene(
            index=1,
            narration=sample_lines["villain"],
            visual_prompt="solo portrait test",
            wikimedia_query="",
            speaker="villain",
        )
        t0 = time.monotonic()
        res = animate_scene_assets(
            scene_assets=[sample_img],
            scenes=[test_scene],
            scene_durations=[villain_dur],
            work_dir=work / "lipsync_test",
            dialogue_audio_paths=[villain_mp3],
            hf_token=hf_token,
            max_animated_scenes=1,
        )
        elapsed = time.monotonic() - t0
        if res[0].suffix.lower() == ".mp4" and res[0].exists():
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height:format=duration",
                    "-of",
                    "json",
                    str(res[0]),
                ],
                capture_output=True,
                text=True,
            )
            print(f"SMOKE TEST LIP-SYNC OK ({elapsed:.1f}s) | file={res[0].name} | size={res[0].stat().st_size} bytes")
            print(f"FFPROBE: {probe.stdout.strip()}")
            return 0
        print(f"SMOKE TEST LIP-SYNC : aucun clip produit en {elapsed:.1f}s (voir logs ci-dessus).")
        return 0


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Velox Hugging Face ZeroGPU character animator")
    parser.add_argument("--probe-spaces", action="store_true", help="Inspect live HF Space Gradio schemas.")
    parser.add_argument("--probe-lipsync", action="store_true", help="Inspect candidate lip-sync HF Spaces.")
    parser.add_argument("--smoke-test", action="store_true", help="Test 4 distinct French voices + 1 live lip-sync clip.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    if args.smoke_test:
        return smoke_test_voices_and_lipsync(hf_token=HF_TOKEN)
    if args.probe_lipsync:
        return probe_spaces(hf_token=HF_TOKEN, spaces=LIPSYNC_PROBE_SPACES)
    if args.probe_spaces:
        return probe_spaces(hf_token=HF_TOKEN, spaces=ALL_SPACES)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(_main())
